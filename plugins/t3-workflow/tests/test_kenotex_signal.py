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

from communication import drift, group_store, groups, kenotex_signal


def _run(cmd, cwd, *, env=None):
    p = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)
    if p.returncode != 0:
        raise AssertionError(p.stderr)
    return p


class KenotexSignalTest(unittest.TestCase):
    def setUp(self):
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
        """AC-6: healthy Kenotex todo completion surfaces read-only hint in drift."""
        class HealthyHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/health":
                    body = json.dumps({"ok": True, "service": "kenotex"}).encode()
                elif self.path == "/v1/todos/todo-1":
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

        srv = HTTPServer(("127.0.0.1", 0), HealthyHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            b = kenotex_signal.bind_kenotex(self.repo, group_id=self.gid, task_id="t1", todo_id="todo-1")
            self.assertEqual(Path(b["path"]).stat().st_mode & 0o777, 0o600)
            kctx = kenotex_signal.KenotexCommandContext(base_url=f"http://127.0.0.1:{srv.server_port}", total_budget_sec=2.0)
            g = groups.find_group(self.repo, group_id=self.gid, strict=True)
            summary = drift.compute_group_drift(self.repo, g, kenotex_ctx=kctx)
            codes = [d["code"] for d in summary["taskDrifts"]["t1"]["drifts"]]
            self.assertIn("kenotex_completed_without_report", codes)
            self.assertEqual(kctx.health_calls, 1)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
