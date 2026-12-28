import json
from pathlib import Path
import shlex

from visual_gate_support import BRANCH, ROOT, VisualFixture, VisualGroup
from visualgate import gate


class Hook(VisualFixture):
    def setUp(self):
        super().setUp()
        self.remote()

    def stale(self):
        self.standalone()
        self.install_contract()
        self.capture()
        self.judge()
        self.commit("screen.css")
        self.check("stale", "fingerprint_changed")

    def test_every_push_form_of_a_stale_gate_is_blocked(self):
        self.stale()
        path = shlex.quote(str(self.worker))
        relative = shlex.quote(self.worker.name)
        sha = self.head()
        for command, where in [
            ("git push origin HEAD", self.worker),
            ("git --no-optional-locks push origin HEAD", self.worker),
            (f"git -C {path} push origin HEAD", self.repo),
            (f"git -C .. -C {relative} push origin HEAD", self.worker),
            ("env git push origin HEAD", self.worker),
            ("bash -c 'git push origin HEAD'", self.worker),
            (f"(cd {path} && git push origin HEAD)", self.repo),
            (f"git push origin {sha}:refs/heads/{BRANCH}", self.worker),
        ]:
            with self.subTest(command=command):
                self.deny(command, at=where, reason="fingerprint_changed")
        # Git rejects -C after push, so only the refusal matters and not its code.
        misplaced = self.object(self.hook("git push -C ignored origin HEAD"))["hookSpecificOutput"]
        self.assertEqual(misplaced["permissionDecision"], "deny")
        self.success(self.wf("patch", body={"stage": "completed"}))
        self.deny("git push origin HEAD", reason="fingerprint_changed")
        self.allow("git push --dry-run origin HEAD")
        self.allow("git push -n origin HEAD")
        self.allow("git push origin :refs/heads/old")
        self.allow("git status")
        self.allow("git push origin HEAD", at=self.repo)

    def test_a_blocked_push_registers_no_build_output(self):
        self.stale()
        folder = self.home / "build-output"
        build = f"swift build --build-path {shlex.quote(str(folder))}"

        def paths():
            return [row["path"] for row in json.loads(self.statefile().read_text())["ownership"]["buildOutputs"]]
        self.deny(f"{build} && git push origin HEAD", reason="fingerprint_changed")
        self.assertEqual(paths(), [])
        self.allow(f"{build} && git push --dry-run origin HEAD")
        self.assertEqual(paths(), [str(folder.resolve())])
        self.check("stale", "fingerprint_changed")

    def test_bulk_and_configured_pushes_are_blocked(self):
        self.stale()
        for option in ("--all", "--branches", "--mirror", "--tags"):
            with self.subTest(option=option):
                self.deny(f"git push {option} origin", "push_bulk")
        for key, value in [("remote.origin.push", "refs/heads/*:refs/heads/*"),
                           ("remote.origin.mirror", "true"), ("push.default", "matching")]:
            with self.subTest(key=key):
                self.git("config", key, value)
                self.deny("git push origin", "push_bulk")
                self.git("config", "--unset", key)

    def test_configuration_of_another_remote_does_not_block(self):
        self.standalone()
        self.install_contract()
        self.capture()
        self.judge()
        explicit = f"{self.head()}:refs/heads/{BRANCH}"
        self.git("remote", "add", "backup", self.home / "origin.git")
        for key, value in [("remote.backup.mirror", "true"), ("remote.backup.push", "refs/heads/*:refs/heads/*")]:
            self.git("config", key, value)
        self.allow(f"git push origin {explicit}")
        self.allow(f"git push --repo=origin origin {explicit}")
        self.allow("git push origin")
        for command in (f"git push backup {explicit}", "git push backup", "git push",
                        f'git push "$REMOTE" {explicit}', f"git -c remote.origin.mirror=true push origin {explicit}"):
            with self.subTest(command=command):
                self.deny(command, "push_bulk")

    def test_inherited_git_dir_and_changed_directory(self):
        self.stale()
        private = shlex.quote(str(self.gitdir()))
        plain = shlex.quote(str(self.gitdir(self.repo)))
        direct = self.home / "independent"
        direct.mkdir()
        self.git("init", "-qb", "feat/independent", at=direct)
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--allow-empty", "-qm", "Independent fixture", at=direct)
        self.standalone(at=direct, expectedBaseSha=self.head(direct))
        for template in ("GIT_DIR={target} git push origin HEAD", "git --git-dir={target} push origin HEAD"):
            self.deny(template.format(target=shlex.quote(str(self.gitdir(direct)))), at=self.repo)
        for template in ("GIT_DIR={target} git push origin HEAD",
                         "export GIT_DIR={target}; git push origin HEAD",
                         "git --git-dir={target} push origin HEAD"):
            with self.subTest(template=template):
                self.deny(template.format(target=private), at=self.repo)
                self.allow(template.format(target=plain))
        for separator in (";", "&&"):
            self.deny(f"cd {shlex.quote(str(self.worker))} {separator} git push origin HEAD", at=self.repo)
            self.allow(f"cd {shlex.quote(str(self.repo))} {separator} git push origin HEAD")
        self.deny(f"git -C {shlex.quote(str(self.repo))} -C {shlex.quote(str(self.worker))}"
                  " push origin HEAD")

    def test_unresolved_destination_and_source(self):
        self.stale()
        for target in ('"$TARGET"', '"$(pwd)"', "'*'"):
            with self.subTest(target=target):
                command = f"git -C {target} push origin HEAD"
                self.deny(command, "push_destination_unresolved")
                self.allow(command, at=self.repo)
        for source in ('"$SHA":refs/heads/feat/x', "unresolvable:refs/heads/feat/x"):
            with self.subTest(source=source):
                self.deny(f"git push origin {source}", "push_source_unresolved")
                self.allow(f"git push origin {source}", at=self.repo)
        self.marker().write_text("{")
        self.deny("git push origin HEAD", reason="marker_invalid")

    def test_documented_forms(self):
        self.stale()
        self.capture(serial=2)
        self.judge(number=2)
        head = self.head()
        for options in ("", "--force-with-lease=refs/heads/feat/x:" + self.sha):
            with self.subTest(options=options):
                self.allow(f"git push {options} origin {head}:refs/heads/{BRANCH}")
                command = f'git push {options} origin "$SHA":refs/heads/"$BRANCH"'
                self.deny(command, "push_source_unresolved")
                reply = self.object(self.hook(command))["hookSpecificOutput"]["permissionDecisionReason"]
                self.assertIn("t3-visual-gate.py push", reply)
        pushed = self.visual("push", "--remote", "origin", "--commit", head, "--branch", BRANCH)
        self.assertTrue(pushed["pushed"])

    def test_child_worktrees(self):
        self.stale()
        registered = self.linked("registered")
        replay = self.linked("replay")
        self.success(self.workflow_child(registered, "upsert-delegate"))
        self.success(self.workflow_child(replay, "upsert-replay"))
        self.success(self.wf("patch", body={"mergeState": {"contractSha": self.head()}}))
        self.success(self.wf("upsert-delegate", body=dict(role="BLUE", step="implement", generation=2,
                                                         hasWorktree=True, clientRequestId="incoming",
                                                         terminalState="active", disposition="active")))
        unregistered = self.linked("unregistered")
        context = self.object(self.python(ROOT / "scripts/t3-test-gate.py", "status", at=unregistered))
        self.assertEqual(context["role"], "child-delegate")
        for child in (registered, replay, unregistered):
            self.deny("git push origin HEAD", at=child)
        self.statefile().unlink()
        for child in (registered, replay):
            self.deny("git push origin HEAD", at=child, reason="state_missing")


