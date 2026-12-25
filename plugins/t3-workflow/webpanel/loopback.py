"""HTTP security shell for local panels: loopback only, random port, and a token that stays in the URL fragment.

Every request needs exactly one Host, 127.0.0.1:<port> or localhost:<port>. API requests also need the token, and
writes need exactly one Origin that names the same Host, and a JSON content type. An app provides state() for
GET /api/state and handle_action(body) for POST /api/action. The model settings panel overrides Handler._handle
because its routes and localized errors differ.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
import subprocess
import time
from urllib.parse import urlsplit
import webbrowser

from communication.contracts import decode

BODY_LIMIT = 262144
FRAGMENT = "/#[A-Za-z0-9_-]{43}"  # token_urlsafe(32) produces 43 unpadded characters.


class Conflict(Exception):
    """The request was based on outdated data and changed nothing. The reply carries the current state."""

    def __init__(self, message, state):
        super().__init__(message)
        self.state = state


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Do not persist URLs or local settings.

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

    # Host and Origin are read with get_all: a repeated header is refused, because another reader could have used the
    # other value. The matched Host belongs to one request, so it is returned and never stored on the shared server.
    def matched_host(self):
        values = self.headers.get_all("Host", [])
        return values[0] if len(values) == 1 and values[0] in self.server.hosts else None

    def origin_matches(self, host):
        return self.headers.get_all("Origin") == ["http://" + host]

    def authorized(self, host, write):
        token = self.headers.get("X-Panel-Token", "").encode()
        return (secrets.compare_digest(token, self.server.token.encode())
                and (not write or self.origin_matches(host)))

    def _handle(self, write=False):
        host = self.matched_host()
        if host is None:
            return self.reply(403, {"error": "Invalid Host header."})
        if not write and self.path in self.server.static:
            file, mime = self.server.static[self.path]
            return self.reply(200, file.read_bytes(), mime)
        if self.path != ("/api/action" if write else "/api/state"):
            return self.reply(404, {"error": "Not found."})
        if not self.authorized(host, write):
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


def bind_server(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.host = "127.0.0.1:" + str(server.server_port)
    # T3's environment-port preview opens the same loopback server as localhost.
    server.hosts = (server.host, "localhost:" + str(server.server_port))
    server.token = secrets.token_urlsafe(32)
    server.timeout = 1
    server.last_active = time.monotonic()
    return server


def server_for(app, static):
    """static maps a URL path to (file Path, MIME type). An app that cannot load its state never gets a server."""
    app.state()
    server = bind_server(Handler)
    server.app = app
    server.static = static
    return server


def serve(app, static, idle):
    serve_until_idle(server_for(app, static), idle)


def serve_until_idle(server, idle):
    """Print the panel URL, then answer requests until the panel has been idle for this many seconds."""
    with server:
        print(f"http://{server.host}/#{server.token}", flush=True)
        while time.monotonic() - server.last_active < idle:
            server.handle_request()


def panel_url(value, name):
    if not isinstance(value, str):
        raise ValueError(f"缺少本地{name}链接。")
    match = re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):([1-9][0-9]{0,4})" + FRAGMENT, value)
    if not match or int(match[1]) > 65535:
        raise ValueError(f"无效的本地{name}链接。")
    return value


def preview_request(url):
    """Arguments for T3's preview_open. Only the calling agent can run it in the current thread."""
    parts = urlsplit(url)
    return {"target": {"kind": "environment-port", "port": parts.port, "protocol": "http",
                       "path": "/#" + parts.fragment}, "open": True, "reuseExistingTab": False}


def external_url(payload, name):
    """Return the panel URL of untrusted launch JSON: {"target": ...}, or {"url": ...} from an older version."""
    if not isinstance(payload, dict) or not payload.keys() & {"url", "target"}:
        return panel_url(None, name)
    if "target" not in payload:
        return panel_url(payload["url"], name)
    target = payload["target"]
    # Check the port and path before joining them: port 80 and path "80/#..." would otherwise form port 8080.
    if ("url" in payload or not isinstance(target, dict) or target.keys() != {"kind", "port", "protocol", "path"}
            or target["kind"] != "environment-port" or target["protocol"] != "http"
            or type(target["port"]) is not int or not 1 <= target["port"] <= 65535
            or not isinstance(target["path"], str) or not re.fullmatch(FRAGMENT, target["path"])):
        raise ValueError(f"无效的本地{name}链接。")
    return f"http://127.0.0.1:{target['port']}{target['path']}"


def open_external_payload(stream, name):
    """Open the running panel that this launch JSON describes in the system browser."""
    try:
        payload = decode(stream.read())
    except (ValueError, RecursionError):
        # The decoder error can quote the payload or keep a copy of it, and the payload holds the token.
        raise ValueError(f"无法读取本地{name}的启动 JSON。") from None
    open_external(external_url(payload, name))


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
        # The first line is the URL or the reason for a failure. Never repeat a URL: it could hold a token.
        if not line.startswith("http://"):
            raise ValueError(line or f"{name}启动失败。")
        url = panel_url(line, name)
    except BaseException:
        proc.terminate()
        raise
    finally:
        proc.stdout.close()
    if t3_preview:
        print(json.dumps(preview_request(url)), flush=True)
    else:
        print(url, flush=True)
        if not no_browser:
            open_external(url)
