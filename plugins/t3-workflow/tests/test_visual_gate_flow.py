from copy import deepcopy
import json
from pathlib import Path
import os
import selectors
import shutil
import subprocess
import sys

from test_flow import T3
from visual_gate_support import PLAN, ROOT, VISUAL, VisualFixture, VisualGroup, fields, plan_block


# Stop the real prepare immediately before replacing the published flow record.
# The marker check is made by the parent while that replacement is suspended.
PAUSE_BEFORE_RECORD_REPLACE = r"""
from pathlib import Path
import os, runpy, sys
from communication import store
replace = store.os.replace
def stop(source, destination, *args, **kwargs):
    if Path(destination).parent.name == "t3-flow-v1":
        print("record-ready", flush=True)
        if sys.stdin.readline() == "interrupt\n":
            os._exit(77)
    return replace(source, destination, *args, **kwargs)
store.os.replace = stop
script, *args = sys.argv[1:]
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""


# Observe public marker paths without requiring any particular marker writer.
EXIT_AFTER_MARKERS = r"""
import json, os, runpy, sys

paths = json.loads(os.environ["VISUAL_TEST_MARKER_PATHS"])
target = int(os.environ["VISUAL_TEST_MARKER_COUNT"])
checking = False

def observe(event, args):
    global checking
    if checking:
        return
    checking = True
    try:
        if sum(os.path.lexists(path) for path in paths) == target:
            os._exit(77)
    finally:
        checking = False

sys.addaudithook(observe)
script, *args = sys.argv[1:]
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""


