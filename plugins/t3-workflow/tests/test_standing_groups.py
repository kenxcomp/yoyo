"""Standing-rule business behavior through the released Group command surface."""
from copy import deepcopy
import io
import json
import os
import select
import subprocess
import sys
import tarfile
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from standing_group_support import BASELINE, CATEGORY, INCIDENT, ROOT, TASK, GroupFixture, group_store
from communication.contracts import digest
MERGE = {
    "prState": "open", "isDraft": False, "hasMergeConflicts": False, "baseBranch": "main",
    "targetBranchAllowed": True, "codexReviewClean": True, "unresolvedThreads": 0,
    "blockingCommentsCount": 0, "ciAllRequiredPassed": True, "prNumber": 42,
    "prUrl": "https://github.com/example/project/pull/42",
}


class StandingGroups(GroupFixture):
    def test_SR_I_2_D6_provenance_consume_notify(self):
        self.rules(CATEGORY)
        decision = self.pause()
        self.admit(self.dossier(decision))
        grant = self.permitted(self.permit())
        receipt, = [json.loads(data) for data in self.receipts().values()]
        self.assertEqual(receipt["auditId"], grant["auditId"])
        self.assertEqual(receipt["actionSource"], "engine-checked")
        self.assertEqual(receipt["action"]["command"]["choice"], INCIDENT["recommendation"])

    def test_SR_I_2_D6_provenance_reconcile(self):
        self.rules(CATEGORY)
        decision = self.pause(reconcile=True)
        self.admit(self.dossier(decision))
        self.permitted(self.permit())

    def test_SR_I_2_D6_absent_stale_or_foreign_origin(self):
        self.rules(CATEGORY)
        decision = self.seed_pause()
        dossier = self.dossier(decision)
        receipt = decision["originReceiptId"]
        path = self.worker_receipt(decision)
        receipt_data = json.loads(path.read_bytes())
        older_incident = {k: INCIDENT[k] for k in ("event", "options", "recommendation")}
        older_incident["summary"] = "Unused candidate on the same request"
        _, older = self.publish(older_incident, "older")
        foreign = group_store.receipts_dir(self.repo) / f"result-{self.gid}-foreign.json"
        foreign.write_text(json.dumps(dict(receipt_data, receiptId=foreign.stem, taskId="other-task",
                                           event=dict(receipt_data["event"], task="other-task"))))
        foreign.chmod(0o600)
        for bad in (None, older["receiptId"], foreign.stem):
            with self.subTest(origin=bad):
                with group_store.group_transaction(self.repo, "refs/heads/main") as group:
                    group["decisions"][decision["decisionId"]]["originReceiptId"] = bad
                before = self.files()
                self.assertNotEqual(self.submit(dossier).returncode, 0)
                self.assertEqual(self.files(), before)
        with group_store.group_transaction(self.repo, "refs/heads/main") as group:
            group["decisions"][decision["decisionId"]]["originReceiptId"] = receipt
        self.admit(dossier)
        self.permitted(self.permit())

    def assert_fact_replay(self, key):
        self.launch()
        _, original = self.publish(INCIDENT, key)
        for fields in ({"decisionCategory": "p0-defect"}, {"decisionEffects": ["separate-task"]},
                       {"optionActions": ["approve-plan", "other"]}, {}):
            with self.subTest(fields=fields):
                changed = {k: v for k, v in INCIDENT.items()
                           if fields or k not in ("decisionCategory", "decisionEffects", "optionActions")}
                changed.update(fields)
                before = self.files()
                bad = self._flow(self.worker, *self.result_args(changed, key), ok=False)
                self.assertNotEqual(bad.returncode, 0, "a replay may not relabel its own receipt")
                self.assertEqual(self.files(), before)
                _, good = self.publish(INCIDENT, key)
                self.assertEqual(good["receiptId"], original["receiptId"])

    def test_SR_I_2_D6_repeated_normal_result(self):
        self.assert_fact_replay(None)

    def test_SR_I_2_D6_repeated_human_direct_result(self):
        self.assert_fact_replay("same-operation")

    def test_SR_I_2_D5_stored_plan_and_dossier_fields_at_submit(self):
        self.rules("planning-only-approval")
        decision = self.seed_pause(plan=True)
        dossier = self.dossier(decision, category="planning-only-approval", plan=True)
        mutations = {
            "pauseKind": "product-decision", "options": list(reversed(decision["options"])),
            "recommendation": decision["options"][1],
        }
        for field, bad in mutations.items():
            with self.subTest(field=field):
                with group_store.group_transaction(self.repo, "refs/heads/main") as group:
                    group["decisions"][decision["decisionId"]][field] = bad
                before = self.files()
                self.assertNotEqual(self.submit(dossier).returncode, 0)
                self.assertEqual(self.files(), before)
                with group_store.group_transaction(self.repo, "refs/heads/main") as group:
                    group["decisions"][decision["decisionId"]][field] = decision[field]
        path = self.worker_receipt(decision)
        original = path.read_bytes()
        for field, value in (("decisionCategory", "uncertain-risk"), ("decisionEffects", ["pr-merge"]),
                             ("optionActions", ["other", "other"])):
            with self.subTest(fact=field):
                changed = json.loads(original)
                changed["standingFacts"][field] = value
                path.write_text(json.dumps(changed))
                before = self.files()
                self.assertNotEqual(self.submit(dossier).returncode, 0)
                self.assertEqual(self.files(), before)
                path.write_bytes(original)
        self.admit(dossier)
        self.permitted(self.permit())

    def worker_receipt(self, decision):
        return group_store.receipts_dir(self.repo) / (decision["originReceiptId"] + ".json")

    def test_SR_I_2_D5_uncertain_plan_at_permit(self):
        self.rules("planning-only-approval")
        decision = self.seed_pause(plan=True)
        original = self.dossier(decision, category="planning-only-approval", plan=True)
        self.admit(original)
        path = self.worker_receipt(decision)
        data = path.read_bytes()
        bad = json.loads(data)
        bad["standingFacts"]["decisionCategory"] = "uncertain-risk"
        path.write_text(json.dumps(bad))
        self.rejected_permit(self.permit(), {})
        path.write_bytes(data)
        # A rejected permit is terminal. Resubmit the same action with a fresh identity.
        good = self.dossier(decision, category="planning-only-approval", cid="control", plan=True)
        self.admit(good, "control")
        self.assertTrue(self.obj(self.permit("control"), "corrected plan permit")["permitted"])

    def test_SR_I_2_single_action_source_and_A8_dossier_refusals(self):
        self.rules(CATEGORY)
        dossier = self.dossier(self.seed_pause())
        for flag in ("--file", "--payload"):
            with self.subTest(flag=flag):
                before = self.files()
                self.assertNotEqual(self.submit(dossier, flag, self._wjson("external", {})).returncode, 0)
                self.assertEqual(self.files(), before)
        raw = dossier["availableOptions"][0]["action"]["command"]
        before = self.files()
        self.assertNotEqual(self.group("submit", "--file", self._wjson("raw", raw), "--no-send").returncode, 0)
        self.assertEqual(self.files(), before)
        cases = [dict(category=category) for category in (
            "general-decision", "uncertain-risk", "destructive-git-or-push", "production-release",
            "pr-auto-merge", "external-blocker-requires-human", "custom-category", "Product-Fork")]
        cases += [dict(effects=[effect]) for effect in (
            "human-credential", "separate-task", "pr-merge", "destructive", "production-release")]
        cases.append({"facts": {"isDestructive": True}})
        for changes in cases:
            with self.subTest(changes=changes):
                before = self.files()
                self.assertNotEqual(self.submit(dict(dossier, **changes)).returncode, 0)
                self.assertEqual(self.files(), before)
        self.admit(dossier)
        self.permitted(self.permit())

    def test_SR_I_5_A8_missing_revoked_corrupt_or_unwritable(self):
        rules = self.rules(CATEGORY)
        dossier = self.dossier(self.seed_pause())
        for cid, fault in (("missing", "missing"), ("revoked", "revoked"), ("corrupt", "corrupt"),
                           ("unsafe-audit", "unsafe-audit"), ("control", None)):
            candidate = deepcopy(dossier)
            candidate["availableOptions"][0]["action"]["command"]["commandId"] = cid
            self.rules(CATEGORY)
            self.admit(candidate, cid)
            with self.subTest(fault=fault):
                if fault == "missing":
                    rules.unlink()
                elif fault == "revoked":
                    self.obj(self.standing(*self.revoke_args(rules)), "revoke matching rule")
                elif fault == "corrupt":
                    rules.write_text("{")
                elif fault == "unsafe-audit":
                    destination = self.base / self.project_key / "standing-audit"
                    destination.parent.mkdir(mode=0o700, exist_ok=True)
                    destination.write_text("file blocks audit directory")
                if fault:
                    self.rejected_permit(self.permit(cid), self.receipts(), cid)
                else:
                    self.assertTrue(self.obj(self.permit(cid), "unobstructed permit")["permitted"])
                if fault == "unsafe-audit":
                    destination.unlink()

    def test_SR_I_17_D21_unsafe_permit_location_and_recovery(self):
        self.rules(CATEGORY)
        self.admit(self.dossier(self.seed_pause()))
        unsafe = self.repo / "session-state"
        external = self.tmp / "linked-state"
        external.mkdir(mode=0o700)
        (external / self.project_key).symlink_to(self.worker, target_is_directory=True)
        for path in (unsafe, external):
            with self.subTest(path=path.name):
                before = self.files()
                worker_paths = set(self.worker.rglob("*"))
                self.assertNotEqual(self.permit(env=dict(self.env, T3_AUTONOMOUS_STATE_DIR=str(path))).returncode, 0)
                self.assertFalse(unsafe.exists())
                self.assertEqual(set(self.worker.rglob("*")), worker_paths)
                self.assertEqual(self.files(), before)
                self.assertEqual(self.entry()["status"], "claimed")
        first = self.permitted(self.permit())
        retry = self.permitted(self.permit(env=dict(self.env, T3_AUTONOMOUS_STATE_DIR=str(unsafe))))
        self.assertEqual(retry["auditId"], first["auditId"])
        self.assertFalse(unsafe.exists())

    def test_SR_I_5_A7_A10_D24_lost_output_then_rotation_and_store_unavailable(self):
        rules = self.rules(CATEGORY)
        self.admit(self.dossier(self.seed_pause()))
        self.success(self.permit(), "commit permit before the caller loses its output")
        receipt, = [json.loads(data) for data in self.receipts().values()]
        self.obj(self.standing(*self.revoke_args(rules)), "revoke after permit")
        rules.write_text("{")
        self.rotate()
        self.obj(self.group("claim", *self.command_args()), "claim after rotation")
        again = self.permitted(self.permit())
        self.assertTrue(again["idempotent"])
        self.assertEqual(again["permitEpoch"], self.epoch)
        self.assertEqual((again["auditId"], again["ruleScope"], again["category"]),
                         (receipt["auditId"], "project", CATEGORY))
        self.assertEqual(len(self.receipts()), 1)

    def rotate(self):
        self.obj(self.group("bind-dispatcher", "--group", self.gid, "--dispatcher", "replacement",
                            "--rotate", "--dead-evidence", "Synthetic exit observation", "--no-send"),
                 "rotate Dispatcher epoch")
        self.epoch, self.dispatcher = 2, "replacement"

    def baseline_root(self):
        dest = self.tmp / "released"
        dest.mkdir()
        archive = subprocess.run(["git", "archive", BASELINE, "plugins/t3-workflow"],
                                 cwd=ROOT.parents[1], env=self.env, check=True, stdout=subprocess.PIPE).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as source:
            source.extractall(dest, filter="data")
        return dest / "plugins/t3-workflow"

    def test_SR_I_13_D8_baseline_claim_creates_no_legacy_permit(self):
        released = self.baseline_root()
        self.rules(CATEGORY)
        decision = self.seed_pause()
        for cid in ("queued", "committed", "rotated-queued", "rotated-committed"):
            self.obj(self.submit(self.dossier(decision, cid=cid)), "queue standing command for older Dispatcher")
        for cid in ("committed", "rotated-committed"):
            self.obj(self.group("claim", *self.command_args(cid)), "claim before committing")
            self.assertTrue(self.obj(self.permit(cid), "commit before version skew")["permitted"])
        for ids in (("queued", "committed"), ("rotated-queued", "rotated-committed")):
            for cid in ids:
                with self.subTest(epoch=self.epoch, command=cid):
                    args = self.command_args(cid)
                    self.obj(self.group("claim", *args, root=released), "released claim")
                    self.assertFalse(self.entry(cid).get("permitCommittedAt"))
                    self.assertFalse(self.entry(cid).get("permitEpoch"))
                    self.assertNotEqual(self.group("permit", *args, root=released).returncode, 0)
                    self.assertNotEqual(self.group("complete", *args, root=released).returncode, 0)
                    clean = self._wjson("released-clean-pr", dict(MERGE, headSha=self.base_sha))
                    check = self.group("verify-merge", *args, "--pr-observation", clean,
                                       "--no-send", root=released)
                    self.assertNotEqual(check.returncode, 0)
                    self.obj(self.group("complete", *args, "--status", "rejected", "--no-send",
                                        root=released), "released administrative rejection")
            if self.epoch == 1:
                self.rotate()

    def test_SR_I_8_D7_D19_A9_no_standing_merge_even_with_clean_pr(self):
        for repo in ("example/project", "foreign/project", "fork/project"):
            with self.subTest(repo=repo):
                command = self.command(op="pr.merge", expectedHeadSha=self.base_sha, taskId=TASK, prNumber=42,
                                       prUrl=f"https://github.com/{repo}/pull/42")
                action = {"kind": "group.command", "command": command, "payload": None}
                self.rules("pr-auto-merge", CATEGORY)
                before = self.files()
                self.assertNotEqual(self.submit(self.describe("pr-auto-merge", action)).returncode, 0)
                self.assertEqual(self.files(), before)
                self.assertNotEqual(self.auto("record-standing-decision", "--json",
                                             json.dumps(self.describe("pr-auto-merge", action)),
                                             "--dedupe-key", "merge").returncode, 0)
                self.assertEqual(self.files(), before)
        self.rules(CATEGORY)
        self.admit(self.dossier(self.seed_pause()))
        self.permitted(self.permit())

    def test_K4_retained_single_merge_gate_failures_and_clean_control(self):
        session = self.values(self.auto("enable", "--group", self.gid, "--target-ref", "refs/heads/main",
                                        "--coordinator", self.scope, "--target-branch", "main",
                                        "--allow-merge-targets", "main"))["SESSION_ID"]
        observation = dict(MERGE, headSha=self.base_sha)
        changes = {"prState": "closed", "isDraft": True, "hasMergeConflicts": True,
                   "baseBranch": "other", "targetBranchAllowed": False, "headSha": "0" * 40,
                   "codexReviewClean": False, "unresolvedThreads": 1, "blockingCommentsCount": 1,
                   "ciAllRequiredPassed": False, "prNumber": 43,
                   "prUrl": "https://github.com/example/other/pull/42"}
        for origin in ("user-confirmed", "autonomous-policy"):
            for n, (field, value) in enumerate([*changes.items(), (None, None)]):
                with self.subTest(origin=origin, field=field):
                    cid = f"{origin}-{n}"
                    cmd = self.command(cid, op="pr.merge", authSource=origin, expectedHeadSha=self.base_sha,
                                       taskId=TASK, prNumber=42, prUrl=MERGE["prUrl"])
                    if origin == "autonomous-policy":
                        cmd.update(autonomousSessionId=session, decisionAuditId="AD-001")
                    self.obj(self.group("submit", "--file", self._wjson("merge", cmd), "--no-send"),
                             "submit previously supported merge")
                    self.obj(self.group("claim", *self.command_args(cid)), "claim merge")
                    if origin == "autonomous-policy":
                        result = self.group("permit", *self.command_args(cid), "--session", session)
                        self.assertTrue(self.obj(result, "existing session permit")["permitted"])
                    obs = observation if field is None else dict(observation, **{field: value})
                    outcome = self.obj(self.group("verify-merge", *self.command_args(cid), "--no-send",
                                                  "--pr-observation", self._wjson("observation", obs)),
                                       "live merge gate")
                    self.assertEqual(outcome["allowed"], field is None)
                    self.assertEqual(outcome["action"], "merge" if field is None else "hold")
                    if field is not None:
                        self.assertFalse(outcome.get("hostArgs"))
        self.assertEqual(self.receipts(), {})

    def test_SR_I_4_D23_interrupted_receipt_projection(self):
        rules = self.rules(CATEGORY)
        self.admit(self.dossier(self.seed_pause()))
        target = group_store.group_path(self.repo, "refs/heads/main")
        wrapper = """
import os, runpy, sys
script, group_file, *args = sys.argv[1:]
replace = os.replace
def interrupt(source, destination, **kwargs):
    if os.fspath(destination) == group_file:
        os._exit(83)
    return replace(source, destination, **kwargs)
os.replace = interrupt
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""
        crashed = self.run_cli([sys.executable, "-B", "-c", wrapper, ROOT / "scripts/t3-flow.py",
                                target, "group", "permit", *self.command_args()])
        self.assertEqual(crashed.returncode, 83, crashed.stderr)
        receipt, = [json.loads(data) for data in self.receipts().values()]
        self.assertFalse(self.entry().get("standingPermit"))
        self.obj(self.standing(*self.revoke_args(rules)), "revoke after interruption")
        self.assert_projection(receipt["auditId"], "unconfirmed")
        self.rejected_permit(self.permit(), self.receipts())
        self.rules(CATEGORY)
        dossier = self.dossier(next(iter(self.record()["decisions"].values())), cid="control")
        self.admit(dossier, "control")
        grant = self.obj(self.permit("control"), "commit unobstructed control")
        self.assertTrue(grant["permitted"])
        self.assert_projection(grant["auditId"], "authorized")

    def assert_projection(self, audit_id, status):
        audit = self.obj(self.standing("audit", "show", "--audit-id", audit_id), "CLI audit projection")
        self.assertEqual(audit["status"], status)
        with subprocess.Popen([sys.executable, "-B", ROOT / "scripts/t3-autonomous-panel.py",
                               "serve", "--rules-only", "--repo", self.repo], env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as panel:
            try:
                self.assertTrue(select.select([panel.stdout], [], [], 5)[0], "panel publishes its URL")
                url = urlsplit(panel.stdout.readline().strip())
                self.assertEqual(url.hostname, "127.0.0.1")
                req = Request(f"http://{url.netloc}/api/state", headers={"X-Panel-Token": url.fragment})
                with urlopen(req, timeout=5) as response:
                    data = json.load(response)
                item, = [item for item in data["audits"]["items"] if item["auditId"] == audit_id]
                self.assertEqual(item["status"], status)
            finally:
                if panel.poll() is None:
                    panel.terminate()

    def test_SR_I_13_D8_released_resumes_interrupted_worker_pause(self):
        released = self.baseline_root()
        self.rules(CATEGORY)
        self.launch()
        _, meta = self.publish(INCIDENT, "interrupted")
        group_record = group_store.group_path(self.repo, "refs/heads/main")
        # The engine resolves the Git directory, and macOS temp paths contain a symlink.
        flow_record = self.task_lock().resolve().with_suffix(".json")
        wrapper = """
