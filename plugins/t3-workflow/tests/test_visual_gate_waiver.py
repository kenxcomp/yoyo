from copy import deepcopy
import json
import os
import re
from pathlib import Path

from standing_group_support import GroupFixture
from visual_gate_support import ROOT, VisualFixture, VisualGroup, digest, fields, judge_reply
import test_autonomous_panel


CATEGORY = "visual-fidelity-waiver"
PASSAGE = "The framework prevents custom spacing in compact windows."
VERSION = "Applies to FixtureUI 17.2."


def performance(accepted=100, faithful=125, direction="lower-is-better"):
    return dict(type="performance-regression", summary="The layout increases rendering time.",
                metric="render duration", unit="ms", direction=direction, command="fixture benchmark",
                conditions="1280x800 while idle", accepted=accepted, faithful=faithful)


class FailedRun(VisualFixture):
    def failed(self, *, direct=True, number=1):
        if number == 1:
            self.flow_start(direct=direct)
            self.install_contract()
            if not direct:
                self.stage2()
        self.capture(serial=number)
        self.judge(number=number, failed=True)


class Requesting(FailedRun):
    def test_request_copies_the_findings(self):
        self.failed()
        requested = self.request_waiver()
        self.assertRegex(requested["waiverId"], r"^vw-[0-9a-f]{32}$")
        self.assertEqual(requested["token"], f"approve-visual-waiver {requested['waiverId']}")
        self.assertEqual(requested["options"][0], requested["token"])
        self.assertEqual(json.loads(Path(requested["path"]).read_text()), requested["request"])
        finding, = requested["request"]["findings"]
        actual, = self.section()["runs"][-1]["findings"]
        for key in ("id", "cell", "kind", "scope"):
            self.assertEqual(finding[key], actual[key])
        shown = self.visual("waiver-show", "--coordinator", "coord", "--task", "T42", at=self.repo)
        self.assertEqual(shown["request"], requested["request"])
        self.assertEqual(shown["options"], requested["options"])
        self.assertEqual(shown["visualWaiver"]["request"], requested["request"])

    def test_invalid_requests(self):
        self.flow_start(direct=True)
        self.install_contract()
        self.capture()
        self.judge()
        self.request_waiver(reason="waiver_not_needed")
        self.failed(number=2)
        sound = self.waiver_input()
        before_image = self.section()["captures"]["items"][0]["path"]
        for overrides, reason in [
            ({"after": []}, "finding_missing"),
            ({"after": [dict(sound["after"][0], finding="F99")]}, "finding_unknown"),
            ({"after": [dict(sound["after"][0], path=before_image)]}, "image_unchanged"),
            ({"after": [dict(sound["after"][0], path="relative.png")]}, "image_invalid"),
            ({"cause": {"type": "os-framework-limit"}}, "cause_invalid"),
            ({"applicability": []}, "field_not_accepted"),
        ]:
            with self.subTest(reason=reason):
                before = self.statefile().read_bytes()
                self.request_waiver(dict(sound, **overrides), reason=reason)
                self.assertEqual(self.statefile().read_bytes(), before)


