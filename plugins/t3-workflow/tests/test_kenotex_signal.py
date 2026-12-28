"""Phase C Kenotex read-only cross-signal tests: D10(I-31), AC-6."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from home_isolation import isolate_home
from communication import drift, group_store, groups, kenotex_signal


def _run(cmd, cwd, *, env=None):
    p = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)
    if p.returncode != 0:
        raise AssertionError(p.stderr)
    return p


class KenotexSignalTest(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        self.tmp = Path(tempfile.mkdtemp(prefix="yoyo-kenotex-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.env = {
            **os.environ, "HOME": str(self.tmp / "home"),
            "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@e.st",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@e.st",
        }
        (self.tmp / "home").mkdir()
        _run(["git", "init", "-b", "main"], self.repo, env=self.env)
        (self.repo / "a.txt").write_text("hi\n")
        _run(["git", "add", "."], self.repo, env=self.env)
        _run(["git", "commit", "-m", "init"], self.repo, env=self.env)
        boot = groups.bootstrap(self.repo, target_ref="main", lead_thread="L1", project="p1")
        self.gid = boot["groupId"]
        groups.bind_dispatcher(self.repo, group_id=self.gid, dispatcher_thread="D1")
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g:
            for i in range(1, 6):
                g["tasks"][f"t{i}"] = {"taskId": f"t{i}", "transportMode": "local-v2", "status": "running"}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_single_health_probe_unreachable_and_command_budget(self):
        """I-31 & AC-6: unreachable/unhealthy Kenotex probes /health at most once within <=2.0s budget."""
        counts = {"health": 0, "todos": 0}

        class UnhealthyHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/health":
                    counts["health"] += 1
                    self.send_response(503)
                    self.end_headers()
                    return
                counts["todos"] += 1
                self.send_response(404)
                self.end_headers()

            def log_message(self, *args):
                pass

        srv = HTTPServer(("127.0.0.1", 0), UnhealthyHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            for i in range(1, 6):
                kenotex_signal.bind_kenotex(self.repo, group_id=self.gid, task_id=f"t{i}", todo_id=f"todo-{i}")
            t0 = time.monotonic()
            kctx = kenotex_signal.KenotexCommandContext(base_url=f"http://127.0.0.1:{srv.server_port}", total_budget_sec=2.0)
            g = groups.find_group(self.repo, group_id=self.gid, strict=True)
            drift.compute_group_drift(self.repo, g, kenotex_ctx=kctx)
            elapsed = time.monotonic() - t0
            self.assertEqual(counts["health"], 1)
            self.assertEqual(counts["todos"], 0)
            self.assertLess(elapsed, 2.0)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_healthy_kenotex_emits_completion_hint(self):
        """AC-6 & C18: real Kenotex /health status=='ok' + instance file discovery + Bearer auth enforcement."""
        secret_tok = "tok-test-kenotex-123456"
        seen_auth = {"health": None, "todo": None}

        class AuthenticKenotexHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                auth = self.headers.get("Authorization")
                if self.path == "/health":
                    seen_auth["health"] = auth
                    body = json.dumps({"status": "ok", "apiVersion": 7, "identity": "production"}).encode()
                elif self.path == "/v1/todos/todo-1":
                    seen_auth["todo"] = auth
                    if auth != f"Bearer {secret_tok}":
                        self.send_response(401)
                        self.end_headers()
                        return
                    body = json.dumps({"ok": True, "data": {"id": "todo-1", "completed": True}}).encode()
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        srv = HTTPServer(("127.0.0.1", 0), AuthenticKenotexHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            kdir = self.tmp / "kenotex-app-support"
            kdir.mkdir()
            inst_file = kdir / "local-http-instance.json"
            inst_file.write_text(json.dumps({
                "apiVersion": 7, "identity": "production", "pid": os.getpid(), "port": srv.server_port,
            }))
            (kdir / "local-http-token").write_text(secret_tok + "\n")

            b = kenotex_signal.bind_kenotex(self.repo, group_id=self.gid, task_id="t1", todo_id="todo-1")
            self.assertEqual(Path(b["path"]).stat().st_mode & 0o777, 0o600)

            old_env = {k: os.environ.get(k) for k in ("T3_KENOTEX_TEST_URL", "T3_KENOTEX_API_URL", "T3_KENOTEX_INSTANCE_FILE")}
            try:
                os.environ.pop("T3_KENOTEX_TEST_URL", None)
                os.environ.pop("T3_KENOTEX_API_URL", None)
                os.environ["T3_KENOTEX_INSTANCE_FILE"] = str(inst_file)
                kctx = kenotex_signal.KenotexCommandContext(total_budget_sec=2.0)
                g = groups.find_group(self.repo, group_id=self.gid, strict=True)
                summary = drift.compute_group_drift(self.repo, g, kenotex_ctx=kctx)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            codes = [d["code"] for d in summary["taskDrifts"]["t1"]["drifts"]]
            self.assertIn("kenotex_completed_without_report", codes)
            self.assertEqual(kctx.health_calls, 1)
            # /health MUST be unauthenticated; /v1/todos/* MUST send Bearer token!
            self.assertIsNone(seen_auth["health"])
            self.assertEqual(seen_auth["todo"], f"Bearer {secret_tok}")

            # Identity mismatch must refuse without sending Bearer token!
            kctx_bad = kenotex_signal.KenotexCommandContext(
                base_url=f"http://127.0.0.1:{srv.server_port}", token=secret_tok,
                expected_identity="other-instance", total_budget_sec=2.0,
            )
            self.assertFalse(kctx_bad.is_available())

            # Cycle 2 C9: explicit subtaskId binding with completed parent todo & MISSING subtask MUST NOT report signalCompleted!
            kenotex_signal.bind_kenotex(
                self.repo, group_id=self.gid, task_id="t1", todo_id="todo-1", subtask_id="sub-deleted-999",
            )
            kctx_sub = kenotex_signal.KenotexCommandContext(
                base_url=f"http://127.0.0.1:{srv.server_port}", token=secret_tok,
                expected_identity="production", total_budget_sec=2.0,
            )
            sig_sub = kctx_sub.query_task_signal(self.repo, self.gid, "t1")
            self.assertIsNotNone(sig_sub)
            self.assertTrue(sig_sub["todoCompleted"])
            self.assertIsNone(sig_sub["subtaskCompleted"])
            self.assertFalse(sig_sub["signalCompleted"])
            g_sub = groups.find_group(self.repo, group_id=self.gid, strict=True)
            d_sub = drift.compute_group_drift(self.repo, g_sub, kenotex_ctx=kctx_sub)
            self.assertNotIn(
                "kenotex_completed_without_report",
                [d["code"] for d in (d_sub["taskDrifts"].get("t1") or {}).get("drifts", [])],
            )
        finally:
            srv.shutdown()
            srv.server_close()

    def test_step_back_c26_slow_trickling_body_bounded_by_total_budget(self):
        """Step-Back C26: trickling HTTP response body MUST abort within total_budget_sec (no unbounded read)."""
        class SlowHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"status":"ok","identity":"production"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                for b in body:
                    try:
                        self.wfile.write(bytes([b]))
                        self.wfile.flush()
                    except OSError:
                        return
                    time.sleep(0.15)

            def log_message(self, fmt, *args):
                pass

        srv = HTTPServer(("127.0.0.1", 0), SlowHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            kctx = kenotex_signal.KenotexCommandContext(
                base_url=f"http://127.0.0.1:{srv.server_port}",
                token="tok", expected_identity="production",
                total_budget_sec=0.45,
            )
            t0 = time.monotonic()
            avail = kctx.is_available()
            elapsed = time.monotonic() - t0
            self.assertFalse(avail)
            self.assertLess(elapsed, 1.5, f"trickling read exceeded budget: {elapsed:.2f}s")
        finally:
            srv.shutdown()
            srv.server_close()

        # Round 5 C28: slow trickling HTTP response headers MUST also abort strictly within total_budget_sec!
        class SlowHeadersHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                raw_hdr = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nX-Slow: "
                try:
                    self.connection.sendall(raw_hdr)
                    for _ in range(30):
                        self.connection.sendall(b"a")
                        time.sleep(0.12)
                    self.connection.sendall(b"\r\nContent-Length: 2\r\n\r\n{}")
                except OSError:
                    return

            def log_message(self, fmt, *args):
                pass

        srv_h = HTTPServer(("127.0.0.1", 0), SlowHeadersHandler)
        th = threading.Thread(target=srv_h.serve_forever, daemon=True)
        th.start()
        try:
            kctx_h = kenotex_signal.KenotexCommandContext(
                base_url=f"http://127.0.0.1:{srv_h.server_port}",
                token="tok", expected_identity="production",
                total_budget_sec=0.45,
            )
            t0 = time.monotonic()
            avail_h = kctx_h.is_available()
            elapsed_h = time.monotonic() - t0
            self.assertFalse(avail_h)
            self.assertLess(elapsed_h, 1.2, f"trickling headers exceeded budget: {elapsed_h:.2f}s")
        finally:
            srv_h.shutdown()
            srv_h.server_close()

        # Round 6 C28: Connection: close + Transfer-Encoding: chunked with slow chunk header aborts within budget!
        class SlowChunkCloseHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    self.connection.sendall(
                        b"HTTP/1.1 200 OK\r\n"
                        b"Content-Type: application/json\r\n"
                        b"Transfer-Encoding: chunked\r\n"
                        b"Connection: close\r\n\r\n"
                        b"2;ext="
                    )
                    for _ in range(30):
                        self.connection.sendall(b"x")
                        time.sleep(0.12)
                    self.connection.sendall(b"\r\n{}\r\n0\r\n\r\n")
                except OSError:
                    return

            def log_message(self, fmt, *args):
                pass

        srv_c = HTTPServer(("127.0.0.1", 0), SlowChunkCloseHandler)
        tc = threading.Thread(target=srv_c.serve_forever, daemon=True)
        tc.start()
        try:
            kctx_c = kenotex_signal.KenotexCommandContext(
                base_url=f"http://127.0.0.1:{srv_c.server_port}",
                token="tok", expected_identity="production",
                total_budget_sec=0.45,
            )
            t0 = time.monotonic()
            avail_c = kctx_c.is_available()
            elapsed_c = time.monotonic() - t0
            self.assertFalse(avail_c)
            self.assertLess(elapsed_c, 1.2, f"Connection: close slow chunk exceeded budget: {elapsed_c:.2f}s")
        finally:
            srv_c.shutdown()
            srv_c.server_close()

        # Round 6 C29: out-of-range Kenotex port degrades gracefully to unavailable without breaking board/drift!
        kenotex_signal.bind_kenotex(self.repo, group_id=self.gid, task_id="t1", todo_id="todo-oob")
        kctx_oob = kenotex_signal.KenotexCommandContext(
            base_url="http://127.0.0.1:99999",
            token="tok", expected_identity="production",
            total_budget_sec=0.5,
        )
        self.assertFalse(kctx_oob.is_available())
        g_oob = groups.find_group(self.repo, group_id=self.gid, strict=True)
        d_oob = drift.compute_group_drift(self.repo, g_oob, kenotex_ctx=kctx_oob)
        self.assertEqual(d_oob["groupId"], self.gid)


if __name__ == "__main__":
    unittest.main()
