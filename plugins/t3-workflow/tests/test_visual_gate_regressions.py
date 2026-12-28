"""Behavior that review round 1 of the visual gate found missing."""
from argparse import Namespace
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

# The fixtures put the plugin on the import path, so they come first.
import test_visual_gate_merge as merging
import test_visual_gate_waiver as waivers
from visual_gate_support import DIMENSIONS, PLAN, ROOT, VisualFixture, VisualGroup, fields, judge_reply
from communication.group_store import command_file_path
from visualgate import waiver as waiver_module

ACTIVATION = {"visualGate": "required"}
FIX = "Fix the finding instead"
LEGACY = ("local-direct-legacy", "remote-legacy", "non-shared-legacy")


def rendering_reply(run, dimension):
    """A FAIL whose finding has an allowed kind and scope, but the given dimension."""
    reply = judge_reply(run, failed=True)
    reply["cells"][0]["dimensions"].update({"spacing": "pass", dimension: "fail"})
    reply["findings"][0].update(dimension=dimension, kind="rendering")
    return reply


class LateActivation(VisualGroup):
    def unrelated_merge(self, cid):
        url = "https://example.invalid/example/project/pull/43"
        command = self.command_envelope(cid, "pr.merge", expectedHeadSha=self.head(), prNumber=43, prUrl=url)
        command["taskId"] = "unowned"
        result = self.merge(cid=cid, command=command, observation=dict(prNumber=43, prUrl=url))
        self.assertEqual(result.pop("commandId"), cid)
        return result

    def open_decision(self):
        notice = dict(version=1, groupId=self.gid, notificationId="pause", kind="decision.required", terminal=False,
                      epoch=self.epoch, taskId="task-1", decisionId="worker-decision", originKind="worker-pause",
                      originReceiptId="receipt-1", summary="Choose a design", options=["A", "B"], recommendation="A")
        self.obj(self.group("notify", "--file", self.file("notice", notice), "--dispatcher", self.dispatcher,
                            "--no-send"), "open decision")

    def refuse_activation(self, cid, op, *, task="task-1", **extra):
        command = dict(self.command_envelope(cid, op, **extra), taskId=task)
        result = self.submit_command(command, ACTIVATION)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("visual_gate_transport", result.stderr)
        self.assertNotIn(cid, self.record()["commands"])
        self.assertFalse(command_file_path(self.repo, self.gid, cid).exists())

    def test_late_activation_needs_the_local_transport(self):
        for index, transport in enumerate(LEGACY):
            with self.subTest(transport=transport):
                if index:
                    self.setUp()
                self.obj(self.queue_launch(transport=transport, required=False), "submit ungated launch")
                self.open_decision()
                before = self.unrelated_merge("before")
                self.assertTrue(before["allowed"], before)
                self.refuse_activation("steer", "task.steer", summary="Use the locked design.")
                self.refuse_activation("resolve", "task.resolve", choice="A", decisionId="worker-decision")
                self.assertEqual(self.unrelated_merge("after"), before)

    def test_late_activation_of_an_unknown_task(self):
        self.refuse_activation("steer", "task.steer", task="nobody", summary="Use the locked design.")
        self.assertTrue(self.unrelated_merge("after")["allowed"])


class RejectedActivation(VisualGroup):
    def test_rejected_activation_changes_no_merge(self):
        """An observation without the source of the PR is enough while no task of the target is gated."""
        self.obj(self.queue_launch(required=False), "submit ungated launch")
        self.prepare_launch()
        self.bind_launch()
        command = self.command_envelope("late", "task.steer", summary="Use the locked design.")
        self.obj(self.submit_command(command, ACTIVATION), "submit late activation")
        self.assertTrue(self.merge(cid="queued")["allowed"])
        self.obj(self.group("claim", *self.command_args("late")), "claim late activation")
        self.obj(self.group("complete", *self.command_args("late"), "--status", "rejected", "--error",
                            "Design change declined.", "--no-send"), "reject late activation")
        for cid, task in (("own", "task-1"), ("other", "unowned")):
            command = self.command_envelope(cid, "pr.merge", expectedHeadSha=self.head(), prNumber=42,
                                            prUrl="https://example.invalid/example/project/pull/42")
            command["taskId"] = task
            result = self.merge(cid=cid, command=command)
            self.assertTrue(result["allowed"], result)
        # A record that nobody can read proves nothing, so the source stays necessary.
        path = self.flow_path()
        record = path.read_bytes()
        path.write_text("{")
        self.merge_hold(self.merge(cid="damaged"), "pr_source_missing")
        # A reopened slot does not carry a task on that its record ruled out.
        path.write_bytes(record)
        self.obj(self.group("close", "--group", self.gid, "--lead", "L1", "--force", "--reason", "Rotate the group"),
                 "close group")
        merging.Merging.open_group(self)
        path.write_text("{")
        command = self.command_envelope("reopened", "pr.merge", expectedHeadSha=self.head(), prNumber=42,
                                        prUrl="https://example.invalid/example/project/pull/42")
        command["taskId"] = "unowned"
        result = self.merge(cid="reopened", command=command)
        self.assertTrue(result["allowed"], result)


