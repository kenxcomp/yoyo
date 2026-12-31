from unittest.mock import patch

from cleanup_targets_support import BRANCH, HOSTED, REF, TARGETS, TargetFixture, fixture


class CleanupTargetsMutations(TargetFixture):
    def test_remote_absence_and_no_origin_are_distinct_skips(self):
        for absent_origin in (False, True):
            with self.subTest(no_origin=absent_origin), fixture() as case:
                path = case.standalone()
                if absent_origin:
                    case.git("remote", "remove", "origin")
                else:
                    case.git("update-ref", "-d", REF, at=case.bare)
                before = case.git_state(path)
                operation = case.prepare(path, *TARGETS)["operationId"]
                case.finish_standalone(path)
                answer = case.execute(operation)
                case.assert_reason(answer, "remoteBranch", "no_origin" if absent_origin else "already_absent",
                                   status="skipped")
                case.assert_targets(path, before, ("worktree", "localBranch"))

    def test_remote_deletion_preserves_tracking_ref_and_other_clone(self):
        path = self.standalone()
        clone = self.clone_origin()
        tracking_ref = f"refs/remotes/origin/{BRANCH}"
        before, tracked = self.git_state(path), self.git("rev-parse", tracking_ref)
        tracked_clone = self.git("rev-parse", tracking_ref, at=clone)
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        answer = self.execute(operation)
        self.assertEqual(answer["rows"][2]["status"], "deleted")
        self.assertIn("git fetch --prune", answer["rows"][2]["detail"])
        self.assert_targets(path, before, ("remoteBranch",))
        self.assertEqual(self.git("rev-parse", tracking_ref), tracked)
        self.assertEqual(self.git("rev-parse", tracking_ref, at=clone), tracked_clone)

    def test_local_ref_compare_and_symbolic_ref_races(self):
        """D8: a late symbolic ref never deletes the branch it points to."""
        for symbolic in (False, True):
            with self.subTest(symbolic=symbolic), fixture() as case:
                path = case.standalone()
                operation = case.prepare(path, "worktree", "localBranch")["operationId"]
                case.finish_standalone(path)
                initial = case.git_state(path)
                other_ref = "refs/heads/unrelated"
                case.git("update-ref", other_ref, initial[2])
                new_tip = case.git("rev-parse", "main")
                command = (("symbolic-ref", REF, other_ref) if symbolic else
                           ("update-ref", REF, new_tip, initial[2]))
                case.install_git_hook(f'if kind == "localBranch":\n    run("-C", {str(case.repo)!r}, *{command!r})')
                result = case.execute(operation)
                self.assertEqual(case.git("rev-parse", other_ref), initial[2])
                if symbolic and result["rows"][1]["status"] == "deleted":
                    self.assertEqual(case.git_state(path), (False, False, None, initial[3]))
                else:
                    case.assert_reason(result, "localBranch", "ownership_unproven" if symbolic else "local_tip_moved")
                    self.assertEqual(case.git_state(path), (False, False, initial[2] if symbolic else new_tip,
                                                           initial[3]))

    def test_server_lease_preserves_tip_from_second_clone(self):
        path = self.standalone()
        clone = self.clone_origin()
        self.git("switch", "-q", "-c", "racing", f"origin/{BRANCH}", at=clone)
        moved = self.commit(clone, "racing.txt")
        self.git("fetch", "-q", clone, "refs/heads/racing:refs/heads/racing", at=self.bare)
        before = self.git_state(path)
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        self.install_git_hook(f'''
if kind == "remoteBranch":
    assert "--force-with-lease={REF}:{before[3]}" in args
    run("-C", {str(self.bare)!r}, "update-ref", {REF!r}, {moved!r}, {before[3]!r})
''')
        result = self.execute(operation)
        self.assert_reason(result, "remoteBranch", "remote_tip_moved")
        self.assertEqual(self.git_state(path), (*before[:3], moved))
        self.assertEqual(self.mutations(), ["remoteBranch"])

    def test_origin_reroute_after_probe_cannot_redirect_deletion(self):
        """D8: the bound literal destination is checked again before the push."""
        path = self.standalone()
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        evidence, _ = self.observe("--operation", operation)
        before = self.git_state(path)
        alternate = self.tmp / "alternate.git"
        self.git("clone", "-q", "--bare", self.bare, alternate)
        self.install_git_hook(f'''
if "ls-remote" in args:
    probe = subprocess.run([git, *args])
    if probe.returncode == 0:
        run("-C", {str(self.repo)!r}, "config", "remote.origin.url", {str(alternate)!r})
    raise SystemExit(probe.returncode)
''')
        result = self.execute(operation, evidence=evidence)
        self.assertEqual(result["rows"][2]["status"], "retained")
        self.assertIn(result["rows"][2]["reason"], ("remote_destination_ambiguous", "confirmed_facts_changed"))
        self.assert_targets(path, before)
        self.assertEqual(self.git("rev-parse", REF, at=alternate), before[3])

    def test_ssh_transport_keeps_caller_command_and_strips_git_dir(self):
        """D13: a hosted read uses the provided transport even with caller-local Git variables."""
        path = self.standalone()
        self.configure_hosted()
        self.gh_results()
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        evidence, _ = self.observe("--operation", operation)
        before = self.git_state(path)
        foreign = self.new_repo("different-git-dir")
        self.transport_log.write_text("")
        with patch.dict("os.environ", GIT_DIR=str(foreign / ".git")):
            answer = self.execute(operation, evidence=evidence)
        self.assertEqual(answer["rows"][2]["status"], "deleted")
        self.assert_targets(path, before, ("remoteBranch",))
        transport = self.transport_log.read_text().splitlines()
        self.assertTrue(any("git-upload-pack" in line for line in transport), transport)
        self.assertTrue(any("git-receive-pack" in line for line in transport), transport)
        self.assertTrue(all(line.startswith("unset\t") for line in transport), transport)
        self.assertEqual(self.git("remote", "get-url", "origin"), HOSTED)

    def test_remote_hook_rejection_retains_branch(self):
        path = self.standalone()
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        hook = self.bare / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o700)
        before = self.git_state(path)
        self.assert_reason(self.execute(operation), "remoteBranch", "remote_rejected")
        self.assert_targets(path, before)

    def test_branch_checked_out_in_another_worktree_is_shared_veto(self):
        path = self.standalone()
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        second = self.tmp / "another-checkout"
        self.git("worktree", "add", "-q", "--force", second, BRANCH)
        before = self.git_state(path)
        result = self.execute(operation)
        self.assert_reason(result, "remoteBranch", "branch_checked_out")
        self.assert_targets(path, before)
        self.assertEqual(self.git("rev-parse", "HEAD", at=second), before[2])

    def test_network_calls_do_not_hold_strategy_group_retirement_or_executor_locks(self):
        path = self.standalone()
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        evidence, _ = self.observe("--operation", operation)
        before = self.git_state(path)
        probe = self.tmp / "locks-at-network.txt"
        self.install_git_hook(f'''
import fcntl
if "ls-remote" in args or kind == "remoteBranch":
    common = Path({str(self.repo / ".git")!r})
    roots = (common / "t3-project-groups-v1", common / "t3-flow-v1",
             common / "t3-coordinator-cleanup-v1", common / "t3-cleanup-targets-v1",
             Path(os.environ["HOME"]) / ".config/t3-workflow")
    with open({str(probe)!r}, "a") as log:
        print("probe", file=log)
        for root in roots:
            for lock in root.rglob("*.lock"):
                with lock.open("rb") as handle:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        print(lock.name, file=log)
''')
        result = self.execute(operation, evidence=evidence)
        self.assertEqual(result["rows"][2]["status"], "deleted")
        checks = probe.read_text().splitlines()
        self.assertGreaterEqual(len(checks), 2)
        self.assertEqual(set(checks), {"probe"})
        self.assert_targets(path, before, ("remoteBranch",))