class Activation(VisualGroup):
    def test_mockup_and_token_gate_a_new_launch(self):
        for index, (constraint, mockup, source) in enumerate([
            ("", "https://example.invalid/mockup", "mockup"),
            (f"A, {VISUAL} B", "", "explicit"),
        ]):
            with self.subTest(source=source):
                if index:
                    # Each case has an independent group, command log and checkout.
                    self.setUp()
                self.obj(self.queue_launch(constraint=constraint, mockup=mockup), "submit launch")
                self.assertEqual(self.entry("launch").get("visualGateVersion"), 1)
                self.assertEqual(self.entry("launch")["sourceRepository"], "")
                card = self.prepare_launch()
                self.assertIn("t3-visual-gate.py status", json.dumps(card))
                self.assertIn("references/visual-gate.md", json.dumps(card))
                self.bind_launch()
                status = self.visual("status")
                self.assertTrue(status["required"])
                path = self.flow_path()
                self.assertEqual(json.loads(path.read_text())["visualGate"], dict(v=1, source=source))

    def test_queued_launch_before_the_upgrade_stays_ungated(self):
        legacy = self.legacy()
        self.obj(self.queue_launch(mockup="https://example.invalid/mockup", root=legacy), "queue on old plugin")
        self.assertNotIn("visualGateVersion", self.entry("launch"))
        card = self.prepare_launch()
        self.bind_launch()
        self.check("not_required", "no_marker")
        self.assertNotIn("t3-visual-gate.py status", json.dumps(card))
        self.assertFalse(self.marker().exists())
        self.assertNotIn("visualGate", json.loads(self.statefile().read_text()))
        self.assertNotIn("visualGate", json.loads(self.flow_path().read_text()))

    def test_other_transports_refuse_a_gated_launch(self):
        for index, transport in enumerate(("local-direct-legacy", "remote-legacy", "non-shared-legacy")):
            with self.subTest(transport=transport):
                if index:
                    self.setUp()
                legacy = VisualGroup()
                self.addCleanup(legacy.doCleanups)
                legacy.setUp()
                legacy.obj(legacy.queue_launch(transport=transport, root=legacy.legacy()),
                           "pre-upgrade submission")
                legacy.obj(legacy.group("claim", *legacy.command_args("launch")), "claim frozen launch")
                # The public grouped flow prepare fence only dispatches local-v2.
                refusal = legacy.python(ROOT / "scripts/t3-flow.py", "prepare", *legacy.scope_args,
                                        "--stage", "1", "--tier", "ui-light", "--batch", "visual-launch",
                                        "--launch", legacy.file("launch", legacy.launch_payload),
                                        "--command-id", "launch", at=legacy.repo)
                self.assertNotEqual(refusal.returncode, 0, refusal.stdout)
                self.assertFalse(legacy.marker().exists())
                self.assertNotIn("visualGateVersion", legacy.entry("launch"))
                result = self.queue_launch(transport=transport)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("visual_gate_transport", result.stderr)
                self.assertNotIn("launch", self.record()["commands"])

    def test_existing_checkout_is_gated_before_bind(self):
        self.obj(self.queue_launch(), "submit launch")
        self.prepare_launch()
        self.deny("git push origin HEAD")
        self.bind_launch()
        self.check("missing", "contract_missing")

    def test_late_activation_needs_the_flag_and_the_payload(self):
        self.obj(self.queue_launch(required=False), "submit ungated launch")
        self.prepare_launch()
        self.bind_launch()
        self.group_hold()
        for cid, payload, flags, code in [
            ("missing", None, ("--visual-gate",), "visual_gate_payload_required"),
            ("extra", {"visualGate": "required", "extra": True}, ("--visual-gate",),
             "visual_gate_payload_required"),
            ("no-flag", {"visualGate": "required"}, (), "visual_gate_flag_required"),
        ]:
            with self.subTest(code=code, command=cid):
                argv = self.group_resolution(cid, payload, *flags)
                result = self.python(ROOT / "scripts/t3-flow.py", *argv, at=self.repo)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(code, result.stderr)
                self.assertFalse(self.marker().exists())
        standalone = self.ungrouped_pause()
        with self.subTest(context="no held stage"):
            error = standalone.resolution(2, "Review the alternate design.", "--visual-gate", ok=False)
            self.assertIn("visual_gate_stage", error)
        with self.subTest(context="no resolution"):
            standalone.pause_flow()
            error = standalone.prepare(2, "--visual-gate", batch="without-resolution", ok=False)
            self.assertIn("visual_gate_stage", error)

    def group_hold(self, *, run="R1"):
        event = self.object(self.python(ROOT / "scripts/t3-flow.py", "result", "--request",
                                        self.request, "--thread", "W1", "--incident",
                                        self.file("incident", dict(event="blocked", summary="Need design input."))))
        self.assertEqual(self.group_consume(event, run)["action"], "hold")

    def group_consume(self, event, run):
        return self.object(self.python(ROOT / "scripts/t3-flow.py", "consume", *self.scope_args,
                                       "--run", run, "--thread", "W1", "--channel", "message",
                                       "--result", self.file("event", event), "--status", "completed",
                                       "--idle", at=self.repo))

    def group_resolution(self, cid, payload, *flags, stage=1):
        text = "Continue the work with the approved design."
        command = self.command_envelope(cid, "task.steer", summary=text)
        self.obj(self.submit_command(command, payload), f"submit {cid}")
        self.obj(self.group("claim", *self.command_args(cid)), f"claim {cid}")
        selected = self._batch("task-1", cid)["modelSelection"]
        answer = self.home / "resolution.txt"
        answer.write_text(text)
        return ("prepare", *self.scope_args, "--channel", "message", "--stage", str(stage),
                "--tier", "ui-light", "--batch", cid, "--selection", self.file("selection", selected),
                "--resolution", answer, "--command-id", cid, *flags)

    def ungrouped_pause(self, *, stage=2):
        case = VisualFixture()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.flow_start(required=False, existing=True)
        case.stage2()
        if stage == 3:
            case.stage3()
        return case

    def late(self, case, stage=2):
        return case.resolution(stage, "Use the approved alternate design.", "--visual-gate")

    def test_late_activation_marks_every_registered_worktree(self):
        case = self.ungrouped_pause()
        children = [case.linked("delegate"), case.linked("replay")]
        for child in children:
            case.success(case.workflow_child(child, f"upsert-{child.name}"))
        case.pause_flow()
        card = self.late(case)
        self.assertIn("references/visual-gate.md", json.dumps(card))
        self.assertEqual(case.flow_record()["visualGate"], dict(v=1, source="late"))
        for child in children:
            self.assertEqual(case.marker(child).read_bytes(), case.marker().read_bytes())
        case.statefile().unlink()
        for child in children:
            case.deny("git push origin HEAD", at=child, reason="state_missing")

        denied = self.ungrouped_pause()
        child = denied.linked()
        denied.success(denied.workflow_child(child, "upsert-delegate"))
        denied.pause_flow()
        # A directory at the marker path makes an atomic marker write fail
        # without relying on permissions or which account runs the tests.
        denied.marker(child).mkdir()
        error = denied.resolution(2, "Use the approved alternate design.", "--visual-gate", ok=False)
        self.assertIn("visual_gate_worktree", error)
        self.assertIn(str(child), error)
        self.assertNotIn("visualGate", denied.flow_record())

        active = self.ungrouped_pause()
        child = active.linked()
        active.pause_flow()
        active.success(active.workflow_child(child, "upsert-delegate", terminal="active"))
        record = active.flow_record()
        active.resolution(2, "Use the approved alternate design.", "--visual-gate", ok=False)
        self.assertEqual(active.flow_record(), record)
        self.assertFalse(active.marker().exists())

    def suspended_activation(self, case, stage):
        answer = case.home / "resolution.txt"
        answer.write_text("Use the approved alternate design.")
        selection = case.batch("resume")["modelSelection"]
        args = ("prepare", *T3, "--channel", "message", "--stage", str(stage), "--batch", "resume",
                "--selection", case.file("resume-selection", selection),
                "--resolution", answer, "--visual-gate")
        return self.stop_before_commit(case, args)

    def stop_before_commit(self, case, args):
        argv = [sys.executable, "-B", "-c", PAUSE_BEFORE_RECORD_REPLACE,
                ROOT / "scripts/t3-flow.py", *args]
        child = subprocess.Popen(argv, cwd=case.repo, env=dict(getattr(case, "env", os.environ),
                                                               PYTHONPATH=str(ROOT)),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True)
        self.addCleanup(self.stop_process, child)
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(timeout=15), "prepare must reach the flow record replacement")
        line = child.stdout.readline()
        if line != "record-ready\n":
            _, error = child.communicate(timeout=5)
            self.fail(f"Late activation must reach the guarded record replacement: {line}{error}")
        return child

    @staticmethod
    def stop_process(process):
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)

    def test_late_activation_and_upsert_interleave(self):
        for op in ("upsert-delegate", "upsert-replay"):
            with self.subTest(op=op):
                case = self.ungrouped_pause()
                child = case.linked()
                case.pause_flow()
                preparing = self.suspended_activation(case, 2)
                self.assertTrue(case.marker().is_file())
                case.success(case.workflow_child(child, op))
                self.assertEqual(case.marker(child).read_bytes(), case.marker().read_bytes())
                out, err = preparing.communicate("continue\n", timeout=15)
                self.assertEqual(preparing.returncode, 0, out + err)
                case.statefile().unlink()
                case.deny("git push origin HEAD", at=child, reason="state_missing")

    def test_interrupted_activation_leaves_the_ungated_baseline(self):
        self.group_stage3()
        children = [self.linked("delegate"), self.linked("replay")]
        for child in children:
            self.success(self.workflow_child(child, f"upsert-{child.name}"))
        self.commit("screen.css")
        self.group_hold(run="R3")
        for count in (1, 2):
            with self.subTest(markers_at_crash=count):
                self.assert_partial_activation_cleanup(children, count)
        for disposition in ("reject", "supersede-dispatcher", "repeat"):
            with self.subTest(disposition=disposition):
                cid = f"activate-{disposition}"
                args = self.group_resolution(cid, {"visualGate": "required"}, "--visual-gate", stage=3)
                before = self.flow_path().read_bytes()
                preparing = self.stop_before_commit(self, args)
                for path in (self.worker, *children):
                    self.assertTrue(self.marker(path).is_file(), path)
                preparing.communicate("interrupt\n", timeout=15)
                self.assertEqual(preparing.returncode, 77)
                self.assertEqual(self.flow_path().read_bytes(), before)
                self.check("not_required", "activation_uncommitted")
                if disposition == "repeat":
                    self.object(self.python(ROOT / "scripts/t3-flow.py", *args, at=self.repo))
                    self.assertEqual(json.loads(self.flow_path().read_text())["visualGate"],
                                     dict(v=1, source="late"))
                    continue
                if disposition == "reject":
                    self.obj(self.group("complete", *self.command_args(cid), "--status",
                                        "rejected", "--error", "Design change declined.", "--no-send"),
                             "reject interrupted activation")
                else:
                    self.obj(self.group("bind-dispatcher", "--group", self.gid, "--dispatcher", "D2",
                                        "--rotate", "--dead-evidence", "D1 stopped", "--no-send"),
                             "supersede Dispatcher epoch")
                    self.assertNotEqual(self.python(ROOT / "scripts/t3-flow.py", *args,
                                                    at=self.repo).returncode, 0)
                    self.dispatcher, self.epoch = "D2", 2
                    self.scope_args = (*self.scope_args[:-3], "D2", "--epoch", "2")
                self.check("not_required", "activation_uncommitted")
                self.assert_baseline_recalibration()

    def assert_partial_activation_cleanup(self, children, count):
        worktrees = (self.worker, *children)
        markers = [self.marker(path) for path in worktrees]
        self.assertFalse(any(os.path.lexists(marker) for marker in markers))
        before = self.flow_path().read_bytes()
        state = self.statefile().read_bytes()
        try:
            cid = f"activate-with-{count}-markers"
            args = self.group_resolution(cid, {"visualGate": "required"}, "--visual-gate", stage=3)
            env = dict(self.env, VISUAL_TEST_MARKER_PATHS=json.dumps(list(map(str, markers))),
                       VISUAL_TEST_MARKER_COUNT=str(count))
            stopped = self.invoke([sys.executable, "-B", "-c", EXIT_AFTER_MARKERS,
                                   ROOT / "scripts/t3-flow.py", *args], at=self.repo, env=env)
            self.assertEqual(stopped.returncode, 77, stopped.stdout + stopped.stderr)
            self.assertTrue(markers[0].is_file(), "the host marker must be written first")
            self.assertEqual(sum(marker.is_file() for marker in markers), count)
            self.assertEqual(self.flow_path().read_bytes(), before)
            self.check("not_required", "activation_uncommitted")
            for path in worktrees:
                self.allow("git push origin HEAD", at=path)
            self.assert_baseline_recalibration()
            self.obj(self.group("complete", *self.command_args(cid), "--status", "rejected",
                                "--error", "Design change declined.", "--no-send"),
                     "reject interrupted activation")
            recovery = self.group_resolution(f"recover-from-{count}-markers", None, stage=3)
            self.object(self.python(ROOT / "scripts/t3-flow.py", *recovery, at=self.repo))
            self.assertFalse(any(os.path.lexists(marker) for marker in markers))
            self.assertNotIn("visualGate", json.loads(self.flow_path().read_text()))
        finally:
            self.flow_path().write_bytes(before)
            self.statefile().write_bytes(state)

    def group_stage3(self):
        self.obj(self.queue_launch(required=False), "submit ungated launch")
        self.prepare_launch()
        self.bind_launch()
        for stage in (2, 3):
            event = self.object(self.python(ROOT / "scripts/t3-flow.py", "result", "--thread",
                                            "W1", "--request", self.request))
            self.assertEqual(self.group_consume(event, f"R{stage - 1}")["action"], "ready")
            batch = f"stage-{stage}"
            selection = self._batch("task-1", batch)["modelSelection"]
            card = self.object(self.python(ROOT / "scripts/t3-flow.py", "prepare", *self.scope_args,
                                           "--stage", str(stage), "--tier", "ui-light", "--channel",
                                           "message", "--batch", batch, "--selection",
                                           self.file("selection", selection), at=self.repo))
            self.request = card["clientRequestId"]
            self.success(self.python(ROOT / "scripts/t3-flow.py", "bind", *self.scope_args,
                                     "--thread", "W1", "--worker", self.worker, "--run", f"R{stage}",
                                     "--request", self.request, at=self.repo))
            live = "stage2-implementing" if stage == 2 else "stage3-cr-pr"
            self.success(self.wf("patch", body={"stage": live}))
            if stage == 2:
                body = dict(status="passed", alignmentSummary="Aligned", verifiedTests=["unit tests"])
                self.success(self.wf("record-calibration", body=body))

    def assert_baseline_recalibration(self):
        current = self.statefile().read_bytes()
        # The baseline is older than this key of the build outputs, and refuses a state that has it.
        state = json.loads(current)
        state.pop("buildRootId", None)
        self.statefile().write_text(json.dumps(state))
        body = dict(status="passed", alignmentSummary="Aligned", verifiedTests=["unit tests"])
        before = self.success(self.wf("record-calibration", root=self.legacy(), body=body))
        expected = json.loads(self.statefile().read_text())
        self.statefile().write_text(json.dumps(state))
        after = self.success(self.wf("record-calibration", body=body))
        actual = json.loads(self.statefile().read_text())
        self.assertEqual(after.stdout, before.stdout)
        for state in (expected, actual):
            state.pop("updatedAt", None)
            state["planCalibration"].pop("calibratedAt", None)
        self.assertEqual(actual, expected)
        self.statefile().write_bytes(current)


