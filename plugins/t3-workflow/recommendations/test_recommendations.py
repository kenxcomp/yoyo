"""Run with python3 -B -m unittest discover -s recommendations."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "tests"))
from home_isolation import isolate_home
from recommendations import cache, evidence
from recommendations.panel import preview, report

EXAMPLE = ROOT / "references/recommend-example.json"
SCRIPT = ROOT / "scripts/t3-recommend.py"


class Recommendations(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        env = patch.dict(os.environ, {"HOME": home.name, "T3_TRI_PLAN_CONFIG": "", "T3_CR_LOOP_CONFIG": ""})
        env.start()
        self.addCleanup(env.stop)
        self.payload = json.loads(EXAMPLE.read_text().replace(".invalid/", ".example/"))
        self.payload["asOf"] = evidence.today().isoformat()
        self.case = self.payload["cases"][0]
        self.a, self.b = self.case["candidates"]
        self.models = {}
        self.add(self.a)
        self.add(self.b)

    def add(self, item, access="subscribed"):
        spec = {key: item[key] for key in ("provider", "model", "effortKey", "version")}
        spec.update(access=access, efforts=[t["effort"] for t in item["trials"] if t["effort"]])
        self.models[spec["provider"], spec["model"]] = spec
        return spec

    def activate(self, expected="none"):
        return cache.activate(self.payload, self.models, expected)

    def test_two_rankings_effort_includes_retries_and_problem_matters(self):
        debug = dict(deepcopy(self.case), problem="debugging", minAccepted=10)
        self.payload["cases"].append(debug)
        self.activate()
        result = preview(self.models)
        self.assertEqual(set(result["roles"]), evidence.ROLES)
        blue = result["roles"]["BLUE"]
        self.assertEqual(blue["best"]["selection"]["effort"], "medium")
        self.assertEqual(blue["best"]["ranking"][0]["quality"], 100)
        self.assertEqual(blue["best"]["ranking"][0]["cost"], 0.055)
        self.assertEqual(blue["value"]["selection"]["model"], "fake-b-2")
        self.assertEqual(blue["value"]["ranking"][1]["effort"], "medium")
        role = preview(self.models, problem="debugging")["roles"]["BLUE"]
        self.assertEqual(role["value"]["selection"]["effort"], "high")
        self.assertEqual(role["value"]["ranking"][1]["reason"], "insufficient")
        self.assertFalse(preview(self.models, problem="review")["roles"]["BLUE"]["best"]["ranking"])

    def test_true_rank_subscription_and_authorization(self):
        self.add(self.a, access="unknown")
        extra = dict(self.b, model="fake-c", version="fake-c")
        self.case["candidates"].append(extra)
        spec = self.add(extra)
        denied = self.add(self.b, access="unsubscribed")
        self.activate()

        def best():
            return preview(self.models)["roles"]["BLUE"]["best"]

        self.assertEqual([(r["rank"], r["reason"]) for r in best()["ranking"]],
                         [(1, "unknown"), (2, "unsubscribed"), (3, "")])
        self.assertEqual(best()["selection"]["model"], "fake-c")
        for reason in ("temporary", "unauthorized", "unknown", "unsubscribed", "paid"):
            spec["access"] = reason
            self.assertIsNone(best()["selection"])
        denied.update(access="subscribed", unauthorizedRoles=["BLUE"])
        self.assertIsNone(best()["selection"])
        denied["unauthorizedRoles"] = []
        self.assertEqual(best()["selection"]["model"], self.b["model"])

    def test_live_role_version_and_effort_support(self):
        first = self.add(self.a)
        first["efforts"] = ["high"]
        self.add(self.b)["roles"] = ["RED"]
        version = self.activate()
        entry = preview(self.models)["roles"]["BLUE"]["best"]
        self.assertEqual(entry["selection"]["effort"], "high")
        self.assertEqual(entry["ranking"][1]["reason"], "unsupported")
        first["version"] = "changed"
        self.activate(version)
        self.assertIsNone(preview(self.models)["roles"]["BLUE"]["best"]["selection"])

    def test_supported_cost_and_quality_reorder_the_available_ranking(self):
        self.add(self.a)["efforts"] = ["low"]
        self.b["trials"][0].update(firstPass=9, accepted=9, workMicros=600000)
        self.activate()
        role = preview(self.models)["roles"]["BLUE"]
        for mode in ("best", "value"):
            leader = role[mode]["ranking"][0]
            self.assertEqual(leader["rank"], 1)
            self.assertEqual(leader["localRank"], 2)
            self.assertEqual(leader["quality"], 80)
            self.assertEqual(leader["globalQuality"], 100)
            self.assertEqual(role[mode]["selection"]["model"], self.b["model"])

    def test_value_uses_exact_ratio_and_quality_at_the_purchased_effort(self):
        self.a["trials"][0].update(workMicros=150000, retryMicros=90000)
        self.b["trials"][0].update(firstPass=9, accepted=9, workMicros=270000)
        version = self.activate()
        self.assertEqual(preview(self.models)["roles"]["BLUE"]["value"]["selection"]["model"],
                         self.b["model"])
        # Distinct cost ratios that round to the same IEEE double.
        self.case["minAccepted"] = 9
        self.a["trials"][1].update(accepted=8, firstPass=8)
        self.a["trials"][2].update(workMicros=999999999999999)
        self.b["trials"][0].update(workMicros=899999999999999)
        self.activate(version)
        self.assertEqual(preview(self.models)["roles"]["BLUE"]["value"]["selection"]["model"],
                         self.b["model"])

    def test_sparse_evidence_requires_qualifying_verified_default(self):
        self.case["candidates"] = [self.a]
        self.a["trials"] = self.a["trials"][:1]
        spec = self.add(self.a)
        version = self.activate()
        role = preview(self.models)["roles"]["BLUE"]["best"]
        self.assertTrue(role["ranking"][0]["provisional"])
        self.assertIsNone(role["selection"])
        spec["verifiedDefault"] = "low"
        self.activate(version)
        role = preview(self.models)["roles"]["BLUE"]["best"]
        self.assertEqual(role["selection"]["effort"], "low")

    def test_group_distinct_families_and_three_designers(self):
        self.case["role"] = "DESIGNERS"
        alias = dict(self.b, model="fake-c", version="fake-c")
        third = dict(alias, model="fake-d", version="fake-d", family="third")
        for item in (alias, third):
            self.case["candidates"].append(item)
            self.add(item)
        self.payload["cases"].append(dict(self.case, role="PLAN_COUNCIL"))
        self.activate()
        result = preview(self.models)["roles"]
        self.assertEqual([m["model"] for m in result["DESIGNERS"]["best"]["selection"]],
                         ["fake-a-1", "fake-b-2", "fake-d"])
        self.add(third, "temporary")
        result = preview(self.models)["roles"]
        self.assertIsNone(result["DESIGNERS"]["value"]["selection"])
        self.assertEqual(len(result["PLAN_COUNCIL"]["value"]["selection"]), 2)

    def test_avoid_greedy_dead_end_when_selecting_three_designers(self):
        self.case["role"] = "DESIGNERS"
        self.case["candidates"] = []
        for model, family, version in (("a", "a", "v1"), ("b", "a", "v2"),
                                       ("c", "b", "v1"), ("d", "c", "v3")):
            candidate = dict(self.b, model=model, family=family, version=version)
            self.case["candidates"].append(candidate)
            self.add(candidate)
        self.activate()
        selected = preview(self.models)["roles"]["DESIGNERS"]["best"]["selection"]
        self.assertEqual([m["model"] for m in selected], ["b", "c", "d"])

    def test_reject_invalid_input_without_cache_mutation(self):
        version = self.activate()
        trial = self.a["trials"][0]
        source = self.a["sources"][0]
        for obj, key, invalid in (
            (self.payload, "asOf", "9999-01-01"), (source, "date", "9999-01-01"),
            (source, "url", "https://vendor.invalid#heading"),
            (source, "url", "https://vendor.example#access_token=fragment"),
            (source, "url", "https://-bad.example/"), (self.a, "sources", self.a["sources"] + [source]),
            (source, "url", "file:///private"), (source, "url", "https://a:b@host.example"),
            (source, "url", "https://foo.example/x?key=some"), (source, "kind", "community"),
            (self.case, "role", "UNKNOWN"), (self.case, "problem", "misc"),
            (self.a, "effortKey", "mistake"), (self.a, "version", "model-latest"),
            (self.a, "sources", []), (self.a, "trials", [trial, trial]),
            (self.a, "access", "subscribed"), (trial, "accepted", 11),
            (trial, "firstPass", True), (trial, "retries", 0), (trial, "quality", 120),
            (trial, "workMicros", float("nan")), (trial, "retryMicros", -1),
        ):
            with self.subTest(field=key), patch.dict(obj, {key: invalid}), self.assertRaises(ValueError):
                self.activate(version)
        with self.assertRaises(ValueError):
            evidence.decode(io.BytesIO(b'{"schema":1,"schema":1}'))
        with self.assertRaises(ValueError):
            cache.activate(dict(json.loads(EXAMPLE.read_text()), asOf=self.payload["asOf"]),
                           self.models, version)
        self.assertEqual(cache.versions(), [version])
        self.assertEqual(cache.active(), version)

    def test_expiry_drift_tamper_and_rollback(self):
        self.assertEqual(preview(self.models)["status"], "missing")
        old = self.activate()
        self.case["minAccepted"] = 9
        new = self.activate(old)
        self.assertEqual(preview(self.models, old)["roles"]["BLUE"]["minAccepted"], 8)
        with self.assertRaises(ValueError):
            cache.rollback(old, old)
        self.assertEqual(cache.active(), new)
        self.assertEqual(cache.rollback(old, new), old)
        with patch.object(cache, "today", return_value=evidence.today() + timedelta(days=7)):
            stale = preview(self.models)
            self.assertEqual(stale["status"], "expired")
            self.assertIsNone(stale["roles"]["BLUE"]["best"]["selection"])
            self.assertTrue(stale["roles"]["BLUE"]["best"]["ranking"])
        self.add(self.a)["efforts"].append("ultra")
        changed = preview(self.models)
        self.assertEqual(changed["status"], "drift")
        self.assertIsNone(changed["roles"]["BLUE"]["best"]["selection"])
        (cache.directory() / old).write_text("{}")
        self.assertEqual(preview(self.models)["status"], "invalid")
        self.assertEqual(preview(self.models, "../../outside")["status"], "invalid")
        self.assertEqual(cache.rollback(new, old), new)

    def test_concurrent_refresh_and_failed_activation(self):
        def attempt(count):
            data = dict(self.payload, cases=[dict(self.case, minAccepted=count)])
            try:
                return cache.activate(data, self.models, "none")
            except (ValueError, BlockingIOError):
                return None

        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(attempt, range(1, 6)))
        self.assertEqual([result for result in results if result], [cache.active()])
        original = cache.active()
        with patch.object(os, "replace", side_effect=OSError), self.assertRaises(OSError):
            self.activate(original)
        self.assertEqual(cache.active(), original)
        self.assertEqual(cache.versions(), [original])
        failed = cache.digest(dict(catalog=cache.fingerprint(self.models), evidence=self.payload))
        self.assertEqual(preview(self.models, failed)["status"], "invalid")
        with self.assertRaises(ValueError):
            cache.rollback(failed, original)
        self.assertEqual(preview(self.models)["status"], "ok")
        self.assertEqual(self.activate(original), failed)

    def test_cli_dry_run_and_persistence(self):
        caps = self.home / "caps.json"
        caps.write_text(json.dumps({"providers": [
            dict(providerInstanceId="demo", canRunChildTask=True, models=[dict(id="fake-b-2")])
        ]}))
        source = self.home / "evidence.json"
        source.write_text(json.dumps(self.payload))

        def cli(*args):
            proc = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)

        self.assertTrue(cli("validate", EXAMPLE)["valid"])
        output = cli("preview", "--capabilities", caps, "--evidence", source)
        # Enabled T3 provider without explicit denial auto-detects as available.
        self.assertEqual(output["roles"]["BLUE"]["best"]["selection"],
                         dict(provider="demo", model="fake-b-2", effortKey="", effort=""))
        self.assertFalse(cache.directory().exists())
        with self.assertRaises(ValueError):
            cache.activate(self.payload, self.models, "none", output["version"])
        current = cli("activate", source, "--capabilities", caps, "--expected", "none",
                      "--reviewed", output["version"])["active"]
        self.assertEqual(output["version"], current)
        self.assertEqual(cli("versions")["versions"], [current])
        self.assertEqual(cli("preview", "--capabilities", caps)["version"], current)
        self.assertEqual(cli("rollback", current, "--expected", current)["active"], current)

    def test_leaderboard_evidence_ranking_and_activation(self):
        day = str(evidence.today())
        lb = {
            "schema": 1,
            "asOf": day,
            "cases": [
                {
                    "kind": "leaderboard",
                    "role": "HOST",
                    "problem": "routine",
                    "criteria": "Head-to-head blind coding battles (Elo)",
                    "harness": "AgentDuel blind repository battles",
                    "unit": "Elo",
                    "minScore": 980,
                    "candidates": [
                        {
                            "provider": "included",
                            "model": "a",
                            "version": "a-2026",
                            "family": "alpha",
                            "effortKey": "effort",
                            "provisional": True,
                            "sources": [
                                {"kind": "official", "url": "https://example.org/a", "date": day},
                                {"kind": "price", "url": "https://example.org/price", "date": day},
                                {"kind": "benchmark", "url": "https://agentduel.com/leaderboard", "date": day},
                            ],
                            "ratings": [
                                {"effort": "medium", "score": 1060, "costMicros": 1440000, "elapsedSeconds": 330},
                                {"effort": "high", "score": 1219, "costMicros": 1970000, "elapsedSeconds": 240},
                            ],
                        },
                        {
                            "provider": "included",
                            "model": "b",
                            "version": "b-2026",
                            "family": "beta",
                            "effortKey": "effort",
                            "sources": [
                                {"kind": "official", "url": "https://example.org/b", "date": day},
                                {"kind": "price", "url": "https://example.org/price", "date": day},
                                {"kind": "benchmark", "url": "https://agentduel.com/leaderboard", "date": day},
                            ],
                            "ratings": [
                                {"effort": "low", "score": 990, "costMicros": 620000, "elapsedSeconds": 168},
                            ],
                        },
                    ],
                }
            ],
        }
        models = {
            ("included", "a"): dict(provider="included", model="a", version="a-2026", access="subscribed",
                                    effortKey="effort", efforts=["medium", "high"], verifiedDefault="medium",
                                    unauthorizedRoles=[]),
            ("included", "b"): dict(provider="included", model="b", version="b-2026", access="subscribed",
                                    effortKey="effort", efforts=["low", "medium"], verifiedDefault="low",
                                    unauthorizedRoles=[]),
        }
        evidence.validate(lb)
        rec = dict(catalog=cache.fingerprint(models), evidence=lb)
        rep = report(rec, models, "routine", cache.digest(rec))
        host = rep["roles"]["HOST"]
        self.assertEqual(host["metricKind"], "leaderboard")
        self.assertEqual(host["unit"], "Elo")
        # Best Performance picks a at high (1219 Elo)
        self.assertEqual(host["best"]["selection"], dict(provider="included", model="a", effortKey="effort", effort="high"))
        self.assertTrue(host["best"]["ranking"][0]["provisional"])
        # Best Value picks b at low ($0.62, >= 980 Elo floor)
        self.assertEqual(host["value"]["selection"], dict(provider="included", model="b", effortKey="effort", effort="low"))
        ver = cache.activate(lb, models, "none", rep["version"])
        self.assertEqual(ver, rep["version"])
        self.assertEqual(preview(models, ver, "routine")["roles"]["HOST"]["best"]["selection"]["model"], "a")
        # Leaderboard snapshots (with case.kind) must not be chosen as legacy 14-role rollback targets.
        self.assertFalse(cache.is_compatible_without(rec, "DISPATCHER"))
        self.assertIsNone(cache.plan_compatible_restore("DISPATCHER", models=models)["targetVersion"])
