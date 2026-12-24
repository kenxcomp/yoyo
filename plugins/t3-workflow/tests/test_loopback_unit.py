"""Pure helpers of the shared loopback shell: URL and launch JSON validation, and request header matching."""
from email.message import Message
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from webpanel import loopback

NAME = "测试面板"
TOKEN = "Zq" * 20 + "x-_"
IP, LOCAL = f"http://127.0.0.1:49152/#{TOKEN}", f"http://localhost:49152/#{TOKEN}"
TARGET = {"kind": "environment-port", "port": 49152, "protocol": "http", "path": "/#" + TOKEN}
PREVIEW = {"target": TARGET, "open": True, "reuseExistingTab": False}

BAD_URLS = {
    "no port": f"http://127.0.0.1/#{TOKEN}", "port 0": f"http://localhost:0/#{TOKEN}",
    "port 65536": f"http://localhost:65536/#{TOKEN}", "leading zero": f"http://127.0.0.1:080/#{TOKEN}",
    "non-ASCII digits": f"http://127.0.0.1:４９/#{TOKEN}", "https": f"https://localhost:80/#{TOKEN}",
    "uppercase": f"http://LOCALHOST:80/#{TOKEN}", "trailing dot": f"http://localhost.:80/#{TOKEN}",
    "suffix": f"http://localhost.example.org:80/#{TOKEN}", "user info": f"http://localhost:80@example.org:80/#{TOKEN}",
    "IPv6": f"http://[::1]:80/#{TOKEN}", "other loopback": f"http://127.0.0.2:80/#{TOKEN}",
    "path": f"http://localhost:80/x#{TOKEN}", "query": f"http://localhost:80/?x#{TOKEN}",
    "short token": f"http://localhost:80/#{TOKEN[:-1]}", "long token": f"http://localhost:80/#{TOKEN}a",
    "newline": IP + "\n", "leading space": " " + IP, "empty": "", "number": 7, "null": None, "list": [IP],
}
BAD_TARGETS = {
    "kind": dict(TARGET, kind="url"), "kind type": dict(TARGET, kind=["environment-port"]),
    "protocol": dict(TARGET, protocol="https"), "port 0": dict(TARGET, port=0), "negative": dict(TARGET, port=-1),
    "port 65536": dict(TARGET, port=65536), "huge": dict(TARGET, port=10 ** 5000), "boolean": dict(TARGET, port=True),
    "float": dict(TARGET, port=49152.0), "string": dict(TARGET, port="49152"), "null port": dict(TARGET, port=None),
    "path moves the port": dict(TARGET, port=80, path="80/#" + TOKEN), "host in path": dict(TARGET, path="@x/#" + TOKEN),
    "no slash": dict(TARGET, path="#" + TOKEN), "other path": dict(TARGET, path="/x#" + TOKEN),
    "newline": dict(TARGET, path="/#" + TOKEN + "\n"), "short": dict(TARGET, path="/#" + TOKEN[:-1]),
    "path type": dict(TARGET, path=["/#" + TOKEN]), "extra key": dict(TARGET, host="example.org"),
    **{"no " + key: {name: value for name, value in TARGET.items() if name != key} for key in TARGET},
    "url string": IP, "list": [TARGET], "null": None, "empty": {},
}