def unusable_mockups(design):
    return {"list": f"{design}, {design}", "URL list": f"file://{design}, file://{design}", "fragment": f"{design}#dark",
            "missing": f"{design}.missing", "missing in home": "~/missing.html"}


class Mockups(VisualGroup):
    def test_unusable_local_mockup_is_refused_at_submit(self):
        for name, mockup in unusable_mockups(self.design()).items():
            with self.subTest(mockup=name):
                result = self.queue_launch(constraint="", mockup=mockup)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("visual_gate_mockup", result.stderr)
                self.assertNotIn("launch", self.record().get("commands") or {})
                self.assertFalse(command_file_path(self.repo, self.gid, "launch").exists())
        # The refusals left nothing behind, so the corrected launch can use the same command ID.
        self.obj(self.queue_launch(constraint="", mockup=f"file://{self.design()}"), "submit one file")
        self.prepare_launch()
        self.bind_launch()
        self.install_contract()

    def test_folder_and_references_that_are_not_local(self):
        for index, mockup in enumerate(("~", "https://example.invalid/a.html#dark", "designs/later.html")):
            with self.subTest(mockup=mockup):
                if index:
                    self.setUp()
                self.obj(self.queue_launch(constraint="", mockup=mockup), "submit launch")
                self.assertEqual(self.entry("launch")["visualGateVersion"], 1)
                if mockup == "~":
                    self.prepare_launch()
                    self.bind_launch()
                    self.install_contract()

    def test_folder_of_a_handoff_with_two_files(self):
        folder = self.home / "handoff" / "artifacts"
        folder.mkdir(parents=True)
        designs = [folder / "light.html", folder / "dark.html"]
        for path in designs:
            path.write_text(path.name)
        self.obj(self.queue_launch(constraint="", mockup=str(folder)), "submit handoff folder")
        self.prepare_launch()
        self.bind_launch()
        self.visual("contract", "--file", self.contract_file(), "--design", designs[0], "--design", designs[1])
        self.assertEqual({item["path"] for item in self.section()["contract"]["designs"]},
                         {str(path.resolve()) for path in designs})


class UngroupedMockups(VisualFixture):
    def test_unusable_local_mockup_is_refused_without_a_group(self):
        self.launch["workspace"] = dict(type="existing_worktree", worktreePath=str(self.worker))
        for name, mockup in unusable_mockups(self.design()).items():
            with self.subTest(mockup=name):
                self.meta["uiMockupRef"] = mockup
                self.assertIn("visual_gate_mockup", self.prepare(1, ok=False))
                self.assertFalse(self.marker().exists())
                self.assertFalse(list((self.gitdir(self.repo) / "t3-flow-v1").glob("*.json")))
        self.flow_start(activation="mockup")
        self.install_contract()


