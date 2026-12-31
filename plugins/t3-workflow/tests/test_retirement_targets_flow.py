import os
import selectors
import subprocess

from cleanup_targets_support import LEAD, TARGETS, WORKER, fixture
from test_retirement_targets import RetirementTargetsFixture


class RetirementTargetsFlow(RetirementTargetsFixture):
    def walk_to_summary(self, result):
        for _ in range(20):
            answer = self.next(result)
            result = None
            self.assertNotEqual(answer["state"], "halt", answer)
            if answer["state"] == "wait":
                self.work()
                continue
            self.assertEqual(answer["state"], "action", answer)
            if answer["action"]["step"] == "deliver-summary":
                return self.with_summary(answer)
            result = self.perform(answer["action"])
        self.fail("Retirement did not reach its summary")

    def test_changed_tip_and_default_void_confirmation_with_retained_rows(self):
        """D9: changed bound facts after issue require another confirmation."""
        for moved_tip in (True, False):
            with self.subTest(moved_tip=moved_tip), fixture(RetirementTargetsFixture) as case:
                selection = TARGETS if moved_tip else ("remoteBranch",)
                path = case.setup_retirement(*selection)
                first = case.approve_targets()
                _, action = case.until_target()
                if moved_tip:
                    case.commit(path, "after-issue.txt")
                    reason = "local_tip_moved"
                else:
                    case.git("update-ref", "refs/heads/other-default", "refs/heads/main", at=case.bare)
                    case.git("symbolic-ref", "HEAD", "refs/heads/other-default", at=case.bare)
                    reason = "confirmed_facts_changed"
                before = case.git_state(path)
                answer = case.run_reclaim(action)
                for target in selection:
                    case.assert_reason(answer, target, reason)
                case.assert_targets(path, before)
                halted = case.next("ok")
                self.assertEqual((halted["state"], halted["reason"]), ("halt", "confirmation_void"), halted)
                self.assertIn({"subject": WORKER, "field": reason}, halted["changes"])
                self.assertEqual(case.state()["confirmationId"], first["confirmationId"])
                case.assert_targets(path, before)

    def test_retirement_lock_and_unreachable_origin_continue(self):
        for condition in ("locked", "unreachable"):
            with self.subTest(condition=condition), fixture(RetirementTargetsFixture) as case:
                path = case.setup_retirement(*TARGETS)
                confirmed = case.approve_targets()
                _, action = case.until_target()
                if condition == "locked":
                    case.git("worktree", "lock", "--reason", "confirmed worker became locked", path)
                else:
                    case.bare.rename(case.tmp / "saved-origin-path")
                    case.bare = case.tmp / "saved-origin-path"
                before = case.git_state(path)
                result = case.run_reclaim(action)
                if condition == "locked":
                    case.assert_reason(result, "worktree", "worktree_locked")
                    case.assert_reason(result, "localBranch", "worktree_retained")
                    self.assertEqual(result["rows"][2]["status"], "deleted")
                    case.assert_targets(path, before, ("remoteBranch",))
                else:
                    for name in TARGETS:
                        case.assert_reason(result, name, "remote_unreachable")
                    case.assert_targets(path, before)
                advanced = case.next("ok")
                self.assertNotEqual(advanced["state"], "halt", advanced)
                self.assertEqual(case.state()["confirmationId"], confirmed["confirmationId"])

    def test_target_branch_advancing_independently_does_not_void_confirmation(self):
        path = self.setup_retirement(*TARGETS)
        approved = self.approve_targets()
        _, action = self.until_target()
        before = self.git_state(path)
        clone = self.clone_origin()
        new_main = self.commit(clone, "unrelated-main.txt")
        self.git("fetch", "-q", clone, "+refs/heads/main:refs/heads/main", at=self.bare)
        self.git("fetch", "-q", self.bare, "refs/heads/main:refs/remotes/origin/main")
        self.assertEqual(self.git("rev-parse", "refs/remotes/origin/main"), new_main)
        result = self.run_reclaim(action)
        self.assertEqual([r["status"] for r in result["rows"]], ["deleted"] * 3)
        self.assert_targets(path, before, TARGETS)
        self.assertNotEqual(self.next("ok")["state"], "halt")
        self.assertEqual(self.state()["confirmationId"], approved["confirmationId"])

    def test_archive_reversal_new_run_and_already_archived_not_listed(self):
        for mode in ("unarchived", "newer-run", "already-archived"):
            with self.subTest(mode=mode), fixture(RetirementTargetsFixture) as case:
                path = case.setup_retirement(*TARGETS)
                before = case.git_state(path)
                if mode == "already-archived":
                    case.admit_settle(case.gid, path, payload={"worktreePath": str(path)})
                    job = case.start_settle(case.gid, "settle")
                    self.assertTrue(case.clean_worker(job)["gitStatusClean"])
                    case.end_settle(job)
                    case.archive_worker()
                    self.assertNotIn(WORKER, [item["threadId"] for item in case.host.list()])
                    plan = case.approve_targets()
                    self.assertNotIn("archive-worker", [item["step"] for item in plan["dryRun"]["actions"]])
                    _, action = case.until_target()
                    result = case.run_reclaim(action)
                    self.assertEqual([r["status"] for r in result["rows"]], ["deleted"] * 3)
                    case.assert_targets(path, before, TARGETS)
                else:
                    case.approve_targets()
                    _, action = case.until_target()
                    case.host.thread(WORKER)["archived"] = False
                    if mode == "newer-run":
                        case.host.message(WORKER, "A new run started")
                        case.host.finish(WORKER)
                        case.archive_worker()
                    result = case.run_reclaim(action)
                    for name in TARGETS:
                        case.assert_reason(result, name, "archive_unproven")
                    case.assert_targets(path, before)

    def test_multi_task_worker_requires_both_cleanup_proofs_before_reclaim(self):
        path = self.setup_retirement(*TARGETS)
        self.launch_record(self.gid, task="other-task", status="completed")
        before = self.git_state(path)
        plan = self.approve_targets()
        action_names = [(action["step"], action["subject"]) for action in plan["dryRun"]["actions"]]
        reclaim = action_names.index(("reclaim-targets", WORKER))
        self.assertEqual(action_names[reclaim - 1], ("archive-worker", WORKER))
        self.assertEqual(sum(step == "settle-task" for step, _ in action_names[:reclaim]), 2)
        steps, action = self.until_target()
        self.assertEqual(sum(step == "settle-task" for step, _ in steps), 2)
        self.assertTrue(self.host.thread(WORKER)["archived"])
        self.assert_targets(path, before)
        answer = self.run_reclaim(action)
        self.assertEqual([row["status"] for row in answer["rows"]], ["deleted"] * 3)
        self.assert_targets(path, before, TARGETS)

    def test_pause_then_retry_same_operation_on_a_new_action(self):
        path = self.setup_retirement(*TARGETS)
        self.approve_targets()
        _, action = self.until_target()
        before = self.git_state(path)
        directory = self.action_evidence(action)
        fifo = self.tmp / "executor-hold"
        os.mkfifo(fifo)
        hook = f'''
    if target.parent.name == "operations":
        rows = json.loads(Path(source).read_text())["targets"]
        if any(row["target"] == "worktree" and row["status"] in ("deleted", "skipped") for row in rows):
            print("paused", flush=True)
            with open({str(fifo)!r}) as channel:
                channel.read()
'''
        self.install_git_hook("")
        with self.replace_hook(hook), subprocess.Popen(self.action_argv(action, directory), cwd=self.repo,
                                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                       text=True) as running:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(running.stdout, selectors.EVENT_READ)
                    self.assertTrue(selector.select(timeout=45), "Executor did not pause")
                    self.assertEqual(running.stdout.readline().strip(), "paused")
                waiting = self.next()
                self.assertEqual((waiting["state"], waiting["reason"]), ("wait", "cleanup_running"), waiting)
                self.assert_targets(path, before, ("worktree",))
            finally:
                if running.poll() is None:
                    running.kill()
                running.communicate(timeout=5)
        operation = self.only_operation()
        self.assertEqual(self.operation(operation)["targets"][0]["status"], "attempting")
        self.host.message(LEAD, "Recover outstanding action")
        repeated = self.next()
        self.assertEqual(repeated["state"], "action", repeated)
        second = repeated["action"]
        self.assertNotEqual(second["id"], action["id"])
        original = self.run_reclaim(action, status="refused", directory=directory)
        self.assertEqual(original["reason"], "action_not_outstanding")
        answer = self.run_reclaim(second)
        self.assertEqual(answer["operationId"], operation)
        self.assert_targets(path, before, TARGETS)
        self.assertEqual(self.mutations(), list(TARGETS))
        summary = self.walk_to_summary("ok")
        rows = self.summary_rows(summary)
        self.assertIn(rows["worktree"]["status"], ("deleted", "skipped"))

    def only_operation(self):
        operations = list((self.repo / ".git/t3-cleanup-targets-v1/operations").glob("*.json"))
        self.assertEqual(len(operations), 1)
        return operations[0].stem

    def test_two_interruptions_require_new_confirmation_for_remaining_branches(self):
        """D10: a final result_unknown with a sealed attempt supplies absent-worktree provenance."""
        path = self.setup_retirement(*TARGETS)
        self.approve_targets()
        _, action = self.until_target()
        before = self.git_state(path)
        self.install_git_hook("")
        hook = '''
    if target.parent.name == "operations":
        rows = json.loads(Path(source).read_text())["targets"]
        if any(row["target"] == "worktree" and row["status"] in ("skipped", "deleted") for row in rows):
            os._exit(86)
'''
        for ordinal in (1, 2):
            directory = self.action_evidence(action)
            with self.replace_hook(hook):
                process = subprocess.run(self.action_argv(action, directory), cwd=self.repo, capture_output=True,
                                         text=True, timeout=55)
            self.assertEqual(process.returncode, 86, (process.stdout, process.stderr))
            self.assert_targets(path, before, ("worktree",))
            self.assertEqual(self.operation(self.only_operation())["targets"][0]["status"], "attempting")
            self.host.message(LEAD, f"Recover executor after interruption {ordinal}")
            following = self.next()
            if ordinal == 1:
                self.assertEqual((following["state"], following["action"]["step"]), ("action", "reclaim-targets"))
                action = following["action"]
            else:
                self.assertEqual((following["state"], following["reason"]), ("halt", "result_unknown"), following)
        self.assertEqual(self.mutations(), ["worktree"])
        plan = self.target_preflight()
        self.assertEqual(self.display_rows(plan)["worktree"]["reason"], "already_absent")
        self.assert_targets(path, before, ("worktree",))
        self.show(plan)
        self.host.say(plan["code"])
        self.assertTrue(self.target_confirm(plan)["confirmed"])
        _, action = self.until_target()
        answer = self.run_reclaim(action)
        self.assertEqual([r["status"] for r in answer["rows"][1:]], ["deleted", "deleted"])
        self.assert_targets(path, before, TARGETS)
        self.assertEqual(self.mutations(), list(TARGETS))
        summary = self.walk_to_summary("ok")
        self.assertEqual(self.summary_rows(summary)["worktree"]["attribution"], "unknown")

    def test_manual_removal_without_attempt_voids_and_never_reclaims_branches(self):
        """D10: absence alone supplies no authority for a branch mutation."""
        path = self.setup_retirement(*TARGETS)
        self.approve_targets()
        _, action = self.until_target()
        before = self.git_state(path)
        self.git("worktree", "remove", "--", path)
        self.assert_targets(path, before, ("worktree",))
        result = self.run_reclaim(action)
        self.assert_reason(result, "worktree", "confirmed_facts_changed")
        self.assert_targets(path, before, ("worktree",))
        following = self.next("ok")
        self.assertEqual((following["state"], following["reason"]), ("halt", "confirmation_void"), following)
        fresh = self.target_preflight(verdict=None)
        rows = self.display_rows(fresh)
        for target in ("localBranch", "remoteBranch"):
            self.assertEqual(rows[target]["reason"], "ownership_unproven", rows[target])
        self.assert_targets(path, before, ("worktree",))

    def test_retirement_after_settlement_removed_only_worktree(self):
        path = self.setup_retirement(*TARGETS)
        before = self.git_state(path)
        self.admit_settle(self.gid, path, "worktree")
        self.settle_without_completing(self.gid)
        self.archive_worker()
        settled = self.settle_executor(self.gid)
        self.assertEqual(settled["rows"][0]["status"], "deleted")
        self.group_flow(self.gid, "complete", "settle", "--status", "completed", "--no-send")
        self.assert_targets(path, before, ("worktree",))
        plan = self.approve_targets()
        row = self.display_rows(plan)["worktree"]
        self.assertEqual(row["reason"], "already_absent")
        self.assert_targets(path, before, ("worktree",))
        _, action = self.until_target()
        result = self.run_reclaim(action)
        self.assertEqual([r["status"] for r in result["rows"][1:]], ["deleted", "deleted"])
        self.assert_targets(path, before, TARGETS)

    def test_refused_reclaim_does_not_consume_outstanding_targets(self):
        path = self.setup_retirement(*TARGETS)
        self.approve_targets()
        _, action = self.until_target()
        before = self.git_state(path)
        refused = self.next("refused")
        self.assertEqual((refused["state"], refused["reason"]), ("halt", "action_refused"), refused)
        stale = self.run_reclaim(action, status="refused", directory=self.new_evidence())
        self.assertEqual(stale["reason"], "action_not_outstanding")
        self.assert_targets(path, before)
