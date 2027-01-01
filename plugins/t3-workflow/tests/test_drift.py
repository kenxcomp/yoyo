"""Phase C drift & watchdog tests: D10(I-31), AC-5, AC-7."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from home_isolation import isolate_home
from communication import drift, group_store, groups, watchdog

FLOW = ROOT / "scripts" / "t3-flow.py"
TEMPLATE = ROOT / "references" / "watchdog-template.md"


def _run(cmd, cwd, *, env=None):
    p = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)
    if p.returncode != 0:
        raise AssertionError(f"cmd failed ({p.returncode}): {p.stderr}")
    return p


class DriftAndWatchdogTest(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        self.tmp = Path(tempfile.mkdtemp(prefix="yoyo-drift-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.env = {
            **os.environ, "HOME": str(self.tmp / "home"),
            "T3_KENOTEX_TEST_URL": "",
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

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_board_scan_receipts_fail_soft_and_unpaginated_watchdog_over_20_tasks(self):
        """D10 -> I-31 & AC-5/AC-7: corrupt sidecar fail-soft, >20 tasks task #21 detected, autonomous skipped."""
        rdir = group_store.ensure_private_dir(group_store.receipts_dir(self.repo), create=True)
        # Plant a corrupt receipt sidecar
        bad_file = rdir / f"result-{self.gid}-corrupt.json"
        bad_file.write_text("{not valid json")
        bad_file.chmod(0o600)

        # Register 21 local-v2 tasks; task-21 has a missing worktree path so drift triggers on item #21!
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g:
            for i in range(1, 22):
                tid = f"task-{i:02d}"
                g["tasks"][tid] = {
                    "taskId": tid, "transportMode": "local-v2", "status": "running",
                    "worktreePath": str(self.tmp / f"missing-wt-{i}") if i == 21 else None,
                }
        # Snapshot files/mtimes before strictly read-only board & watchdog
        git_dir = Path(_run(["git", "rev-parse", "--git-common-dir"], self.repo, env=self.env).stdout.strip())
        if not git_dir.is_absolute():
            git_dir = (self.repo / git_dir).resolve()
        before_files = sorted(str(p.relative_to(git_dir)) for p in git_dir.rglob("*") if p.is_file())

        board_out = json.loads(_run(
            [sys.executable, "-B", str(FLOW), "group", "board", "--group", self.gid, "--page-size", "20", "--json"],
            self.repo, env=self.env,
        ).stdout)
        self.assertTrue(board_out["found"])
        grp = board_out["group"]
        self.assertEqual(len(grp["tasks"]), 20)
        self.assertTrue(grp["receipts"]["errors"])
        self.assertTrue(grp["drift"]["hasDrift"])
        self.assertEqual(grp["drift"]["totalTasksScanned"], 21)
        self.assertIn("task-21", grp["drift"]["taskDrifts"])
        codes_21 = [d["code"] for d in grp["drift"]["taskDrifts"]["task-21"]["drifts"]]
        self.assertIn("worktree_probe_error", codes_21)

        # Watchdog scans all 21 tasks unpaginated & catches task-21!
        wd = json.loads(_run(
            [sys.executable, "-B", str(FLOW), "group", "watchdog", "--json"],
            self.repo, env=self.env,
        ).stdout)
        self.assertTrue(wd["readOnly"])
        self.assertEqual(wd["checkedGroupsCount"], 1)
        self.assertIn("task-21", wd["groupsWithDrift"][0]["taskDrifts"])

        # Strict zero writes to git dir (no lock files, no state mutations)
        after_files = sorted(str(p.relative_to(git_dir)) for p in git_dir.rglob("*") if p.is_file())
        self.assertEqual(before_files, after_files)

        # Enable autonomous mode on this group -> watchdog skips it!
        sess_file, _ = group_store.autonomous_group_paths(self.repo, self.gid, "refs/heads/main")
        sess_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        group_store.atomic_write_json(sess_file, {
            "enabled": True, "groupId": self.gid, "targetRef": "refs/heads/main", "sessionId": "auto-1",
        })
        wd_skip = watchdog.run_watchdog(self.repo)
        self.assertEqual(wd_skip["checkedGroupsCount"], 0)
        self.assertEqual(len(wd_skip["skippedAutonomousGroups"]), 1)

        # Closed group skips receipt scanning & drift probing
        groups.close_group(self.repo, group_id=self.gid, lead_thread="L1", force=True, reason="done")
        b_closed = groups.board(self.repo, group_id=self.gid)
        self.assertEqual(b_closed["group"]["receipts"]["errors"], [])
        self.assertFalse(b_closed["group"]["drift"]["hasDrift"])

        # Watchdog template exists and is strictly read-only
        self.assertTrue(TEMPLATE.is_file())
        tpl_txt = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("group watchdog --json", tpl_txt)
        self.assertIn("read-only", tpl_txt.lower())

    def test_c22_non_dict_json_sidecars_fail_soft_across_all_scanners(self):
        """C22: valid JSON with non-dict root (null / []) never crashes board, drift, reconcile, or stop_debt."""
        from communication import reconcile
        from policy import stop_debt

        rdir = group_store.ensure_private_dir(group_store.receipts_dir(self.repo), create=True)
        for name, body in (
            (f"result-{self.gid}-null.json", "null\n"),
            (f"cont-{self.gid}-list.json", "[1, 2, 3]\n"),
            (f"pub-{self.gid}-str.json", '"oops"\n'),
            (f"result-{self.gid}-bad-tid.json", '{"taskId": ["t1"]}\n'),
            (f"cont-{self.gid}-bad-rid.json", '{"taskId": "t1", "receiptId": ["r"]}\n'),
            (f"result-{self.gid}-bad-ev.json", '{"taskId": "t1", "event": []}\n'),
        ):
            p = rdir / name
            p.write_text(body)
            p.chmod(0o600)
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g:
            g["tasks"]["t1"] = {"taskId": "t1", "transportMode": "local-v2", "status": "running"}

        # C22 (Step-Back): structurally incomplete cont-* (missing event) and pub-* (missing https:// prUrl)
        # MUST fail shape validation into errors[] across board, drift, reconcile, and stop_debt without crashing!
        (rdir / f"cont-{self.gid}-missing-event.json").write_text(
            json.dumps({"version": 1, "kind": "continuation", "groupId": self.gid, "taskId": "t1"}),
            encoding="utf-8",
        )
        (rdir / f"pub-{self.gid}-missing-prurl.json").write_text(
            json.dumps({"version": 1, "kind": "pr.published", "groupId": self.gid, "taskId": "t1", "head": "a" * 40}),
            encoding="utf-8",
        )
        # Round 5 C22: decision.required receipt missing required event.summary / options fails full event validation!
        (rdir / f"cont-{self.gid}-missing-summary.json").write_text(
            json.dumps({
                "version": 1, "kind": "continuation", "groupId": self.gid, "taskId": "t1",
                "event": {"v": 1, "stage": 1, "task": "t1", "request": "r1", "head": "a" * 40,
                          "event": "decision.required", "evidenceRef": "incident"},
            }),
            encoding="utf-8",
        )

        b = groups.board(self.repo, group_id=self.gid)
        self.assertGreaterEqual(len(b["group"]["receipts"]["errors"]), 9)
        self.assertGreaterEqual(len(b["group"]["drift"]["receiptErrors"]), 9)
        self.assertEqual(b["group"]["receipts"]["continuations"], [])
        self.assertEqual(b["group"]["receipts"]["publications"], [])
        cands = reconcile.list_candidates(self.repo, group_id=self.gid)
        self.assertGreaterEqual(len(cands["errors"]), 9)
        self.assertEqual(cands["candidates"], [])
        debts = stop_debt.evaluate_role_debt(
            self.repo, {"role": "worker", "groupId": self.gid, "taskId": "t1", "threadId": "W1"}
        )
        self.assertEqual(debts, [])


    def test_an_error_in_the_scan_of_one_task_stays_with_that_task(self):
        """C5 and I-31: whatever a damaged record raises, the other tasks keep their drift."""
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g:
            for tid in ("t1", "t2"):
                g["tasks"][tid] = {"taskId": tid, "transportMode": "local-v2", "status": "running",
                                   "worktreePath": str(self.tmp / "missing")}
        group = groups.find_group(self.repo, group_id=self.gid)
        group["tasks"]["t3"] = {**group["tasks"]["t1"], "taskId": "t3", "cleanupIntent": True}
        for error in (ValueError, KeyError, TypeError, AttributeError):
            def diagnose(repo, group, facts, *rest):
                if facts.task_id == "t1":
                    raise error("/private/path")
                return []
            with self.subTest(error=error.__name__), mock.patch.object(drift, "_diagnose", side_effect=diagnose):
                found = drift.compute_group_drift(self.repo, group)["taskDrifts"]
                codes = {tid: [item["code"] for item in result["drifts"]] for tid, result in found.items()}
                self.assertEqual(codes, {"t1": ["worktree_probe_error", "flow_read_error"],
                                         "t2": ["worktree_probe_error"], "t3": ["flow_read_error"]})
                self.assertEqual(found["t1"]["drifts"][1]["detail"], f"damaged record ({error.__name__})")

    def test_the_requested_task_is_diagnosed_first_and_the_answer_keeps_its_order(self):
        """The probe budget is shared, so the task of `board --task` must not wait behind the others."""
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g:
            for tid in ("t1", "t2", "t3"):
                g["tasks"][tid] = {"taskId": tid, "transportMode": "local-v2", "status": "running"}
        order = []
        def diagnose(repo, group, facts, *rest):
            order.append(facts.task_id)
            return [{"code": "test_gate_probe_error", "taskId": facts.task_id}]
        with mock.patch.object(drift, "_diagnose", side_effect=diagnose):
            for task, expected in ((None, ["t1", "t2", "t3"]), ("t3", ["t3", "t1", "t2"]), ("x", ["t1", "t2", "t3"])):
                with self.subTest(task=task):
                    order.clear()
                    found = groups.board(self.repo, group_id=self.gid, task_id=task)["group"]["drift"]["taskDrifts"]
                    self.assertEqual((order, list(found)), (expected, ["t1", "t2", "t3"]))
            order.clear()
            group = groups.find_group(self.repo, group_id=self.gid)
            report = drift.compute_group_drift(self.repo, group, include_runtime_diagnostics=False)
            self.assertEqual((order, report["taskDrifts"]), ([], {}))


if __name__ == "__main__":
    unittest.main()
