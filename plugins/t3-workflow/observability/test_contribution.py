"""Exercise the actual collector and reader using only disposable projects and homes."""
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
from observability.contribution import annotate, record, standard_review
from observability.contribution_report import report
from observability.insights import DAY, report as workflow_report
from observability.retention import prune
from observability.store import digest

IDS = dict(case="private-review", round="1")
BASE = dict(base="a" * 40, head="b" * 40)
PROOF = dict(verified=True, proof="private-reference")
ROUTE = dict(provider="private-provider", model="private-model", effort="high")
SLOT = dict(kind="cr_slot", slot="reviewer", attempt=1, status="completed", **ROUTE)
START = dict(kind="cr_start", purpose="initial-full", slots=["reviewer"], **BASE)
PLAN = dict(kind="plan_result", candidates=[dict(ROUTE, model="private-" + m, picks=n)
                                           for m, n in zip("ABC", (0, 2, 0))],
            judge=ROUTE, winner=0)


def revealed_task(repo):
    task = ".trellis/tasks/private-plan"
    path = repo / task / "research/plans/planning-state.json"
    path.parent.mkdir(parents=True)
    run = "run-p1-123-456-7"
    path.write_text(json.dumps({"phases": {"1": {"design_run_id": run},
                                           "2": {"status": "completed", "phase2a_locked": True,
                                                 "receipt_scope": "standalone"}}}))
    return dict(case=digest("plan\0" + task), round=run)