class Contracts(VisualFixture):
    def test_committed_plan_rules_are_required_for_stage_2(self):
        plan = self.worker / "design.md"
        self.flow_start(plan=plan.name)
        before_plan = self.head()
        self.commit(plan.name, plan_block(PLAN))
        self.success(self.wf("patch", body={"taskMeta": {"planCommitSha": self.head()}}))
        readiness = self.wf("check-stage-ready", "--for", "stage2")
        self.assertEqual(readiness.returncode, 1, readiness.stdout + readiness.stderr)
        self.assertIn("contract_missing", readiness.stdout)
        refused = self.wf("patch", body={"stage": "stage2-implementing"})
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("contract_missing", refused.stderr + refused.stdout)
        for rule in PLAN["rules"]:
            invalid = deepcopy(PLAN)
            del invalid["rules"][rule]
            self.commit(plan.name, plan_block(invalid))
            self.success(self.wf("patch", body={"taskMeta": {"planCommitSha": self.head()}}))
            self.install_contract(source="--plan", path=plan.name, reason="rule_missing")
        self.commit(plan.name, plan_block(PLAN) * 2)
        self.success(self.wf("patch", body={"taskMeta": {"planCommitSha": self.head()}}))
        self.install_contract(source="--plan", path=plan.name, reason="block_duplicate")
        # Another file is no plan of this task. The plan itself has to be in planCommitSha.
        self.install_contract(source="--plan", path="prd.md", reason="contract_not_allowed")
        self.success(self.wf("patch", body={"taskMeta": {"planCommitSha": before_plan}}))
        self.install_contract(source="--plan", path=plan.name, reason="plan_uncommitted")
        without_size = {key: value for key, value in PLAN.items() if key != "fixedSize"}
        self.commit(plan.name, plan_block(without_size))
        self.success(self.wf("patch", body={"taskMeta": {"planCommitSha": self.head()}}))
        self.install_contract(source="--plan", path=plan.name)
        self.check("pass", "contract_ready", "--phase", "plan")

    def test_each_contract_source(self):
        rows = [("single-track", True, False), ("tdd", True, False), ("single-track", False, False),
                ("small-direct", False, False), ("standard", False, False), ("standard", False, True)]
        for index, (tier, committed, sha) in enumerate(rows):
            with self.subTest(tier=tier, committed=committed, standard_plan_sha=sha):
                if index:
                    self.setUp()
                opts = {"workflowTier": tier}
                if tier == "standard":
                    self.standard_launch(with_sha=sha)
                else:
                    if committed:
                        self.commit("design.md", plan_block(PLAN))
                        opts.update(planCommitSha=self.head(), planDocRef="design.md")
                    self.standalone(**opts)
                if committed:
                    self.install_contract(source="--plan", path="design.md")
                else:
                    self.install_contract()
                self.check("pass", "contract_ready", "--phase", "plan")

    def test_contract_file_cannot_narrow(self):
        self.standalone()
        for changes in ({"fixedSize": False}, {"nonUiPaths": ["tools/"]},
                        {"platform": "mobile"}, {"platform": "web"}):
            with self.subTest(changes=changes):
                self.install_contract(dict(PLAN, **changes), reason="scope_narrowed")
        self.install_contract()
        self.check("pass", "contract_ready", "--phase", "plan")

    def test_later_contract_is_additive(self):
        original = dict(PLAN, nonUiPaths=["tools/", "fixtures/"])
        self.commit("design.md", plan_block(original))
        self.standalone(workflowTier="single-track", planDocRef="design.md", planCommitSha=self.head())
        self.install_contract(source="--plan", path="design.md")
        for change, reason in [({"nonUiPaths": ["tools/", "fixtures/", "app/"]}, "scope_narrowed"),
                               ({"themes": ["dark"]}, "scope_narrowed"),
                               ({"themes": ["light", "dark"], "nonUiPaths": ["tools/"]}, None)]:
            with self.subTest(change=change):
                self.commit("design.md", plan_block(dict(original, **change)))
                self.success(self.wf("patch", body={"taskMeta": {"planCommitSha": self.head()}}))
                self.install_contract(source="--plan", path="design.md", reason=reason)


