import json

from cleanup_targets_support import PROFILES, PreferenceFixture, profile


class CleanupPolicyCLI(PreferenceFixture):
    def test_read_set_override_clear_and_reset(self):
        task, coordinator = PROFILES
        view = self.read_cleanup()
        self.assertEqual(set(view["profiles"]), set(PROFILES))
        for name in PROFILES:
            self.assertEqual(view["profiles"][name]["status"], "not_configured")
        global_value = profile("worktree", "remoteBranch")
        project_value = profile("localBranch", remember=False)
        result = self.save_cleanup(global_value, view["revision"])
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = json.loads(result.stdout)
        self.assertEqual(saved["affected"], ["global"])
        self.assertEqual(saved["profiles"][task]["effective"], global_value)
        self.assertEqual(saved["profiles"][coordinator]["status"], "not_configured")
        result = self.save_cleanup(project_value, saved["revision"], scope="project")
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = json.loads(result.stdout)
        self.assertEqual(saved["affected"], ["project"])
        self.assertEqual(saved["profiles"][task]["effective"], project_value)
        self.assertEqual(saved["profiles"][task]["source"], "project")
        for _ in range(2):
            saved = self.policy_json("cleanup", "clear", "--scope", "project", "--profile", task,
                                     "--revision", saved["revision"])
            self.assertEqual(saved["affected"], ["project"])
            self.assertEqual(saved["profiles"][task]["effective"], global_value)
        result = self.save_cleanup(project_value, saved["revision"], scope="project")
        self.assertEqual(result.returncode, 0, result.stderr)
        reset = self.policy_json("cleanup", "reset", "--profile", task, "--revision",
                                 json.loads(result.stdout)["revision"])
        self.assertEqual(reset["affected"], ["global", "project"])
        self.assertEqual(reset["profiles"][task]["status"], "not_configured")

    def test_global_outside_git_and_invalid_scopes(self):
        task = PROFILES[0]
        view = self.read_cleanup("--profile", task, cwd=self.tmp)
        self.assertEqual(view["projectKey"], "")
        self.assertEqual(set(view["profiles"]), {task})
        result = self.save_cleanup(profile("remoteBranch"), view["revision"], cwd=self.tmp)
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = json.loads(result.stdout)
        before = self.strategy.read_bytes()
        for scope, code in (("project", 1), ("thread", 2), ("task", 2)):
            with self.subTest(scope=scope):
                refused = self.save_cleanup(profile(), saved["revision"], scope=scope, cwd=self.tmp)
                self.assertEqual(refused.returncode, code, refused.stderr)
                self.assertEqual(refused.stdout, "")
                self.assertEqual(self.strategy.read_bytes(), before)
        reset = self.policy_json("cleanup", "reset", "--profile", task, "--revision",
                                 saved["revision"], cwd=self.tmp)
        self.assertEqual(reset["affected"], ["global"])

    def test_stale_revision_preserves_document_bytes(self):
        view = self.read_cleanup()
        result = self.save_cleanup(profile("worktree"), view["revision"])
        self.assertEqual(result.returncode, 0, result.stderr)
        before = self.strategy.read_bytes()
        stale = self.save_cleanup(profile("remoteBranch"), view["revision"], scope="project")
        self.assertEqual(stale.returncode, 1, stale.stderr)
        self.assertEqual(stale.stdout, "")
        self.assertIn("strategy changed, reload before saving", stale.stderr)
        self.assertEqual(self.strategy.read_bytes(), before)