class Contributions(unittest.TestCase):
    ids = IDS

    def setUp(self):
        isolate_home(self)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), T3_WORKFLOW_METRICS="1", T3_MODEL_WORKFLOW="")
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.home / "private-project"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        self.key = project_key(self.repo)
        self.store = self.home / ".t3-workflow-observations"

    def cli(self, action, *args, rows=(), ok=True):
        script = "t3-insights.py" if action == "contributions" else "t3-contribution.py"
        data = "".join(json.dumps(dict(self.ids, **r)) + "\n" for r in rows)
        process = subprocess.run([sys.executable, "-B", ROOT / "scripts" / script,
                                  action, "--repo", self.repo, *args], input=data,
                                 text=True, capture_output=True, timeout=10)
        self.assertEqual(process.returncode == 0, ok, process.stdout + process.stderr)
        return process.stdout

    def capture(self, *rows):
        for row in rows:
            self.assertTrue(record(self.key, "standalone", dict(self.ids, **row)))

    def feedback(self, **row):
        self.assertTrue(annotate(self.key, dict(self.ids, **PROOF, **row), repo=self.repo))

    def test_reveal_replay_matchups_and_adoption(self):
        self.ids = revealed_task(self.repo)
        self.cli("capture", rows=[dict(kind="plan_start")])
        self.assertEqual(report(self.key, 30)["plans"]["models"], [])
        self.cli("capture", rows=[PLAN, PLAN])
        self.cli("annotate", rows=[dict(kind="plan_execution", position=0, version="private-v",
                                        **dict(ROUTE, model="private-A"), **PROOF)])
        self.feedback(kind="plan_adoption", revision=1, status="implemented")
        self.feedback(kind="plan_adoption", revision=2, status="discarded")
        self.feedback(kind="context", problem="design", risk="high")
        raw = self.cli("contributions")
        self.assertNotIn("private-", raw)
        self.assertNotIn("private-", "".join(p.read_text() for p in self.store.rglob("*.json")))
        plans = json.loads(raw)["plans"]
        self.assertEqual(plans["coverage"]["valid"], 1)
        self.assertEqual(len(plans["matchups"]), 3)
        a, b, c = [next(r for r in plans["models"] if r["model"] == digest("private-" + name)[:16])
                   for name in "ABC"]
        self.assertEqual((a["wins"], a["discarded"], a["verified"], a["risk"]), (1, 1, True, "high"))
        self.assertEqual((c["picks"], c["picked_rounds"]), (0, 0))
        self.assertEqual((b["picked_rounds"], b["picks"], c["wins"]), (1, 2, 0))
        self.assertIn("private-A", self.cli("contributions", "--identify", "private-A"))
        export = self.home / "report"
        self.cli("contributions", "--identify", "private-A", "--export", export, ok=False)
        self.assertFalse(export.exists())
        self.cli("contributions", "--format", "markdown", "--export", export)
        self.assertIn("## plans", export.read_text())
        self.assertNotIn("private-", export.read_text())
        self.capture(dict(kind="plan_void", reason="superseded"))
        for revision, status in [(2, "discarded"), (3, "delivered")]:
            with self.assertRaisesRegex(ValueError, "no longer current"):
                self.feedback(kind="plan_adoption", revision=revision, status=status)
        self.feedback(kind="plan_execution", position=1, **dict(ROUTE, model="private-B"))
        newer = report(self.key, 30)["plans"]
        self.assertEqual(sum(g["verified"] for g in newer["models"]), 2)
        self.assertEqual(newer["coverage"]["current"], 0)
        self.assertEqual(sum(g.get("superseded_wins", 0) for g in newer["models"]), 1)
        self.assertEqual(sum(g.get("discarded", 0) for g in newer["models"]), 0)

    def test_adoption_requires_a_live_matching_reveal(self):
        self.ids = revealed_task(self.repo)
        self.capture(PLAN)
        self.feedback(kind="plan_adoption", revision=1, status="implemented")
        state = next(self.repo.rglob("planning-state.json"))
        saved = state.read_bytes()
        for change in ({"1": {"design_run_id": "run-p1-123-456-8"}},
                       {"2": {"status": "completed", "phase2a_locked": True, "receipt_scope": "bound"}},
                       {"2": {"status": "phase2a_locked", "phase2a_locked": True}}):
            data = json.loads(saved)
            data["phases"].update(change)
            state.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "cannot confirm"):
                self.feedback(kind="plan_adoption", revision=2, status="delivered")
            results = report(self.key, 30, repo=self.repo)["plans"]
            self.assertEqual(results["coverage"]["unknown_current"], 1)
            self.assertEqual(sum(m["implemented"] for m in results["models"]), 0)
        state.write_bytes(saved)
        self.assertEqual(report(self.key, 30, repo=self.repo)["plans"]["coverage"]["current"], 1)
        self.assertEqual(report(self.key, 30)["plans"]["coverage"]["unknown_current"], 1)
        pending = state.with_name(".pending.tx.json")
        pending.write_text("{}")
        with self.assertRaisesRegex(ValueError, "cannot confirm"):
            self.feedback(kind="plan_adoption", revision=2, status="delivered")
        pending.unlink()
        state.symlink_to(state.rename(self.home / "other-state"))
        self.assertEqual(report(self.key, 30, repo=self.repo)["plans"]["coverage"]["unknown_current"], 1)

    def test_annotation_and_reporting_share_round_and_reveal_checks(self):
        import ast
        for name, entry, check in (("contribution.py", "annotate", "current_reveals"),
                                   ("contribution_report.py", "plans", "current_reveals"),
                                   ("contribution.py", "_prior_locked", "grouped_events"),
                                   ("contribution_report.py", "rounds", "grouped_events")):
            source = Path(__file__).with_name(name).read_text()
            self.assertNotIn("planning-state.json", source)
            function = next(f for f in ast.parse(source).body if isinstance(f, ast.FunctionDef) and f.name == entry)
            self.assertTrue(any(isinstance(n, ast.Call) and getattr(n.func, "id", "") == check
                                for n in ast.walk(function)))

    def test_failed_round_unmatched_and_duplicate_candidates(self):
        self.capture(dict(kind="plan_start"), dict(kind="plan_void", reason="failed"),
                     dict(kind="plan_start", round="2"), dict(kind="plan_void", reason="unknown", round="3"))
        self.cli("capture", rows=[dict(PLAN, candidates=PLAN["candidates"][:1] * 3)], ok=False)
        coverage = report(self.key, 30)["plans"]["coverage"]
        self.assertEqual((coverage["attempts"], coverage["incomplete"], coverage["unknown_identity"],
                          coverage["failed"], coverage["valid"]), (3, 1, 1, 1, 0))

    def test_miss_requires_original_scope_and_revision(self):
        self.capture(START, SLOT, dict(kind="cr_end", status="completed", findings=0,
                                       closed_ms=time.time_ns() // 1_000_000))
        miss = dict(kind="cr_miss", status="confirmed", severity="P1", revision=1, source="feedback",
                    finding="private-defect", existed=True, in_scope=True, unreported=True, **PROOF, **BASE)
        for change in [dict(head="c" * 40), dict(severity="P2"), dict(verified=False), dict(existed=False),
                       dict(in_scope=False), dict(unreported=False), dict(revision=2), dict(round="2")]:
            with self.assertRaises(ValueError):
                annotate(self.key, dict(IDS, **dict(miss, **change)))
        self.cli("annotate", rows=[miss, miss])
        later = json.loads(self.cli("contributions", "--min-followup-days", "7"))
        self.assertEqual(later["scan"]["insufficient_followup"], 1)
        self.assertEqual(later["reviews"]["coverage"]["rounds"], 0)
        team = report(self.key, 30)["reviews"]["team"]
        self.assertEqual((team["zero_findings"], team["known_misses"]), (1, 1))
        self.cli("annotate", rows=[dict(miss, revision=2, status="withdrawn")])
        self.assertIsNone(report(self.key, 30)["reviews"]["team"]["known_misses"])
        self.cli("annotate", rows=[dict(miss, revision=3, existed=False, status="new_change")])
        self.assertEqual(report(self.key, 30)["reviews"]["coverage"]["new_change"], 1)

    def test_confirmed_miss_checks_case_history_through_target_round(self):
        now = time.time_ns()
        for number, root in (("1", "C1"), ("2", None), ("3", "C2")):
            self.ids = dict(IDS, round=number)
            finding = dict(kind="cr_finding", finding=root, severity="P1", outcome="confirmed",
                           slot="reviewer", evidence="location")
            with patch("time.time_ns", return_value=now - (4 - int(number)) * 1_000_000):
                self.capture(START, SLOT, *([finding] if root else []),
                             dict(kind="cr_end", status="completed", findings=int(bool(root))))
        self.ids = dict(IDS, round="2")
        miss = dict(kind="cr_miss", status="confirmed", severity="P1", revision=1, source="review",
                    existed=True, in_scope=True, unreported=True, **PROOF, **BASE)
        before = set(self.store.rglob("*.json"))
        rejected = self.cli("annotate", rows=[dict(miss, finding="C1")], ok=False)
        self.assertEqual(json.loads(rejected), {"accepted": 0, "rejected": 1})
        self.assertEqual(set(self.store.rglob("*.json")), before)
        self.cli("annotate", rows=[dict(miss, finding="C2")])
        reviews = report(self.key, 30)["reviews"]
        self.assertEqual(reviews["team"]["known_misses"], 1)
        self.assertEqual(reviews["coverage"].get("unverifiable_misses", 0), 0)

    def test_mixed_scope_history_cannot_establish_a_prior_report(self):
        with patch("time.time_ns", return_value=time.time_ns() - 1_000_000):
            self.capture(START)
            self.assertTrue(record(self.key, "bound", dict(IDS, kind="cr_finding", finding="C1",
                            severity="P1", outcome="confirmed", slot="reviewer", evidence="location")))
        self.ids = dict(IDS, round="2")
        self.capture(START, SLOT, dict(kind="cr_end", status="completed", findings=0))
        miss = dict(kind="cr_miss", status="confirmed", severity="P1", revision=1, source="review",
                    finding="C1", existed=True, in_scope=True, unreported=True, **PROOF, **BASE)
        self.cli("annotate", rows=[miss])
        result = report(self.key, 30)
        self.assertEqual(result["scan"]["ambiguous_rounds"], 1)
        self.assertEqual(result["reviews"]["team"]["known_misses"], 1)

    def test_partial_review_allows_verified_claims_but_not_team_misses(self):
        self.capture(dict(START, slots=["reviewer", "other"]), SLOT,
                     dict(SLOT, slot="other", status="failed"),
                     dict(kind="cr_finding", finding="C1", severity="P1", outcome="confirmed",
                          slot="reviewer", evidence="location"),
                     dict(kind="cr_end", status="partial", findings=1))
        self.feedback(kind="cr_check", slot="reviewer", finding="C1", evidence="test", result="verified", **BASE)
        self.feedback(kind="cr_impact", finding="C1", evidence="test", action="fix", **BASE)
        team = report(self.key, 30)["reviews"]["team"]
        self.assertEqual(team["impacts"], {"fix": 1})
        self.assertEqual(team["evidence_checks"], {"verified": 1})
        with self.assertRaisesRegex(ValueError, "unknown original claim"):
            self.feedback(kind="cr_check", slot="other", finding="C1", evidence="test", result="verified", **BASE)
        with self.assertRaisesRegex(ValueError, "missing participants"):
            self.feedback(kind="cr_miss", finding="late", status="confirmed", severity="P1", revision=1,
                          source="feedback", existed=True, in_scope=True, unreported=True, **BASE)

    def test_unpublished_temp_file_does_not_block_intact_round(self):
        self.capture(START, SLOT, dict(kind="cr_end", status="completed", findings=0))
        # Simulate a collector hard timeout after writing but before publication.
        code = """import os, sys
from unittest.mock import patch
from observability.contribution import record
from observability.test_contribution import START, IDS
with patch('os.fsync', lambda _: os._exit(42)):
    record(sys.argv[1], 'standalone', dict(IDS, **START, round='2'))
"""
        child = subprocess.run([sys.executable, "-B", "-c", code, self.key], cwd=ROOT, timeout=10)
        self.assertEqual(child.returncode, 42)
        data = report(self.key, 30)
        self.assertEqual(data["scan"]["interrupted"], 1)
        self.assertEqual(data["reviews"]["coverage"]["complete_rounds"], 1)
        self.feedback(kind="context", risk="low", problem="review", **BASE)
        self.capture(dict(START, round="2"), dict(SLOT, round="2"),
                     dict(kind="cr_end", status="partial", findings=1, round="2"))
        with self.assertRaisesRegex(ValueError, "incomplete findings"):
            self.feedback(kind="cr_impact", finding="C1", action="fix", evidence="test", round="2", **BASE)

    def test_verified_claim_execution_cost_and_impact(self):
        self.capture(START, SLOT, dict(kind="cr_finding", finding="C1", severity="P0", outcome="confirmed",
                                      slot="reviewer", evidence="location"),
                     dict(kind="cr_end", status="completed", findings=1))
        self.feedback(kind="cr_impact", finding="C1", action="fix", evidence="test", **BASE)
        self.feedback(kind="cr_check", finding="C1", slot="reviewer", result="verified",
                      evidence="static", **BASE)
        self.feedback(kind="cr_usage", slot="reviewer", attempt=1, tokens=321, **ROUTE, **BASE)
        self.cli("annotate", rows=[dict(kind="cr_usage", slot="reviewer", attempt=1,
                                        **dict(ROUTE, model="wrong"), **BASE, **PROOF)], ok=False)
        model, = report(self.key, 30)["reviews"]["models"]
        self.assertTrue(model["verified"])
        self.assertEqual(model["tokens_per_severe"], 321)
        self.assertIsNone(model["cost_micros"])
        self.assertEqual(model["impacts"], {"fix": 1})
        self.assertEqual(model["evidence_checks"], {"verified": 1})
        self.assertEqual(model["evidence"], {"static": 1})
        self.assertIsNone(report(self.key, 30)["reviews"]["including_rework"]["tokens"])
        for _ in range(2):
            self.feedback(kind="cr_rework", tokens=79, **BASE)
        combined = report(self.key, 30)["reviews"]["including_rework"]
        self.assertEqual((combined["tokens_per_severe"], combined["tokens_per_case"]), (400, 400))
        self.assertIsNone(combined["cost_micros"])

    def test_bound_and_unknown_route_isolated_from_host(self):
        path = self.home / "binding"
        route = dict(project=self.key, version=1, thread="private-owner", task="private-task")
        path.write_text(json.dumps(dict(taskMeta=dict(modelConfig=dict(_routing=route),
                                                     coordinatorThreadId=route["thread"]))))
        os.environ["T3_MODEL_WORKFLOW"] = str(path)
        self.cli("capture", rows=[START, dict(SLOT, model="", provider=""),
                                  dict(kind="cr_end", status="completed", findings=0)])
        self.assertEqual(report(self.key, 30)["reviews"]["coverage"]["unknown_models"], 1)
        self.assertEqual(report(self.key, 30)["reviews"]["models"], [])
        self.assertEqual(report("other", 30)["reviews"]["coverage"]["rounds"], 0)
        self.assertEqual(workflow_report(self.key, "quality", 30)["quality"]["coverage"]["tasks"], 0)
        path.write_text(path.read_text().replace(self.key, "wrong-project"))
        self.cli("capture", rows=[START], ok=False)
        self.assertEqual(prune(self.key, 1, now=time.time_ns() // 1_000_000 + DAY * 2)["scan"]["eligible"], 1)

    def test_standard_checkpoint_and_metrics_off(self):
        proof = dict(BASE, reviewer=dict(batch="b1", selection=dict(providerInstanceId="provider",
                     model="model", options=dict(reasoningEffort="low"))), dispositions=[])
        scope = dict(project=self.key, coordinator="coord", task="task")
        os.environ["T3_WORKFLOW_METRICS"] = "0"
        standard_review(scope, proof)
        self.cli("capture", rows=[START])
        self.assertFalse(self.store.exists())
        os.environ["T3_WORKFLOW_METRICS"] = "1"
        standard_review(scope, proof)
        standard_review(scope, proof)
        os.environ["T3_WORKFLOW_METRICS"] = "0"
        result = report(self.key, 30)["reviews"]
        group, = result["models"]
        self.assertEqual((group["scope"], group["purpose"], group["effort"]), ("bound", "standard", "low"))
        self.assertEqual(group["zero_findings"], 1)
        self.assertIsNone(result["team"]["round_wall_ms"])

    def test_standard_unknown_effort_preserves_complete_checkpoint(self):
        scope = dict(project=self.key, coordinator="coord", task="task")
        for index, options in enumerate([dict(reasoningEffort="unexpected"), dict(effort=["high"]),
                                         dict(thought_level="high", effort="low")]):
            selection = dict(providerInstanceId="provider", model="model", options=options)
            reviewer = dict(batch=str(index), selection=selection)
            standard_review(scope, dict(BASE, reviewer=reviewer, dispositions=[]))
        reviews = report(self.key, 30)["reviews"]
        self.assertEqual(reviews["coverage"]["complete_rounds"], 3)
        group, = reviews["models"]
        self.assertEqual((group["effort"], group["zero_findings"]), ("", 3))
        standard_review(scope, dict(BASE, reviewer=dict(reviewer, batch="invalid"),
                                    dispositions=[dict(resolution="open", finding="C1", severity="invalid")]))
        self.assertEqual(report(self.key, 30)["reviews"]["coverage"]["rounds"], 3)

    def test_window_preserves_earlier_knowledge_and_later_revision(self):
        hit = dict(kind="cr_finding", finding="C1", severity="P1", outcome="confirmed",
                   slot="reviewer", evidence="location")
        end = dict(kind="cr_end", status="completed", findings=1)
        with patch("time.time_ns", return_value=time.time_ns() - 10 * DAY * 1_000_000):
            self.capture(START, SLOT, hit, dict(end, closed_ms=time.time_ns() // 1_000_000))
        end["closed_ms"] = time.time_ns() // 1_000_000
        revise = dict(kind="cr_revision", finding="C1", severity="P2", revision=1,
                      outcome="confirmed", basis="lower")
        self.capture(*(dict(e, round="2") for e in (START, SLOT, hit, end, revise)))
        recent = report(self.key, 7)["reviews"]["team"]
        self.assertEqual((recent["completed"], recent["rechecks"], recent["p1"]), (1, 1, 0))
        mature = report(self.key, 30, min_followup_days=7)["reviews"]["team"]
        self.assertEqual((mature["p1"], mature["p2"], mature["completed"]), (0, 1, 1))

    def test_delayed_end_uses_native_close_and_legacy_age_is_unknown(self):
        old = time.time_ns() // 1_000_000 - 8 * DAY
        with patch("time.time_ns", return_value=old * 1_000_000):
            self.capture(START, SLOT)
        end = dict(kind="cr_end", status="completed", findings=0)
        self.capture(dict(end, closed_ms=old + 123))
        mature = report(self.key, 30, min_followup_days=7)
        self.assertEqual(mature["reviews"]["team"]["round_wall_ms"], 123)
        self.assertEqual(mature["reviews"]["coverage"]["complete_rounds"], 1)
        self.capture(*(dict(e, round="legacy") for e in (START, SLOT, end)))
        self.assertIsNone(report(self.key, 30)["reviews"]["team"]["round_wall_ms"])
        mature = report(self.key, 30, min_followup_days=7)
        self.assertEqual(mature["scan"]["unknown_followup"], 1)
        self.assertEqual(mature["reviews"]["coverage"]["rounds"], 1)

    def test_ambiguous_slot_blocks_both_report_and_miss_annotation(self):
        self.capture(START, SLOT, dict(SLOT, status="failed"),
                     dict(kind="cr_end", status="completed", findings=0))
        self.assertEqual(report(self.key, 30)["reviews"]["coverage"]["unknown_results"], 1)
        with self.assertRaisesRegex(ValueError, "incomplete findings"):
            self.feedback(kind="cr_miss", finding="late", status="confirmed", severity="P1", revision=1,
                          source="feedback", existed=True, in_scope=True, unreported=True, **BASE)

    def test_conflicting_completion_cannot_credit_another_attempt(self):
        hit = dict(kind="cr_finding", finding="C1", severity="P1", outcome="confirmed",
                   slot="reviewer", evidence="static")
        self.capture(START, SLOT, dict(SLOT, attempt=2), dict(SLOT, attempt=2, status="failed"),
                     hit, dict(kind="cr_end", status="completed", findings=1,
                               closed_ms=time.time_ns() // 1_000_000))
        result = report(self.key, 30)["reviews"]
        self.assertEqual(result["coverage"]["ambiguous_slots"], 1)
        self.assertEqual(result["coverage"]["unknown_results"], 1)
        self.assertEqual(result["team"]["confirmed"], 0)
        self.assertIsNone(result["team"]["round_wall_ms"])
        for annotation in (dict(kind="cr_check", slot="reviewer", result="verified"),
                           dict(kind="cr_impact", action="fix")):
            with self.assertRaisesRegex(ValueError, "incomplete findings"):
                self.feedback(**annotation, finding="C1", evidence="test", **BASE)

    def test_followup_distinguishes_old_unclosed_and_older_orphan(self):
        with patch("time.time_ns", return_value=time.time_ns() - 10 * DAY * 1_000_000):
            self.capture(START, dict(SLOT, status="dispatched"))
        report_old = report(self.key, 30, min_followup_days=7)
        stats = report_old["reviews"]["coverage"]
        self.assertEqual((stats["partial_rounds"], stats["unknown_results"], stats["not_returned"]), (1, 1, 1))
        self.assertNotIn("insufficient_followup", report_old["scan"])

    def test_outside_window_orphan_supplies_history_without_affecting_cost(self):
        hit = dict(kind="cr_finding", finding="C1", severity="P1", outcome="confirmed",
                   slot="reviewer", evidence="location")
        with patch("time.time_ns", return_value=time.time_ns() - 10 * DAY * 1_000_000):
            self.capture(dict(hit, round="old"))
        self.capture(START, SLOT, hit, dict(kind="cr_end", status="completed", findings=1))
        self.feedback(kind="cr_usage", slot="reviewer", attempt=1, tokens=100, **ROUTE, **BASE)
        self.feedback(kind="cr_rework", tokens=50, **BASE)
        data = report(self.key, 7)["reviews"]
        self.assertEqual(data["team"]["rechecks"], 1)
        self.assertNotIn("unmatched_rounds", data["coverage"])
        self.assertEqual(data["including_rework"]["tokens"], 150)

    def test_conflict_excluded_and_closed_schema(self):
        self.cli("capture", rows=[dict(START, prompt="private-data"), dict(START, head="short")], ok=False)
        self.cli("capture", rows=[START, START, dict(START, head="c" * 40)], ok=False)
        data = report(self.key, 30)
        self.assertEqual(data["scan"]["excluded_cases"], 1)
        self.assertEqual(data["scan"]["excluded_case_refs"], [digest(IDS["case"])[:16]])
        self.assertEqual(data["reviews"]["coverage"]["rounds"], 0)