class Waivers(waivers.FailedRun):
    auto = waivers.Autonomous.auto
    audit = waivers.Autonomous.audit
    state = waivers.Autonomous.state

    def setUp(self):
        super().setUp()
        self.session = fields(self.success(self.auto("enable", "--target-branch", "main",
                                                     select_session=False)))["SESSION_ID"]

    def approval(self, waiver):
        return waivers.audit_body(self.home, waiver)

    def test_only_spacing_and_theme_can_be_waived_autonomously(self):
        self.flow_start(direct=True)
        self.install_contract()
        self.capture()
        run = self.start_judge()
        self.register_judge(run)
        self.record_run(run, reply=rendering_reply(run, "clipping"))
        clipped = self.request_waiver()
        for dimension in DIMENSIONS:
            with self.subTest(dimension=dimension):
                request = deepcopy(clipped["request"])
                request["findings"][0]["dimension"] = dimension
                name = waiver_module.identity(request)
                body = self.approval(dict(request=request, token=waiver_module.token(name),
                                          options=waiver_module.options(name)))
                refused = None if dimension in ("spacing", "theme") else "worker-fix"
                values = self.audit("evaluate-risk", body, next_step=refused)
                if refused:
                    self.assertIn(dimension, values["REASON"])
        self.audit("record-decision", self.approval(clipped), next_step="worker-fix")
        self.assertFalse(self.state().get("autoDecisions"))
        # A person can still accept the same finding.
        pause = self.pause_flow(options=clipped["options"])
        self.resolution(1, clipped["token"], "--pause-event", self.file("pause-event", pause),
                        "--visual-approval", "user-confirmed")
        self.check("waived", "waiver_covers_findings")

    def test_every_record_has_the_printed_options(self):
        self.failed()
        waiver = self.request_waiver()
        printed = waiver["options"]
        location = Path(fields(self.success(self.auto("path")))["STATE_FILE"])
        before = location.read_bytes()
        body = dict(self.approval(waiver), availableOptions=printed[:1])
        self.audit("record-decision", dict(body, category="product-fork"), next_step="queue-pending")
        self.assertEqual(self.state()["refusedWaivers"][0]["availableOptions"], printed)
        location.write_bytes(before)
        audit = self.audit("record-decision", body)["DECISION_ID"]
        self.assertEqual(self.state()["autoDecisions"][0]["availableOptions"], printed)
        # An entry without the full list is no authority.
        self.pause_flow(options=printed)
        stored = location.read_bytes()
        shortened = json.loads(stored)
        shortened["autoDecisions"][0]["availableOptions"] = printed[:1]
        location.write_text(json.dumps(shortened))
        approval = ("--visual-approval", audit, "--visual-session", self.session)
        self.assertIn("visual_waiver_unauthorized", self.resolution(1, waiver["token"], *approval, ok=False))
        location.write_bytes(stored)
        self.resolution(1, waiver["token"], *approval)
        self.check("waived", "waiver_covers_findings")

    def test_waiver_pause_offers_exactly_the_printed_options(self):
        self.failed()
        waiver = self.request_waiver()
        printed = waiver["options"]
        for options in (printed[:2], printed[::-1], [*printed, "Wait"], ["Please " + printed[0], *printed[1:]]):
            with self.subTest(options=options):
                body = dict(event="decision.required", summary="A spacing mismatch.", options=options,
                            recommendation=options[0])
                refused = self.python(ROOT / "scripts/t3-flow.py", "result", "--request", self.request, "--thread",
                                      "worker", "--incident", self.file("incident", body), at=self.worker)
                self.assertNotEqual(refused.returncode, 0, refused.stdout)
                self.assertIn("exactly the options of waiver-request", refused.stderr)
        self.pause_flow(options=printed)

    def test_received_pause_decides_what_can_be_approved(self):
        self.failed()
        waiver = self.request_waiver()
        printed = waiver["options"]
        audit = self.audit("record-decision", self.approval(waiver))["DECISION_ID"]
        # A changed message is refused, and a pause without the offer cannot be resolved by the audit.
        body = dict(event="decision.required", summary="A spacing mismatch.", options=printed, recommendation=printed[0])
        event = self.child("result", "--incident", self.file("incident", body))
        self.assertIn("exactly the options", self.consume(dict(event, options=[*printed, "Wait"]), ok=False))
        self.consume(dict(event, options=["Fix the spacing", "Ask a person"], recommendation="Ask a person"))
        self.assertIn("visual_waiver_unauthorized", self.resolution(
            1, waiver["token"], "--visual-approval", audit, "--visual-session", self.session, ok=False))

    def test_group_audit_needs_the_options_of_the_pause(self):
        name = "vw-" + "a" * 32
        printed = waiver_module.options(name)
        entry = dict(op="task.resolve", decisionId="D", decisionAuditId="AD-001", autonomousSessionId="S")
        for options, source, authority in ((printed, "autonomous-policy", "AD-001"),
                                           ([*printed, "Wait"], "autonomous-policy", None),
                                           ([*printed, "Wait"], "user-confirmed", "user-confirmed")):
            with self.subTest(source=source, options=options), patch.object(waiver_module, "_audited", return_value=True):
                group = dict(groupId="G", commands={"C": dict(entry, authSource=source)},
                             decisions={"D": dict(status="open", originReceiptId="R", options=options)})
                self.assertEqual(waiver_module._authority(self.repo, {}, name, {}, group, "C", None, None, None), authority)


