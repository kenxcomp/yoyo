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


class Contributions(unittest.TestCase):
    def setUp(self):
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
        data = "".join(json.dumps(dict(IDS, **r)) + "\n" for r in rows)
        process = subprocess.run([sys.executable, "-B", ROOT / "scripts" / script,
                                  action, "--repo", self.repo, *args], input=data,
                                 text=True, capture_output=True, timeout=10)
        self.assertEqual(process.returncode == 0, ok, process.stdout + process.stderr)
        return process.stdout

    def capture(self, *rows):
        for row in rows:
            self.assertTrue(record(self.key, "standalone", dict(IDS, **row)))

    def feedback(self, **row):
        self.assertTrue(annotate(self.key, dict(IDS, **PROOF, **row)))

    def test_reveal_replay_matchups_and_adoption(self):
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
        newer = report(self.key, 30)["plans"]
        self.assertEqual(newer["coverage"]["current"], 0)
        self.assertEqual(sum(g.get("superseded_wins", 0) for g in newer["models"]), 1)
        self.assertEqual(sum(g.get("discarded", 0) for g in newer["models"]), 0)

    def test_failed_round_unmatched_and_duplicate_candidates(self):
        self.capture(dict(kind="plan_start"), dict(kind="plan_void", reason="failed"),
                     dict(kind="plan_start", round="2"), dict(kind="plan_void", reason="unknown", round="3"))
        self.cli("capture", rows=[dict(PLAN, candidates=PLAN["candidates"][:1] * 3)], ok=False)
        coverage = report(self.key, 30)["plans"]["coverage"]
        self.assertEqual((coverage["attempts"], coverage["incomplete"], coverage["unknown_identity"],
                          coverage["failed"], coverage["valid"]), (3, 1, 1, 1, 0))

    def test_miss_requires_original_scope_and_revision(self):
        self.capture(START, SLOT, dict(kind="cr_end", status="completed", findings=0))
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

    def test_window_preserves_earlier_knowledge_and_later_revision(self):
        hit = dict(kind="cr_finding", finding="C1", severity="P1", outcome="confirmed",
                   slot="reviewer", evidence="location")
        end = dict(kind="cr_end", status="completed", findings=1)
        with patch("time.time_ns", return_value=time.time_ns() - 10 * DAY * 1_000_000):
            self.capture(START, SLOT, hit, end)
        revise = dict(kind="cr_revision", finding="C1", severity="P2", revision=1,
                      outcome="confirmed", basis="lower")
        self.capture(*(dict(e, round="2") for e in (START, SLOT, hit, end, revise)))
        recent = report(self.key, 7)["reviews"]["team"]
        self.assertEqual((recent["completed"], recent["rechecks"], recent["p1"]), (1, 1, 0))
        mature = report(self.key, 30, min_followup_days=7)["reviews"]["team"]
        self.assertEqual((mature["p1"], mature["p2"], mature["completed"]), (0, 1, 1))

    def test_conflict_excluded_and_closed_schema(self):
        self.cli("capture", rows=[dict(START, prompt="private-data"), dict(START, head="short")], ok=False)
        self.cli("capture", rows=[START, START, dict(START, head="c" * 40)], ok=False)
        data = report(self.key, 30)
        self.assertEqual(data["scan"]["excluded_cases"], 1)
        self.assertEqual(data["scan"]["excluded_case_refs"], [digest(IDS["case"])[:16]])
        self.assertEqual(data["reviews"]["coverage"]["rounds"], 0)
