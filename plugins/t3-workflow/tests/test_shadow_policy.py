"""Grouped prepare records immutable policy facts and leaves dispatch in control."""
import json
import re
import sys
import time

from observation_support import LOW, ObservationFixture, ROOT, SCRIPTS, digest, policy_name


DEFAULTS = {"direct": [], "standard": ["slot1"], "deep": ["slot1", "slot2", "slot3"],
            "critical": ["slot1", "slot2", "slot3"]}
# Each tuple gives validity for (empty default, nonempty default,
# empty declared, nonempty declared). The nonempty Direct default uses slot1.
MATRIX = (
    ("direct", "coordinator", (True, False, True, True)),
    ("standard", "coordinator", (False, True, False, True)),
    ("deep", "coordinator", (False, True, False, True)),
    ("critical", "coordinator", (False, True, False, True)),
    ("direct", "derived", (True, False, True, True)),
    ("standard", "derived", (False, True, False, True)),
    ("deep", "derived", (False, True, False, True)),
    ("critical", "derived", (False, True, False, True)),
)
FLOORS = {"direct": ("medium", "standard"), "standard": ("medium", "standard"),
          "deep": ("high", "deep"), "critical": ("critical", "critical")}


def policy(actual="deep", source="coordinator", order="default", slots=None, event_id="initial-strategy"):
    if slots is None:
        slots = DEFAULTS[actual]
    event = dict(v=1, kind="policy", event_id=event_id, policy_version=1, actual=actual,
                 assessment_source=source, reviewer_order_source=order, reviewers=slots)
    if source == "coordinator":
        event.update(risk="low", assessment=LOW, recommended="direct", omitted_reviewers=slots)
    else:
        risk, tier = FLOORS[actual]
        event.update(risk=risk, recommended=tier, omitted_reviewers=[])
    return event


