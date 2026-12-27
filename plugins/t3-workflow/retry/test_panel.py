"""Exercise the local Retry Panel HTTP server, security checks, blind redaction and t3-retry.py CLI."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "model-settings"))
sys.path.append(str(ROOT / "tests"))

from home_isolation import isolate_home
from retry.panel import RetryPanelApp, server_for
from retry.snapshots import _git
from retry.store import RetryStore
from settings import catalog
from test_webpanel import PanelCLI


CAPS = {
    "inheritedProviderInstanceId": "antigravity",
    "providers": [
        {
            "providerInstanceId": "antigravity",
            "canRunChildTask": True,
            "canRunCrossProviderChildTask": True,
            "models": [{"id": "gemini-4-neon", "options": [{"id": "thought_level", "values": ["medium", "high"], "default": "high"}]}],
        },
        {
            "providerInstanceId": "claudeAgent",
            "canRunChildTask": True,
            "canRunCrossProviderChildTask": True,
            "models": [{"id": "claude-opus-5-5", "options": [{"id": "effort", "values": ["high", "xhigh"], "default": "high"}]}],
        },
        {
            "providerInstanceId": "codex",
            "canRunChildTask": True,
            "canRunCrossProviderChildTask": True,
            "models": [{"id": "gpt-6.2-sol", "options": [{"id": "reasoningEffort", "values": ["high", "xhigh"], "default": "high"}]}],
        },
    ],
}


class RetryPanelTests(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), T3_WORKFLOW_METRICS="1")
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.home / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "main.py").write_text("print('v1')\n", encoding="utf-8")
        _git(self.repo, "add", "main.py")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "init")
        self.store = RetryStore(self.repo, "thread-panel")
        self.app = RetryPanelApp(
            self.store,
            catalog(CAPS),
            runs=[{"runId": "run:1", "ordinal": 1, "status": "completed",
                   "providerInstanceId": "antigravity", "model": "gemini-4-neon"}],
            origin=dict(provider="antigravity", model="gemini-4-neon", effort="high"),
        )
        self.server = server_for(self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://{self.server.host}"

    def _req(self, path, body=None, token=None, origin=None):
        headers = {"X-Panel-Token": self.server.token if token is None else token}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Origin"] = self.base if origin is None else origin
            data = json.dumps(body).encode("utf-8")
        req = Request(self.base + path, data=data, headers=headers, method="POST" if body is not None else "GET")
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def cli(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "T3_"))}
        env["XDG_CONFIG_HOME"] = str(self.home / ".config")
        return PanelCLI(self, ROOT / "scripts/t3-retry.py", self.repo, env)

    def test_A2_cli_preview_roundtrip(self):
        self.cli().assert_preview_roundtrip("--thread", "preview-thread", "--capabilities", "-", "--idle", "30",
                                            stdin=json.dumps(CAPS))

    def test_A2_cli_plain_urls(self):
        self.cli().assert_plain("--thread", "preview-thread", "--capabilities", "-", "--idle", "30",
                                stdin=json.dumps(CAPS))

    def test_A2_cli_external_payloads(self):
        self.cli().assert_external_payloads()

    def test_A2_cli_external_refuses_invalid_stdin(self):
        self.cli().assert_refusals()

    def test_security_blind_redaction_origin_preservation_and_panel_flow(self):
        with self.assertRaises(HTTPError) as ctx:
            self._req("/api/state", token="wrong")
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()
        with self.assertRaises(HTTPError) as ctx:
            self._req("/api/action", body={"action": "snapshot"}, origin="http://evil.invalid")
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()

        # Observation store permission error does NOT break /api/state (C18).
        with patch("retry.panel.personal_calibration", side_effect=PermissionError("unsafe")):
            status, state = self._req("/api/state")
            self.assertEqual(status, 200)
            self.assertEqual(state["personal"]["totalComparisons"], 0)

        # Verify latest_stable picks highest-ordinal completed run regardless of order,
        # rejects explicit non-completed runId, does NOT borrow current effort onto older runs,
        # and does NOT borrow self.origin onto manual checkpoints (C6, C11).
        self.app.runs = [
            {"runId": "run:1", "ordinal": 1, "status": "completed",
             "providerInstanceId": "antigravity", "executedModel": "gemini-4-neon"},
            {"runId": "run:2", "ordinal": 2, "status": "completed",
             "providerInstanceId": "antigravity", "executedModel": "gemini-4-neon"},
            {"runId": "run:3", "ordinal": 3, "status": "waiting",
             "providerInstanceId": "codex", "model": "gpt-6.2-sol"},
        ]
        # Explicit non-completed runId rejected with 400 (C6).
        with self.assertRaises(HTTPError) as ctx:
            self._req("/api/action", {"action": "snapshot", "label": "bad",
                                      "sourcePoint": {"type": "run", "runId": "run:3"}})
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        # Manual checkpoint does not fabricate origin from self.origin (C11).
        _, cp_res = self._req("/api/action", {
            "action": "snapshot", "label": "cp-manual",
            "sourcePoint": {"type": "checkpoint", "checkpointId": "cp-99"},
        })
        self.assertIsNone(cp_res["created"]["origin"])

        # Older run without matching origin_run_id keeps effort="" (unknown, C11) while latest_stable picks ordinal 2 (C6).
        _, snap_res = self._req("/api/action", {
            "action": "snapshot",
            "label": "pre-retry",
            "sourcePoint": {"type": "latest_stable"},
            "prompt": "Fix printing bug",
            "evalCandidate": True,
        })
        self.assertEqual(snap_res["created"]["sourcePoint"], {"type": "run", "runId": "run:2"})
        self.assertEqual(snap_res["created"]["origin"], dict(provider="antigravity", model="gemini-4-neon", effort="", effortKey=""))
        snap_id = snap_res["created"]["id"]

        # When NO completed run exists, latest_stable returns 400 (C6).
        self.app.runs = [{"runId": "run:9", "ordinal": 9, "status": "waiting", "providerInstanceId": "codex", "model": "gpt-6.2-sol"}]
        with self.assertRaises(HTTPError) as ctx:
            self._req("/api/action", {"action": "snapshot", "label": "bad", "sourcePoint": {"type": "latest_stable"}})
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        # Switch panel origin to another model and verify reusing old snapshot preserves snap's origin (C11).
        self.app.origin = dict(provider="codex", model="gpt-6.2-sol", effort="high")

        candidates = [
            {"provider": "claudeAgent", "model": "claude-opus-5-5", "effort": "high", "effortKey": "effort"},
            {"provider": "codex", "model": "gpt-6.2-sol", "effort": "xhigh", "effortKey": "reasoningEffort"},
        ]
        _, plan_res = self._req("/api/action", {
            "action": "planSession",
            "snapshotId": snap_id,
            "mode": "worktree",
            "role": "HOST",
            "problem": "debugging",
            "reason": "buggy_code",
            "blind": True,
            "candidates": candidates,
        })
        sess = plan_res["session"]
        self.assertEqual(sess["origin"]["model"], "gemini-4-neon")
        # Blind unresolved session hides provider/model in HTTP response and blocks exportEval (C12).
        for c in sess["candidates"]:
            self.assertNotIn("provider", c)
            self.assertNotIn("model", c)
        with self.assertRaises(HTTPError) as ctx:
            self._req("/api/action", {"action": "exportEval", "sessionId": sess["id"]})
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        # Complete both candidates and adopt c1 via panel.
        raw_sess = self.store.load()["sessions"][0]
        wt = Path(raw_sess["candidates"][0]["worktreePath"])
        (wt / "main.py").write_text("print('v2-fixed')\n", encoding="utf-8")
        self.store.bind_candidate(sess["id"], "c1", status="completed")
        self.store.bind_candidate(sess["id"], "c2", status="completed")

        _, res = self._req("/api/action", {
            "action": "resolve",
            "sessionId": sess["id"],
            "outcome": "merged",
            "winnerId": "c1",
            "adopt": True,
            "recordMetrics": True,
        })
        self.assertTrue(res["resolved"]["metricsRecorded"])
        # Default for merged keeps worktrees until explicit cleanupWorktrees (C15).
        self.assertEqual(res["resolved"]["cleanedWorktrees"], [])
        self.assertEqual((self.repo / "main.py").read_text(encoding="utf-8"), "print('v2-fixed')\n")

        _, clean_res = self._req("/api/action", {"action": "cleanupWorktrees", "sessionId": sess["id"]})
        self.assertEqual(set(clean_res["cleaned"]["cleanedWorktrees"]), {"c1", "c2"})

        _, exp = self._req("/api/action", {"action": "exportEval", "sessionId": sess["id"]})
        self.assertEqual(exp["evalCase"]["schemaVersion"], 1)
        self.assertEqual(exp["evalCase"]["prompt"], "Fix printing bug")

    def test_cli_snapshot_plan_resolve_and_export(self):
        script = ROOT / "scripts/t3-retry.py"
        def run(*args):
            p = subprocess.run([sys.executable, "-B", str(script), *args],
                               cwd=self.home, text=True, capture_output=True, timeout=15)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            return json.loads(p.stdout)

        snap = run("snapshot", "--repo", str(self.repo), "--thread", "t-cli",
                   "--run-id", "run:9", "--origin", "antigravity/gemini-4-neon@high",
                   "--prompt", "Propose cleaner architecture", "--label", "cp1")
        sess = run("plan-session", "--repo", str(self.repo), "--thread", "t-cli",
                   "--snapshot-id", snap["id"], "--mode", "readonly",
                   "--role", "HOST", "--problem", "design", "--reason", "wrong_approach",
                   "--candidate", "claudeAgent/claude-opus-5-5@high",
                   "--candidate", "codex/gpt-6.2-sol@high")
        run("bind-candidate", "--repo", str(self.repo), "--thread", "t-cli",
            "--session-id", sess["id"], "--candidate-id", "c1", "--thread-id", "fork-a",
            "--status", "completed", "--elapsed-ms", "2100", "--summary", "Cleaner design")
        run("bind-candidate", "--repo", str(self.repo), "--thread", "t-cli",
            "--session-id", sess["id"], "--candidate-id", "c2", "--thread-id", "fork-b",
            "--status", "completed", "--elapsed-ms", "2400")
        resolved = run("resolve", "--repo", str(self.repo), "--thread", "t-cli",
                       "--session-id", sess["id"], "--outcome", "selected", "--winner-id", "c1")
        self.assertTrue(resolved["metricsRecorded"])
        exported = run("export-eval", "--repo", str(self.repo), "--thread", "t-cli", "--session-id", sess["id"])
        self.assertEqual(exported["winnerId"], "c1")

    def test_origin_run_id_scoping_timeout_504_and_open_cli_wiring(self):
        # C11: origin_run_id applies effort ONLY to the matching runId, leaving older runs' effort unknown.
        self.app.runs = [
            {"runId": "run:1", "ordinal": 1, "status": "completed",
             "providerInstanceId": "antigravity", "executedModel": "gemini-4-neon"},
            {"runId": "run:2", "ordinal": 2, "status": "completed",
             "providerInstanceId": "antigravity", "executedModel": "gemini-4-neon"},
        ]
        self.app.origin = dict(provider="antigravity", model="gemini-4-neon", effort="high", effortKey="thought_level")
        self.app.origin_run_id = "run:2"

        _, snap_old = self._req("/api/action", {
            "action": "snapshot", "label": "old-run",
            "sourcePoint": {"type": "run", "runId": "run:1"},
        })
        self.assertEqual(snap_old["created"]["origin"]["effort"], "")

        _, snap_cur = self._req("/api/action", {
            "action": "snapshot", "label": "cur-run",
            "sourcePoint": {"type": "run", "runId": "run:2"},
        })
        self.assertEqual(snap_cur["created"]["origin"]["effort"], "high")

        # C12: Omitting effort on --origin keeps effort unknown even for matching origin_run_id,
        # and explicit run.effort takes precedence over self.origin.
        self.app.origin = dict(provider="antigravity", model="gemini-4-neon", effort="")
        self.app.origin_run_id = "run:1"
        _, snap_no_eff = self._req("/api/action", {
            "action": "snapshot", "label": "no-eff",
            "sourcePoint": {"type": "run", "runId": "run:1"},
        })
        self.assertEqual(snap_no_eff["created"]["origin"]["effort"], "")
        self.app.runs[1]["effort"] = "medium"
        self.app.origin = dict(provider="antigravity", model="gemini-4-neon", effort="high", effortKey="thought_level")
        self.app.origin_run_id = "run:2"
        _, snap_run_eff = self._req("/api/action", {
            "action": "snapshot", "label": "run-eff",
            "sourcePoint": {"type": "run", "runId": "run:2"},
        })
        self.assertEqual(snap_run_eff["created"]["origin"]["effort"], "medium")

        # C10: subprocess.TimeoutExpired during an action returns HTTP 504 JSON cleanly.
        with patch.object(self.store, "create_snapshot", side_effect=subprocess.TimeoutExpired(cmd=["git"], timeout=30)):
            with self.assertRaises(HTTPError) as ctx:
                self._req("/api/action", {
                    "action": "snapshot", "label": "slow",
                    "sourcePoint": {"type": "run", "runId": "run:2"},
                })
            self.assertEqual(ctx.exception.code, 504)
            body = json.loads(ctx.exception.read().decode("utf-8"))
            self.assertIn("timed out", body["error"].lower())
            ctx.exception.close()

        # C11: CLI `open --origin-run-id` forwards originRunId into launch_panel -> serve payload.
        from contextlib import redirect_stdout
        import io
        from retry import panel as panel_mod
        captured = {}
        class FakeStdin:
            def write(self, data):
                captured["raw"] = captured.get("raw", "") + data
            def close(self):
                pass
        class FakeStdout:
            def readline(self):
                return f"http://127.0.0.1:45678/#{'a' * 43}\n"
            def close(self):
                pass
        class FakeProc:
            stdin = FakeStdin()
            stdout = FakeStdout()
            def terminate(self):
                pass
        out_buf = io.StringIO()
        with patch.object(panel_mod.subprocess, "Popen", return_value=FakeProc()), redirect_stdout(out_buf):
            panel_mod.launch_panel(
                ROOT / "scripts/t3-retry.py", self.repo, "t-open", CAPS,
                runs=self.app.runs, origin=self.app.origin, origin_run_id="run:2", no_browser=True,
            )
        self.assertTrue(out_buf.getvalue().strip().startswith("http://127.0.0.1:45678/#"))
        payload = json.loads(captured["raw"])
        self.assertEqual(payload["originRunId"], "run:2")

        help_proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts/t3-retry.py"), "open", "--help"],
            text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(help_proc.returncode, 0)
        self.assertIn("--origin-run-id", help_proc.stdout)

    def test_cycle2_round1_anchor_validation_live_catalog_and_patch_preview(self):
        # C8: Unknown sourcePoint.type returns 400 (never silently falls back to latest_stable).
        with self.assertRaises(HTTPError) as ctx:
            self._req("/api/action", {
                "action": "snapshot", "label": "typo",
                "sourcePoint": {"type": "ruun", "runId": "run:1"},
            })
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        # C8: Conflicting snapshotId + sourcePoint in planSession returns 400.
        _, snap_ok = self._req("/api/action", {
            "action": "snapshot", "label": "ok",
            "sourcePoint": {"type": "run", "runId": "run:1"},
            "prompt": "Fix bug",
        })
        snap_id = snap_ok["created"]["id"]
        with self.assertRaises(HTTPError) as ctx:
            self._req("/api/action", {
                "action": "planSession", "snapshotId": snap_id,
                "sourcePoint": {"type": "run", "runId": "run:1"},
                "candidates": [{"provider": "codex", "model": "gpt-6.2-sol", "effort": "high"}],
            })
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        # C8: CLI plan-session rejects conflicting --snapshot-id + --run-id with non-zero exit.
        p_conf = subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts/t3-retry.py"), "plan-session",
             "--repo", str(self.repo), "--thread", "t-conf",
             "--snapshot-id", snap_id, "--run-id", "run:1",
             "--candidate", "codex/gpt-6.2-sol@high"],
            text=True, capture_output=True, timeout=10,
        )
        self.assertNotEqual(p_conf.returncode, 0)

        # C4: planSession rejects models absent from live capabilities, unauthorized/temporary models, and unsupported efforts.
        self.app.models[("codex", "gpt-6.2-sol")]["access"] = "unauthorized"
        for bad_cand in (
            {"provider": "codex", "model": "nonexistent-model", "effort": "high"},
            {"provider": "codex", "model": "gpt-6.2-sol", "effort": "high"},
            {"provider": "claudeAgent", "model": "claude-opus-5-5", "effort": "low"},
        ):
            with self.assertRaises(HTTPError) as ctx:
                self._req("/api/action", {
                    "action": "planSession", "snapshotId": snap_id,
                    "candidates": [bad_cand],
                })
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()
        self.app.models[("codex", "gpt-6.2-sol")]["access"] = "authorized"

        # C2: Two worktree candidates with identical diffstat still expose distinct unified patch text in /api/action diffs,
        # and web/app.js renders expandable diff-details + diff-patch preview.
        _, plan_res = self._req("/api/action", {
            "action": "planSession", "snapshotId": snap_id, "mode": "worktree",
            "candidates": [
                {"provider": "claudeAgent", "model": "claude-opus-5-5", "effort": "high"},
                {"provider": "codex", "model": "gpt-6.2-sol", "effort": "high"},
            ],
        })
        sess_id = plan_res["session"]["id"]
        raw_s = next(s for s in self.store.load()["sessions"] if s["id"] == sess_id)
        (Path(raw_s["candidates"][0]["worktreePath"]) / "main.py").write_text("print('alpha')\n", encoding="utf-8")
        (Path(raw_s["candidates"][1]["worktreePath"]) / "main.py").write_text("print('beta')\n", encoding="utf-8")
        _, diff_res = self._req("/api/action", {"action": "diffs", "sessionId": sess_id})
        self.assertIn("print('alpha')", diff_res["diffs"]["c1"]["patch"])
        self.assertIn("print('beta')", diff_res["diffs"]["c2"]["patch"])
        app_js = (ROOT / "retry/web/app.js").read_text(encoding="utf-8")
        self.assertIn("diff-details", app_js)
        self.assertIn("diff-patch", app_js)
        self.assertIn("reconcilePicked", app_js)


if __name__ == "__main__":
    unittest.main()
