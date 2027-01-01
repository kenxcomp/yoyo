import json

from cleanup_targets_support import TARGETS, TargetFixture, fixture


class CleanupTargetsStandalone(TargetFixture):
    def test_prepare_freezes_identity_without_mutation_and_tip_movement_vetoes(self):
        """D4: a commit after prepare retains every selected target."""
        path = self.standalone()
        before = self.git_state(path)
        prepared = self.prepare(path, *TARGETS)
        self.assertEqual(prepared["mainRoot"], str(self.repo))
        self.assert_targets(path, before)
        operation = prepared["operationId"]
        journal = self.operation(operation)
        self.assertEqual((journal["entry"], journal["state"]), ("standalone", "open"))
        self.commit(path, "after-prepare.txt")
        self.finish_standalone(path)
        changed = self.git_state(path)
        answer = self.execute(operation)
        for target in TARGETS:
            self.assert_reason(answer, target, "local_tip_moved")
        self.assert_targets(path, changed)

    def test_workflow_owned_worktree_cannot_use_standalone_lane(self):
        """D4: both an unsettled group task and an active retirement retain their targets."""
        for retirement in (False, True):
            with self.subTest(retirement=retirement), fixture() as case:
                if retirement:
                    path = case.version1(state=True)
                    case.publish()
                    case.approve()
                else:
                    gid = case.unit()
                    path = case.member(gid, state=True)
                    case.publish()
                before = case.git_state(path)
                result = case.prepare(path, "remoteBranch")
                self.assertEqual([(row["disposition"], row["reason"]) for row in result["rows"]],
                                 [("keep", "owned_by_workflow")] * 3, result)
                case.assert_targets(path, before)

    def test_final_command_argv_can_run_outside_the_target_only(self):
        for retain in (False, True):
            with self.subTest(retain=retain), fixture() as case:
                path = case.standalone()
                prepared = case.prepare(path, *TARGETS)
                self.assertEqual(prepared["mainRoot"], str(case.repo))
                operation = prepared["operationId"]
                case.finish_standalone(path)
                if retain:
                    (path / "untracked").write_text("preserve")
                before = case.git_state(path)
                status = case.git("status", "--porcelain", at=path)
                disk = case.run_process(["df", "-h", "."], path)
                self.assertTrue(disk.strip())
                self.assertEqual(bool(status), retain)
                evidence = case.observe("--operation", operation)[0]
                refusal = case.target("run", "--operation", operation, "--evidence", evidence,
                                      cwd=path, status="refused")
                self.assertEqual(refusal["reason"], "inside_target")
                case.assert_targets(path, before)
                argv = [str(evidence) if arg == "{evidence}" else arg for arg in prepared["argv"]]
                answer = json.loads(case.run_process(argv, prepared["mainRoot"]))
                self.assertEqual(answer.get("status"), "finished", answer)
                self.assertEqual(answer["operationId"], operation)
                if retain:
                    for target in TARGETS:
                        case.assert_reason(answer, target, "untracked_changes")
                    case.assert_targets(path, before)
                else:
                    self.assertEqual([row["status"] for row in answer["rows"]], ["deleted"] * 3)
                    case.assert_targets(path, before, TARGETS)

    def test_missing_target_branch_retains_every_selected_target(self):
        path = self.tree("task")
        self.publish()
        self.host.add(self.invoker, worktreePath=str(path), branch="feat/task")
        before = self.git_state(path)
        entry = ("--worktree", path, "--thread", self.invoker)
        evidence, _ = self.observe(*entry)
        choice = self.file(self.saved_choice(*TARGETS))
        prepared = self.target("prepare", *entry, "--choice", choice, "--evidence", evidence, status="prepared")
        self.assertEqual([(row["disposition"], row["reason"]) for row in prepared["rows"]],
                         [("keep", "ownership_unproven")] * 3, prepared)
        self.assert_targets(path, before)