class ShadowPolicy(ObservationFixture):
    def numbered_launch(self, label, **brief):
        self.task = f"task-{label}"
        self.batch_id = f"batch-{label}"
        self.launch_id = f"launch-{label}"
        self.launch(**brief)

    def event(self):
        rows = self.rows(path=self.task_path(), kind="policy")
        self.assertEqual(len(rows), 1, "an accepted initial grouped prepare must store one policy original")
        path = self.task_path() / f"{policy_name()}.json"
        self.assertTrue(path.is_file(), "the event must use the initial-strategy identity")
        event = rows[0]["data"]
        self.assertIn("assessment_source", event, "the grouped policy row must identify assessment provenance")
        self.assertIn("reviewer_order_source", event, "the grouped policy row must identify order provenance")
        return event

    def test_every_brief_shape_stores_one_event(self):
        self.boot()
        cases = (
            ("both", {"risk": LOW, "reviewers": ["alpha", "beta"]}, "coordinator", "declared"),
            ("risk", {"risk": LOW}, "coordinator", "default"),
            ("neither", {}, "derived", "default"),
        )
        for tier in (None, "auto", "direct"):
            for shadow in (False, True):
                for shape, brief, source, order in cases:
                    with self.subTest(tier=tier, shadow=shadow, shape=shape):
                        self.preferences(tier, shadow=shadow)
                        self.numbered_launch(f"{tier}-{int(shadow)}-{shape}", **brief)
                        if tier == "direct" and shape == "neither":
                            result = self.script("t3-flow.py", *self.initial_args)
                            self.assertNotEqual(result.returncode, 0)
                            self.assertIn("requires a risk assessment", result.stderr)
                            self.assertEqual(self.rows(path=self.task_path()), [])
                            continue
                        self.prepare()
                        want = policy("direct", source, order, brief.get("reviewers"))
                        actual = self.event()
                        self.assert_policy(actual, want)
                        self.assertEqual(self.status()["strategy"], "direct")

        for label, tier, brief, expected in (
            ("empty-explicit-direct", "direct", {"risk": LOW, "reviewers": []},
             policy("direct", "coordinator", "declared", [])),
            ("standard-shorthand", "standard", {"workflow": "single-track", "risk": LOW, "plan": ["Verify"]},
             policy("standard")),
            ("invalid-risk", "auto", {"risk": dict(LOW, impact="unsupported")},
             policy("direct", "derived")),
            ("invalid-slots", "auto", {"risk": LOW, "reviewers": ["!invalid"]}, policy("direct")),
        ):
            with self.subTest(label):
                self.preferences(tier)
                self.numbered_launch(label, **brief)
                self.prepare()
                self.assert_policy(self.event(), expected)
                if label.startswith("invalid-"):
                    self.assertEqual(self.status().get("assessmentStatus"), "invalid")

    def assert_policy(self, actual, expected):
        expected = dict(expected, event_id=digest(expected["event_id"]),
                        reviewers=[digest(x) for x in expected["reviewers"]],
                        omitted_reviewers=sorted(digest(x) for x in expected["omitted_reviewers"]))
        self.assertEqual(actual, expected, "saved policy must match the frozen evidence and order")

    def test_new_events_have_known_order(self):
        self.boot()
        self.preferences("auto")
        for index, brief in enumerate(({"risk": LOW}, {"risk": LOW, "workflow": "tdd"}, {})):
            self.numbered_launch(index, **brief)
            self.prepare()
        replay = self.json_ok(self.replay())
        report = self.report()
        self.assertEqual(replay["reviewer_coverage"]["unknown_order"], 0,
                         "new default and empty Direct orders must be known")
        self.assertEqual(replay["reviewer_coverage"]["with_order"], 2)
        self.assertEqual(replay.get("derived_assessments"), 1)
        self.assertEqual(replay["reviewer_coverage"].get("derived_with_order"), 1)
        self.assertEqual(report["shadow"]["unknown_omissions"], 0)
        self.assertEqual(report["coverage"]["with_policy"], 3)
        self.assertEqual(report["shadow"].get("derived_with_order"), 1)
        self.assertRegex(self.report(markdown=True).lower(), r"floor[^\n]*derived|derived[^\n]*floor")

    def representations(self, event, valid):
        self.task = event["event_id"]
        incoming = self.import_quality(event)
        result = self.replay([event])
        self.assertEqual((incoming.returncode, result.returncode), (0, 0) if valid else (1, 1),
                         f"import and JSONL replay must agree on marked event validity: {event}")
        if valid:
            stored = self.rows(path=self.task_path(), kind="policy")
            self.assertEqual(len(stored), 1)
            self.assert_policy(stored[0]["data"], event)
            comparison = self.json_ok(result)
            if event["assessment_source"] == "derived":
                self.assertEqual((comparison["compared"], comparison["derived_assessments"]), (0, 1))
            else:
                self.assertEqual(comparison["reviewer_coverage"]["with_order"], 1)
        else:
            self.assertEqual(self.rows(path=self.task_path()), [])
            self.inject_saved(event)
        report = self.json_ok(self.replay())
        self.assertEqual(report["scan"].get("malformed", 0), 0 if valid else 1,
                         "repository replay must count each invalid saved marked event as malformed")
        self.assertEqual(report["reviewer_coverage"]["with_order"],
                         int(valid and event.get("assessment_source") == "coordinator"))
        for file in self.task_path().glob("*.json"):
            file.unlink()

    def inject_saved(self, event):
        folder = self.task_path()
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        for parent in (self.store, folder.parents[1], folder.parent):
            parent.chmod(0o700)
        data = dict(event, event_id=digest(event["event_id"]))
        if "reviewers" in data:
            data["reviewers"] = [digest(x) for x in data["reviewers"]]
        if "omitted_reviewers" in data:
            data["omitted_reviewers"] = sorted(digest(x) for x in data["omitted_reviewers"])
        row = dict(kind="quality", project=folder.parents[1].name, coordinator=folder.parent.name,
                   task=folder.name, timestamp_ms=time.time_ns() // 1_000_000, event_id=data["event_id"], data=data)
        path = folder / f"{policy_name(event['event_id'])}.json"
        path.write_text(json.dumps(row))
        path.chmod(0o600)

    def test_marked_policy_representations(self):
        # A raw invalid slot has no distinguishable saved form. Its raw inputs must
        # reject it before hashing. Saved validation rejects a non-digest identifier.
        cases = [("ordered-omissions", policy(slots=["slot2", "slot1", "slot3"], order="declared"), True)]
        for actual, source, expected in MATRIX:
            variants = (("default", []), ("default", DEFAULTS[actual] or ["slot1"]),
                        ("declared", []), ("declared", ["alpha", "beta", "gamma"]))
            for (order, slots), valid in zip(variants, expected):
                cases.append((f"{actual}-{source}-{order}-{bool(slots)}",
                              policy(actual, source, order, slots), valid))
        missing_source = policy()
        del missing_source["reviewer_order_source"]
        cases.extend((
            ("missing-provenance", missing_source, False),
            ("wrong-critical-floor", dict(policy("critical", "derived"), risk="high", recommended="deep"), False),
            ("wrong-omitted-slot", dict(policy(), omitted_reviewers=["slot1"]), False),
            ("wrong-default-order", policy(slots=["slot1", "slot2", "slot4"]), False),
            ("unknown-version", dict(policy(), policy_version=2), False),
            ("derived-omits", dict(policy(source="derived"), omitted_reviewers=["slot2"]), False),
            ("derived-assessment", dict(policy(source="derived"), assessment=LOW), False),
        ))
        for label, event, valid in cases:
            with self.subTest(label):
                self.representations(dict(event, event_id=label), valid)
        bad_slot = policy(order="declared", slots=["!invalid"], event_id="invalid-slot")
        with self.subTest("slot syntax"):
            self.task = bad_slot["event_id"]
            self.assertEqual(self.import_quality(bad_slot).returncode, 1)
            self.assertNotEqual(self.replay([bad_slot]).returncode, 0)
            self.inject_saved(bad_slot)
            path = self.task_path() / f"{policy_name(self.task)}.json"
            row = json.loads(path.read_text())
            row["data"].update(reviewers=["!invalid"], omitted_reviewers=["!invalid"])
            path.write_text(json.dumps(row))
            self.assertEqual(self.json_ok(self.replay())["scan"]["malformed"], 1)

    def test_existing_operator_row_is_kept(self):
        self.boot()
        self.preferences(shadow=False)
        legacy = self.script("t3-policy.py", "evaluate", "--record", "--repo", self.repo,
                             "--coordinator", self.scope, "--task", self.task,
                             "--actual", "deep", "--risk", self.file("risk", LOW))
        legacy_data = self.json_ok(legacy)
        self.assertTrue(legacy_data["recorded"])
        original = self.task_path() / f"{policy_name()}.json"
        saved = original.read_bytes()
        self.launch(workflow="tdd", risk=LOW)
        payload = self.prepare()
        self.assertEqual(self.status()["strategy"], "deep")
        self.assertEqual(saved, original.read_bytes())
        self.assertEqual(len(self.rows(path=self.task_path(), kind="policy")), 1)
        self.assertEqual(len(list(self.task_path().glob("*.conflict"))), 1,
                         "the grouped projection must audit the conflict with the operator original")
        self.assertEqual(list(self.task_path().glob("*.replay")), [])
        for result in (self.replay(), self.replay([legacy_data])):
            counts = self.json_ok(result)["reviewer_coverage"]
            self.assertEqual(counts["unknown_order"], 1)
        self.assertEqual(self.report()["shadow"]["unknown_omissions"], 1)
        retry = self.flow(*self.initial_args, "--retry", payload["clientRequestId"])
        self.assertEqual(payload, retry)

    def test_derived_floor_is_never_a_downgrade(self):
        self.boot()
        for label, brief in (("trellis", {"trellis": True}), ("high-risk-cr", {"cr": "high-risk"})):
            with self.subTest(label):
                self.numbered_launch(label, reviewers=["alpha", "beta"], **brief)
                self.prepare()
                want = dict(policy("direct", "derived", "declared", ["alpha", "beta"]),
                            risk="high", recommended="deep")
                self.assert_policy(self.event(), want)
        critical = policy("critical", "derived", event_id="critical-floor")
        # Two policy events in one task are ambiguous and excluded, so this one gets a task of its own.
        self.json_ok(self.import_quality(critical, task="task-critical"), "a derived Critical floor must be accepted")
        for index, replay in enumerate((self.replay([critical]), self.replay())):
            with self.subTest(source=("file", "repo")[index]):
                result = self.json_ok(replay)
                self.assertEqual(result["derived_floors"],
                                 {"critical->critical": 1} if index == 0 else
                                 {"direct->deep": 2, "critical->critical": 1})
                self.assertEqual(result["actual_to_candidate"], {})
                self.assertEqual(result["compared"], 0)
                self.assertEqual(result["missing_assessments"], 0)
                self.assertEqual(result["reviewer_coverage"]["with_order"], 0)
                self.assertEqual(result["reviewer_coverage"]["unknown_order"], 0)
        shadow = self.report()["shadow"]
        self.assertEqual((shadow["derived"], shadow["lower"], shadow["compared"]), (3, 0, 0))

    def normalized_prepare(self, payload):
        status = self.status()
        request = payload["clientRequestId"]
        command = status.pop("command")
        message = payload["message"].replace(request, "<request>").replace(self.task, "<task>")
        message = re.sub(r"(?m)^(\[t3-bind:[^\n]*:)[a-f0-9]{32}\]$", r"\1<binding-signature>]", message)
        return (
            message,
            {k: v for k, v in payload.items() if k not in {"clientRequestId", "message"}},
            {k: v for k, v in status.items() if k != "batch"},
            {k: v for k, v in command.items() if k not in {"request", "task"}},
        )

    def prepare_with_patch(self, target):
        patcher = r"""
import importlib.util, runpy, sys
root, script, target, *args = sys.argv[1:]
sys.path.insert(0, root)
from policy import routing
def unexpected(*args, **kwargs):
    print("observation seam invoked", file=sys.stderr)
    raise RuntimeError("test observation failure")
if target in ("evaluate", "check_evidence"):
    setattr(routing, target, unexpected)
elif importlib.util.find_spec("policy.shadow"):
    from policy import shadow
    shadow.publish = unexpected
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""
        return self.run_command([sys.executable, "-B", "-c", patcher, ROOT, SCRIPTS / "t3-flow.py",
                                 target, *self.initial_args])

    def test_collection_failure_never_changes_prepare(self):
        self.boot()
        self.preferences("auto")
        self.numbered_launch("disabled", risk=LOW)
        self.env["T3_WORKFLOW_METRICS"] = "0"
        baseline = self.normalized_prepare(self.prepare())
        self.assertEqual(self.rows(path=self.task_path()), [])
        self.numbered_launch("disabled-patch", risk=LOW)
        result = self.prepare_with_patch("evaluate")
        payload = self.json_ok(result, "disabled collection must never invoke optional evaluation")
        self.assertNotIn("observation seam invoked", result.stderr)
        self.assertEqual(self.normalized_prepare(payload), baseline)
        self.env["T3_WORKFLOW_METRICS"] = "1"

        self.numbered_launch("store", risk=LOW)
        self.store.mkdir(mode=0o755)
        self.store.chmod(0o755)
        self.assertEqual(self.normalized_prepare(self.prepare()), baseline)
        self.assertEqual(list(self.store.iterdir()), [])
        self.store.rmdir()

        self.numbered_launch("helper", risk=LOW)
        result = self.prepare_with_patch("publish")
        self.assertEqual(self.normalized_prepare(self.json_ok(result)), baseline)
        self.assertIn("observation seam invoked", result.stderr)
        self.assertEqual({row["kind"] for row in self.rows(path=self.task_path())}, {"start", "command"})

        self.numbered_launch("evidence", risk=LOW)
        result = self.prepare_with_patch("check_evidence")
        self.json_ok(result, "an unexpected evidence check exception must allow launch")
        self.assertEqual(self.status().get("assessmentStatus"), "invalid")
        self.assertEqual(self.event()["assessment_source"], "derived")

        self.env.pop("T3_WORKFLOW_METRICS")
        self.preferences("standard", metrics=False)
        brief = {"workflow": "single-track", "risk": LOW, "plan": ["Verify"]}
        self.numbered_launch("standard-control", **brief)
        standard = self.normalized_prepare(self.prepare())
        self.assertEqual(standard[2]["strategy"], "standard")
        for malformed in ("invalid", None):
            with self.subTest(metrics=malformed):
                label = "missing" if malformed is None else "invalid"
                self.preferences("standard", metrics=malformed)
                if malformed is None:
                    props = json.loads(self.prefs.read_text())
                    del props["metrics"]
                    self.prefs.write_text(json.dumps(props))
                self.numbered_launch(f"corrupt-metrics-{label}", **brief)
                self.assertEqual(self.normalized_prepare(self.prepare()), standard)
                self.assertEqual(self.rows(path=self.task_path()), [])
        self.numbered_launch("corrupt-routing", risk=LOW)
        self.preferences("unsupported")
        self.assertNotEqual(self.script("t3-flow.py", *self.initial_args).returncode, 0)
        self.assertEqual(self.rows(path=self.task_path()), [])

    def test_retry_adds_no_policy_event(self):
        self.boot()
        self.preferences("auto")
        for label, metrics in (("new", "1"), ("old", "0")):
            with self.subTest(label):
                self.env["T3_WORKFLOW_METRICS"] = metrics
                self.numbered_launch(label)
                first = self.prepare()
                if metrics == "1":
                    self.assertEqual(self.event()["assessment_source"], "derived",
                                     "the initial prepare without risk must record one marked policy event")
                events = self.rows(path=self.task_path(), kind="policy")
                self.env["T3_WORKFLOW_METRICS"] = "1"
                retry = self.flow(*self.initial_args, "--retry", first["clientRequestId"])
                self.assertEqual(retry, first)
                self.assertEqual(self.rows(path=self.task_path(), kind="policy"), events)
                self.assertEqual(list(self.task_path().glob(f"{policy_name()}.*")),
                                 [self.task_path() / f"{policy_name()}.json"] if events else [])

        with self.subTest("resume"):
            self.numbered_launch("resumable", workflow="single-track")
            self.prepare()
            rows = self.rows(path=self.task_path(), kind="policy")
            self.bind()
            self.assertEqual(self.consume(self.worker_result())["action"], "ready")
            batch = self.batch("second-batch")
            self.flow("prepare", *self.flow_flags(), "--stage", "2", "--batch", "second-batch",
                      "--selection", self.file("resume-selection", batch["modelSelection"]))
            self.assertEqual(self.status()["command"]["op"], "stage.resume")
            self.assertEqual(self.rows(path=self.task_path(), kind="policy"), rows)
            self.assertEqual(len(rows), 1, "a resumed task retains the policy event from its initial prepare")
            self.assertEqual(list(self.task_path().glob(f"{policy_name()}.*")),
                             [self.task_path() / f"{policy_name()}.json"])
