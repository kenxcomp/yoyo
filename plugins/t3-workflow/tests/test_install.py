"""Exercise all public installers without touching any installed skills or settings."""
import os
from pathlib import Path
from shutil import copytree, ignore_patterns
import subprocess
import tempfile
import unittest


PLUGINS = Path(__file__).resolve().parents[2]
NAMES = ("t3-workflow", "t3-tri-plan", "t3-cr-loop")


class Installation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.old = self.home / "旧目录"
        self.new = self.home / "new clone"
        self.settings = self.home / ".config/t3-workflow/model-settings.json"
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("preserve me")
        for name in NAMES:
            copytree(PLUGINS / name, self.old / name, ignore=ignore_patterns("__pycache__"))
        copytree(self.old, self.new)

    def install(self, source, plugin, *args, ok=True):
        script = source / plugin / "scripts/install-skills.sh"
        result = subprocess.run(["bash", script, *args], cwd=self.home, timeout=15,
                                env=dict(os.environ, HOME=str(self.home)), capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        self.assertEqual(self.settings.read_text(), "preserve me")
        return result.stdout + result.stderr

    def test_install_recheck_and_switch_source(self):
        for target in (self.home / ".agents/skills", self.home / ".claude/skills"):
            args = ["--target", target] if ".claude" in target.parts else []
            for name in NAMES:
                self.install(self.old, name, *args)
                self.install(self.old, name, *args, "--check")
                self.assertIn("WRONG SOURCE", self.install(self.new, name, *args, "--check", ok=False))
                self.install(self.new, name, *args, ok=False)
                self.install(self.new, name, *args, "--uninstall")
                self.install(self.old, name, *args, "--check")
                self.install(self.old, name, *args, "--uninstall")
                self.install(self.new, name, *args)
                self.install(self.new, name, *args, "--check")
            links = {p.name: p.lstat().st_ino for p in target.iterdir() if p.is_symlink()}
            expected = {p.parent.name for n in NAMES for p in (self.new / n / "skills").glob("*/SKILL.md")}
            self.assertEqual(set(links), expected)
            for name in NAMES:
                self.install(self.new, name, *args)
            self.assertEqual(links, {p.name: p.lstat().st_ino for p in target.iterdir()})

    def test_conflict_at_last_skill_never_installs_partial_set(self):
        project = self.home / "独立 project"
        target = project / ".agents/skills"
        target.mkdir(parents=True)
        for name, last in zip(NAMES, ("t3-model-settings", "t3-tri-plan", "t3-cr-loop-pr")):
            conflict = target / last
            conflict.mkdir()
            (conflict / "SKILL.md").write_text("user-owned")
            self.install(self.new, name, "--project", project, ok=False)
            self.install(self.new, name, "--project", project, "--check", ok=False)
            self.install(self.new, name, "--project", project, "--uninstall")
            self.assertEqual(list(target.iterdir()), [conflict])
            self.assertEqual((conflict / "SKILL.md").read_text(), "user-owned")
            conflict.rename(self.home / last)
            self.install(self.new, name, "--project", project)
            self.install(self.new, name, "--project", project, "--check")
            self.install(self.new, name, "--project", project, "--uninstall")

    def test_missing_runtime_resource_fails_check(self):
        for name, file in zip(NAMES, ("communication/cards.py", "scripts/lib/BlindReport.pm",
                                      "scripts/CRRound.pm")):
            self.install(self.new, name)
            (self.new / name / file).unlink()
            self.install(self.new, name, "--check", ok=False)
            self.install(self.new, name, "--uninstall")