class Release(VisualFixture):
    def test_abandoned_tasks_release_other_branches(self):
        self.flow_start(direct=True)
        self.pause_flow(kind="failed")
        self.assert_release_after_reset(self, BRANCH)
        group = VisualGroup()
        self.addCleanup(group.doCleanups)
        group.setUp()
        group.obj(group.queue_launch(), "submit gated launch")
        group.prepare_launch()
        group.bind_launch()
        child = group.linked()
        group.success(group.workflow_child(child, "upsert-delegate"))
        group.obj(group.group("close", "--group", group.gid, "--lead", "L1", "--force",
                              "--reason", "Abandon gated task"), "force close group")
        self.assert_release_after_reset(group, "feat/task-1")
        group.deny("git push origin HEAD", at=child)

    def assert_release_after_reset(self, case, old_branch, new_branch="feat/unrelated"):
        case.success(case.wf("reset", "--confirm"))
        case.git("switch", "-qc", new_branch)
        case.check("not_required", "released")
        case.allow("git push origin HEAD")
        case.deny(f"git push origin {old_branch}:refs/heads/old")
        case.deny(f"git push origin HEAD:refs/heads/{old_branch}")
        case.git("checkout", "-q", "--detach", "HEAD")
        case.deny("git push origin HEAD")

    def test_leftover_child_stays_gated(self):
        self.standalone()
        child = self.linked()
        self.success(self.workflow_child(child, "upsert-delegate"))
        self.success(self.wf("reset", "--confirm"))
        self.git("switch", "-qc", "feat/unrelated")
        self.check("not_required", "released")
        self.deny("git push origin HEAD", at=child)
        self.standalone(required=False)
        self.check("invalid", "leftover_child", at=child)
        self.allow("git push origin HEAD")

    def test_same_branch_stays_gated_after_reset_and_init(self):
        self.standalone()
        self.success(self.wf("patch", body={"stage": "cleaned-up"}))
        self.deny("git push origin HEAD")
        self.standalone(required=False, force=True)
        self.check("missing", "contract_missing")
        self.success(self.wf("patch", body={"stage": "cleaned-up"}))
        self.success(self.wf("reset", "--confirm"))
        self.deny("git push origin HEAD", reason="state_missing")
        self.standalone(required=False)
        self.check("missing", "contract_missing")

    def test_archive_of_an_earlier_state_does_not_release(self):
        self.standalone()
        self.success(self.wf("reset", "--confirm"))
        self.standalone()
        self.statefile().unlink()
        self.git("switch", "-qc", "feat/unrelated")
        self.check("invalid", "state_missing")
        self.deny("git push origin HEAD", reason="state_missing")
        self.git("switch", "-q", BRANCH)
        self.standalone()
        self.assert_release_after_reset(self, BRANCH, "feat/next")

    def test_archive_of_an_earlier_binding_does_not_release(self):
        self.flow_start(direct=True)
        self.success(self.wf("reset", "--confirm"))
        gate.bind_marker(json.loads(self.flow_path().read_text()))
        self.git("switch", "-qc", "feat/unrelated")
        self.check("invalid", "state_missing")