class RefusedWaiver(VisualGroup):
    def session_command(self, op, body=None):
        args = ("--session", self.session) if body else ("--target-branch", "main")
        return self.auto(op, *args, "--group", self.gid, "--target-ref", "refs/heads/main", "--coordinator",
                         self.scope, *(("--json", json.dumps(body)) if body else ()))

    def test_fix_decision_after_a_refused_waiver_reaches_the_worker(self):
        self.obj(self.queue_launch(), "submit gated launch")
        self.prepare_launch()
        self.bind_launch()
        self.install_contract()
        self.capture()
        run = self.start_judge()
        self.register_judge(run)
        reply = judge_reply(run, failed=True)
        reply["findings"][0]["scope"] = "global"
        self.record_run(run, reply=reply)
        waiver = self.request_waiver()
        incident = dict(event="decision.required", summary="A spacing mismatch.", options=waiver["options"],
                        recommendation=waiver["token"])
        event, meta = self.publish(incident)
        self.consume_notify(event, meta, incident)
        decision, = self.record()["decisions"].values()

        self.session = self.values(self.session_command("enable"))["SESSION_ID"]
        refused = fields(self.session_command("record-decision", waivers.audit_body(self.home, waiver)))
        self.assertEqual((refused["NEXT"], refused["REFUSED_ID"]), ("worker-fix", "RW-001"))
        # The decision of autonomous-mode-protocol.md, section 2C, step 3.
        body = dict(category="general-decision", threadId="W1", threadLink="https://example.invalid/thread",
                    summary="Resolve the pause of a refused visual waiver",
                    availableOptions=["Approve the requested visual waiver (refused as RW-001)", FIX,
                                      "Ask a person to look at the screen"],
                    recommendedChoice=FIX, rationale="The finding needs a fix.", evidence={"refusal": "RW-001"})
        # The printed options contain the token, so the engine treats that input as the waiver again.
        repeated = fields(self.session_command("record-decision", dict(body, availableOptions=waiver["options"])))
        self.assertEqual(repeated["REFUSED_ID"], "RW-001")
        recorded = self.values(self.session_command("record-decision", body))["DECISION_ID"]
        self.assertRegex(recorded, r"^AD-\d{3}$")

        command = dict(self.command_envelope("fix", "task.resolve", choice=FIX, decisionId=decision["decisionId"]),
                       authSource="autonomous-policy", decisionAuditId=recorded, autonomousSessionId=self.session)
        self.obj(self.submit_command(command), "submit fix decision")
        self.obj(self.group("claim", *self.command_args("fix")), "claim fix decision")
        self.obj(self.group("permit", *self.command_args("fix"), "--session", self.session), "permit fix decision")
        selection = self._batch("task-1", "fix")["modelSelection"]
        answer = self.home / "resolution.txt"
        answer.write_text(FIX)
        card = self.object(self.python(
            ROOT / "scripts/t3-flow.py", "prepare", *self.scope_args, "--stage", "1", "--tier", "ui-light", "--batch",
            "fix", "--selection", self.file("selection", selection), "--resolution", answer, "--command-id", "fix",
            at=self.repo))
        self.assertIn(FIX, card["message"])
        self.assertEqual(card["threadId"], "W1")
        self.assertFalse(json.loads(self.flow_path().read_text())["visualGate"].get("waivers"))
        self.check("failed", "judge_failed")


