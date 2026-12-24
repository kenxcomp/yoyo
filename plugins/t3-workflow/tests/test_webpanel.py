"""Request guards of the shared loopback shell, over real sockets."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from webpanel import loopback

TOKEN = "a" * 43


class App:
    def __init__(self):
        self.bodies = []

    def state(self):
        return {"calls": len(self.bodies)}

    def handle_action(self, body):
        self.bodies.append(body)
        if body == {"action": "conflict"}:
            raise loopback.Conflict("已过期", {"current": True})
        if body == {"action": "refuse"}:
            raise RuntimeError("busy")
        return {"body": body}


class Shell(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        one, two = Path(temp.name, "one"), Path(temp.name, "two")
        for folder in (one, two):
            folder.mkdir()
        (one / "index.html").write_text("<p>page</p>")
        (two / "style.css").write_text("p{}")
        (one / "private.txt").write_text("private")
        self.app = App()
        self.server = loopback.server_for(self.app, {
            "/": (one / "index.html", "text/html"), "/style.css": (two / "style.css", "text/css")})
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.host, self.origin = self.server.host, "http://" + self.server.host

    def send(self, method, path, headers, body=b""):
        lines = [f"{method} {path} HTTP/1.1", *(f"{name}: {value}" for name, value in headers), "Connection: close"]
        with socket.create_connection(self.server.server_address, timeout=5) as conn:
            conn.sendall("\r\n".join(lines).encode() + b"\r\n\r\n" + body)
            with conn.makefile("rb") as reader:
                head, _, content = reader.read().partition(b"\r\n\r\n")
        return int(head.split()[1]), head.decode(), content

    def post(self, body, drop=(), extra=(), **changes):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        headers = {"Host": self.host, "Origin": self.origin, "X-Panel-Token": self.server.token,
                   "Content-Type": "application/json", "Content-Length": len(body)}
        headers.update({name.replace("_", "-"): value for name, value in changes.items()})
        status, _, content = self.send("POST", "/api/action", [
            *((name, value) for name, value in headers.items() if name not in drop), *extra], body)
        return status, json.loads(content)

    def test_A1_a_failed_write_check_returns_403_and_never_reaches_the_app(self):
        cases = {
            "wrong host": dict(Host="localhost"), "missing host": dict(drop=("Host",)),
            "repeated host": dict(extra=(("Host", self.host),)),
            "second host differs": dict(extra=(("Host", "wrong.invalid"),)),
            "wrong origin": dict(Origin="http://wrong.invalid"), "missing origin": dict(drop=("Origin",)),
            "null origin": dict(Origin="null"), "repeated origin": dict(extra=(("Origin", self.origin),)),
            "wrong token": dict(X_Panel_Token=TOKEN), "missing token": dict(drop=("X-Panel-Token",)),
            "form body": dict(Content_Type="application/x-www-form-urlencoded"),
            "missing type": dict(drop=("Content-Type",)),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertEqual(self.post({"action": "x"}, **change)[0], 403)
        self.assertEqual(self.app.bodies, [])
        self.assertEqual(self.post({"action": "x"}, Content_Type="application/json; charset=utf-8")[0], 200)

    def test_A1_reads_need_the_host_and_api_reads_need_the_token(self):
        host, token = ("Host", self.host), ("X-Panel-Token", self.server.token)
        self.assertEqual(self.send("GET", "/api/state", [host, token])[0], 200)
        self.assertEqual(self.send("GET", "/api/state", [host])[0], 403)
        for headers in ([], [("Host", "wrong.invalid")], [host, host]):
            for path in ("/", "/style.css", "/api/state"):
                with self.subTest(path=path, headers=headers):
                    self.assertEqual(self.send("GET", path, [*headers, token])[0], 403)

    def test_static_files_come_only_from_the_map(self):
        host = ("Host", self.host)
        status, head, body = self.send("GET", "/", [host])
        self.assertEqual((status, body), (200, b"<p>page</p>"))
        for part in ("Cache-Control: no-store", "default-src 'self'", "frame-ancestors 'none'", "nosniff"):
            self.assertIn(part, head)
        self.assertEqual(self.send("GET", "/style.css", [host])[2], b"p{}")
        for path in ("/private.txt", "/../one/private.txt", "/index.html", "/?x"):
            with self.subTest(path):
                self.assertEqual(self.send("GET", path, [host])[0], 404)

    def test_bodies_are_strict_json_within_the_limit(self):
        for body in (b'{"action":"a","action":"b"}', b'{"a":NaN}', b"\xff", b"", b"[" * 100000):
            with self.subTest(body[:30]):
                self.assertEqual(self.post(body)[0], 400)
        self.assertEqual(self.post(b"{}", Content_Length=loopback.BODY_LIMIT + 1)[0], 400)
        self.assertEqual(self.app.bodies, [])

    def test_A5_a_conflict_carries_the_current_state(self):
        self.assertEqual(self.post({"action": "conflict"}), (409, {"error": "已过期", "state": {"current": True}}))
        self.assertEqual(self.post({"action": "refuse"}), (409, {"error": "busy"}))


class Launch(unittest.TestCase):
    def start(self, code, **kwargs):
        output = io.StringIO()
        with redirect_stdout(output):
            loopback.launch([sys.executable, "-c", code], "测试面板", **kwargs)
        return output.getvalue()

    def test_A1_announces_only_a_valid_url(self):
        url = f"http://127.0.0.1:45678/#{TOKEN}"
        shown = json.loads(self.start(f"print({url!r})", t3_preview=True))
        self.assertEqual(shown, {"url": url, "open": True, "reuseExistingTab": False})
        with mock.patch.object(loopback, "open_external") as opened:
            code = f"import json,sys; print({url!r} if json.load(sys.stdin) == {{'a': 1}} else 'no payload')"
            self.assertEqual(self.start(code, payload={"a": 1}).strip(), url)
            opened.assert_called_once_with(url)
        for code, message in (("print('会话不存在')", "会话不存在"), ("pass", "测试面板启动失败"),
                              ("print('http://127.0.0.1:1/#short')", "无效的本地测试面板链接")):
            with self.subTest(code), self.assertRaisesRegex(ValueError, message):
                self.start(code)

    def test_panel_url_accepts_only_loopback_urls_with_a_token(self):
        for bad in (None, "", f"https://127.0.0.1:80/#{TOKEN}", f"http://localhost:80/#{TOKEN}",
                    f"http://127.0.0.1:99999/#{TOKEN}", f"http://127.0.0.1:80/x#{TOKEN}",
                    f"http://127.0.0.1:80/#{TOKEN}\n"):
            with self.subTest(bad), self.assertRaises(ValueError):
                loopback.panel_url(bad, "测试面板")


if __name__ == "__main__":
    unittest.main()
