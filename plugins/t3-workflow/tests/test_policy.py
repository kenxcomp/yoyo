"""Risk floors, observational routing and opt-in preferences, without real configuration."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from home_isolation import isolate_home
from observability.quality import normalize, record_quality
from observability.store import digest
from policy import dispatch, preferences, routing, shadow, standard

LOW = dict(v=1, complexity="low", impact="low", uncertainty="low",
           exposure="low", recoverability="high", signals=[])
DEFAULT = dict(tier=None, shadow=False)


def launch(route, risk, tier="single-track"):
    return dict(strategy=route, risk=risk, plan=["Verify formatting"],
                meta=dict(workflowTier=tier, implementationAuthorized=True))


class Policy(unittest.TestCase):
    def setUp(self):
        isolate_home(self)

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
        brief = dict(data)
        result, observation = dispatch.configure(data, DEFAULT)
        self.assertIsNone(observation)
        self.assertEqual(result["strategy"], "direct")
        self.assertEqual(shadow.policy_event(brief, None, result["strategy"])["recommended"], "critical")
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

    def test_optional_path_checks_evidence_without_a_recommendation(self):
        with patch.object(routing, "evaluate", side_effect=AssertionError("evaluated before the commit")):
            for risk, slots, status in ((LOW, [], None), (LOW, ["A", "B"], None), (LOW, ["A", "A"], "invalid"),
                                        (dict(LOW, v=2), [], "invalid"), ("text", [], "invalid"), (None, [], "missing")):
                route, comparison = dispatch.configure(dict(launch("auto", risk), reviewers=slots), DEFAULT)
                self.assertIsNone(comparison)
                self.assertEqual(route.get("assessmentStatus"), status)
                route, _ = dispatch.configure(dict(launch(None, risk), reviewers=slots), DEFAULT)
                self.assertNotIn("assessmentStatus", route)
        with patch.object(routing, "check_evidence", side_effect=RuntimeError("unexpected")):
            route, _ = dispatch.configure(launch("auto", LOW), DEFAULT)
            self.assertEqual(route["assessmentStatus"], "invalid")
            with self.assertRaises(RuntimeError):
                dispatch.configure(launch("standard", LOW), DEFAULT)

    def test_shadow_floor_and_order_tables(self):
        council = ["slot1", "slot2", "slot3"]
        for workflow, trellis, tier, actual, recommended, risk in (
                ("small-direct", False, None, "direct", "standard", "medium"),
                ("small-direct", True, None, "direct", "deep", "high"),
                ("small-direct", False, "high-risk", "direct", "deep", "high"),
                ("single-track", False, "standard", "standard", "standard", "medium"),
                ("single-track", False, "standard", "deep", "deep", "high"),
                ("tdd", False, "ui-light", "deep", "deep", "high"),
                ("tdd", True, "high-risk", "critical", "critical", "critical")):
            brief = dict(meta=dict(workflowTier=workflow, hasTrellis=trellis), routine=True)
            # Missing and invalid evidence give the same conservative floor.
            for evidence in ({}, dict(risk=None), dict(risk=dict(LOW, impact="unknown"))):
                event = shadow.policy_event(dict(brief, **evidence), tier, actual)
                self.assertEqual((event["recommended"], event["risk"], event["omitted_reviewers"]), (recommended, risk, []))
                self.assertEqual(event["assessment_source"], "derived")
                self.assertNotIn("assessment", event)
                normalize(event)
        for actual, slots, expected in (
                ("direct", None, ("default", [])), ("direct", [], ("declared", [])),
                ("direct", ["B"], ("declared", ["B"])), ("standard", None, ("default", ["slot1"])),
                ("standard", [], ("default", ["slot1"])), ("standard", ["slot1"], ("declared", ["slot1"])),
                ("deep", [], ("default", council)), ("critical", None, ("default", council)),
                ("deep", ["B", "A"], ("declared", ["B", "A"])), ("deep", ["B", "B"], ("default", council)),
                ("deep", "slot1", ("default", council)), ("deep", ["bad slot"], ("default", council))):
            self.assertEqual(shadow.frozen_order(actual, slots), expected)

    def test_shadow_projection_keeps_the_coordinator_assessment(self):
        moderate = dict(LOW, complexity="medium")
        for slots, source, omitted in ((["B", "A", "C"], "declared", ["A", "C"]), ("bad", "default", ["slot2", "slot3"])):
            event = shadow.policy_event(dict(launch("auto", moderate), reviewers=slots), None, "deep")
            self.assertEqual((event["assessment_source"], event["reviewer_order_source"]), ("coordinator", source))
            self.assertEqual((event["recommended"], event["risk"], event["omitted_reviewers"]), ("standard", "low", omitted))
            self.assertEqual(event["assessment"], moderate)
            saved = normalize(event)
            self.assertEqual(normalize(saved, stored=True), saved)
        # A failing evaluator leaves the task unknown. It does not turn evidence into a derived floor.
        with patch.object(routing, "evaluate", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            shadow.policy_event(launch("auto", moderate), None, "deep")

    def test_marked_events_pass_one_semantic_validator(self):
        moderate = dict(LOW, complexity="medium")
        coordinator = shadow.policy_event(dict(launch("auto", moderate), reviewers=["B", "A", "C"]), None, "deep")
        default = shadow.policy_event(launch("auto", moderate), None, "deep")
        derived = shadow.policy_event(launch("auto", None), None, "deep")
        direct = shadow.policy_event(dict(launch("auto", LOW, "small-direct"), reviewers=[]), None, "direct")
        for event in (coordinator, default, derived, direct):
            self.assertTrue(routing.replay([event]))
            self.assertTrue(routing.replay([normalize(event)], saved=True))
        self.assertEqual(direct["omitted_reviewers"], [])

        def without(event, *names):
            return {key: value for key, value in event.items() if key not in names}

        invalid = [
            without(coordinator, "assessment_source"), without(coordinator, "reviewer_order_source"),
            without(coordinator, "risk"), without(coordinator, "reviewers", "omitted_reviewers"),
            without(coordinator, "omitted_reviewers"), without(coordinator, "assessment"),
            dict(coordinator, policy_version=2), dict(coordinator, omitted_reviewers=["B", "C"]),
            dict(coordinator, omitted_reviewers=["A"]), dict(coordinator, recommended="deep"),
            dict(default, reviewers=["slot1", "slot2", "other"], omitted_reviewers=["slot2", "other"]),
            dict(default, reviewers=["slot2", "slot1", "slot3"], omitted_reviewers=["slot1", "slot3"]),
            dict(derived, omitted_reviewers=["slot3"]), dict(derived, assessment=moderate),
            dict(derived, risk="medium"), dict(derived, recommended="standard", risk="medium"),
            dict(derived, actual="critical"), dict(derived, recommended="direct", risk="low"),
            dict(coordinator, reviewers=["B", "bad slot", "C"], omitted_reviewers=["C"]),
        ]
        for actual, order in (("standard", ["slot1"]), ("deep", list(shadow.COUNCIL)), ("critical", list(shadow.COUNCIL))):
            for base in (shadow.policy_event(launch("auto", None), None, actual),
                         shadow.policy_event(launch("auto", moderate), None, actual)):
                self.assertEqual(base["reviewers"], order)
                invalid.append(dict(base, reviewer_order_source="declared", reviewers=[], omitted_reviewers=[]))
        for event in invalid:
            with self.subTest(event=event), self.assertRaises(ValueError):
                normalize(event)
            with self.assertRaises(ValueError):
                routing.replay([event])
        saved = normalize(default)
        with self.assertRaises(ValueError):
            normalize(dict(saved, reviewers=[digest("other"), *saved["reviewers"][1:]]), stored=True)
        with patch.dict(os.environ, T3_WORKFLOW_METRICS="1"):
            scope = dict(project="p", coordinator="c", task="t")
            self.assertFalse(record_quality(**scope, event=invalid[0]))
            self.assertTrue(record_quality(**scope, event=default))

    def test_replay_counts_derived_floors_separately(self):
        derived = shadow.policy_event(launch("auto", None), None, "deep")
        direct = shadow.policy_event(dict(launch("auto", LOW, "small-direct"), reviewers=[]), None, "direct")
        finding = dict(v=1, kind="finding", event_id="first", reviewer="slot3", finding="C1",
                       severity="P0", outcome="confirmed")
        stats = routing.replay([dict(derived, findings=[finding]), direct])
        self.assertEqual((stats["compared"], stats["missing_assessments"], stats["derived_assessments"]), (1, 0, 1))
        self.assertEqual(stats["derived_floors"], {"deep->deep": 1})
        self.assertEqual(stats["actual_to_candidate"], {"direct->direct": 1})
        coverage = stats["reviewer_coverage"]
        self.assertEqual((coverage["with_order"], coverage["unknown_order"], coverage["derived_with_order"]), (1, 0, 1))
        self.assertEqual(coverage["with_reports"] + coverage["unmatched_reports"], 0)
        self.assertIsNone(stats["observed_discoveries_by_omitted_reviewers"])

    def test_launch_preferences_only_tolerate_the_metrics_field(self):
        import json
        path = preferences._path()
        path.parent.mkdir(parents=True)
        valid = dict(v=1, metrics=True, global_layer=dict(tier="standard"), project={}, thread={}, task={})
        for metrics in ("yes", None, 1):
            path.write_text(json.dumps(dict(valid, metrics=metrics)))
            view = preferences.read_launch_preferences({})
            self.assertEqual((view["effective"]["tier"], view["metrics"]), ("standard", False))
            with self.assertRaises(ValueError):
                preferences.read_preferences({})
        for text in (json.dumps({k: v for k, v in valid.items() if k != "metrics"}), json.dumps(valid)):
            path.write_text(text)
            self.assertEqual(preferences.read_launch_preferences({})["effective"]["tier"], "standard")
        for broken in ("{", "[]", json.dumps(dict(valid, metrics="yes", global_layer=dict(tier="bogus"))),
                       json.dumps(dict(valid, metrics="yes", v=2))):
            path.write_text(broken)
            with self.assertRaises(ValueError):
                preferences.read_launch_preferences({})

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
                "global_layer": {"tier": "auto", "shadow": True, "futureFlag": "enabled"},
                "project": {
                    keys["project"]: {"futureFlag": "custom", "futureNote": "keep me"},
                    other_project: {"futureFlag": "other"},
                },
                "thread": {},
                "task": {},
            }
            path.write_text(json.dumps(initial))

            # Read ignores unknown keys without failing and keeps effective/layers clean.
            view = preferences.read_preferences(keys)
            self.assertEqual(view["effective"], {
                "tier": "auto", "shadow": True, "uiDesign": "dual-model", "uiDesignPrompt": ""
            })
            self.assertEqual(view["layers"]["global"], {"tier": "auto", "shadow": True})
            self.assertEqual(view["layers"]["project"], {})
            self.assertTrue(preferences.metrics_enabled())

            # Saving known fields preserves unknown keys in the same layer, other scopes, and top level.
            updated = preferences.save_preferences(
                keys, revision=view["revision"], scope="project", tier="deep", shadow=None, metrics=None,
                ui_design="external-handoff",
            )
            self.assertEqual(updated["effective"], {
                "tier": "deep", "shadow": True, "uiDesign": "external-handoff", "uiDesignPrompt": ""
            })
            self.assertEqual(updated["layers"]["project"], {"tier": "deep", "uiDesign": "external-handoff"})
            on_disk = json.loads(path.read_text())
            self.assertEqual(on_disk["futureTop"], {"note": "keep"})
            self.assertEqual(on_disk["global_layer"]["futureFlag"], "enabled")
            self.assertEqual(on_disk["project"][keys["project"]], {
                "futureFlag": "custom",
                "futureNote": "keep me",
                "tier": "deep",
                "uiDesign": "external-handoff",
            })
            self.assertEqual(on_disk["project"][other_project], {"futureFlag": "other"})

            # Clearing known fields on a scoped layer keeps the entry when unknown keys remain.
            cleared = preferences.save_preferences(
                keys, revision=updated["revision"], scope="project",
                tier=None, shadow=None, metrics=None, ui_design=None, ui_design_prompt=None,
            )
            self.assertEqual(cleared["layers"]["project"], {})
            on_disk = json.loads(path.read_text())
            self.assertEqual(on_disk["project"][keys["project"]], {
                "futureFlag": "custom",
                "futureNote": "keep me",
            })

            # Saving global_layer preserves its unknown keys too.
            g_saved = preferences.save_preferences(
                keys, revision=cleared["revision"], scope="global", tier="standard", shadow=False, metrics=False
            )
            self.assertEqual(g_saved["effective"], {
                "tier": "standard", "shadow": False, "uiDesign": "dual-model", "uiDesignPrompt": ""
            })
            on_disk = json.loads(path.read_text())
            self.assertEqual(on_disk["global_layer"], {
                "futureFlag": "enabled",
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
            mutated["project"][keys["project"]]["futureNote"] = "edited elsewhere"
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

    def test_ui_design_mode_and_prompt_inheritance_and_validation(self):
        import json
        import subprocess
        keys = dict(project="e"*64, thread="a"*64, task="f"*64)
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"HOME": home}, clear=True):
            read = preferences.read_preferences
            save = preferences.save_preferences
            initial = read(keys)
            self.assertEqual(initial["effective"]["uiDesign"], "dual-model")
            self.assertEqual(initial["effective"]["uiDesignPrompt"], "")

            # Save tier first, then update uiDesign independently without clobbering tier/shadow.
            s1 = save(keys, revision=initial["revision"], scope="global", tier="deep", shadow=True, metrics=True)
            s2 = save(keys, revision=s1["revision"], scope="global",
                      ui_design="external-handoff", ui_design_prompt="  Use Claude Desktop\r\nwith HIG  ")
            self.assertEqual(s2["effective"]["tier"], "deep")
            self.assertTrue(s2["effective"]["shadow"])
            self.assertEqual(s2["effective"]["uiDesign"], "external-handoff")
            self.assertEqual(s2["effective"]["uiDesignPrompt"], "Use Claude Desktop\nwith HIG")
            self.assertTrue(s2["metrics"])

            # Updating tier/shadow without passing ui_design preserves saved uiDesign & uiDesignPrompt.
            s3 = save(keys, revision=s2["revision"], scope="global", tier="standard", shadow=False, metrics=None)
            self.assertEqual(s3["effective"]["tier"], "standard")
            self.assertEqual(s3["effective"]["uiDesign"], "external-handoff")
            self.assertEqual(s3["effective"]["uiDesignPrompt"], "Use Claude Desktop\nwith HIG")

            # Child scope overrides mode and can explicitly clear an inherited prompt or reset to inherit.
            s4 = save(keys, revision=s3["revision"], scope="project", ui_design="dual-model", ui_design_prompt="")
            self.assertEqual(s4["effective"]["uiDesign"], "dual-model")
            self.assertEqual(s4["effective"]["uiDesignPrompt"], "")
            self.assertIn("uiDesignPrompt", s4["layers"]["project"])
            s5 = save(keys, revision=s4["revision"], scope="project", ui_design=None, ui_design_prompt=None)
            self.assertEqual(s5["effective"]["uiDesign"], "external-handoff")
            self.assertEqual(s5["effective"]["uiDesignPrompt"], "Use Claude Desktop\nwith HIG")
            self.assertEqual(s5["layers"]["project"], {})

            # Copy unbound thread layer into group thread key when absent.
            s6 = save(keys, revision=s5["revision"], scope="thread",
                      ui_design="dual-model", ui_design_prompt="Thread note")
            new_thread = "b" * 64
            self.assertTrue(preferences.copy_scope_layer_if_absent("thread", keys["thread"], new_thread))
            self.assertFalse(preferences.copy_scope_layer_if_absent("thread", keys["thread"], new_thread))
            copied = read(dict(keys, thread=new_thread, task=""))
            self.assertEqual(copied["effective"]["uiDesign"], "dual-model")
            self.assertEqual(copied["effective"]["uiDesignPrompt"], "Thread note")

            # Validation rejects invalid mode, over-length prompt and control characters.
            cur_rev = read(keys)["revision"]
            with self.assertRaisesRegex(ValueError, "ui design mode"):
                save(keys, revision=cur_rev, scope="project", ui_design="single-model")
            with self.assertRaisesRegex(ValueError, "exceeds"):
                save(keys, revision=cur_rev, scope="project", ui_design_prompt="x" * 1001)
            with self.assertRaisesRegex(ValueError, "control character"):
                save(keys, revision=cur_rev, scope="project", ui_design_prompt="bad\x07bell")

            # CLI `t3-policy.py preferences` exposes uiDesign and uiDesignPrompt.
            repo = Path(home) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
            policy_cli = Path(__file__).resolve().parents[1] / "scripts/t3-policy.py"
            proc = subprocess.run(
                [sys.executable, "-B", str(policy_cli), "preferences",
                 "--repo", str(repo), "--coordinator", "group-g1", "--task", "t1"],
                check=True, capture_output=True, text=True,
                env={**os.environ, "HOME": home},
            )
            eff = json.loads(proc.stdout)
            self.assertEqual(eff["uiDesign"], "external-handoff")
            self.assertEqual(eff["uiDesignPrompt"], "Use Claude Desktop\nwith HIG")

    def _write_strategy(self, keys, **changes):
        data = dict(v=1, metrics=False, global_layer={}, project={}, thread={keys["thread"]: {"tier": "deep"}}, task={})
        path = preferences._path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(data, **changes)))
        return path

    def test_inheritance_skips_invalid_preferences_that_explicit_access_rejects(self):
        keys = dict(project="e"*64, thread="a"*64, task="f"*64)
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"HOME": home}, clear=True):
            path = self._write_strategy(keys)
            revision = preferences.read_preferences(keys)["revision"]
            valid = path.read_bytes()
            payloads = {
                "string metrics": valid.replace(b"false", b'"yes"'),
                "null metrics": valid.replace(b"false", b"null"),
                "integer metrics": valid.replace(b"false", b"1"),
                "missing keys": b'{"v":2}',
                "invalid layer": valid.replace(b"deep", b"unknown"),
                "invalid map": valid.replace(b'"project": {}', b'"project": []'),
                "truncated JSON": valid[:-1],
                "empty file": b"",
                "not UTF-8": b"\xff\xfe\xfa",
                "nested too deeply": b"[" * 200_000,
                "lone surrogate": valid.replace(b'deep"', b'deep", "note": "\\ud800"'),
                "number out of range": valid.replace(b'deep"', b'deep", "note": 1e999'),
            }
            for name, raw in payloads.items():
                with self.subTest(name):
                    self.assertNotEqual(raw, valid)
                    path.write_bytes(raw)
                    self.assertFalse(preferences.copy_scope_layer_if_absent("thread", keys["thread"], "b"*64))
                    with self.assertRaises((ValueError, RecursionError)):
                        preferences.read_preferences(keys)
                    with self.assertRaises((ValueError, RecursionError)):
                        preferences.save_preferences(keys, revision=revision, scope="global", metrics=False)
                    self.assertEqual(path.read_bytes(), raw)
                    self.assertEqual({p.name for p in path.parent.iterdir()}, {"strategy.json", "strategy.lock"})

    def test_inheritance_rejects_unsafe_paths_even_with_invalid_content(self):
        keys = dict(project="e"*64, thread="a"*64, task="f"*64)

        def copy():
            return preferences.copy_scope_layer_if_absent("thread", keys["thread"], "b"*64)

        for metrics in (False, "yes"):
            with self.subTest(metrics=metrics), tempfile.TemporaryDirectory() as home, \
                    patch.dict(os.environ, {"HOME": home}, clear=True):
                path = self._write_strategy(keys, metrics=metrics)
                raw = path.read_bytes()
                target = Path(home) / "elsewhere.json"

                def link(*_):
                    path.rename(target)
                    path.symlink_to(target)

                def unlink():
                    path.unlink()
                    target.rename(path)

                link()
                with self.assertRaisesRegex(ValueError, "unsafe strategy path"):
                    copy()
                unlink()
                # A link that appears after the first check is caught by the check under the lock.
                with patch.object(preferences.fcntl, "flock", side_effect=link), \
                        self.assertRaisesRegex(ValueError, "unsafe strategy path"):
                    copy()
                unlink()
                lock = path.with_suffix(".lock")
                lock.unlink()
                lock.symlink_to(Path(home) / "elsewhere.lock")
                with self.assertRaises(OSError):
                    copy()
                lock.unlink()
                real = path.parent.with_name("real")
                path.parent.rename(real)
                path.parent.symlink_to(real)
                with self.assertRaisesRegex(ValueError, "unsafe strategy path"):
                    copy()
                self.assertEqual((real / "strategy.json").read_bytes(), raw)
