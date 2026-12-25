"""The local panel server of the Hub: three static files and one read-only view model."""
from pathlib import Path
import signal
import sys
import threading
import time

from webpanel import loopback

from . import view
from .scan import SCRIPT, Scanner

NAME = "Coordinator 总控台"
PREFIX = "t3-coordinator-hub: "
WEB = Path(__file__).resolve().parent / "web"
STATIC = {"/": (WEB / "index.html", "text/html"), "/style.css": (WEB / "style.css", "text/css"),
          "/app.js": (WEB / "app.js", "text/javascript")}


class HubHandler(loopback.Handler):
    def _handle(self, write=False):
        host = self.matched_host()
        if host is None:
            return self.reply(403, {"error": "Invalid Host header."})
        if write:
            # The body is never read, so the connection cannot be used again.
            self.close_connection = True
            return self.reply(405, {"error": "The panel is read-only."})
        if self.path in STATIC:
            file, mime = STATIC[self.path]
            return self.reply(200, file.read_bytes(), mime)
        if self.path != "/api/state":
            return self.reply(404, {"error": "Not found."})
        if not self.authorized(host, False) or not (self.headers.get_all("Origin") is None
                                                    or self.origin_matches(host)):
            return self.reply(403, {"error": "Invalid panel token or origin."})
        self.server.last_active = time.monotonic()
        try:
            state = view.build(self.server.scanner.scan(), self.server.texts)
        except Exception:
            # An exception text can hold a path.
            state = view.unavailable(time.time())
        self.server.last_active = time.monotonic()
        self.reply(200, state)


def _report_nothing(*_args):
    """A page that was closed during a request is normal, and a traceback would hold local paths."""


def serve(value, idle):
    """Run the panel for one validated input until it is idle or the process is told to stop."""
    scanner = Scanner(value["roots"])

    def stop(*_args):
        scanner.close()
        raise SystemExit(0)

    if threading.current_thread() is threading.main_thread():
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, stop)
    try:
        server = loopback.bind_server(HubHandler)
        server.scanner, server.texts = scanner, value["texts"]
        server.handle_error = _report_nothing
        loopback.serve_until_idle(server, idle)
    finally:
        scanner.close()


def launch(value, *, idle, t3_preview):
    command = [sys.executable, "-I", "-B", str(SCRIPT), "serve", "--idle", str(idle)]
    try:
        loopback.launch(command, NAME, payload=value, t3_preview=t3_preview)
    except ValueError as exc:
        # A failed server reports its reason on its first line, with the prefix that the caller adds again.
        raise ValueError(str(exc).removeprefix(PREFIX)) from exc