class LoopbackHelpers(unittest.TestCase):
    def refused(self, function, *args):
        with self.assertRaises(ValueError) as caught:
            function(*args, NAME)
        self.assertIn(NAME, str(caught.exception))
        self.assertNotIn(TOKEN[:-1], str(caught.exception))
        return caught.exception

    def test_panel_url_accepts_both_hosts_and_the_port_limits(self):
        for host in ("127.0.0.1", "localhost"):
            for port in (1, 65535):
                url = f"http://{host}:{port}/#{TOKEN}"
                self.assertEqual(loopback.panel_url(url, NAME), url)

    def test_bad_urls_are_refused_directly_and_as_legacy_payloads(self):
        for case, url in BAD_URLS.items():
            with self.subTest(case):
                self.refused(loopback.panel_url, url)
                self.refused(loopback.external_url, {"url": url, "open": True})

    def test_preview_request_is_the_locked_object_for_both_hosts(self):
        for url in (IP, LOCAL):
            self.assertEqual(loopback.preview_request(url), PREVIEW)
        self.assertIs(type(loopback.preview_request(IP)["target"]["port"]), int)

    def test_external_url_reads_both_payloads(self):
        for url in (IP, LOCAL):
            self.assertEqual(loopback.external_url({"url": url, "open": True, "reuseExistingTab": False}, NAME), url)
        self.assertEqual(loopback.external_url({"url": IP}, NAME), IP)
        self.assertEqual(loopback.external_url(PREVIEW, NAME), IP)
        self.assertEqual(loopback.external_url({"target": TARGET, "open": "ignored"}, NAME), IP)

    def test_external_url_refuses_ambiguous_payloads_and_bad_targets(self):
        for payload in (None, [], [PREVIEW], IP, 7, {}, {"open": True}, {"url": IP, "target": TARGET},
                        {"url": None, "target": TARGET}, {"url": IP, "target": None}):
            with self.subTest(payload):
                self.refused(loopback.external_url, payload)
        for case, target in BAD_TARGETS.items():
            with self.subTest(case):
                self.refused(loopback.external_url, {"target": target})

    def test_open_external_payload_opens_one_validated_url(self):
        for payload, url in ((PREVIEW, IP), ({"url": LOCAL}, LOCAL)):
            with mock.patch("webbrowser.open", return_value=True) as browser:
                loopback.open_external_payload(io.StringIO(json.dumps(payload)), NAME)
            browser.assert_called_once_with(url)
        with mock.patch("webbrowser.open", return_value=False), self.assertRaises(ValueError) as caught:
            loopback.open_external_payload(io.StringIO(json.dumps(PREVIEW)), NAME)
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_unreadable_launch_json_gets_one_fixed_message(self):
        good = json.dumps(PREVIEW)
        messages = set()
        with mock.patch("webbrowser.open") as browser:
            for raw in ("", IP, good + good, good[:-1], f'{{"url":"{IP}","url":"{IP}"}}', f'{{"{TOKEN}":1,"{TOKEN}":2}}',
                        good.replace("49152", '49152,"port":80'), good.replace("49152", "NaN"),
                        "[" * 200000, b"\xff" + good.encode()):
                with self.subTest(raw[:40]):
                    stream = io.BytesIO(raw) if isinstance(raw, bytes) else io.StringIO(raw)
                    error = self.refused(loopback.open_external_payload, stream)
                    # A traceback must not show the decoder error, which keeps the whole document.
                    self.assertTrue(error.__suppress_context__)
                    messages.add(str(error))
            self.refused(loopback.open_external_payload, io.StringIO(json.dumps({"target": dict(TARGET, port=0)})))
        browser.assert_not_called()
        self.assertEqual(len(messages), 1)

    def test_launch_never_repeats_an_unexpected_url(self):
        for line in (f"http://example.org:80/#{TOKEN}", IP + "a"):
            with self.subTest(line), self.assertRaises(ValueError) as caught:
                loopback.launch([sys.executable, "-c", f"print({line!r})"], NAME)
            self.assertNotIn(TOKEN, str(caught.exception))

    def test_a_request_matches_one_host_and_only_its_own_origin(self):
        hosts = ("127.0.0.1:80", "localhost:80")

        def request(*headers):
            message = Message()
            for name, value in headers:
                message[name] = value
            return SimpleNamespace(headers=message, server=SimpleNamespace(hosts=hosts))
        for host, other in (hosts, hosts[::-1]):
            self.assertEqual(loopback.Handler.matched_host(request(("Host", host))), host)
            self.assertIsNone(loopback.Handler.matched_host(request(("Host", host), ("Host", other))))
            for origins, expected in (((host,), True), ((other,), False), ((host, host), False), ((), False)):
                headers = [("Origin", "http://" + origin) for origin in origins]
                self.assertIs(loopback.Handler.origin_matches(request(*headers), host), expected)
        for host in ("localhost", "LOCALHOST:80", "localhost.:80", "localhost:81", "[::1]:80", "localhost:80 ", ""):
            self.assertIsNone(loopback.Handler.matched_host(request(("Host", host))), host)
        self.assertIsNone(loopback.Handler.matched_host(request()))


if __name__ == "__main__":
    unittest.main()
