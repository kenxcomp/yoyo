import json

from visual_gate_support import VisualFixture, fields


class Section(VisualFixture):
    def test_operations_and_revisions(self):
        self.standalone()
        self.install_contract()
        initial = self.section()
        self.assertEqual(initial["v"], 1)
        self.assertEqual(initial["revision"], 1)
        self.assertEqual(initial["runs"], [])
        for gate, revision in (("another-gate", initial["revision"]), (initial["gateId"], 0)):
            before = self.statefile().read_bytes()
            refused = self.update("set-contract", gate, revision, initial["contract"])
            self.assertEqual(refused.returncode, 2)
            self.assertIn("STATE_CONFLICT", refused.stdout + refused.stderr)
            self.assertEqual(self.statefile().read_bytes(), before)
        self.capture()
        self.assertEqual(self.section()["revision"], initial["revision"] + 1)
        self.assertEqual(self.section()["gateId"], initial["gateId"])
        run = self.start_judge()
        self.assertEqual(self.section()["pendingRun"]["nonce"], run["nonce"])
        self.visual("judge-start", "--drop")
        self.assertIsNone(self.section()["pendingRun"])
        before = self.statefile().read_bytes()
        current = self.section()
        self.assertEqual(self.update("finish-run", current["gateId"], current["revision"],
                                     dict(run, verdict="PASS")).returncode, 2)
        self.assertEqual(self.statefile().read_bytes(), before)
        self.standalone(force=True)
        self.install_contract()
        self.assertNotEqual(self.section()["gateId"], initial["gateId"])
        refused = self.update("set-contract", initial["gateId"], 1, initial["contract"])
        self.assertEqual(refused.returncode, 2)
        self.assertIn("STATE_CONFLICT", refused.stdout + refused.stderr)

    def test_init_and_patch_refuse_the_section(self):
        self.standalone(required=False)
        before = self.statefile().read_bytes()
        for args in [("patch",), ("init", "--force")]:
            with self.subTest(command=args):
                state = json.loads(before)
                body = {"visualGate": {"v": 1}}
                if args[0] == "init":
                    body["taskMeta"] = state["taskMeta"]
                result = self.wf(*args, body=body)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(self.statefile().read_bytes(), before)
        self.check("not_required", "no_marker")

    def test_lost_truncated_and_reset_state_keep_the_gate(self):
        self.standalone()
        original = self.statefile().read_bytes()
        self.install_contract()
        self.capture()
        self.judge()
        for content, reason in ((None, "state_missing"), (b'{"stage":', "state_unreadable")):
            with self.subTest(reason=reason):
                if content is None:
                    self.statefile().unlink()
                else:
                    self.statefile().write_bytes(content)
                self.check("invalid", reason)
                self.deny("git push origin HEAD", reason=reason)
                self.statefile().write_bytes(original)
        self.success(self.wf("reset", "--confirm"))
        self.check("invalid", "state_missing")
        self.standalone(required=False)
        self.check("missing", "contract_missing")
        self.deny("git push origin HEAD", reason="contract_missing")

    def test_stage_3_recalibration_keeps_the_stage(self):
        self.standalone()
        self.install_contract()
        self.capture()
        self.judge()
        self.calibrate()
        self.success(self.wf("patch", body={"stage": "stage3-cr-pr"}))
        self.commit("app.css")
        self.calibrate()
        self.assertEqual(json.loads(self.statefile().read_text())["stage"], "stage3-cr-pr")
        self.check("stale", "fingerprint_changed")


class Preserved(VisualFixture):
    def test_damaged_ungated_state_behaves_as_before(self):
        self.standalone(required=False)
        self.statefile().write_text('{"stage":')
        legacy = self.legacy()
        for args in [("show",), ("check-stage-ready", "--for", "stage3"), ("patch",)]:
            with self.subTest(command=args):
                body = {"stage": "stage3-cr-pr"} if args[0] == "patch" else None
                before = self.wf(*args, root=legacy, body=body)
                after = self.wf(*args, body=body)
                self.assertEqual((after.returncode, after.stdout, after.stderr),
                                 (before.returncode, before.stdout, before.stderr))
        self.assertEqual(self.statefile().read_text(), '{"stage":')