class Approving(FailedRun):
    def approve(self, waiver, pause, *extra, ok=True, text=None):
        return self.resolution(1, text or waiver["token"], *extra,
                               "--pause-event", self.file("pause-event", pause), ok=ok)

    def grouped(self, *, offer=True, op="task.resolve", autonomous=False):
        case = VisualGroup()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.obj(case.queue_launch(), "submit gated launch")
        case.prepare_launch()
        case.bind_launch()
        case.install_contract()
        case.capture()
        case.judge(failed=True)
        waiver = case.request_waiver()
        options = waiver["options"] if offer else ["Fix the spacing", "Ask a person"]
        incident = dict(event="decision.required", summary="A localized spacing mismatch.",
                        options=options, recommendation=options[0])
        event, meta = case.publish(incident)
        case.consume_notify(event, meta, incident)
        decision, = case.record()["decisions"].values()
        extra = {"decisionId": decision["decisionId"]} if op == "task.resolve" else {"summary": waiver["token"]}
        if op == "task.resolve":
            extra["choice"] = waiver["token"]
        command = case.command_envelope("resolution", op, **extra)
        if autonomous:
            session, entry = self.audit_approval(case, waiver)
            command.update(authSource="autonomous-policy", decisionAuditId=entry, autonomousSessionId=session)
        case.obj(case.submit_command(command), "submit resolution")
        case.obj(case.group("claim", *case.command_args()), "claim resolution")
        if autonomous:
            case.obj(case.group("permit", *case.command_args(), "--session", session), "permit resolution")
        selection = case._batch("task-1", "resolution")["modelSelection"]
        answer = case.home / "resolution.txt"
        answer.write_text(waiver["token"])
        result = case.python(ROOT / "scripts/t3-flow.py", "prepare", *case.scope_args,
                             "--stage", "1", "--tier", "ui-light", "--batch", "resolution",
                             "--selection", case.file("selection", selection), "--resolution", answer,
                             "--command-id", "resolution", at=case.repo)
        return case, waiver, result

    def audit_approval(self, case, waiver):
        sid = case.values(case.auto("enable", "--target-branch", "main", "--group", case.gid,
                                   "--target-ref", "refs/heads/main", "--coordinator", case.scope))["SESSION_ID"]
        body = audit_body(case.home, waiver)
        result = case.auto("record-decision", "--session", sid, "--group", case.gid,
                           "--target-ref", "refs/heads/main", "--coordinator", case.scope,
                           "--json", json.dumps(body))
        return sid, case.values(result)["DECISION_ID"]

    def test_each_authority(self):
        self.failed()
        waiver = self.request_waiver()
        pause = self.pause_flow(options=waiver["options"])
        self.approve(waiver, pause, "--visual-approval", "user-confirmed")
        self.check("waived", "waiver_covers_findings")
        for autonomous in (False, True):
            with self.subTest(grouped=True, autonomous=autonomous):
                case, waiver, result = self.grouped(autonomous=autonomous)
                case.success(result)
                case.check("waived", "waiver_covers_findings")
                record = json.loads(case.flow_path().read_text())
                self.assertEqual(record["visualGate"]["waivers"][0]["id"], waiver["waiverId"])
        self.setUp()
        self.failed()
        waiver = self.request_waiver()
        self.pause_flow(options=waiver["options"])
        sid = fields(self.success(self.shell(ROOT / "scripts/t3-autonomous-state.sh", "enable",
                                             "--target-branch", "main")))["SESSION_ID"]
        decision = fields(self.success(self.shell(ROOT / "scripts/t3-autonomous-state.sh", "record-decision",
                                                   "--session", sid, "--json",
                                                   json.dumps(audit_body(self.home, waiver)))))["DECISION_ID"]
        self.resolution(1, waiver["token"], "--visual-approval", decision, "--visual-session", sid)
        self.check("waived", "waiver_covers_findings")

    def test_decision_must_offer_the_token(self):
        case, waiver, refusal = self.grouped(offer=False)
        self.assertNotEqual(refusal.returncode, 0, refusal.stdout)
        self.assertIn("visual_waiver_unauthorized", refusal.stderr)
        self.assertFalse(json.loads(case.flow_path().read_text())["visualGate"].get("waivers"))
        self.setUp()  # The grouped fixture replaced HOME.
        self.failed()
        waiver = self.request_waiver()
        pause = self.pause_flow(options=["Fix the spacing", "Ask a person"])
        self.assertIn("visual_waiver_unauthorized",
                      self.approve(waiver, pause, "--visual-approval", "user-confirmed", ok=False))

    def test_foreign_and_missing_authority(self):
        self.failed()
        waiver = self.request_waiver()
        pause = self.pause_flow(options=waiver["options"])
        before = self.flow_record()
        for extra, text, event, code in [
            ((), waiver["token"], pause, "visual_waiver_unauthorized"),
            (("--visual-approval", "user-confirmed"), waiver["token"], dict(pause, task="foreign"),
             "visual_waiver_unauthorized"),
            (("--visual-approval", "user-confirmed"), waiver["token"] + " plus a change", pause,
             "visual_waiver_text"),
            (("--visual-approval", "user-confirmed"), "approve-visual-waiver vw-" + "9" * 32, pause,
             "visual_waiver_mismatch"),
            (("--visual-approval", "AD-999", "--visual-session", "foreign"), waiver["token"], pause,
             "visual_waiver_unauthorized"),
        ]:
            with self.subTest(code=code, flags=extra):
                self.assertIn(code, self.approve(waiver, event, *extra, ok=False, text=text))
                self.assertEqual(self.flow_record(), before)
        self.assertIn("visual_waiver_unauthorized",
                      self.resolution(1, waiver["token"], "--visual-approval", "user-confirmed", ok=False))
        self.check_audit_authority(waiver, pause)
        case, _, result = self.grouped(op="task.steer")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("visual_waiver_unauthorized", result.stderr)

    def check_audit_authority(self, waiver, pause):
        def audit(op, *args):
            return self.shell(ROOT / "scripts/t3-autonomous-state.sh", op, *args)

        sid = fields(self.success(audit("enable", "--target-branch", "main")))["SESSION_ID"]
        good = audit_body(self.home, waiver)
        refused = audit("record-decision", "--session", sid, "--json",
                        json.dumps(dict(good, category="product-fork")))
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        refused_id = fields(refused)["REFUSED_ID"]
        self.assertRegex(refused_id, r"^RW-\d{3}$")
        self.assertIn("visual_waiver_unauthorized", self.approve(
            waiver, pause, "--visual-approval", refused_id, "--visual-session", sid, ok=False))
        self.success(audit("disable", "--session", sid))
        for change in ("fingerprint", "extra-finding"):
            with self.subTest(audit=change):
                sid = fields(self.success(audit("enable", "--target-branch", "main")))["SESSION_ID"]
                wrong = deepcopy(good)
                request = wrong["visualWaiver"]["request"]
                if change == "fingerprint":
                    request["fingerprint"] = "0" * 64
                else:
                    request["findings"].append(dict(request["findings"][0], id="F2"))
                result = audit("record-decision", "--session", sid, "--json", json.dumps(wrong))
                values = fields(result)
                if result.returncode == 0:
                    audit_id = values["DECISION_ID"]
                else:
                    self.assertEqual(values["DECISION"], "refuse-visual-waiver")
                    audit_id = values["REFUSED_ID"]
                self.assertIn("visual_waiver_unauthorized", self.approve(
                    waiver, pause, "--visual-approval", audit_id, "--visual-session", sid, ok=False))
                self.success(audit("disable", "--session", sid))
        # A valid approval from another session must not authorize this pause.
        other = fields(self.success(audit("enable", "--target-branch", "main")))["SESSION_ID"]
        approved = fields(self.success(audit("record-decision", "--session", other,
                                            "--json", json.dumps(good))))["DECISION_ID"]
        self.assertIn("visual_waiver_unauthorized", self.approve(
            waiver, pause, "--visual-approval", approved, "--visual-session", sid, ok=False))

    def test_approval_covers_only_its_run(self):
        self.failed()
        waiver = self.request_waiver()
        pause = self.pause_flow(options=waiver["options"])
        self.approve(waiver, pause, "--visual-approval", "user-confirmed")
        self.check("waived", "waiver_covers_findings")
        self.failed(number=2)
        self.check("failed", "judge_failed")
        self.commit("ui.css")
        self.check("stale", "fingerprint_changed")


