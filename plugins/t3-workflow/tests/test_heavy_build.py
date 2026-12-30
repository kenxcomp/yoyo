"""Exercise heavy build policy through the same entries used by the harness."""
import json
import sys
import unittest

import stale_run_support as support


class HeavyFixture(support.GateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.xcode()

    def check(self, command, cwd=None):
        response = self.tg("check", "--json", "--command", command, cwd=cwd)
        return json.loads(response.stdout)

    def hook(self, command, cwd=None, script=None):
        request = json.dumps(dict(tool_name="Bash", tool_input={"command": command}, cwd=str(cwd or self.host_wt)))
        if script:
            result = support.existing.run_cmd([sys.executable, "-B", script, "hook", "--harness", "claude"],
                                              cwd or self.host_wt, env=self.env, input_text=request)
        else:
            result = self.tg("hook", "--harness", "claude", input_text=request)
        output = self.ok(result)
        root = script.parent.parent if script else support.ROOT
        return json.loads(output.replace(str(root), "@PLUGIN@"))

    def child(self):
        result = support.existing.run_cmd([
            "bash", support.existing.WF_STATE, "upsert-delegate", "--json", json.dumps(dict(
                role="blue", step="step2", generation=1, clientRequestId="child",
                hasWorktree=True, canonicalWorktreePath=str(self.unrelated_wt),
                terminalState="active", disposition="active")),
        ], self.host_wt, env=self.env)
        self.ok(result)
        self.assertEqual(json.loads(self.ok(self.tg("status", cwd=self.unrelated_wt)))["role"], "child-delegate")
        return self.unrelated_wt


class HeavyAdmission(HeavyFixture):
    def test_archive_and_release_forms_wait_for_the_final_gate(self):
        for command in (
            "xcodebuild archive", "xcodebuild -scheme archive build -configuration Release",
            "env OTHER=value xcrun xcodebuild -project archive build archive",
            "true && xcodebuild -exportArchive -archivePath Debug",
            "xcodebuild -scheme -list archive",
        ):
            with self.subTest(command=command):
                decision = self.hook(command).get("hookSpecificOutput", {})
                self.assertEqual(decision.get("permissionDecision"), "deny")
                checked = self.check(command)
                self.assertEqual(checked.get("code"), "TASK_FULL_FORBIDDEN_IN_STAGE")
        for argv in (("archive",), ("build", "-configuration", "Release")):
            with self.subTest(argv=argv):
                result = self.tg("run", "--", "xcodebuild", *argv)
                self.assertEqual(result.returncode, 42)
                for text in ("TASK_FULL_FORBIDDEN_IN_STAGE", "heavy build", "unlock-final", "run --", "grant-override"):
                    self.assertIn(text, result.stderr)
                self.assertFalse(self.xcode_log.exists())

    def test_release_components_and_configuration_spellings(self):
        for selection in ("Release", "reLEASE-Prod", "Release_AdHoc", "App Release", "App.Release"):
            for mode in ("-configuration '{}'", "-configuration='{}'", "CONFIGURATION='{}'"):
                with self.subTest(selection=selection, mode=mode):
                    command = f"xcodebuild BuIlD {mode.format(selection)}"
                    result = self.check(command)
                    self.assertEqual(result["tier"], "task-full")
                    self.assertEqual(result["heavyReason"], "xcode")
                    self.assertEqual(result["evidenceKind"], "build")
        free_names = ("Prerelease", "ReleaseCandidate", "AppStore", "Distribution", "Production", "Profile", "Beta")
        for selection in free_names:
            with self.subTest(selection=selection):
                self.assertTrue(self.check(f"xcodebuild build -configuration {selection}")["allowed"])
        for action in ("build-for-testing", "analyze", "docbuild", "install", ""):
            with self.subTest(action=action):
                result = self.check(f"xcodebuild {action} -configuration Release -configuration Debug")
                self.assertEqual(result["tier"], "task-full")
        test = self.check("xcodebuild test -configuration Release -only-testing:AppTests/testOne")
        self.assertIn(test["tier"], ("task-full", "repo-wide"))
        self.assertEqual(test["evidenceKind"], "verification")

    def test_lease_use_deduplication_and_override(self):
        self.ok(self.unlock("--max-runs", "2"))
        self.ok(self.tg("run", "--", "xcodebuild", "archive"))
        self.assertEqual(self.status()["lease"]["remainingRuns"], 1)
        raw = self.hook("xcodebuild build -configuration Release")
        decision = raw.get("hookSpecificOutput", {})
        self.assertEqual(decision.get("permissionDecision"), "deny")
        self.assertIn("FINAL_GATE_REQUIRES_MANAGED_RUN", decision["permissionDecisionReason"])
        repeat = self.check("xcodebuild archive")
        self.assertEqual(repeat.get("code"), "ALREADY_VERIFIED_FOR_HEAD")
        self.ok(self.override())
        self.ok(self.tg("run", "--", "xcodebuild", "archive"))
        self.assertEqual(self.xcode_log.read_text().splitlines(), ["archive", "archive"])

    def test_child_delegate_cannot_run_a_heavy_build(self):
        child = self.child()
        decision = self.hook("xcodebuild archive", child).get("hookSpecificOutput", {})
        self.assertEqual(decision.get("permissionDecision"), "deny")
        result = self.tg("run", "--", "xcodebuild", "archive", cwd=child)
        self.assertEqual(result.returncode, 42)
        for text in ("CHILD_DELEGATE_FOCUSED_ONLY", "heavy build", "host"):
            self.assertIn(text, result.stderr)
        self.assertFalse(self.xcode_log.exists())

    def test_trusted_exemption_is_unchanged_for_host_and_child(self):
        self.user_policy(allowCommands=["^xcodebuild archive$"])
        prior = support.baseline(self.tmp / "baseline") / "scripts/t3-test-gate.py"
        for repo in (self.host_wt, self.child()):
            with self.subTest(repo=repo):
                self.assertEqual(self.hook("xcodebuild archive", repo), self.hook("xcodebuild archive", repo, prior))
                self.assertTrue(self.check("xcodebuild archive", repo)["allowed"])

    def test_free_commands_stay_free(self):
        prior = support.baseline(self.tmp / "baseline") / "scripts/t3-test-gate.py"
        for command in ("xcodebuild -scheme archive build", "xcodebuild build -configuration Debug",
                        "xcodebuild -dry-run -configuration Release", "xcodebuild -resolvePackageDependencies",
                        "xcodebuild build-for-testing -configuration Debug",
                        "xcodebuild -showBuildSettings -configuration Release", "swift build", "cargo build --release",
                        "xcodebuild clean -configuration Release", "xcodebuild installsrc -configuration Release"):
            with self.subTest(command=command):
                hook = self.hook(command)
                self.assertEqual(hook, self.hook(command, script=prior))
                self.assertNotEqual(hook.get("hookSpecificOutput", {}).get("permissionDecision"), "deny")


class HeavyPolicy(HeavyFixture):
    def test_patterns_append_from_user_and_pinned_project(self):
        support.seed_policy(self, releaseBuildPatterns=["^echo project", "^echo overlap"])
        self.user_policy(default={"heavyBuildPatterns": ["^echo user", "^echo overlap"]},
                         projects={self.real_project_key: {"releaseBuildPatterns": ["^echo override"]}})
        for command, reason in (
            ("echo user", "heavy-pattern"), ("echo project", "release-pattern"),
            ("echo overlap", "release-pattern"), ("echo override", "release-pattern"),
        ):
            with self.subTest(command=command):
                result = self.check(command)
                self.assertEqual(result["tier"], "task-full")
                self.assertEqual(result["heavyReason"], reason)

    def test_heavy_floor_beats_focused_patterns_and_custom_runners(self):
        self.user_policy(heavyBuildPatterns=["^echo heavy", "^my-runner"], focusedPatterns=["^echo heavy"],
                         customRunners=[dict(name="fixture", commandPattern="^my-runner", focusFlags=["--case"],
                                             defaultWithoutFocus="repo-wide")])
        for command, kind in (("echo heavy", "build"), ("my-runner --case sample", "verification")):
            with self.subTest(command=command):
                result = self.check(command)
                self.assertEqual(result["tier"], "task-full")
                self.assertEqual(result["evidenceKind"], kind)

    def test_invalid_values_are_refused_like_the_other_lists(self):
        for field in ("heavyBuildPatterns", "releaseBuildPatterns"):
            for value in ("archive", ["["], [""], ["x" * 513], ["x"] * 65):
                with self.subTest(field=field, value=repr(value)[:50]):
                    policy = self.tmp / "invalid-policy.json"
                    policy.write_text(json.dumps({"v": 1, field: value}))
                    result = support.existing.run_cmd(
                        [sys.executable, "-B", support.existing.POLICY_CLI, "validate", "test-policy", policy],
                        self.host_wt, env=self.env,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(field, result.stderr)
                    self.assertNotIn("unknown", result.stderr.lower())
                    self.assertRegex(result.stderr, r"must be|invalid regex")

    def test_working_tree_cannot_change_the_pinned_policy(self):
        (self.host_wt / ".t3-test-policy.json").write_text(json.dumps({"v": 1, "allowCommands": ["^pytest$"]}))
        self.assertEqual(self.check("pytest")["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")

    def test_policy_without_the_new_keys_is_unchanged(self):
        self.assertEqual(self.check("echo suite-red")["code"], "TASK_FULL_FORBIDDEN_IN_STAGE")
        self.assertTrue(self.check("echo ordinary-build")["allowed"])
