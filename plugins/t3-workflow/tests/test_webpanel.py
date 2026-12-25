"""Real-socket tests and CLI fixtures for local panel transport."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from webpanel import loopback

TOKEN = "a" * 43


def raw_request(address, method, path, headers, body=b""):
    lines = [f"{method} {path} HTTP/1.1", *(f"{name}: {value}" for name, value in headers), "Connection: close"]
    with socket.create_connection(address, timeout=5) as conn:
        conn.sendall("\r\n".join(lines).encode() + b"\r\n\r\n" + body)
        with conn.makefile("rb") as reader:
            head, _, content = reader.read().partition(b"\r\n\r\n")
    return int(head.split()[1]), head.decode(), content


def panel_request(address, token, method, path, hosts, origins, body=None):
    headers = [("Host", host) for host in hosts] + [("Origin", origin) for origin in origins]
    if token is not None:
        headers.append(("X-Panel-Token", token))
    data = b"" if body is None else json.dumps(body).encode()
    if body is not None:
        headers.extend([("Content-Type", "application/json"), ("Content-Length", len(data))])
    return raw_request(address, method, path, headers, data)


def assert_request_matrix(test, server, write_path, write_body, write_state):
    address = server.server_address
    test.assertEqual(address[0], "127.0.0.1")
    port = address[1]
    hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
    wrong_port = 1 if port != 1 else 2
    host_cases = [(host,) for host in hosts]
    host_cases += [(), (hosts[0], hosts[0]), (hosts[1], hosts[1]), hosts, hosts[::-1]]
    host_cases += [(host,) for host in (
        "localhost", "127.0.0.1", f"127.0.0.1:{wrong_port}", f"localhost:{wrong_port}",
        f"LOCALHOST:{port}", f"localhost.:{port}", f"localhost:{port} ",
        f"127.0.0.1:{port} ", f"[::1]:{port}", f"example.invalid:{port}",
    )]
    origins = tuple("http://" + host for host in hosts)
    origin_cases = [(origin,) for origin in origins]
    origin_cases += [(), (origins[0], origins[0]), (origins[1], origins[1]), origins, origins[::-1]]
    origin_cases += [(origin,) for origin in (
        "null", "http://localhost", f"http://localhost:{wrong_port}", f"http://LOCALHOST:{port}",
        f"http://localhost.:{port}", f"http://localhost:{port} ", f"http://[::1]:{port}",
        f"https://localhost:{port}", f"http://example.invalid:{port}",
    )]
    routes = (("GET", "/"), ("GET", "/api/state"), ("POST", write_path))
    for host_values in host_cases:
        valid_host = len(host_values) == 1 and host_values[0] in hosts
        for origin_values in origin_cases:
            for method, path in routes:
                write = method == "POST"
                allowed = valid_host and (not write or origin_values == ("http://" + host_values[0],))
                with test.subTest(host=host_values, origin=origin_values, method=method, path=path):
                    before = write_state() if write else None
                    status, headers, _ = panel_request(
                        address, server.token, method, path, host_values, origin_values,
                        write_body() if write else None,
                    )
                    if write and not allowed:
                        test.assertEqual((status, write_state()), (403, before))
                    else:
                        test.assertEqual(status, 200 if allowed else 403)
                        if write:
                            test.assertNotEqual(write_state(), before)
                    test.assertIn("Cache-Control: no-store", headers)
                    test.assertIn("frame-ancestors 'none'", headers)

    for host, origin in zip(hosts, origins):
        for bad_token in (None, "incorrect-token"):
            for method, path in routes:
                write = method == "POST"
                with test.subTest(host=host, token=bad_token, method=method, path=path):
                    before = write_state()
                    status, _, _ = panel_request(
                        address, bad_token, method, path, (host,), (origin,),
                        write_body() if write else None,
                    )
                    test.assertEqual(status, 200 if path == "/" else 403)
                    test.assertEqual(write_state(), before)
        with test.subTest(host=host, route="missing"):
            for headers, expected in (((host,), 404), ((host, host), 403)):
                test.assertEqual(panel_request(
                    address, None, "GET", "/missing", headers, (),
                )[0], expected)


def concurrent_writes(server, path, bodies):
    hosts = (f"127.0.0.1:{server.server_port}", f"localhost:{server.server_port}")
    jobs = [(host, origin) for host in hosts for origin in hosts]
    barrier = threading.Barrier(len(jobs))

    def send(job):
        index, (host, origin) = job
        barrier.wait(timeout=5)
        return panel_request(
            server.server_address, server.token, "POST", path, (host,),
            ("http://" + origin,), bodies[index // 2],
        )[0]

    with ThreadPoolExecutor(len(jobs)) as pool:
        return list(pool.map(send, enumerate(jobs)))


def preview_target(port, token):
    return {"target": {"kind": "environment-port", "port": port, "protocol": "http", "path": "/#" + token},
            "open": True, "reuseExistingTab": False}


CLI_HARNESS = """
import json
from pathlib import Path
import runpy
import subprocess
import sys
import webbrowser

