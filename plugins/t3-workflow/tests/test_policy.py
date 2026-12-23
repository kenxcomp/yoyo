"""Risk floors, observational routing and opt-in preferences, without real configuration."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from policy import dispatch, preferences, routing, standard

LOW = dict(v=1, complexity="low", impact="low", uncertainty="low",
           exposure="low", recoverability="high", signals=[])
DEFAULT = dict(tier=None, shadow=False)


def launch(route, risk, tier="single-track"):
    return dict(strategy=route, risk=risk, plan=["Verify formatting"],
                meta=dict(workflowTier=tier, implementationAuthorized=True))


class Policy(unittest.TestCase):
    def test_risk_floors_and_reasons(self):
        for level, flags in [
            ("direct", {}), ("standard", dict(exposure="high")), ("standard", dict(signals=["regression"])),
            ("deep", dict(signals=["authorization"])), ("deep", dict(recoverability="low")),
            ("deep", dict(signals=["persistent-state", "cross-device"])),
            ("critical", dict(signals=["data-loss"])), ("critical", dict(impact="critical")),
        ]:
            result = routing.evaluate(dict(LOW, **flags), "deep")
            self.assertEqual(result["recommended"], level)
            self.assertTrue(result["candidate"]["reasons"])
            self.assertEqual(result["candidate"]["arbitration"], "on-demand")
        for flags in (dict(v=True), dict(v=2), dict(extra="anything"),
                      dict(signals=["full-design"] * 2), dict(exposure="tiny")):
            with self.assertRaises(ValueError):
                routing.evaluate(dict(LOW, **flags), "deep")

    def test_legacy_auto_and_retry_keep_original_route(self):
        data = dict(meta=dict(workflowTier="single-track"))
        result, observation = dispatch.configure(data, DEFAULT)
        self.assertIsNone(observation)
        self.assertEqual(result["strategy"], "deep")
        self.assertIsNone(dispatch.configure(data, dict(tier="auto", shadow=True))[1])
        data = launch("auto", dict(LOW, signals=["data-loss"]), "small-direct")
        result, observation = dispatch.configure(data, DEFAULT)
        self.assertEqual(result["strategy"], "direct")
        self.assertEqual(observation["recommended"], "critical")
        self.assertEqual(set(data), {"meta", "plan"})
        original = launch(None, LOW)
        frozen, _ = dispatch.configure(original, dict(tier="standard", shadow=False))
        retried = launch(None, LOW)
        dispatch.configure(retried, None, retry=frozen)
        self.assertEqual(original, retried)
        with self.assertRaisesRegex(ValueError, "changed strategy"):
            dispatch.configure(launch("deep", LOW), None, retry=frozen)

    def test_routine_requires_evidence_separate_from_full_process(self):
        for selected in ("deep", "auto", None):
            data = launch(selected, dict(LOW, signals=["full-design", "full-tdd"]), "tdd")
            route, _ = dispatch.configure(dict(data, routine=True), DEFAULT)
            self.assertTrue(route["routine"])
            self.assertFalse(route.get("highRisk"))
            for risk in (None, dict(LOW, impact="high"), dict(LOW, uncertainty="high"),
                         dict(LOW, signals=["full-design", "user-required-review"]),
                         dict(LOW, signals=["user-required-review"]),
                         dict(LOW, signals=["full-design", "concurrency"]),
                         dict(LOW, signals=["data-loss"]), dict(LOW, recoverability="low"),
                         dict(LOW, signals=["persistent-state", "cross-device"])):
                with self.assertRaises(ValueError):
                    dispatch.configure(dict(data, routine=True, risk=risk), DEFAULT)
        for task in (launch("critical", LOW, "tdd"), launch("standard", LOW),
                     launch("direct", LOW, "small-direct"), launch(None, LOW)):
            with self.assertRaises(ValueError):
                dispatch.configure(dict(task, routine=True), DEFAULT)

    def test_incomplete_shadow_inputs_do_not_block_or_weaken_real_dispatch(self):
        data = launch("auto", dict(LOW, impact="unrecognized"))
        route, comparison = dispatch.configure(data, DEFAULT)
        self.assertIsNone(comparison)
        self.assertEqual(route["assessmentStatus"], "invalid")
        self.assertEqual(route["strategy"], "deep")
        with self.assertRaises(ValueError):
            dispatch.configure(launch("standard", dict(LOW, impact="unrecognized")), DEFAULT)

    def test_replay_validates_evidence_even_without_known_omissions(self):
        for event in ("unexpected", {}, dict(actual="deep", assessment=LOW, risk="high"),
                      dict(actual="deep", assessment=LOW, findings=["untrusted"])):
            with self.assertRaises(ValueError):
                routing.replay([event])
        result = routing.replay([dict(actual="deep", assessment=LOW, reviewers=[])])
        self.assertEqual(result["reviewer_coverage"]["unknown_order"], 1)

    def test_validation_rejects_mixed_tier_controls(self):
        critical = routing.evaluate(dict(LOW, impact="critical"), "deep")["candidate"]
        for override in (dict(review="self"), dict(testing="host"), dict(design="brief")):
            with self.assertRaises(ValueError):
                routing.validate_strategy(dict(critical, **override))

    def test_explicit_tiers_are_checked(self):
        for data in (launch("standard", dict(LOW, impact="high")),
                     launch("deep", LOW), launch("critical", LOW),
                     launch("direct", dict(LOW, signals=["core-path"]), "small-direct"),
                     launch("deep", dict(LOW, impact="critical"), "tdd"),
                     launch("standard", None), dict(launch("standard", LOW), plan=[])):
            with self.assertRaises(ValueError):
                dispatch.configure(data, DEFAULT)
        deep, _ = dispatch.configure(launch("deep", dict(LOW, recoverability="low"), "tdd"), DEFAULT)
        self.assertTrue(deep["recoveryTest"])
        route, event = dispatch.configure(launch("standard", LOW), DEFAULT)
        self.assertFalse(route["standard"]["independentTest"])
        self.assertEqual(event["omitted_reviewers"], ["slot1"])
        route, _ = dispatch.configure(launch("standard", dict(LOW, signals=["regression"])), DEFAULT)
        self.assertTrue(route["standard"]["independentTest"])

    def test_omissions_and_replay(self):
        missing = routing.quality_event(routing.evaluate(LOW, "deep"), "initial")
        self.assertNotIn("omitted_reviewers", missing)
        assessment = dict(LOW, complexity="medium")
        current = routing.evaluate(assessment, "deep", ["B", "A", "C"])
        self.assertEqual(current["omitted_reviewers"], ["A", "C"])
        with self.assertRaises(ValueError):
            routing.evaluate(assessment, "deep", ["A", "A"])
        stats = routing.replay([dict(current, recommended="deep"), missing, dict(actual="direct")])
        self.assertEqual(stats["missing_assessments"], 1)
        self.assertEqual(stats["actual_to_candidate"], {"deep->direct": 1, "deep->standard": 1})
        self.assertEqual(stats["previous_to_candidate"]["deep->standard"], 1)
        self.assertEqual(stats["reviewer_coverage"]["unknown_order"], 1)
        finding = dict(v=1, kind="finding", event_id="first", reviewer="A", finding="C1",
                       severity="P0", outcome="confirmed")
        # A changed recommendation recomputes the omitted set from the original order.
        history = dict(current, recommended="deep", omitted_reviewers=[], findings=[finding])
        key = "observed_discoveries_by_omitted_reviewers"
        self.assertEqual(routing.replay([history])[key]["omitted_unique_p0_p1"], 1)
        history["reviewers"] = ["A", "B", "C"]
        self.assertIsNone(routing.replay([history])[key])
        history["findings"].append(dict(finding, event_id="other", reviewer="B", outcome="duplicate"))
        self.assertEqual(routing.replay([history])[key]["omitted_unique_p0_p1"], 0)

    def test_duplicate_must_reference_a_material_finding(self):
        head = "1"*40
        issue = dict(finding="C1", severity="P1")
        duplicate = dict(finding="C2", severity="P1")
        proof = dict(v=1, disposition="dismiss", resolution="duplicate", duplicateOf="C1",
                     head=head, reason="same cause", evidence=["line-2"], **duplicate)
        with self.assertRaisesRegex(ValueError, "duplicate source"):
            standard.findings([duplicate], [proof], head)
        root = dict(v=1, disposition="blocking", resolution="open", head=head,
                    reason="incorrect", evidence=["line-1"], **issue)
        self.assertEqual(standard.findings([issue, duplicate], [proof, root], head), ["C1"])
        issue["severity"] = root["severity"] = "P2"
        with self.assertRaisesRegex(ValueError, "downgraded"):
            standard.findings([issue, duplicate], [proof, root], head)

    def test_preferences_isolation_conflicts_and_opt_in(self):
        keys = dict(project="e"*64, thread="a"*64, task="f"*64)
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"HOME": home}, clear=True):
            read = preferences.read_preferences
            original = read(keys)
            self.assertFalse(preferences.metrics_enabled())
            for scope, tier in zip(preferences.SCOPES, ["deep", "critical", "standard", "auto"]):
                snapshot = preferences.save_preferences(keys, revision=read(keys)["revision"], scope=scope,
                                                        tier=tier, shadow=None, metrics=True if scope=="global" else None)
                self.assertEqual(snapshot["effective"]["tier"], tier)
            self.assertTrue(snapshot["effective"]["shadow"])
            self.assertTrue(preferences.metrics_enabled())
            self.assertEqual(read(dict(keys, task="0"*64))["effective"]["tier"], "standard")
            self.assertEqual(read(dict(project=keys["project"]))["effective"]["tier"], "critical")
            self.assertEqual(read({})["effective"]["tier"], "deep")
            with self.assertRaisesRegex(ValueError, "changed"):
                preferences.save_preferences(keys, revision=original["revision"], scope="task", tier="direct",
                                             shadow=True, metrics=False)
            with patch.dict(os.environ, T3_WORKFLOW_METRICS="0"):
                self.assertFalse(preferences.metrics_enabled())
            preferences._path().write_text('{"v":2}')
            self.assertFalse(preferences.metrics_enabled())
            with self.assertRaises(ValueError):
                read(keys)

    def test_preferences_tolerate_and_preserve_unknown_keys(self):
        import json
        keys = dict(project="e"*64, thread="a"*64, task="f"*64)
        other_project = "b"*64
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"HOME": home}, clear=True):
            path = preferences._path()
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            initial = {
                "v": 1,
                "metrics": True,
                "futureTop": {"note": "keep"},
                "global_layer": {"tier": "auto", "shadow": True, "uiDesign": "dual-model"},
                "project": {
                    keys["project"]: {"uiDesign": "external-handoff", "uiDesignPrompt": "custom prompt"},
                    other_project: {"uiDesign": "external-handoff"},
                },
                "thread": {},
                "task": {},
            }
            path.write_text(json.dumps(initial))

            # Read ignores unknown keys without failing and keeps effective/layers clean.
            view = preferences.read_preferences(keys)
            self.assertEqual(view["effective"], {"tier": "auto", "shadow": True})
            self.assertEqual(view["layers"]["global"], {"tier": "auto", "shadow": True})
            self.assertEqual(view["layers"]["project"], {})
            self.assertTrue(preferences.metrics_enabled())

            # Saving known fields preserves unknown keys in the same layer, other scopes, and top level.
            updated = preferences.save_preferences(
                keys, revision=view["revision"], scope="project", tier="deep", shadow=None, metrics=None
            )
            self.assertEqual(updated["effective"], {"tier": "deep", "shadow": True})
            self.assertEqual(updated["layers"]["project"], {"tier": "deep"})
            on_disk = json.loads(path.read_text())
            self.assertEqual(on_disk["futureTop"], {"note": "keep"})
            self.assertEqual(on_disk["global_layer"]["uiDesign"], "dual-model")
            self.assertEqual(on_disk["project"][keys["project"]], {
                "uiDesign": "external-handoff",
                "uiDesignPrompt": "custom prompt",
                "tier": "deep",
            })
            self.assertEqual(on_disk["project"][other_project], {"uiDesign": "external-handoff"})

            # Clearing known fields on a scoped layer keeps the entry when unknown keys remain.
            cleared = preferences.save_preferences(
                keys, revision=updated["revision"], scope="project", tier=None, shadow=None, metrics=None
            )
            self.assertEqual(cleared["layers"]["project"], {})
            on_disk = json.loads(path.read_text())
            self.assertEqual(on_disk["project"][keys["project"]], {
                "uiDesign": "external-handoff",
                "uiDesignPrompt": "custom prompt",
            })

            # Saving global_layer preserves its unknown keys too.
            g_saved = preferences.save_preferences(
                keys, revision=cleared["revision"], scope="global", tier="standard", shadow=False, metrics=False
            )
            self.assertEqual(g_saved["effective"], {"tier": "standard", "shadow": False})
            on_disk = json.loads(path.read_text())
            self.assertEqual(on_disk["global_layer"], {
                "uiDesign": "dual-model",
                "tier": "standard",
                "shadow": False,
            })

            # Clearing a layer with NO unknown keys still removes the empty scope entry.
            t_saved = preferences.save_preferences(
                keys, revision=g_saved["revision"], scope="task", tier="deep", shadow=None, metrics=None
            )
            t_cleared = preferences.save_preferences(
                keys, revision=t_saved["revision"], scope="task", tier=None, shadow=None, metrics=None
            )
            self.assertNotIn(keys["task"], json.loads(path.read_text())["task"])

            # Concurrent external change to an unknown key still invalidates revision.
            mutated = json.loads(path.read_text())
            mutated["project"][keys["project"]]["uiDesignPrompt"] = "edited elsewhere"
            path.write_text(json.dumps(mutated))
            with self.assertRaisesRegex(ValueError, "changed"):
                preferences.save_preferences(
                    keys, revision=t_cleared["revision"], scope="project", tier="deep", shadow=None, metrics=None
                )

            # Known keys remain strictly validated even when unknown keys are present.
            bad_tier = json.loads(path.read_text())
            bad_tier["project"][keys["project"]]["tier"] = "bogus"
            path.write_text(json.dumps(bad_tier))
            with self.assertRaisesRegex(ValueError, "invalid workflow strategy"):
                preferences.read_preferences(keys)

            bad_shadow = json.loads(path.read_text())
            bad_shadow["project"][keys["project"]]["tier"] = "deep"
            bad_shadow["project"][keys["project"]]["shadow"] = "yes"
            path.write_text(json.dumps(bad_shadow))
            with self.assertRaisesRegex(ValueError, "invalid shadow toggle"):
                preferences.read_preferences(keys)