def audit_body(home, waiver, *, category=CATEGORY, key="caller-key", source=True):
    copy = home / "framework.txt"
    copy.write_text(PASSAGE + "\n" + VERSION)
    visual = dict(request=deepcopy(waiver["request"]))
    if source:
        visual.update(sourceCopy=dict(path=str(copy), sha256=digest(copy)),
                      applicability=[dict(finding="F1", passage=PASSAGE, versionStatement=VERSION,
                                          restrictedBehavior="Custom compact window spacing",
                                          explanation="The system fixes this spacing.",
                                          assessment="confirmed")])
    return dict(category=category, threadId="worker", threadLink="https://example.invalid/thread",
                summary="Review the spacing waiver", availableOptions=waiver["options"],
                recommendedChoice=waiver["token"], rationale="The design requires a system exception.",
                evidence={"reference": "https://example.invalid/framework"}, dedupeKey=key,
                visualWaiver=visual)


class Autonomous(FailedRun):
    # Reuse the established loopback-only endpoint fixture and its cleanup.
    panel_command = test_autonomous_panel.AutonomousPanel.panel_command
    serve = test_autonomous_panel.AutonomousPanel.serve
    api = test_autonomous_panel.AutonomousPanel.api

    def setUp(self):
        super().setUp()
        self.session = fields(self.success(self.auto("enable", "--target-branch", "main",
                                                     select_session=False)))["SESSION_ID"]
        self.failed()

    def auto(self, op, *args, select_session=True):
        selection = ("--session", self.session) if select_session else ()
        return self.shell(ROOT / "scripts/t3-autonomous-state.sh", op, *selection, *args)

    def audit(self, op, body, *, next_step=None):
        result = self.auto(op, "--json", json.dumps(body))
        values = fields(result)
        self.assertEqual(result.returncode, int(next_step is not None), result.stdout + result.stderr)
        self.assertEqual(values["RISK_LEVEL"], "high")
        if next_step or op == "evaluate-risk":
            self.assertEqual(values["ALLOWED"], "0" if next_step else "1")
        if next_step:
            self.assertEqual(values["DECISION"], "refuse-visual-waiver")
            self.assertEqual(values["NEXT"], next_step)
        return values

    def state(self):
        location = fields(self.success(self.auto("path")))["STATE_FILE"]
        return json.loads(Path(location).read_text())

    def test_allowed_causes(self):
        for cause in (None, performance(), performance(100, 75, "higher-is-better")):
            with self.subTest(cause=cause):
                waiver = self.request_waiver(self.waiver_input(cause))
                body = audit_body(self.home, waiver, source=cause is None)
                self.audit("evaluate-risk", body)
                audit = self.audit("record-decision", body)
                self.assertRegex(audit["DECISION_ID"], r"^AD-\d{3}$")

    def test_refused_findings_measurements_and_categories(self):
        waiver = self.request_waiver()
        accepted = audit_body(self.home, waiver)
        for kind in ("layout-drift", "missing-element", "clipping", "alignment", "spacing"):
            with self.subTest(kind=kind):
                body = deepcopy(accepted)
                finding = body["visualWaiver"]["request"]["findings"][0]
                finding["kind"] = kind
                if kind == "spacing":
                    finding["scope"] = "global"
                self.audit("evaluate-risk", body, next_step="worker-fix")
        for measurements in [(100, 124.99), (100, 99), (0, 125), ("slow", 125)]:
            body = audit_body(self.home, waiver, source=False)
            body["visualWaiver"]["request"]["cause"] = performance(*measurements)
            self.audit("evaluate-risk", body, next_step="worker-fix")
        for category in ("product-fork", "p0-defect", "general-decision", "unknown"):
            self.audit("evaluate-risk", dict(accepted, category=category), next_step="queue-pending")
        Path(self.waiver_input()["after"][0]["path"]).write_bytes(b"replaced")
        self.audit("evaluate-risk", accepted, next_step="worker-fix")

    def test_source_must_be_confirmed(self):
        waiver = self.request_waiver()
        valid = audit_body(self.home, waiver)
        for after_approval in (False, True):
            if after_approval:
                self.audit("record-decision", valid)
            for change in ("unsupported", "ambiguous", "missing", "quote", "version"):
                with self.subTest(after_approval=after_approval, change=change):
                    body = deepcopy(valid)
                    entries = body["visualWaiver"]["applicability"]
                    if change == "missing":
                        entries.clear()
                    elif change in ("unsupported", "ambiguous"):
                        entries[0]["assessment"] = change
                    elif change == "quote":
                        entries[0]["passage"] = "No such passage"
                    else:
                        entries[0]["versionStatement"] = "Applies to 17.2 but not in the source"
                    self.audit("evaluate-risk", body, next_step="queue-pending")
                    if after_approval:
                        count = len(self.state()["autoDecisions"])
                        self.audit("record-decision", body, next_step="queue-pending")
                        self.assertEqual(len(self.state()["autoDecisions"]), count)

        # A complete mapping for F1 must never authorize F2 implicitly.
        self.capture(serial=8)
        run = self.start_judge("two-findings")
        self.register_judge(run, task="two-findings")
        reply = judge_reply(run, failed=True)
        second = reply["cells"][1]
        second["dimensions"]["spacing"] = "fail"
        reply["findings"].append(dict(reply["findings"][0], id="F2", cell=second["cell"]))
        self.record_run(run, task="two-findings", reply=reply)
        request = self.waiver_input()
        request["after"].append(dict(finding="F2", path=self.images(serial=1001)[1]["path"]))
        waiver = self.request_waiver(request)
        incomplete = audit_body(self.home, waiver)
        self.audit("evaluate-risk", incomplete, next_step="queue-pending")
        self.audit("record-decision", incomplete, next_step="queue-pending")
        self.assertNotIn(waiver["waiverId"], json.dumps(self.state()["autoDecisions"]))

    def test_refusal_is_never_shown_as_adopted(self):
        waiver = self.request_waiver()
        body = audit_body(self.home, waiver, category="product-fork")
        refused = self.audit("record-decision", body, next_step="queue-pending")
        self.assertRegex(refused["REFUSED_ID"], r"^RW-\d{3}$")
        repeated = self.audit("record-decision", body, next_step="queue-pending")
        self.assertEqual(repeated["REFUSED_ID"], refused["REFUSED_ID"])
        self.assertEqual(repeated["DEDUPLICATED"], "1")
        state = self.state()
        self.assertFalse(state.get("autoDecisions"))
        recorded, = state["refusedWaivers"]
        for key in ("refusedAt", "visualWaiver", "reason", "next"):
            self.assertIn(key, recorded)
        report = self.success(self.auto("report", "--stdout")).stdout
        self.assertIn("## 已拒绝的视觉豁免", report)
        self.env = dict(os.environ)
        # The flow fixture keeps its request ID under the name of this helper.
        self.request = test_autonomous_panel.AutonomousPanel.request.__get__(self)
        with self.serve("--session", self.session, repo=self.worker) as url:
            panel = self.api(url)
        self.assertIn(refused["REFUSED_ID"], json.dumps(panel["refusedWaivers"]))
        for category in panel["categories"]:
            self.assertNotIn(waiver["waiverId"], json.dumps(category["decisions"]))
        disabled = fields(self.success(self.auto("disable")))
        page = Path(disabled["HTML_REPORT_FILE"]).read_text()
        self.assertIn("已拒绝的视觉豁免", page)
        self.assertIn(waiver["waiverId"], page)

    def test_repeated_records(self):
        waiver = self.request_waiver()
        body = audit_body(self.home, waiver)
        first = self.audit("record-decision", body)["DECISION_ID"]
        second = self.audit("record-decision", dict(body, dedupeKey="another"))["DECISION_ID"]
        self.assertEqual(first, second)
        changed = deepcopy(body)
        changed["visualWaiver"]["applicability"][0]["explanation"] = "A different explanation."
        self.audit("record-decision", changed, next_step="queue-pending")
        self.assertEqual(len(self.state()["autoDecisions"]), 1)
        other = self.request_waiver(self.waiver_input(performance()))
        different = self.audit("record-decision", audit_body(self.home, other, source=False))
        self.assertNotEqual(first, different["DECISION_ID"])
        refused_body = audit_body(self.home, self.request_waiver(
            self.waiver_input(performance(100, 110))), source=False)
        rw = self.audit("record-decision", refused_body, next_step="worker-fix")["REFUSED_ID"]
        self.assertEqual(rw, self.audit("record-decision", dict(refused_body, dedupeKey="new caller key"),
                                       next_step="worker-fix")["REFUSED_ID"])