events = sys.argv.pop(1)
sys.argv.pop(0)
script, command, *_ = sys.argv
sys.path.insert(0, str(Path(script).parent))
popen = subprocess.Popen

def record(kind, value):
    with open(events, "a") as stream:
        print(json.dumps([kind, value]), file=stream)

def spawn(*args, **kwargs):
    child = popen(*args, **kwargs)
    if kwargs.get("start_new_session"):
        record("server", child.pid)
    return child

def open_browser(url, *args, **kwargs):
    record("browser", url)
    return True

def reject_spawn(event, args):
    if event in {"subprocess.Popen", "os.system", "os.posix_spawn", "os.exec", "os.fork", "pty.spawn"}:
        record("spawn", None)
        raise AssertionError("open-external attempted to start a process")

if command == "open-external":
    sys.addaudithook(reject_spawn)
else:
    subprocess.Popen = spawn
webbrowser.open = open_browser
runpy.run_path(script, run_name="__main__")
"""


class PanelCLI:
    def __init__(self, test, script, repo, env):
        self.test, self.script, self.repo = test, script, repo
        self.env = {key: value for key, value in env.items() if key != "PYTHONPATH"}
        temp = tempfile.TemporaryDirectory()
        test.addCleanup(temp.cleanup)
        self.events = Path(temp.name) / "events.jsonl"

    def invoke(self, *args, stdin=""):
        self.events.write_text("")
        result = subprocess.run(
            [sys.executable, "-B", "-c", CLI_HARNESS, str(self.events), str(self.script), *args],
            cwd=self.repo, env=self.env, input=stdin, text=True, capture_output=True, timeout=15,
        )
        browsers, servers = [], []
        for line in self.events.read_text().splitlines():
            kind, value = json.loads(line)
            if kind == "server":
                servers.append(value)
                self.test.addCleanup(self.stop, value)
            else:
                self.test.assertEqual(kind, "browser")
                browsers.append(value)
        if args[0] == "open-external":
            self.test.assertEqual(servers, [])
        return result, browsers, servers

    @staticmethod
    def stop(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    def assert_serving(self, url):
        self.test.assertEqual((url.scheme, url.hostname, url.path, url.query),
                              ("http", "127.0.0.1", "/", ""))
        self.test.assertRegex(url.fragment, r"^[A-Za-z0-9_-]{43}$")
        status, _, body = panel_request(
            (url.hostname, url.port), url.fragment, "GET", "/api/state", (url.netloc,), (),
        )
        self.test.assertEqual(status, 200)
        return json.loads(body)

    def assert_preview_roundtrip(self, *flags, stdin=""):
        result, browser, servers = self.invoke("open", *flags, "--t3-preview", stdin=stdin)
        self.test.assertEqual(result.returncode, 0, result.stderr)
        self.test.assertEqual(browser, [])
        self.test.assertEqual(len(servers), 1)
        self.test.assertEqual(len(result.stdout.splitlines()), 1)
        payload = json.loads(result.stdout)
        self.test.assertTrue("target" in payload, "preview output must contain an environment-port target")
        target = payload["target"]
        self.test.assertIs(type(target["port"]), int)
        self.test.assertRegex(target["path"], r"^/#[A-Za-z0-9_-]{43}$")
        self.test.assertEqual(payload, preview_target(target["port"], target["path"][2:]))
        url = f"http://127.0.0.1:{target['port']}{target['path']}"
        state = self.assert_serving(urlsplit(url))
        self.assert_opens(url, stdin=result.stdout)
        self.test.assertEqual(self.assert_serving(urlsplit(url)), state)

    def assert_plain(self, *flags, stdin="", no_browser_supported=True):
        modes = ((), ("--no-browser",)) if no_browser_supported else ((),)
        for mode in modes:
            with self.test.subTest(mode=mode):
                result, browser, servers = self.invoke("open", *flags, *mode, stdin=stdin)
                self.test.assertEqual(result.returncode, 0, result.stderr)
                self.test.assertEqual(len(servers), 1)
                lines = result.stdout.splitlines()
                self.test.assertEqual(len(lines), 1)
                self.assert_serving(urlsplit(lines[0]))
                self.test.assertEqual(browser, [] if mode else lines)

    def assert_opens(self, url, *flags, stdin=""):
        result, browsers, _ = self.invoke("open-external", *flags, stdin=stdin)
        self.test.assertEqual(result.returncode, 0, result.stderr)
        self.test.assertEqual(browsers, [url])
        self.test.assertNotIn(urlsplit(url).fragment, result.stdout + result.stderr)

    def assert_external_payloads(self):
        for host in ("127.0.0.1", "localhost"):
            with self.test.subTest(host=host):
                url = f"http://{host}:49152/#{TOKEN}"
                self.assert_opens(url, stdin=json.dumps({"url": url}))
        for port in (1, 65535):
            with self.test.subTest(target_port=port):
                payload = dict(preview_target(port, TOKEN), open=False, reuseExistingTab=True)
                self.assert_opens(f"http://127.0.0.1:{port}/#{TOKEN}", stdin=json.dumps(payload))

    def assert_refusals(self):
        url = f"http://127.0.0.1:49152/#{TOKEN}"
        target = preview_target(49152, TOKEN)["target"]
        cases = {
            "array root": [],
            "null root": None,
            "string root": url,
            "number root": 49152,
            "boolean root": True,
            "missing both": {"open": True},
            "ambiguous": {"url": url, "target": target},
            "legacy type": {"url": 49152},
            "legacy scheme": {"url": url.replace("http:", "https:")},
            "legacy host": {"url": url.replace("127.0.0.1", "example.invalid")},
            "legacy path": {"url": url.replace("/#", "/other#")},
            "legacy zero port": {"url": url.replace("49152", "0")},
            "legacy large port": {"url": url.replace("49152", "65536")},
            "legacy missing port": {"url": url.replace(":49152", "")},
            "legacy query": {"url": url.replace("/#", "/?extra=1#")},
            "legacy token length": {"url": url + "x"},
            "legacy token charset": {"url": url[:-1] + "!"},
            "target type": {"target": target["path"]},
        }
        for key in target:
            cases[f"missing {key}"] = {"target": {k: v for k, v in target.items() if k != key}}
        cases["extra key"] = {"target": dict(target, extra=TOKEN)}
        for key, values in (
            ("kind", ("url", None)), ("protocol", ("https", None)),
            ("port", (0, -1, 65536, True, False, 49152.0, "49152", None)),
            ("path", (None, "/other#" + TOKEN, "/#" + TOKEN[:-1], "/#" + TOKEN + "x", "/#" + TOKEN[:-1] + "!")),
        ):
            for value in values:
                cases[f"{key}={value!r}"] = {"target": dict(target, **{key: value})}
        depth = 1_000_000  # Newer Python versions limit JSON depth by stack size, not by a fixed count.
        strict_json = {
            "duplicate root key": '{"url":' + json.dumps(url) + ',"url":' + json.dumps(url) + '}',
            "duplicate target key": '{"target":' + json.dumps(target)[:-1] + ',"port":49152}}',
            "malformed JSON": '{"url":' + json.dumps(url),
            "excessive nesting": json.dumps({"url": url})[:-1] + ',"extra":' + '[' * depth + '0' + ']' * depth + '}',
        }
        errors = {}
        for label, wire in {**{key: json.dumps(value) for key, value in cases.items()}, **strict_json}.items():
            with self.test.subTest(case=label):
                result, browsers, _ = self.invoke("open-external", stdin=wire)
                self.test.assertEqual(browsers, [])
                self.test.assertNotEqual(result.returncode, 0)
                self.test.assertNotIn(TOKEN, result.stdout + result.stderr)
                self.test.assertNotIn("Traceback", result.stderr)
                self.test.assertNotIn("usage:", result.stderr)
                self.test.assertTrue(result.stderr.strip())
                if label in strict_json:
                    errors[label] = result.stderr.strip()
        self.test.assertLessEqual(len(set(errors.values())), 1, errors)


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
        return raw_request(self.server.server_address, method, path, headers, body)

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

    def test_A1_host_origin_matrix(self):
        assert_request_matrix(self, self.server, "/api/action",
                              lambda: {"action": "matrix"}, lambda: list(self.app.bodies))

    def test_A1_concurrent_writes_match_their_own_host(self):
        bodies = [{"action": "canonical"}, {"action": "localhost"}]
        self.assertEqual(concurrent_writes(self.server, "/api/action", bodies), [200, 403, 403, 200])
        self.assertCountEqual(self.app.bodies, bodies)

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
        with self.subTest(mode="preview"):
            self.assertEqual(shown, preview_target(45678, TOKEN))
        with mock.patch.object(loopback, "open_external") as opened:
            code = f"import json,sys; print({url!r} if json.load(sys.stdin) == {{'a': 1}} else 'no payload')"
            self.assertEqual(self.start(code, payload={"a": 1}).strip(), url)
            opened.assert_called_once_with(url)
        for code, message in (("print('会话不存在')", "会话不存在"), ("pass", "测试面板启动失败"),
                              ("print('http://127.0.0.1:1/#short')", "无效的本地测试面板链接")):
            with self.subTest(code), self.assertRaisesRegex(ValueError, message):
                self.start(code)

    def test_panel_url_accepts_only_loopback_urls_with_a_token(self):
        for bad in (None, "", f"https://127.0.0.1:80/#{TOKEN}",
                    f"http://127.0.0.1:99999/#{TOKEN}", f"http://127.0.0.1:80/x#{TOKEN}",
                    f"http://127.0.0.1:80/#{TOKEN}\n"):
            with self.subTest(bad), self.assertRaises(ValueError):
                loopback.panel_url(bad, "测试面板")

    def test_panel_url_preserves_either_loopback_host(self):
        for host in ("127.0.0.1", "localhost"):
            with self.subTest(host=host):
                url = f"http://{host}:80/#{TOKEN}"
                try:
                    valid = loopback.panel_url(url, "测试面板")
                except ValueError as exc:
                    self.fail(f"valid {host} panel URL was refused: {exc}")
                self.assertEqual(valid, url)


if __name__ == "__main__":
    unittest.main()
