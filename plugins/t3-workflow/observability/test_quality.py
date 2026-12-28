"""Real CLI, synthetic workflow metadata, temporary home and disposable Git scopes."""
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
from communication import group_store, groups, store as flow_store
from communication.state import git, project_key
from observability.insights import DAY, policies, report
from observability.quality import record_quality
from observability.retention import prune
from observability.scope import Refusal, verify
from observability.store import collection_enabled, digest, directory, load, record
from policy.preferences import read_preferences, save_preferences


POLICY = dict(v=1, kind="policy", event_id="private-event", policy_version=1, actual="deep",
              recommended="standard", risk="high", omitted_reviewers=["private-slot"])
FINDING = dict(v=1, kind="finding", event_id="finding1", reviewer="private-slot",
               finding="private-C1", severity="P1", outcome="confirmed")
RISK = dict(v=1, complexity="low", impact="high", uncertainty="medium",
            recoverability="high", exposure="low", signals=["concurrency"])


class Quality(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), T3_WORKFLOW_METRICS="1")
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.home / "private-repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        self.project = project_key(self.repo)
        self.scope = dict(project=self.project, coordinator="private-thread", task="private-task")
        self.args = ["--coordinator", self.scope["coordinator"], "--task", self.scope["task"]]
        self.store = self.home / ".t3-workflow-observations"

    def add(self, event, **scope):
        self.assertTrue(record_quality(**dict(self.scope, **scope), event=event))

    def cli(self, action, *args, data="", ok=True, script="t3-quality.py"):
        result = subprocess.run([sys.executable, "-B", ROOT / "scripts" / script, action,
                                 "--repo", self.repo, *args], cwd=self.home, text=True,
                                capture_output=True, timeout=10, input=data)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        self.assertNotIn("private-", result.stdout + result.stderr)
        return result.stdout

    def test_validation_redaction_replay_and_conflicts(self):
        for change in (dict(v=True), dict(v=2), dict(policy_version=0), dict(policy_version=True),
                       dict(stage=-1), dict(note="private"), dict(event_id="private message"),
                       dict(omitted_reviewers=["a", "a"]), dict(omitted_reviewers=["x"] * 33),
                       dict(actual="routine"), dict(assessment=dict(RISK, secret="private"))):
            self.assertFalse(record_quality(**self.scope, event=dict(POLICY, **change)))
        self.assertFalse(self.store.exists())
        policy = dict(POLICY, assessment=RISK, omitted_reviewers=["other", "private-slot"])
        self.add(policy)
        self.add(dict(policy, omitted_reviewers=["private-slot", "other"]))
        self.assertFalse(record_quality(**self.scope, event=POLICY))
        self.assertFalse(record_quality(**self.scope, event=dict(FINDING, event_id=POLICY["event_id"])))
        self.add(FINDING)
        events, health = policies(self.project)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["assessment"], RISK)
        self.assertEqual((health["conflicts"], health["replayed_events"]), (1, 1))
        for path in self.store.rglob("*"):
            self.assertFalse(path.stat().st_mode & 0o077)
            if path.is_file():
                self.assertNotIn("private", path.read_text())
        self.add(dict(policy, event_id="second"))
        self.assertEqual(policies(self.project)[1]["ambiguous_policy"], 1)
        self.assertFalse(policies(self.project)[0])

    def test_cross_task_findings_and_shadow_omissions(self):
        self.add(POLICY)
        self.add(FINDING)
        self.add(dict(FINDING, event_id="again", severity="P2"))
        self.add(dict(FINDING, event_id="false", outcome="false_positive", reviewer="other"))
        self.add(dict(FINDING, event_id="decision", outcome="decision", finding="C3"))
        self.add(dict(POLICY, omitted_reviewers=["private-slot", "other"]), task="another")
        self.add(FINDING, task="another")
        self.add(dict(FINDING, event_id="dupe", outcome="duplicate", reviewer="other"), task="another")
        self.add(FINDING, project="different")
        self.add(dict(POLICY, recommended="deep"), task="ambiguous")
        self.add(dict(POLICY, event_id="second"), task="ambiguous")
        for kind, outcome in (("test", "reused"), ("test", "skipped"), ("rework", "fix"),
                              ("feedback", "regression"), ("feedback", "reopen"), ("feedback", "rollback")):
            self.add(dict(v=1, kind=kind, event_id=outcome, outcome=outcome))
        self.assertTrue(record(**self.scope, event_id="gate", kind="gate", stage=3, direction="in"))
        result = report(self.project, "quality", 30)
        self.assertEqual(result["counts"]["tasks"], 3)
        self.assertIsNone(result["observed_bytes"])
        quality = result["quality"]
        self.assertEqual(quality["coverage"]["delivered_with_feedback"], 1)
        self.assertEqual(quality["feedback_tasks"], {"regression": 1, "reopen": 1, "rollback": 1})
        self.assertEqual(quality["test"], {"reused": 1, "skipped": 1})
        self.assertEqual(quality["rework"], {"fix": 1})
        self.assertEqual(quality["by_stage"]["unknown"]["test/reused"], 1)
        self.assertEqual(quality["findings"]["confirmed_classes"], 2)
        for name in ("duplicate", "shared_confirmed", "unique_confirmed", "false_positive", "decision"):
            self.assertEqual(quality["findings"][name], 1)
        shadow = quality["shadow"]
        self.assertEqual(shadow["lower"], 2)
        self.assertEqual(shadow["omitted_unique_p0_p1"], 1)
        self.assertEqual(shadow["omitted_shared_p0_p1"], 1)
        omitted = shadow["omitted_reviewers"]["groups"][0]
        self.assertEqual(omitted["reviewer"], digest("private-slot")[:16])
        self.assertEqual((omitted["tasks"], omitted["unique_p1"]), (2, 1))
        self.assertEqual(quality["coverage"]["ambiguous_policy"], 1)
        self.assertNotIn("private", str(result))

    def test_derived_policy_is_coverage_and_never_a_comparison(self):
        derived = dict(v=1, kind="policy", event_id="initial-strategy", policy_version=1, actual="direct",
                       recommended="standard", risk="medium", assessment_source="derived",
                       reviewer_order_source="default", reviewers=[], omitted_reviewers=[])
        self.add(derived)
        self.add(dict(derived, actual="deep", recommended="deep", risk="high",
                      reviewers=["slot1", "slot2", "slot3"]), task="second")
        self.add(FINDING, task="second")
        direct = dict(RISK, impact="low", uncertainty="low", signals=[])
        self.add(dict(derived, assessment_source="coordinator", reviewer_order_source="declared",
                      recommended="direct", risk="low", assessment=direct), task="direct")
        self.assertFalse(record_quality(**dict(self.scope, task="bad"), event=dict(derived, risk="low")))
        quality = report(self.project, "quality", 30)["quality"]
        shadow = quality["shadow"]
        self.assertEqual((shadow["derived"], shadow["derived_with_order"]), (2, 2))
        self.assertEqual(shadow["derived_floors"], {"deep->deep": 1, "direct->standard": 1})
        self.assertEqual((shadow["compared"], shadow["same"], shadow["higher"], shadow["lower"]), (1, 1, 0, 0))
        for name in ("unknown_omissions", "unmatched_reports", "with_omitted_reports", "without_omitted_reports"):
            self.assertEqual(shadow[name], 0)
        self.assertEqual(quality["coverage"]["with_policy"], 3)
        self.assertEqual(len(shadow["comparisons"]["groups"]), 1)
        text = self.cli("quality", "--format", "markdown", script="t3-insights.py")
        self.assertIn("## Derived floors, not recommendations", text)
        self.assertIn("| direct | standard | 1 |", text)
        replayed = json.loads(self.cli("replay", script="t3-policy.py"))
        self.assertEqual((replayed["derived_assessments"], replayed["compared"]), (2, 1))
        self.assertEqual(replayed["reviewer_coverage"]["unknown_order"], 0)

    def test_delivery_feedback_scope_table(self):
        gid = groups.bootstrap(self.repo, target_ref="main", lead_thread="private-lead", project="p1")["groupId"]
        scope = "group-" + gid

        def flow(coordinator, task, **fields):
            with flow_store.transaction(self.repo, coordinator, task) as row:
                row.update(dict(version=1, coordinator=coordinator, task=task, project=self.project), **fields)

        grouped = dict(version=2, groupId=gid, groupScopeId=scope, writerRole="dispatcher")
        flow(scope, "private-v2", **grouped, thread="private-worker")
        flow(scope, "private-unbound", **grouped)
        flow(scope, "private-v1", thread="private-worker")
        flow("group-looking-owner", "private-task", thread="private-worker")
        flow("private-thread", "private-moved", thread="private-worker", project="0" * 64)
        with group_store.group_transaction(self.repo, "main") as group:
            group["tasks"] = {
                "private-legacy": dict(taskId="private-legacy", workerThreadId="private-worker"),
                "private-queued": dict(taskId="private-queued", status="queued"),
                "private-v1": dict(taskId="private-v1", workerThreadId="private-worker")}
        event = dict(event_id="request", stage=3, direction="in")
        for owner, task, kind in ((self.scope["coordinator"], "private-seen", "result"), (scope, "private-unbound", "gate"),
                                  (self.scope["coordinator"], "private-prepared", "command")):
            self.assertTrue(record(project=self.project, coordinator=owner, task=task, kind=kind, **event))
        self.add(dict(v=1, kind="feedback", event_id="only", outcome="clean"), task="private-silent")
        owner = self.scope["coordinator"]
        for coordinator, task, named, expected in (
                (scope, "private-v2", True, ("flow-record", False)), (scope, "private-legacy", True, ("group-task", False)),
                (scope, "private-legacy", False, ("group-task", False)), (owner, "private-seen", False, ("observed-task", False)),
                ("group-looking-owner", "private-task", False, ("flow-record", False)),
                ("group-looking-owner", "private-task", True, "contradictory-record"),
                (scope, "private-v1", False, "contradictory-record"), (owner, "private-moved", False, "contradictory-record"),
                (scope, "private-unbound", True, "task-without-launch"), (scope, "private-queued", True, "task-without-launch"),
                (owner, "private-prepared", False, "task-without-launch"), (owner, "private-silent", False, "task-without-launch"),
                (scope, "private-other", True, "unverified-scope"), (owner, "private-other", False, "unverified-scope"),
                (owner, " ", False, "unverified-scope")):
            with self.subTest(task=task, named=named):
                before = {path: path.lstat().st_mtime_ns for path in self.store.rglob("*")}
                if isinstance(expected, tuple):
                    self.assertEqual(verify(self.repo, self.project, coordinator, task, grouped=named), expected)
                else:
                    with self.assertRaises(Refusal) as refused:
                        verify(self.repo, self.project, coordinator, task, grouped=named)
                    self.assertEqual(refused.exception.code, expected)
                self.assertEqual({path: path.lstat().st_mtime_ns for path in self.store.rglob("*")}, before)
        path = next(p for p in (self.repo / ".git/t3-flow-v1").glob("*.json") if "private-moved" in p.read_text())
        path.write_text("{")
        with self.assertRaises(Refusal) as refused:
            verify(self.repo, self.project, owner, "private-moved")
        self.assertEqual(refused.exception.code, "contradictory-record")
        folder = self.store / digest(self.project) / digest(owner)
        folder.chmod(0o755)
        with self.assertRaises(Refusal) as refused:
            verify(self.repo, self.project, owner, "private-seen")
        self.assertEqual(refused.exception.code, "storage-unavailable")

    def test_delivery_feedback_incidents_and_unknown_counters(self):
        self.assertTrue(record(**self.scope, event_id="gate", kind="gate", stage=3, direction="in"))
        self.assertTrue(record(**dict(self.scope, task="silent"), event_id="gate", kind="gate", stage=3, direction="in"))
        self.add(dict(v=1, kind="feedback", event_id="legacy", outcome="reopen"), task="no-gate")

        def send(outcome, *extra, ok=True):
            text = self.cli("delivery-feedback", *self.args, "--outcome", outcome, *extra, ok=ok)
            return json.loads(text)["result"]

        self.assertEqual([send("clean"), send("clean")], ["created", "replayed"])
        self.assertEqual(send("regression", ok=False), "conflict")
        self.assertEqual(send("regression", "--event-id", "incident-2"), "created")
        for bad in (["--task", "x", "--workflow", "x"], ["--group", "x"], ["--coordinator", "x"]):
            self.assertFalse(self.cli("delivery-feedback", *bad, "--outcome", "clean", ok=False))
        with patch.dict(os.environ, T3_WORKFLOW_METRICS="0"):
            self.assertFalse(self.cli("delivery-feedback", *self.args, "--outcome", "clean", ok=False))
        quality = report(self.project, "quality", 30)["quality"]
        coverage = quality["coverage"]
        self.assertEqual(quality["feedback_tasks"], {"clean": 1, "regression": 1, "reopen": 1})
        self.assertEqual([coverage[name] for name in ("tasks", "with_feedback", "delivered_with_feedback",
                          "delivered_without_feedback", "feedback_without_gate", "tasks_without_feedback")],
                         [3, 2, 1, 1, 1, 1])
        text = self.cli("quality", "--format", "markdown", script="t3-insights.py")
        self.assertIn("clean 1 · regression 1 · reopen 1 · rollback 0", text)
        self.assertIn("Delivered without feedback 1", text)
        self.assertIn("means an observed final gate", text)

    def test_cli_import_feedback_and_exports(self):
        line = json.dumps(FINDING) + "\n"
        bad = line.replace('"v": 1', '"v": 1, "v": 2')
        result = self.cli("import", *self.args, data=line * 2 + "x"*9000 + "\n" + bad, ok=False)
        self.assertEqual(json.loads(result), {"accepted": 2, "rejected": 2})
        workflow = self.home / "workflow.json"
        route = dict(version=1, project=self.project, thread=self.scope["coordinator"], task=self.scope["task"])
        meta = dict(coordinatorThreadId=route["thread"], modelConfig=dict(_routing=route))
        workflow.write_text(json.dumps(dict(taskMeta=meta)))
        args = ["--event-id", "feedback1", "--outcome", "reopen"]
        self.cli("feedback", "--workflow", workflow, *args)
        self.cli("feedback", *self.args, *args)
        self.cli("feedback", "--workflow", workflow, "--task", "x", *args, ok=False)
        route["project"] = "other"
        workflow.write_text(json.dumps(dict(taskMeta=meta)))
        self.cli("feedback", "--workflow", workflow, *args, ok=False)
        self.assertEqual(len(load(**self.scope)[0]), 2)
        for mode, fmt in (("project", "json"), ("quality", "markdown")):
            out = self.home / fmt
            options = ["--export", out, "--format", fmt]
            self.assertFalse(self.cli(mode, *options, script="t3-insights.py"))
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            text = out.read_text()
            self.assertNotIn("private", text)
            self.assertNotIn(str(self.home), text)
            if fmt == "json":
                self.assertEqual(json.loads(text)["quality"]["feedback"], {"reopen": 1})
            else:
                self.assertIn("## Reviewer contributions", text)
            self.cli(mode, *options, script="t3-insights.py", ok=False)
            self.assertEqual(out.read_text(), text)

    def test_opt_in_disabled_and_storage_failure(self):
        os.environ.pop("T3_WORKFLOW_METRICS")
        self.assertFalse(collection_enabled())
        self.cli("import", *self.args, data=json.dumps(FINDING), ok=False)
        self.assertFalse(self.store.exists())
        save_preferences({}, revision=read_preferences({})["revision"], scope="global",
                         tier=None, shadow=None, metrics=True)
        self.assertTrue(collection_enabled())
        with patch.dict(os.environ, T3_WORKFLOW_METRICS="0"):
            self.assertFalse(record_quality(**self.scope, event=FINDING))
            self.assertFalse(record(**self.scope, kind="gate", stage=3, direction="in", event_id="g"))
            self.assertFalse(self.store.exists())
        self.add(FINDING)
        with directory(**self.scope, exclusive=True):
            self.assertFalse(record_quality(**self.scope, event=POLICY))
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        (self.home / ".config/t3-workflow/strategy.json").write_text("{")
        self.assertFalse(collection_enabled())

    def test_malformed_and_expiry(self):
        self.add(FINDING)
        self.add(FINDING, task="damaged")
        self.add(FINDING, project="other")
        with directory(self.project, self.scope["coordinator"], "damaged") as folder:
            path, = folder.glob("*.json")
            obj = json.loads(path.read_text())
            obj["data"]["reviewer"] = "private-raw"
            path.write_text(json.dumps(obj))
        self.assertEqual(report(self.project, "project", 30)["scan"]["malformed"], 1)
        self.assertEqual(json.loads(self.cli("prune", "--keep-days", "1"))["scan"]["eligible"], 0)
        now = time.time_ns() // 1_000_000 + 2 * DAY
        with directory(**self.scope, exclusive=True):
            self.assertEqual(prune(self.project, 1, now=now)["scan"]["unreadable_or_busy_tasks"], 1)
        with directory(**self.scope) as active:
            foreign = active / "unrelated.conflict"
            foreign.touch()
        self.assertEqual(prune(self.project, 1, now=now, apply=True)["scan"]["cleared"], 0)
        self.assertTrue(foreign.exists())
        foreign.unlink()
        dry = prune(self.project, 1, now=now)
        self.assertEqual((dry["scan"]["eligible"], dry["scan"]["cleared"]), (1, 0))
        self.assertEqual(prune(self.project, 1, now=now, apply=True)["scan"]["cleared"], 1)
        self.assertFalse(load(**self.scope)[0])
        self.assertEqual(len(load(**dict(self.scope, project="other"))[0]), 1)
        self.assertTrue(path.exists())

    def test_missing_and_unmatched_reviewers_cannot_establish_zero_misses(self):
        self.add(dict(POLICY, reviewers=["private-slot"]))
        self.add(dict(POLICY, reviewers=["private-slot"]), task="mismatch")
        self.add(FINDING, task="mismatch")
        self.add(dict(FINDING, reviewer="not-listed", event_id="unexpected"), task="mismatch")
        stats = report(self.project, "quality", 30)["quality"]["shadow"]
        self.assertEqual(stats["unmatched_reports"], 1)
        self.assertEqual(stats["without_omitted_reports"], 1)
        self.assertEqual(stats["with_omitted_reports"], 0)
        self.assertIsNone(stats["omitted_unique_p0_p1"])
        self.assertIsNone(stats["omitted_reviewers"]["groups"][0]["unique_p0_p1"])
        text = self.cli("quality", "--format", "markdown", script="t3-insights.py")
        self.assertIn("Single reporter unknown", text)

    def test_inconsistent_risk_and_partial_replay(self):
        self.assertFalse(record_quality(**self.scope, event=dict(POLICY, assessment=RISK, risk="low")))
        self.add(dict(POLICY, assessment=RISK, reviewers=["private-slot"]))
        self.add(FINDING)
        with directory(**self.scope) as folder:
            item = next(p for p in folder.glob("*.json") if json.loads(p.read_text())["data"]["kind"] == "finding")
            item.write_text("{")
        result, scan = policies(self.project)
        self.assertEqual(result, [])
        self.assertEqual(scan["incomplete_policy_tasks"], 1)
        quality = report(self.project, "quality", 30)["quality"]
        self.assertEqual(quality["shadow"]["compared"], 0)
        self.assertEqual(quality["coverage"]["incomplete_policy_tasks"], 1)

    def test_repeated_import_refreshes_retention_and_unknown_files_are_preserved(self):
        self.add(FINDING)
        self.add(FINDING)
        old = time.time() - 3 * 86400
        with directory(**self.scope) as folder:
            for path in folder.iterdir():
                os.utime(path, (old, old))
            replay, = folder.glob("*.replay")
        self.add(FINDING)
        self.assertGreater(replay.stat().st_mtime, old + 1)
        replay.write_text("unrelated content")
        future = time.time_ns() // 1_000_000 + 3 * DAY
        self.assertEqual(prune(self.project, 1, now=future, apply=True)["scan"]["cleared"], 0)
        self.assertTrue(replay.exists())
        foreign = folder / "other.json"
        foreign.write_text("foreign")
        with self.assertRaises(ValueError):
            load(**self.scope, clear=True)
        self.assertTrue(foreign.exists())
        self.assertTrue(replay.exists())