class Evidence(waivers.FailedRun):
    def test_new_contract_allows_a_new_run_of_the_same_images(self):
        self.failed()
        images = self.images()
        self.capture(images, reason="captures_already_failed")
        # The same bytes at another path keep the digest, and so the block.
        moved = self.home / "moved-contract.md"
        moved.write_bytes(self.contract_file().read_bytes())
        self.install_contract(path=moved)
        self.assertEqual(self.section()["contract"]["planRef"], str(moved))
        self.capture(images, reason="captures_already_failed")

        corrected = deepcopy(PLAN)
        corrected["rules"]["alignmentSpacing"] = "Align the list with the window frame."
        self.install_contract(corrected)
        self.capture(images)
        self.judge(number=2)
        self.check("pass", "fresh_pass")

        self.install_contract()
        self.capture(images, reason="captures_already_failed")
        self.start_judge("judge-3", reason="captures_already_failed")
        self.check("stale", "contract_changed")

    def test_an_old_failure_survives_a_change_of_the_contract(self):
        self.standalone()
        self.install_contract()
        for number in range(1, 22):
            self.capture(serial=number)
            self.judge(number=number, failed=True)
        self.assertNotIn("judge-task-1", [run["taskId"] for run in self.section()["runs"]])
        corrected = deepcopy(PLAN)
        corrected["rules"]["alignmentSpacing"] = "Align the list with the window frame."
        self.install_contract(corrected)
        self.capture(serial=1)
        self.install_contract()
        self.capture(self.images(serial=1), reason="captures_already_failed")

    def test_lost_reply_of_a_failed_run_keeps_the_workflow_state(self):
        self.failed()
        reply = Path(self.section()["runs"][0]["replyPath"])
        content = reply.read_bytes()
        reply.unlink()
        before = json.loads(self.statefile().read_text())
        advice = self.check("invalid", "reply_missing")["next"]
        self.assertIn("restore the lost file, or fix the screen and commit first", advice)
        self.assertNotIn("init", advice)
        self.capture(reason="captures_already_failed")
        # The restored reply proves the failure again, so a waiver stays possible.
        reply.write_bytes(content)
        self.check("failed", "judge_failed")
        reply.unlink()
        self.commit("src/fixed.css")
        self.capture()
        self.judge(number=2)
        self.check("pass", "fresh_pass")
        after = json.loads(self.statefile().read_text())
        for key in ("stage", "taskMeta", "planCalibration", "crState"):
            self.assertEqual(after[key], before[key], key)

    def test_conflicting_reply_cannot_change_accepted_evidence(self):
        self.standalone()
        self.install_contract()
        self.capture()
        run = self.start_judge()
        self.register_judge(run)
        late = self.home / "late-reply.json"
        late.write_text(json.dumps(judge_reply(run, failed=True)))
        spec = importlib.util.spec_from_file_location("visual_gate_cli", ROOT / "scripts/t3-visual-gate.py")
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        store = cli.waiver.store

        def accept_the_other_reply_first(*args):
            self.assertEqual(self.record_run(run)["verdict"], "PASS")
            return store(*args)

        with patch.object(cli.waiver, "store", accept_the_other_reply_first):
            with self.assertRaisesRegex(ValueError, "another recorded run"):
                cli.do_record_run(self.worker, Namespace(task="judge-task", reply=str(late)))
        self.assertEqual([entry["verdict"] for entry in self.section()["runs"]], ["PASS"])
        self.check("pass", "fresh_pass")


class AbandonedTask(VisualFixture):
    def leave_the_unfinished_task(self, constraints):
        self.standalone()
        self.install_contract()
        self.git("switch", "-q", "-c", "feat/next", at=self.worker)
        before = {path: path.read_bytes() for path in (self.statefile(), self.marker())}
        meta = json.loads(self.statefile().read_text())["taskMeta"]
        body = dict(stage="stage2-implementing", taskMeta=dict(meta, uiConstraints=constraints))
        refused = self.wf("init", "--force", body=body)
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn("reset --confirm --force, then init", refused.stderr)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.success(self.wf("reset", "--confirm", "--force"))
        self.success(self.wf("init", body=body))

    def test_next_gated_task_starts_after_the_reset(self):
        self.leave_the_unfinished_task("VISUAL_GATE=required")
        self.check("missing", "contract_missing")
        self.assertEqual(json.loads(self.marker().read_text())["branch"], "feat/next")

    def test_next_ungated_task_starts_after_the_reset(self):
        self.leave_the_unfinished_task("")
        self.check("not_required", "no_marker")

    def test_init_force_repairs_the_task_on_its_own_branch(self):
        self.standalone()
        self.install_contract()
        self.standalone(force=True)
        self.check("missing", "contract_missing")


class Schema(unittest.TestCase):
    def test_approved_waiver_has_only_waivable_findings(self):
        schema = json.loads((ROOT / "references/autonomous-state.schema.json").read_text())
        request = schema["$defs"]["visualWaiver"]["properties"]["request"]["properties"]
        finding = request["findings"]["items"]["properties"]
        self.assertEqual(finding["dimension"]["enum"], ["spacing", "theme"])
