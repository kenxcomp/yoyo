from copy import deepcopy
import json
import shlex

from cleanup_targets_support import LEAD, TARGETS, TASK, WORKER, TargetFixture, fixture
from sidebar_support import DISPATCHER, REMOTE


class CleanupTargetsSettlement(TargetFixture):
    def group_target(self, *, state=True):
        gid = self.unit()
        path = self.member(gid, state=state)
        self.publish()
        return gid, path

    def test_saved_selection_is_frozen_on_submit_and_replay(self):
        gid, path = self.group_target()
        before = self.git_state(path)
        choice = self.saved_choice("worktree", "localBranch")
        evidence, _ = self.observe("--group", gid, "--task", TASK)
        planned = self.target("plan", "--group", gid, "--task", TASK, "--choice", self.file(choice),
                              "--evidence", evidence, status="planned")
        payload = {"worktreePath": str(path), "cleanupTargets": planned["cleanupTargets"]}
        self.assertTrue(self.admit_settle(gid, path, payload=payload)["submitted"])
        frozen = self.repo / ".git/t3-project-groups-v1/commands" / f"{gid}-settle.json"
        frozen_bytes = frozen.read_bytes()
        self.saved_choice("remoteBranch")
        self.admit_settle(gid, path, payload=payload)
        self.assertEqual(frozen.read_bytes(), frozen_bytes)
        self.settle_without_completing(gid)
        self.archive_worker()
        result = self.settle_executor(gid)
        self.assert_rows(result, {"worktree": ("deleted", None), "localBranch": ("deleted", None),
                                  "remoteBranch": ("retained", "not_selected")})
        self.assert_targets(path, before, ("worktree", "localBranch"))

    def test_malformed_and_unbound_admissions_publish_nothing(self):
        gid, path = self.group_target()
        valid = self.payload(path, "remoteBranch")
        before = self.git_state(path)
        for number, (reason, key, value) in enumerate((
            ("choice_invalid", "version", True),
            ("choice_invalid", "workflow", "coordinatorCleanup"),
            ("choice_invalid", "targets", {"worktree": 1, "localBranch": False, "remoteBranch": True}),
            ("identity_invalid", "identity", None),
            ("identity_mismatch", "identity", {**valid["cleanupTargets"]["identity"], "expectedHeadSha": "0" * 40}),
            ("profile_changed", "profile", {"scope": "global", "digest": "0" * 64}),
            ("selection_unknown", "profile", None),
        )):
            with self.subTest(reason=reason, key=key, value=value):
                broken = deepcopy(valid)
                broken["cleanupTargets"][key] = value
                if reason == "selection_unknown":
                    broken["cleanupTargets"].update(source="user", selection={"id": "cleanup-selection-deadbeef0000",
                                                                               "digest": "0" * 64})
                self.assert_submit_refused(gid, f"refused-{number}", broken, reason)
                self.assert_targets(path, before)

    def test_selection_mismatch_subject_consumption_and_autonomous_refusal(self):
        """D3: the sealed flags and subject are required, even with a plausible payload."""
        gid, path = self.group_target()
        other = self.member(gid, task="other", worker="other-worker", state=True)
        prompt = self.target("prompt", "--workflow", "taskCleanup", "--thread", LEAD, "--group", gid,
                             "--task", TASK, status="prompt")
        selected = self.target("choose", "--prompt", prompt["promptId"], "--thread", LEAD, "--answer",
                               self.file({"channel": "native", "promptId": prompt["promptId"], "threadId": LEAD,
                                          "question": prompt["text"]["en"], "options": prompt["labels"]["en"],
                                          "selected": prompt["labels"]["en"][:1], "answered": True}), status="sealed")
        payload = self.payload(path, choice=selected["choice"])
        changed = deepcopy(payload)
        changed["cleanupTargets"]["targets"]["remoteBranch"] = True
        before = self.git_state(path)
        self.assert_submit_refused(gid, "changed", changed, "selection_mismatch")
        other_payload = deepcopy(payload)
        other_payload["worktreePath"] = str(other)
        other_payload["cleanupTargets"]["identity"].update(
            worktreePath=str(other), taskBranch="feat/other", expectedHeadSha=self.git("rev-parse", "HEAD", at=other))
        self.assert_submit_refused(gid, "other", other_payload, "selection_subject", taskId="other",
                                   workerThreadId="other-worker")
        session = self.session(gid)
        autonomous = {"authSource": "autonomous-policy", "autonomousSessionId": session, "decisionAuditId": "AD-701"}
        self.assert_submit_refused(gid, "autonomous", payload, "source_refused", **autonomous)
        self.assertTrue(self.admit_settle(gid, path, payload=payload)["submitted"])
        self.assert_submit_refused(gid, "reused", payload, "selection_consumed")
        self.assert_targets(path, before)

    def test_autonomous_saved_and_retirement_owned_admissions(self):
        gid, path = self.group_target()
        payload = self.payload(path, "remoteBranch")
        before = self.git_state(path)
        self.assert_submit_refused(gid, "lead-owned", {**payload, "archiveBy": "lead",
                                   "inputDigest": self.retire("check-inputs", "--expect", "0" * 64, at=path)["digest"]},
                                   "retirement_owned")
        session = self.session(gid)
        saved = self.admit_settle(gid, path, payload=payload, authSource="autonomous-policy",
                                 autonomousSessionId=session, decisionAuditId="AD-701")
        self.assertTrue(saved["submitted"], saved)
        self.assert_targets(path, before)

    def test_absent_and_retirement_owned_fields_grant_no_authority(self):
        for retirement in (False, True):
            with self.subTest(retirement=retirement), fixture() as case:
                gid = case.unit()
                path = case.member(gid, state=True)
                case.publish()
                before = case.git_state(path)
                payload = {"worktreePath": str(path)}
                if retirement:
                    payload["archiveBy"] = "lead"
                case.admit_settle(gid, path, payload=payload)
                case.settle_without_completing(gid)
                case.archive_worker()
                result = case.settle_executor(gid, status="no_targets", evidence=case.new_evidence())
                self.assertEqual(result, {"status": "no_targets", "operationId": None, "rows": []})
                case.assert_targets(path, before)

    def test_post_submission_commit_cannot_be_reclaimed(self):
        """D4: cleanup runs against the submitted SHA even after another local commit."""
        gid, path = self.group_target()
        self.admit_settle(gid, path, *TARGETS, payload=self.payload(path, *TARGETS))
        self.commit(path, "after-submit.txt")
        # Ordinary settlement has no retirement input digest gate.
        job = self.start_settle(gid, "settle")
        self.workflow_state("patch", "--json", json.dumps({"stage": "cleaned-up"}), at=path)
        receipt = self.flow("group", "cleanup-receipt", "--group", gid, "--command", "settle",
                            "--thread", WORKER, "--no-send", "--file", self.file({
                                "worktreePath": str(path), "gitStatusClean": True, "removedWorktrees": [],
                                "deletedBranches": [], "diskFreeSummary": "80 GiB free"}))
        self.run_process(shlex.split(receipt["delivery"]["ackCommand"]), self.repo)
        self.host.finish(WORKER)
        self.end_settle(job)
        self.archive_worker()
        before = self.git_state(path)
        result = self.settle_executor(gid)
        for name in TARGETS:
            self.assert_reason(result, name, "local_tip_moved")
        self.assert_targets(path, before)

    def test_missing_archive_newer_run_and_unarchive_retain_targets(self):
        """D7: a fresh archive must cover the settled Worker run."""
        for mode in ("missing", "newer-run", "unarchived"):
            with self.subTest(mode=mode), fixture() as case:
                gid = case.unit()
                path = case.member(gid, state=True)
                case.publish()
                before = case.git_state(path)
                case.admit_settle(gid, path, "remoteBranch")
                case.settle_without_completing(gid)
                if mode != "missing":
                    case.archive_worker()
                    if mode == "unarchived":
                        case.host.thread(WORKER)["archived"] = False
                    else:
                        case.host.thread(WORKER)["archived"] = False
                        case.host.message(WORKER, "New work after archive")
                        case.host.finish(WORKER)
                        case.host.thread(WORKER)["archived"] = True
                answer = case.settle_executor(gid)
                case.assert_reason(answer, "remoteBranch", "archive_unproven")
                case.assert_targets(path, before)
                self.assertTrue(case.record(gid)["tasks"][TASK]["cleanupIntent"]["settled"])

    def test_resume_after_two_interruptions_and_completed_group_command(self):
        """D7/D16: archive recovery and executor repetition leave the committed group record intact."""
        gid, path = self.group_target()
        before = self.git_state(path)
        self.admit_settle(gid, path, *TARGETS)
        self.settle_without_completing(gid)
        self.archive_worker()
        directory, _ = self.observe("--group", gid, "--command", "settle")
        self.install_git_hook("")
        interrupt = '''
    if target.parent.name == "operations":
        rows = json.loads(Path(source).read_text())["targets"]
        if any(r["target"] == "worktree" and r["status"] in ("deleted", "skipped") for r in rows):
            os._exit(86)
'''
        with self.replace_hook(interrupt):
            result = self.target_process("run", "--group", gid, "--command", "settle", "--evidence", directory)
            self.assertEqual(result.returncode, 86, result.stderr)
            self.assert_targets(path, before, ("worktree",))
            operations = list((self.repo / ".git/t3-cleanup-targets-v1/operations").glob("*.json"))
            self.assertEqual(len(operations), 1)
            operation = operations[0].stem
            self.assertEqual(self.operation(operation)["targets"][0]["status"], "attempting")
            result = self.target_process("resume", "--operation", operation, "--evidence", directory)
            self.assertEqual(result.returncode, 86, result.stderr)
            self.assert_targets(path, before, ("worktree",))
            self.assertEqual(self.operation(operation)["targets"][0]["status"], "attempting")
        self.group_flow(gid, "complete", "settle", "--status", "completed", "--no-send")
        summary = (f"Unresolved: worktree, localBranch, remoteBranch. "
                   f"Resume with t3-cleanup-targets.py resume --operation {operation} --evidence <directory>")
        notification = self.flow("group", "notify", "--dispatcher", DISPATCHER, "--no-send", "--file",
                                 self.file({"version": 1, "groupId": gid, "epoch": 1, "taskId": TASK,
                                            "commandId": "settle", "notificationId": "settled-targets-unresolved",
                                            "kind": "milestone", "terminal": True, "summary": summary}))
        messages = [entry["hostCall"]["args"]["message"] for entry in notification["delivery"]["fallback"]]
        self.assertTrue(any(operation in message and "--operation" in message for message in messages), notification)
        group_before = self.group_file(gid).read_bytes()
        answer = self.execute(operation, command="resume")
        self.assertEqual(answer["operationId"], operation)
        self.assertEqual([r["status"] for r in answer["rows"][1:]], ["deleted", "deleted"])
        self.assert_targets(path, before, TARGETS)
        self.assertEqual(self.mutations(), list(TARGETS))
        self.assertEqual(self.group_file(gid).read_bytes(), group_before)

    def test_linked_and_cross_repository_lanes_do_not_publish_target_authority(self):
        for environment in (REMOTE, "local"):
            with self.subTest(environment=environment), fixture() as case:
                gid = case.unit()
                _, path = case.declared_member(gid, environment=environment)
                choice = case.saved_choice("remoteBranch")
                before = case.group_file(gid).read_bytes()
                registered = case.git("worktree", "list", "--porcelain", at=path) if environment == "local" else None
                response = case.target("plan", "--group", gid, "--task", TASK, "--choice", case.file(choice),
                                       "--evidence", case.new_evidence(), status="planned")
                self.assertIsNone(response["cleanupTargets"])
                self.assertEqual([(r["disposition"], r["reason"]) for r in response["rows"]],
                                 [("keep", "linked_machine")] * 3)
                self.assertEqual(case.group_file(gid).read_bytes(), before)
                if registered is not None:
                    self.assertEqual(case.git("worktree", "list", "--porcelain", at=path), registered)

    def test_legacy_standing_rule_cannot_authorize_settlement(self):
        gid, path = self.group_target()
        before = self.git_state(path)
        answer = self.submit_target_payload(gid, "standing", {"worktreePath": str(path)}, authSource="standing-rule")
        self.assertNotEqual(answer.returncode, 0, answer.stdout)
        self.assertIn("standing rule never authorizes task.settle", answer.stderr)
        self.assertNotIn("standing", self.record(gid)["commands"])
        self.assert_targets(path, before)

    def test_system_refresh_cannot_authorize_cleanup_targets(self):
        gid, path = self.group_target()
        before = self.git_state(path)
        group = self.group_file(gid)
        record = group.read_bytes()
        result = self.submit_target_payload(gid, "refresh", self.payload(path, "remoteBranch"),
                                            authSource="system-refresh")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(group.read_bytes(), record)
        self.assert_targets(path, before)
