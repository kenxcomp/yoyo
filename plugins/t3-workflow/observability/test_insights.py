"""Exercise the fresh-thread entry point against isolated local observations."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "tests"))

from home_isolation import isolate_home
from communication.state import git, project_key
from observability.insights import DAY, report
from observability.store import digest, directory, record


class Insights(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name).resolve()
        self.store = self.home / ".t3-workflow-observations"
        env = patch.dict(os.environ, HOME=str(self.home), T3_WORKFLOW_METRICS="1")
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.home / "用户 project"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.project = project_key(self.repo)
        self.base = dict(project=self.project, coordinator="private-owner", task="private-task",
                         role="host", stage=1, direction="in", run="r1")

    def cli(self, mode, *args, ok=True):
        process = subprocess.run([sys.executable, "-B", ROOT / "scripts/t3-insights.py", mode, *args],
                                 cwd=self.home, text=True, capture_output=True, timeout=10)
        self.assertEqual(process.returncode == 0, ok, process.stderr)
        if ok:
            self.assertNotIn("private-", process.stdout)
            self.assertNotIn(str(self.home), process.stdout)
            return json.loads(process.stdout)

    def add(self, kind, **extra):
        data = dict(self.base, event_id=kind, kind=kind)
        self.assertTrue(record(**dict(data, **extra)))

    def test_empty_and_invalid_queries_do_not_write(self):
        self.cli("project", ok=False)
        self.cli("overview", "--repo", self.repo, ok=False)
        self.cli("project", "--repo", self.repo, "--days", "0", ok=False)
        self.cli("project", "--repo", self.home, ok=False)
        with patch.dict(os.environ, T3_WORKFLOW_METRICS="0"):
            empty = self.cli("project", "--repo", self.repo)
        self.assertIsNone(empty["observed_bytes"])
        self.assertIsNone(empty["coverage"]["actual_run_fraction"])
        self.assertEqual(empty["scan"]["missing_store"], 1)
        self.assertFalse(empty["collection_in_this_process"])
        self.assertFalse(self.store.exists())

    def test_shared_project_all_coordinators_and_no_silent_widening(self):
        git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@example.invalid",
            "commit", "--no-gpg-sign", "--allow-empty", "-qm", "base")
        linked = self.home / "另一个 workspace"
        git(self.repo, "worktree", "add", "-q", "--detach", str(linked))
        self.add("start")
        self.add("command", payload="private-prompt", direction="out", attempt=2)
        self.add("gate")
        self.add("receipt", coordinator="new-owner", result="invalid")
        self.add("gate", project="other")
        files = {p: p.stat().st_mtime_ns for p in self.store.rglob("*")}
        scoped = self.cli("optimize", "--repo", linked)
        self.assertEqual(scoped["counts"]["tasks"], 2)
        self.assertEqual(scoped["counts"]["delivered"], 1)
        self.assertEqual(scoped["counts"]["without_gate"], 1)
        self.assertEqual(scoped["delivered_with_start"]["wall_ms"]["n"], 1)
        self.assertEqual(scoped["events"]["retries"], 1)
        self.assertEqual(scoped["flagged_tasks"], 2)
        self.assertEqual(self.cli("overview")["counts"]["tasks"], 3)
        self.assertEqual(report("unknown", "project", 30)["counts"]["tasks"], 0)
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.store.rglob("*")}, files)

    def test_whole_task_window_and_unfinished_runs(self):
        now = time.time_ns() // 1_000_000
        self.add("start", timestamp_ms=now - 3 * DAY)
        self.add("gate", timestamp_ms=now)
        self.add("start", task="other", timestamp_ms=now - DAY)
        self.add("gate", task="other", timestamp_ms=now + DAY)
        self.add("command", task="incomplete", timestamp_ms=now, payload="é")
        data = report(self.project, "project", 1, now=now)
        self.assertEqual(data["counts"]["tasks"], 2)
        self.assertEqual(data["counts"]["delivered"], 0)
        self.assertEqual(data["observed_bytes"], 2)
        self.assertEqual(data["scan"]["before_window"], 1)
        all_days = report(self.project, "project", 5, now=now)
        self.assertEqual(all_days["delivered_with_start"]["wall_ms"]["median"], 3 * DAY)

    def test_effort_problem_and_provider_totals_stay_separate(self):
        usage = dict(model="private-model", provider="private-provider", mode="cumulative",
                     source="actual", counters={"input": 9}, role="reviewer", problem="debugging")
        self.add("usage", effort="medium", **usage)
        self.add("usage", effort="medium", **usage)
        self.add("usage", effort="medium", **dict(usage, event_id="second", counters={"input": 13}))
        self.add("usage", effort="medium", task="t2", **usage)
        self.add("usage", effort="high", run="r2", event_id="third", **usage)
        self.add("usage", effort="high", run="r3", event_id="fourth",
                 **dict(usage, source="estimate", tokenizer="private-tokenizer"))
        self.add("usage", task="old", **{k: v for k, v in usage.items() if k != "problem"})
        args = ("--repo", self.repo, "--role", "reviewer")
        result = self.cli("models", *args, "--model", "private-model")
        groups = result["usage"]["groups"]
        self.assertEqual(len(groups), 4)
        self.assertTrue(all(g["tokens"]["total"] is None for g in groups))
        self.assertEqual(groups[0]["tasks"], 2)
        self.assertEqual(groups[0]["tokens"]["input"], 22)
        self.assertEqual(groups[0]["problem"], "debugging")
        self.assertEqual(result["coverage"]["actual_runs"], 4)
        self.assertEqual(result["counts"]["usage_only"], 3)
        self.assertFalse(self.cli("models", *args, "--model", "missing")["usage"]["groups"])
        self.assertFalse(self.cli("models", "--repo", self.repo, "--role", "red")["usage"]["groups"])

    def test_old_and_new_usage_labels_can_coexist_within_task(self):
        args = dict(source="actual", model="model", provider="demo", counters={"total": 150})
        self.add("usage", **args)
        self.add("usage", effort="high", event_id="b", run="r2", **args)
        self.add("usage", effort="high", problem="debugging", event_id="c", run="r3", **args)
        data = report(self.project, "models", 30)
        groups = data["usage"]["groups"]
        self.assertEqual(len(groups), 3)
        self.assertEqual(sum("effort" in g for g in groups), 2)
        self.assertEqual(sum("problem" in g for g in groups), 1)

    def test_conflicting_labels_do_not_split_one_run(self):
        args = dict(source="actual", model="model", provider="demo", counters={"input": 100})
        self.add("usage", effort="medium", **args)
        self.add("usage", effort="high", event_id="other", **args)
        self.assertFalse(record(**self.base, **args, kind="usage", event_id="bad", effort="private-key"))
        result = self.cli("models", "--repo", self.repo)
        self.assertFalse(result["usage"]["groups"])
        self.assertEqual(result["coverage"]["rejected_usage"], 1)

    def test_private_store_damage_and_busy_scopes(self):
        self.add("start")
        base = self.store / digest(self.project)
        (base / digest("link")).symlink_to(base / digest("private-owner"))
        with directory(self.project, "private-owner", "private-task", exclusive=True) as folder:
            (folder / "bad.json").write_text("not json")
            self.assertEqual(self.cli("project", "--repo", self.repo)["scan"]["unreadable_or_busy_tasks"], 1)
        result = self.cli("project", "--repo", self.repo)
        self.assertEqual(result["counts"]["tasks"], 1)
        self.assertEqual(result["scan"]["skipped_directories"], 1)
        self.assertEqual(result["scan"]["malformed"], 1)
        self.store.chmod(0o755)
        self.cli("overview", ok=False)
