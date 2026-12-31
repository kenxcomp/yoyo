import re

from cleanup_targets_support import ROOT, SCRIPTS, PreferenceFixture

REFERENCE = "references/cleanup-targets.md"
SKILLS = ("t3-task-cleanup", "t3-coordinator-cleanup", "t3-branch-coordinator", "t3-branch-dispatcher")


class CleanupTargetsDocuments(PreferenceFixture):
    def help(self, script, *commands):
        return self.run_process(["python3", "-B", SCRIPTS / script, *commands, "--help"], self.repo)

    def test_documented_cleanup_commands_and_options_exist(self):
        target_commands = {
            "prompt": ("--workflow", "--thread", "--group", "--task", "--retirement", "--worktree"),
            "choose": ("--prompt", "--thread", "--answer"),
            "observe": ("--group", "--task", "--command", "--worktree", "--thread", "--target-branch",
                        "--retirement", "--action", "--operation", "--evidence"),
            "plan": ("--group", "--task", "--choice", "--evidence"),
            "prepare": ("--worktree", "--thread", "--choice", "--evidence", "--target-branch"),
            "run": ("--group", "--command", "--operation", "--retirement", "--action", "--evidence"),
            "resume": ("--operation", "--evidence"),
        }
        policy_commands = {
            "read": ("--repo", "--profile"),
            "set": ("--repo", "--profile", "--scope", "--value", "--revision"),
            "clear": ("--repo", "--profile", "--scope", "--revision"),
            "reset": ("--repo", "--profile", "--revision"),
        }
        help_text = self.help("t3-cleanup-targets.py")
        for command in target_commands:
            self.assertRegex(help_text, rf"\b{command}\b")
        for command, options in target_commands.items():
            with self.subTest(command=command):
                usage = self.help("t3-cleanup-targets.py", command)
                for option in options:
                    self.assertIn(option, usage)
        for command, options in policy_commands.items():
            with self.subTest(management=command):
                usage = self.help("t3-policy.py", "cleanup", command)
                for option in options:
                    self.assertIn(option, usage)
        for command in ("scope", "collect", "preflight", "confirm", "next", "status", "check-inputs"):
            with self.subTest(retirement=command):
                usage = self.help("t3-coordinator-cleanup.py", command)
                self.assertEqual("--targets" in usage, command in ("scope", "collect", "preflight", "confirm"))

    def test_shared_reference_links_and_no_blanket_prohibition(self):
        for skill in SKILLS:
            with self.subTest(skill=skill):
                text = (ROOT / "skills" / skill / "SKILL.md").read_text()
                self.assertNotRegex(text, r"(?mi)^\s*-?\s*Never delete the Coordinator's checkout, "
                                          r"a Worker's own worktree or its task branch\.\s*$")
                self.assertNotRegex(text, r"(?mi)^\s*-?\s*Never remove the host's own active worktree\.\s*$")
                self.assertIn(REFERENCE, text)
        for name in ("coordinator-cleanup", "communication", "policy", "coordinator-templates"):
            with self.subTest(reference=name):
                text = (ROOT / "references" / f"{name}.md").read_text()
                self.assertIn("cleanup-targets.md", text)
        reference = ROOT / REFERENCE
        self.assertTrue(reference.is_file(), reference.name)
        text = reference.read_text()
        for token in ("dontAskAgain", "cleanupTargets", "--evidence", "--choice", "--targets",
                      "reclaim-targets", "{evidence}", "resume", "evidence_needed", "mustInclude"):
            self.assertIn(token, text)

    def test_readmes_disclose_selection_and_retirement_confirmation(self):
        for folder in (ROOT, ROOT.parent.parent):
            for name, expected in (
                ("README.md", (r"\bworktree", r"\blocal\b",
                               r"\bremote\b", r"\bconfirm")),
                ("README_CN.md", ("工作树", "本地", "远程分支", "确认")),
            ):
                with self.subTest(readme=(folder / name).relative_to(ROOT.parent.parent)):
                    text = (folder / name).read_text()
                    for term in expected:
                        self.assertRegex(text, re.compile(term, re.IGNORECASE))

    def test_dispatcher_recovery_and_standalone_final_command_are_documented(self):
        dispatcher = (ROOT / "skills/t3-branch-dispatcher/SKILL.md").read_text()
        self.assertIn("cleanup-targets.md", dispatcher)
        self.assertRegex(dispatcher, r"\b(?:archive|archived)\b[\s\S]+?\b(?:executor|reclaim)")
        self.assertRegex(dispatcher, r"(?is)resume.{0,450}milestone|milestone.{0,450}resume")
        standalone = (ROOT / "skills/t3-task-cleanup/SKILL.md").read_text()
        reference = (ROOT / REFERENCE).read_text()
        self.assertIn("cleanup-targets.md", standalone)
        joined = standalone + "\n" + reference
        self.assertIn("MAIN_ROOT", joined)
        self.assertRegex(joined, r"(?is)(?:final|last)\s+(?:shell\s+)?(?:invocation|command)")
        self.assertIn("df -h .", joined)
        self.assertRegex(joined, r"(?is)close\s+or\s+archive[^.]{0,50}\bthread")