import os, runpy, sys
script, group_record, flow_record, *args = sys.argv[1:]
replace = os.replace
flow_committed = False
def interrupt(source, destination, **kwargs):
    global flow_committed
    path = os.fspath(destination)
    if flow_committed and path == group_record:
        os._exit(83)
    value = replace(source, destination, **kwargs)
    if path == flow_record:
        flow_committed = True
    return value
os.replace = interrupt
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""
        result = self.run_cli([sys.executable, "-B", "-c", wrapper, ROOT / "scripts/t3-flow.py",
                               group_record, flow_record, "group", *self.reconcile_args(meta)])
        self.assertEqual(result.returncode, 83, result.stderr)
        self.obj(self.group("reconcile", "--resume-convergence", "--group", self.gid, "--task", TASK,
                            "--dispatcher", self.dispatcher, "--epoch", "1", "--no-send", root=released),
                 "released code resumes the worker pause")
        decision, = self.record()["decisions"].values()
        self.assertEqual(decision["status"], "open")
        command = self.command(op="task.resolve", taskId=TASK, choice=INCIDENT["recommendation"],
                               decisionId=decision["decisionId"], authSource="user-confirmed")
        self.obj(self.group("submit", "--file", self._wjson("manual", command), "--no-send", root=released),
                 "released Dispatcher accepts ordinary human resolution")
        self.assertEqual(self.receipts(), {})

    def test_SR_I_8_D19_frozen_merge_is_refused_at_permit(self):
        self.rules(CATEGORY)
        decision = self.seed_pause()
        control = self.dossier(decision)
        self.admit(control)
        for n, repo in enumerate(("example/project", "foreign/project", "fork/project")):
            with self.subTest(repository=repo):
                cid = f"forged-merge-{n}"
                url = f"https://github.com/{repo}/pull/42"
                command = self.command(cid, op="pr.merge", taskId=TASK, expectedHeadSha=self.base_sha,
                                       prNumber=42, prUrl=url)
                action = {"kind": "group.command", "command": command, "payload": None}
                dossier = self.describe("pr-auto-merge", action)
                envelope = {"command": command, "payload": None, "decision": dossier}
                path = group_store.command_file_path(self.repo, self.gid, cid)
                path.write_text(json.dumps(envelope))
                path.chmod(0o600)
                entry = dict(self.entry(), commandId=cid, op="pr.merge", digest=digest(envelope),
                             decisionId=None)
                with group_store.group_transaction(self.repo, "refs/heads/main") as record:
                    record["commands"][cid] = entry
                self.rejected_permit(self.permit(cid), {}, cid)
                clean = dict(MERGE, headSha=self.base_sha, prUrl=url)
                gate = self.obj(self.group("verify-merge", *self.command_args(cid), "--no-send",
                                           "--pr-observation", self._wjson("clean-pr", clean)), "verify merge")
                self.assertFalse(gate["allowed"])
                self.assertFalse(gate.get("hostArgs"))
        self.permitted(self.permit())

    def contradictory_paths(self, *, first, second, at_permit):
        self.rules(CATEGORY)
        self.launch()
        event, initial = self.publish(INCIDENT, first)
        # A bound request can publish its normal result before the continuation settles it.
        incompatible = dict(INCIDENT, decisionCategory="p0-defect")
        if second is None:
            _, conflict = self.publish(incompatible, second)
        if first is None:
            self.consume_notify(event, initial, INCIDENT)
        else:
            self.reconcile(initial)
        decision, = self.record()["decisions"].values()
        dossier = self.dossier(decision)
        if at_permit:
            self.admit(dossier)
        if second is not None:
            _, conflict = self.publish(incompatible, second)
        self.assertEqual(initial["payloadDigest"], conflict["payloadDigest"])
        self.assertNotEqual(initial["receiptId"], conflict["receiptId"])
        path = group_store.receipts_dir(self.repo) / (conflict["receiptId"] + ".json")
        payload = json.loads(path.read_bytes())
        before = self.files()
        if at_permit:
            self.rejected_permit(self.permit(), {})
            dossier = self.dossier(decision, cid="control")
        else:
            self.assertNotEqual(self.submit(dossier).returncode, 0)
            self.assertEqual(self.files(), before)
        payload["standingFacts"]["decisionCategory"] = CATEGORY
        path.write_text(json.dumps(payload))
        cid = "control" if at_permit else "resolution"
        self.admit(dossier, cid)
        self.assertTrue(self.obj(self.permit(cid), "consistent receipt facts permit the decision")["permitted"])

    def test_SR_I_2_D6_normal_then_direct_contradiction_at_permit(self):
        self.contradictory_paths(first=None, second="later", at_permit=True)

    def test_SR_I_2_D6_direct_then_normal_contradiction_at_submit(self):
        self.contradictory_paths(first="first", second=None, at_permit=False)

    def test_SR_I_2_D6_two_direct_keys_contradiction_at_submit(self):
        self.contradictory_paths(first="first", second="second", at_permit=False)

    def test_K4_retained_worker_pause_can_still_be_resolved_manually(self):
        incident = {k: INCIDENT[k] for k in ("event", "summary", "options", "recommendation")}
        decision = self.pause(incident=incident)
        command = self.command(op="task.resolve", taskId=TASK, choice=decision["recommendation"],
                               decisionId=decision["decisionId"], authSource="user-confirmed")
        self.obj(self.group("submit", "--file", self._wjson("manual", command), "--no-send"),
                 "admit human decision without standing facts")
        self.obj(self.group("claim", *self.command_args()), "claim human decision")
        self.dispatch_resolution(decision["recommendation"])
        self.obj(self.group("complete", *self.command_args(), "--no-send"), "complete human decision")
        self.assertEqual(self.record()["decisions"][decision["decisionId"]]["status"], "resolved")
        self.assertEqual(self.receipts(), {})

    def test_SR_I_3_resolution_dossier_cannot_become_plan_or_stage_approval(self):
        self.rules(CATEGORY)
        dossier = self.dossier(self.seed_pause())
        for operation, extra in (("plan.approve", {}), ("stage.advance", {"stage": 2})):
            with self.subTest(operation=operation):
                altered = deepcopy(dossier)
                altered["availableOptions"][0]["action"]["command"].update(op=operation, **extra)
                before = self.files()
                self.assertNotEqual(self.submit(altered).returncode, 0)
                self.assertEqual(self.files(), before)
        self.admit(dossier)
        self.permitted(self.permit())