class Gates(VisualFixture):
    def test_every_state_at_every_enforcement_point(self):
        self.flow_start()
        plan_patch = {"stage": "stage2-implementing"}
        blocked = self.wf("patch", body=plan_patch)
        self.assertNotEqual(blocked.returncode, 0, blocked.stdout)
        self.assertIn("contract_missing", blocked.stdout + blocked.stderr)
        self.install_contract()
        self.check("pass", "contract_ready", "--phase", "plan")
        self.stage2()
        self.calibrate()
        self.remote()
        self.cr_ready()
        without_run = self.statefile().read_bytes()
        self.capture(serial=89)
        self.judge(number=89)
        witness = self.child("result")
        self.statefile().write_bytes(without_run)
        for state, reason, prepare in [
            ("missing", "run_missing", lambda: None),
            ("failed", "judge_failed", lambda: (self.capture(), self.judge(failed=True))),
            ("waived", "waiver_covers_findings", self.approve_current_failure),
            ("pass", "fresh_pass", lambda: (self.capture(serial=2), self.judge(number=2))),
            ("invalid", "capture_missing", lambda: Path(self.section()["captures"]["items"][0]["path"]).unlink()),
            ("stale", "design_changed", lambda: self.design().write_bytes(b"changed design")),
        ]:
            with self.subTest(state=state):
                prepare()
                check = self.check(state, reason)
                self.check_plan_enforcement(reason if state == "stale" else None)
                ready = self.wf("check-stage-ready", "--for", "stage3")
                self.assertEqual(ready.returncode, int(not check["ok"]), ready.stdout + ready.stderr)
                final = self.final_gate()
                self.assertEqual(final.returncode, int(not check["ok"]), final.stdout + final.stderr)
                self.assertEqual(fields(final)["FINAL_GATE_OK"], str(int(check["ok"])))
                pushed = self.visual("push", "--remote", "origin", "--commit", self.head(), "--branch",
                                     "feat/x", code=int(not check["ok"]), reason=reason)
                self.assertEqual(pushed["pushed"], check["ok"])
                if check["ok"]:
                    self.allow("git push origin HEAD")
                    event = self.child("result")
                    flow = self.flow_path().read_bytes()
                    self.assertEqual(self.consume(event)["action"], "ready")
                    self.flow_path().write_bytes(flow)
                else:
                    self.assertIn(reason, ready.stdout)
                    self.assertIn(reason, final.stdout)
                    self.deny("git push origin HEAD", reason=reason)
                    self.assertIn(reason, self.child("result", ok=False))
                    if state in ("invalid", "stale"):
                        # These transitions change only external inputs. The
                        # valid result and pinned workflow state still match.
                        self.assertIn(reason, self.consume(event, ok=False))
                    elif state in ("missing", "failed"):
                        self.assertIn(reason, self.consume(witness, ok=False))

    def approve_current_failure(self):
        waiver = self.request_waiver()
        pause = self.pause_flow(options=waiver["options"])
        self.resolution(2, waiver["token"], "--visual-approval", "user-confirmed",
                        "--pause-event", self.file("offered-event", pause))
        self.bind("waiver-resume")

    def test_fingerprint_reuse_and_staleness(self):
        self.commit("ui.css", "body {}\n")
        self.commit("design.md", plan_block(dict(PLAN, nonUiPaths=["tools/"])))
        self.standalone(workflowTier="single-track", planDocRef="design.md", planCommitSha=self.head())
        self.install_contract(source="--plan", path="design.md")
        self.capture()
        original = self.judge()
        for path in ("README.md", ".github/data.json", "tests/test_ui.py", "app/__tests__/case.swift",
                     "feature.spec.ts", "test_unit.py", "package_test.go", "tools/helper.py"):
            with self.subTest(excluded=path):
                self.commit(path)
                self.assertEqual(self.check("pass", "fresh_pass")["runId"], original["runId"])
        self.git("commit", "--amend", "-qm", "Same UI")
        self.check("pass", "fresh_pass")
        good = self.head()
        for path in ("new.swift", "ui.css", "tests/runtime.json", "tools/runtime.json", "new.css"):
            with self.subTest(included=path):
                self.commit(path)
                self.check("stale", "fingerprint_changed")
                self.git("reset", "--hard", good)
        for args in [("rm", "ui.css"), ("mv", "ui.css", "renamed.css"),
                     ("update-index", "--chmod=+x", "ui.css")]:
            self.git(*args)
            self.git("commit", "-qm", "Changed runtime tree")
            self.check("stale", "fingerprint_changed")
            self.git("reset", "--hard", good)

        self.git("switch", "-qc", "fixture-rebase", self.sha)
        base = self.commit("README.md", "Rebase target with documentation only.\n")
        self.git("switch", "-q", "feat/x")
        self.git("rebase", "-X", "theirs", base)
        self.check("pass", "fresh_pass")
        good = self.head()
        self.git("update-index", "--add", "--cacheinfo", f"160000,{good},vendor/submodule")
        self.git("commit", "-qm", "Add gitlink")
        self.check("stale", "fingerprint_changed")
        self.git("reset", "--hard", good)

    def test_stage_2_pass_then_test_commit_then_ui_commit(self):
        self.flow_start()
        self.install_contract()
        self.stage2()
        self.capture()
        run = self.judge()
        self.stage3()
        self.commit("tests/test_layout.py")
        self.calibrate()
        self.assertEqual(self.check("pass", "fresh_pass")["runId"], run["runId"])
        self.allow("git push origin HEAD")
        self.commit("app.css")
        self.calibrate()
        self.check("stale", "fingerprint_changed")
        self.deny("git push origin HEAD", reason="fingerprint_changed")
        self.assertIn("fingerprint_changed", self.wf("check-stage-ready", "--for", "stage3").stdout)
        self.capture(serial=2)
        self.judge(number=2)
        self.success(self.wf("check-stage-ready", "--for", "stage3"))
        self.allow("git push origin HEAD")
        self.completed()
        self.assertEqual(self.consume(self.child("result"))["action"], "delivered")

    def test_consume_checks_under_the_task_lock(self):
        self.flow_start()
        self.install_contract()
        self.stage2()
        self.capture()
        self.judge()
        self.calibrate()
        event = self.child("result")
        image = Path(self.section()["captures"]["items"][0]["path"])
        saved = image.read_bytes()
        image.write_bytes(saved + b" ")
        error = self.consume(event, ok=False)
        self.assertIn("capture_changed", error)
        image.write_bytes(saved)
        self.assertEqual(self.consume(event)["action"], "ready")

    def test_final_gate_without_the_evaluator_refuses(self):
        self.cr_ready()
        self.assertEqual(fields(self.success(self.final_gate()))["FINAL_GATE_OK"], "1")
        self.standalone()
        sandbox = self.home / "plugins"
        (sandbox / ROOT.name / "scripts").mkdir(parents=True)
        shutil.copytree(ROOT.parent / "t3-cr-loop", sandbox / "t3-cr-loop")
        result = self.final_gate(root=sandbox / ROOT.name)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(fields(result)["FINAL_GATE_OK"], "0")
        self.assertIn("evaluator_unavailable", result.stdout)

    def test_accepted_receipt_stores_the_verdict(self):
        self.meta["publishAuthorized"] = True
        self.flow_start(direct=True)
        self.install_contract()
        self.capture()
        self.judge()
        self.calibrate()
        url = "https://example.invalid/example/project/pull/42"
        self.completed(url=url)
        publication = dict(url=url, branch="feat/x", base="main", head=self.head(),
                           remoteHead=self.head(), targetHead=self.sha)
        delivered = self.consume(self.child("result"), pr=publication)
        self.assertEqual(delivered["action"], "delivered")
        self.assertEqual(self.flow_record()["completedPublication"]["visual"],
                         dict(status="pass", runTaskId="judge-task-1",
                              fingerprint=self.check("pass", "fresh_pass")["fingerprint"]))


