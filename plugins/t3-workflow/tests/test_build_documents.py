import shutil

from build_output_support import BuildFixture, ROOT


class Documents(BuildFixture):
    def test_guides_name_the_new_steps(self):
        checks = {
            ROOT / "skills/t3-task-cleanup/SKILL.md": ("correct_receipt", "build-outputs"),
            ROOT / "skills/t3-branch-dispatcher/SKILL.md": ("correct_receipt",),
            ROOT / "references/communication.md": ("correct_receipt",),
            ROOT / "references/coordinator-cleanup.md": ("correct_receipt",),
            ROOT / "references/coordinator-templates.md": ("build-root",),
            ROOT / "README.md": ("disk-audit", "references/build-outputs.md"),
            ROOT / "README_CN.md": ("disk-audit", "references/build-outputs.md"),
            ROOT.parents[1] / "README.md": ("disk-audit",),
            ROOT.parents[1] / "README_CN.md": ("disk-audit",),
            ROOT.parents[1] / "docs/agent-architecture.md": ("buildOutputs",),
        }
        self.assertTrue("correct_receipt" in (ROOT / "skills/t3-task-cleanup/SKILL.md").read_text(),
                        "The cleanup skill must describe correct_receipt")
        for path, words in checks.items():
            with self.subTest(path=path):
                content = path.read_text()
                for word in words:
                    self.assertTrue(word in content, f"{path} lacks {word}")
        plugin = self.tmp / ROOT.name
        shutil.copytree(ROOT, plugin, ignore=shutil.ignore_patterns("__pycache__"))
        installer = ["bash", plugin / "scripts/install-skills.sh", "--target", self.tmp / "skills"]
        self.run_process(installer, self.repo)
        self.run_process([*installer, "--check"], self.repo)
        resources = [*sorted((plugin / "buildoutputs").glob("*.py")),
                     plugin / "communication/cleanup_correction.py", plugin / "references/build-outputs.md"]
        for path in resources:
            with self.subTest(resource=path.relative_to(plugin)):
                missing = path.with_suffix(".missing")
                path.rename(missing)
                try:
                    self.run_process([*installer, "--check"], self.repo, expected=2)
                finally:
                    missing.rename(path)
        self.run_process([*installer, "--uninstall"], self.repo)