class Standing(VisualGroup):
    def test_no_category_carries_a_waiver(self):
        reference = (ROOT / "references/standing-rules.md").read_text()
        section = reference.split("## 1. Categories", 1)[1].split("## 2.", 1)[0]
        categories = set(re.findall(r"^\| `([a-z0-9-]+)` \|", section, re.MULTILINE)) | {CATEGORY}
        self.assertIn("product-fork", categories)
        rules_schema = json.loads((ROOT / "references/standing-rules.schema.json").read_text())
        eligible = rules_schema["$defs"]["ruleset"]["properties"]
        self.rules(*eligible)
        ordinary = GroupFixture.describe("product-fork", {"kind": "choice", "outcome": "Proceed"})
        self.obj(self.standing("authorize", "--file", self.file("ordinary", ordinary), "--path",
                               "ungrouped", "--dedupe-key", "ordinary"), "ordinary standing choice")
        token_id = "vw-" + "a" * 32
        for category in sorted(categories):
            for value in (token_id, "approve-visual-waiver " + token_id):
                for place in ("choice", "options", "summary", "evidence"):
                    with self.subTest(category=category, place=place, value=value):
                        dossier = deepcopy(ordinary)
                        dossier["category"] = category
                        if place == "choice":
                            dossier["availableOptions"][0]["action"]["outcome"] = value
                        elif place == "options":
                            dossier["availableOptions"][1]["label"] = value
                        elif place == "summary":
                            dossier["summary"] = value
                        else:
                            dossier["evidence"]["plan"] = value
                        file = self.file("standing", dossier)
                        result = self.standing("authorize", "--file", file, "--path", "ungrouped",
                                               "--dedupe-key", "fixture")
                        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

        control = VisualGroup()
        self.addCleanup(control.doCleanups)
        control.setUp()
        control.rules("product-fork")
        ordinary_pause = control.pause()
        control.admit(control.dossier(ordinary_pause, cid="control"), cid="control")

        decision = self.pause()
        for category in sorted(categories):
            for token_index, value in enumerate((token_id, "approve-visual-waiver " + token_id)):
                for place in ("choice", "options", "summary", "evidence"):
                    with self.subTest(path="grouped", category=category, place=place, value=value):
                        dossier = self.dossier(decision, category=category,
                                               cid=f"guard-{category}-{place}-{token_index}")
                        if place == "choice":
                            dossier["availableOptions"][0]["action"]["command"]["choice"] = value
                        elif place == "options":
                            dossier["availableOptions"][1]["label"] = value
                        elif place == "summary":
                            dossier["summary"] = value
                        else:
                            dossier["evidence"]["plan"] = value
                        grouped = self.submit(dossier)
                        self.assertNotEqual(grouped.returncode, 0, grouped.stdout)
        self.assertFalse(any(key.startswith("guard-") for key in self.record()["commands"]))