class Resuming(VisualFixture):
    def ready_in_stage3(self):
        self.flow_start()
        self.install_contract()
        self.stage2()
        self.capture()
        self.judge()
        self.stage3()

    def test_stop_after_stage_3_recalibration_can_resume(self):
        self.ready_in_stage3()
        self.commit("screen.css")
        self.calibrate()
        self.assertEqual(json.loads(self.statefile().read_text())["stage"], "stage3-cr-pr")
        self.pause_flow()
        card = self.resolution(3, "Continue the review after this adjustment.")
        self.assertIn("clientRequestId", card)

    def test_waiver_stage_matches_what_can_resume(self):
        for direct, target in [(False, "stage3-cr-pr"), (True, "stage2-implementing")]:
            with self.subTest(tier=target):
                if direct:
                    self.setUp()
                    self.flow_start(direct=True)
                    self.install_contract()
                    self.calibrate()
                else:
                    self.ready_in_stage3()
                self.completed()
                self.commit("screen.css")
                self.capture(serial=7)
                self.judge(number=7, failed=True)
                result = self.request_waiver(reason="stage_not_recoverable")
                self.assertIn("patch", result["next"])
                self.assertIn(target, result["next"])
                self.success(self.wf("patch", body={"stage": target}))
                self.finish_waiver(1 if direct else 3)

        live_stages = ("stage1-planning", "stage2-implementing", "stage2-calibrated",
                       "stage3-cr-pr", "completed", "cleaned-up")
        for tier, running in (("stage1", 1), ("stage2", 2), ("stage3", 3),
                              ("small-direct", 1), ("standard", 1)):
            with self.subTest(running=tier):
                case = VisualFixture()
                self.addCleanup(case.doCleanups)
                case.setUp()
                if tier == "standard":
                    case.standard_launch()
                else:
                    case.flow_start(direct=tier == "small-direct")
                case.install_contract()
                if running >= 2:
                    case.stage2()
                if running == 3:
                    case.capture()
                    case.judge()
                    case.stage3()
                case.capture(serial=13)
                case.judge(number=13, failed=True)
                initial_state = case.statefile().read_bytes()
                initial_flow = case.flow_path().read_bytes()
                for live in live_stages:
                    with self.subTest(live=live):
                        case.statefile().write_bytes(initial_state)
                        case.flow_path().write_bytes(initial_flow)
                        case.request = json.loads(initial_flow)["command"]["request"]
                        self.set_live_stage(case, live)
                        case.pause_flow()
                        paused_state = case.statefile().read_bytes()
                        paused_flow = case.flow_path().read_bytes()
                        answer = case.home / "ordinary-resolution.txt"
                        answer.write_text("Continue the current stage.")
                        selected = case.batch("matrix-resume")["modelSelection"]
                        result = case.python(ROOT / "scripts/t3-flow.py", "prepare", *T3,
                                             "--stage", str(running), "--channel", "message",
                                             "--batch", "matrix-resume", "--resolution", answer,
                                             "--selection", case.file("matrix-selection", selected),
                                             at=case.repo)
                        self.assertIn(result.returncode, (0, 1), result.stderr)
                        case.statefile().write_bytes(paused_state)
                        case.flow_path().write_bytes(paused_flow)
                        preceding = (running, live) in {(2, "stage1-planning"),
                                                        (3, "stage2-calibrated")}
                        if result.returncode == 0 and not preceding:
                            case.request_waiver()
                        else:
                            case.request_waiver(reason="stage_not_recoverable")

    def set_live_stage(self, case, live):
        if live in ("stage2-calibrated", "stage3-cr-pr"):
            case.success(case.wf("patch", body={"stage": "stage2-implementing"}))
            case.calibrate()
        if live != "stage2-calibrated":
            case.success(case.wf("patch", body={"stage": live}))

    def finish_waiver(self, stage):
        waiver = self.request_waiver()
        pause = self.pause_flow(options=waiver["options"])
        self.resolution(stage, waiver["token"], "--visual-approval", "user-confirmed",
                        "--pause-event", self.file("offered-event", pause))
        self.bind("waiver-resume")
        self.check("waived", "waiver_covers_findings")
        self.assertEqual(self.flow_record()["visualGate"]["waivers"][-1]["id"], waiver["waiverId"])

    def test_stage_3_fail_waiver_and_completion(self):
        self.ready_in_stage3()
        self.commit("screen.css")
        self.calibrate()
        self.capture(serial=2)
        self.judge(number=2, failed=True)
        self.finish_waiver(3)
        self.calibrate()
        self.completed()
        self.assertEqual(self.consume(self.child("result"))["action"], "delivered")


class Preserved(VisualGroup):
    def test_ungated_tasks_equal_the_baseline(self):
        legacy = self.legacy()
        self.obj(self.queue_launch(required=False, root=legacy), "queue on baseline")
        before = self.prepare_launch(root=legacy)
        after = self.object(self.python(ROOT / "scripts/t3-flow.py", "prepare", *self.scope_args,
                                        "--stage", "1", "--tier", "ui-light", "--batch", "visual-launch",
                                        "--launch", self.file("launch", self.launch_payload),
                                        "--command-id", "launch", "--retry", self.request, at=self.repo))
        self.assertEqual(before, after)
        self.bind_launch(root=legacy)
        for args in [("show",), ("check-stage-ready", "--for", "stage2")]:
            before = self.wf(*args, root=legacy)
            after = self.wf(*args)
            self.assertEqual((after.returncode, after.stdout, after.stderr),
                             (before.returncode, before.stdout, before.stderr))
        self.assertNotIn("visualGate", json.loads(self.statefile().read_text()))
        self.assertFalse(self.marker().exists())