class Command(VisualFixture):
    def test_direct_delivery_stops_before_the_push(self):
        remote = self.remote()
        self.standalone()
        self.install_contract()
        self.capture()
        self.judge()
        previous = self.head()
        self.git("push", "origin", f"{previous}:refs/heads/{BRANCH}")
        head = self.commit("screen.css")
        result = self.visual("push", "--remote", "origin", "--commit", head, "--branch", BRANCH,
                             reason="fingerprint_changed")
        self.assertFalse(result["pushed"])
        self.assertEqual(self.git("rev-parse", f"refs/heads/{BRANCH}", at=remote), previous)

    def test_exact_commit_branch_and_lease(self):
        remote = self.remote()
        self.standalone()
        self.install_contract()
        self.capture()
        self.judge()
        head = self.head()
        args = ("push", "--remote", "origin")
        destination = "refs/heads/feat/delivery"
        self.git("push", "origin", f"{head}:{destination}")
        self.commit("tests/test_ui.py")
        current = self.head()
        for commit, branch, extra, reason in [
            (head, "feat/delivery", (), "head_mismatch"),
            (current, "bad branch", (), "branch_invalid"),
            (current, "feat/delivery", ("--force-with-lease", destination), "lease_invalid"),
        ]:
            with self.subTest(reason=reason):
                self.visual(*args, "--commit", commit, "--branch", branch, *extra, reason=reason)
        (self.worker / "dirty").touch()
        self.visual(*args, "--commit", current, "--branch", "feat/delivery", reason="tree_dirty")
        (self.worker / "dirty").unlink()
        self.visual(*args, "--commit", current, "--branch", "feat/delivery",
                    "--force-with-lease", f"{destination}:{current}", reason="push_failed")
        self.assertEqual(self.git("rev-parse", destination, at=remote), head)
        result = self.visual(*args, "--commit", current, "--branch", "feat/delivery",
                             "--force-with-lease", f"{destination}:{head}")
        self.assertTrue(result["pushed"])
        self.assertEqual(self.git("rev-parse", destination, at=remote), current)


class Preserved(VisualFixture):
    def test_ungated_hook_equals_the_baseline(self):
        self.standalone(required=False)
        legacy = self.legacy()
        roots = [self.repo, self.linked("other")]
        for root in roots:
            selector = shlex.quote(str(root / ".git"))
            where = shlex.quote(str(root))
            commands = ["git push", "git push > output", "bash -c 'git push'",
                        f"git --git-dir={selector} push", f"GIT_DIR={selector} git push",
                        f"git --git-dir={selector} status",
                        f"git -C {shlex.quote(str(self.worker))} -C {where} status",
                        f"git -C {shlex.quote(str(self.worker))} -C {where} push origin HEAD"]
            for command, malformed in [*( (c, False) for c in commands), ("git push", True)]:
                with self.subTest(root=root, command=command, malformed=malformed):
                    previous, budget = self.audited_hook(legacy, command, malformed=malformed)
                    current, counts = self.audited_hook(self.plugin, command, malformed=malformed)
                    self.assertEqual(current, previous)
                    for amount, limit in zip(counts, budget):
                        self.assertLessEqual(amount, limit, (counts, budget))

    @property
    def plugin(self):
        return Path(__file__).resolve().parents[1]
