"""HTTP security shell for local panels: loopback only, random port, and a token that stays in the URL fragment.

Every request needs exactly one matching Host. API requests also need the token, and writes need exactly one matching
Origin and a JSON content type. An app provides state() for GET /api/state and handle_action(body) for
POST /api/action. The model settings panel keeps its own server because its routes and localized errors differ.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
import subprocess
import time
import webbrowser

from communication.contracts import decode

BODY_LIMIT = 262144


class Conflict(Exception):
    """The request was based on outdated data and changed nothing. The reply carries the current state."""

    def __init__(self, message, state):
        super().__init__(message)
        self.state = state


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def reply(self, status, content, mime="application/json"):
        if not isinstance(content, bytes):
            content = json.dumps(content, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; object-src 'none'; form-action 'none'")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _single(self, name, expected):
        # A repeated header is refused: another reader could have used the other value.
        return self.headers.get_all(name) == [expected]

    def _handle(self, write=False):
        host = self.server.host
        if not self._single("Host", host):
            return self.reply(403, {"error": "Invalid Host header."})
        if not write and self.path in self.server.static:
            file, mime = self.server.static[self.path]
            return self.reply(200, file.read_bytes(), mime)
        if self.path != ("/api/action" if write else "/api/state"):
            return self.reply(404, {"error": "Not found."})
        token = self.headers.get("X-Panel-Token", "").encode()
        if (not secrets.compare_digest(token, self.server.token.encode())
                or (write and not self._single("Origin", "http://" + host))):
            return self.reply(403, {"error": "Invalid panel token."})
        if write and self.headers.get_content_type() != "application/json":
            return self.reply(403, {"error": "Invalid content type."})
        try:
            if write:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= BODY_LIMIT:
                    return self.reply(400, {"error": "Invalid JSON request."})
                result = self.server.app.handle_action(self._json(length))
            else:
                result = self.server.app.state()
            self.server.last_active = time.monotonic()
            return self.reply(200, result)
        except Conflict as exc:
            self.server.last_active = time.monotonic()
            return self.reply(409, {"error": str(exc), "state": exc.state})
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return self.reply(400, {"error": str(exc)})
        except RuntimeError as exc:
            return self.reply(409, {"error": str(exc)})
        except subprocess.TimeoutExpired as exc:
            return self.reply(504, {"error": f"Git operation timed out: {exc}"})
        except OSError as exc:
            return self.reply(500, {"error": str(exc)})

    def _json(self, length):
        try:
            return decode(self.rfile.read(length).decode("utf-8"))
        except RecursionError as exc:
            raise ValueError("Invalid JSON request.") from exc

    def do_GET(self):
        self._handle(False)

    def do_POST(self):
        self._handle(True)


def server_for(app, static):
    """static maps a URL path to (file Path, MIME type). An app that cannot load its state never gets a server."""
    app.state()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.host = "127.0.0.1:" + str(server.server_port)
    server.token = secrets.token_urlsafe(32)
    server.app = app
    server.static = static
    server.timeout = 1
    server.last_active = time.monotonic()
    return server


def serve(app, static, idle):
    """Print the panel URL, then answer requests until the panel has been idle for this many seconds."""
    with server_for(app, static) as server:
        print(f"http://{server.host}/#{server.token}", flush=True)
        while time.monotonic() - server.last_active < idle:
            server.handle_request()


def panel_url(value, name):
    if not isinstance(value, str):
        raise ValueError(f"缺少本地{name}链接。")
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/#[A-Za-z0-9_-]{43}", value)
    if not match or int(match[1]) > 65535:
        raise ValueError(f"无效的本地{name}链接。")
    return value


def open_external(url):
    if not webbrowser.open(url):
        raise ValueError("无法打开系统浏览器。")


def launch(command, name, *, payload=None, t3_preview=False, no_browser=False):
    """Start a detached panel server, wait for its URL and announce it. payload is sent as JSON on its stdin."""
    proc = subprocess.Popen(command, start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL if payload is None else subprocess.PIPE, text=True)
    try:
        if payload is not None:
            json.dump(payload, proc.stdin)
            proc.stdin.close()
        line = proc.stdout.readline().strip()
        if not line.startswith("http://127.0.0.1:"):
            raise ValueError(line or f"{name}启动失败。")
        url = panel_url(line, name)
    except BaseException:
        proc.terminate()
        raise
    finally:
        proc.stdout.close()
    if t3_preview:
        print(json.dumps({"url": url, "open": True, "reuseExistingTab": False}), flush=True)
    else:
        print(url, flush=True)
        if not no_browser:
            open_external(url)
