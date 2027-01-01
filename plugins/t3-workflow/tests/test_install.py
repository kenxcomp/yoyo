"""Exercise all public installers without touching any installed skills or settings."""
import os
from pathlib import Path
from shutil import copytree, ignore_patterns
import subprocess
import tempfile
import unittest

from home_isolation import isolate_home


PLUGINS = Path(__file__).resolve().parents[2]
NAMES = ("t3-workflow", "t3-tri-plan", "t3-cr-loop")


class Installation(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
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
        for name, last in zip(NAMES, ("t3-insights", "t3-tri-plan", "t3-cr-loop-pr")):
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

    def test_missing_cross_repo_runtime_resource_fails_check(self):
        name = "t3-workflow"
        files = (
            "scripts/t3-cross-repo.py",
            "references/cross-repo.md",
            *(f"crossrepo/{module}.py" for module in
              ("__init__", "host", "discovery", "payload", "routes", "guard")),
        )
        self.install(self.new, name)
        self.install(self.new, name, "--check")
        for file in files:
            with self.subTest(file=file):
                resource = self.new / name / file
                self.assertTrue(resource.is_file(), f"Missing runtime resource {file}")
                backup = resource.rename(self.home / resource.name)
                try:
                    self.assertIn(file, self.install(self.new, name, "--check", ok=False))
                finally:
                    backup.rename(resource)

    def test_missing_runtime_resource_fails_check(self):
        # Whole packages, so a module added later cannot be left out of the installer list.
        packages = [("t3-workflow", str(p.relative_to(PLUGINS / "t3-workflow")))
                    for pattern in ("standing/*.py", "autonomous_audit/*.py", "autonomous_audit/web/*", "webpanel/*.py",
                                    "sidebar/*.py", "retirement/*.py", "inquiry/*.py", "kerrigan/*.py", "buildoutputs/*.py",
                                    "visualgate/*.py", "nativebridge/*.py", "wip/*.py", "autonomous/*.py", "cleanup_targets/*.py")
                    for p in sorted((PLUGINS / "t3-workflow").glob(pattern))]
        self.assertTrue(packages)
        packages += [("t3-workflow", "scripts/t3-peer-inquiry.py"), ("t3-workflow", "references/peer-inquiry.md"),
                     ("t3-workflow", "scripts/t3-kerrigan.py"), ("t3-workflow", "references/kerrigan.md"),
                     ("t3-workflow", "scripts/t3-native-bridge.py"), ("t3-workflow", "references/native-ui-bridge.md")]
        packages += [("t3-workflow", f) for f in ("scripts/t3-visual-gate.py", "policy/push_guard.py", "references/visual-gate.md",
                                                  "references/visual-judge.schema.json")]
        packages += [("t3-workflow", f"policy/{name}.py") for name in (
            "heavy_build", "build_evidence", "process_identity", "stale_run", "pause_fence")]
        for name, file in (
            *packages,
            ("t3-workflow", "scripts/t3-sidebar.py"),
            ("t3-workflow", "references/sidebar.md"),
            ("t3-workflow", "scripts/t3-coordinator-cleanup.py"),
            ("t3-workflow", "references/coordinator-cleanup.md"),
            ("t3-workflow", "references/cleanup-targets.md"),
            ("t3-workflow", "scripts/t3-cleanup-targets.py"),
            ("t3-workflow", "communication/cleanup_admission.py"),
            ("t3-workflow", "communication/human_evidence.py"),
            ("t3-workflow", "scripts/t3-standing.py"),
            ("t3-workflow", "scripts/t3-standing-lib.sh"),
            ("t3-workflow", "scripts/t3-autonomous-panel.py"),
            ("t3-workflow", "scripts/t3-autonomous-patrol.py"),
            ("t3-workflow", "references/autonomous-mode-protocol.md"),
            ("t3-workflow", "references/autonomous-state.schema.json"),
            ("t3-workflow", "references/standing-rules.md"),
            ("t3-workflow", "references/standing-dossier.schema.json"),
            ("t3-workflow", "references/standing-rules.schema.json"),
            ("t3-workflow", "references/standing-audit.schema.json"),
            ("t3-workflow", "references/autonomous-confirmation.schema.json"),
            ("t3-cr-loop", "scripts/cr-standing.sh"),
            ("t3-workflow", "policy/standard.py"),
            ("t3-workflow", "policy/shadow.py"),
            ("t3-workflow", "observability/scope.py"),
            ("t3-workflow", "observability/cleanup.py"),
            ("t3-workflow", "policy/test_gate.py"),
            ("t3-workflow", "scripts/t3-test-gate.py"),
            ("t3-workflow", "references/test-policy.schema.json"),
            ("t3-workflow", "recommendations/evidence.py"),
            ("t3-workflow", "model-settings/web/profiles.js"),
            ("t3-workflow", "model-settings/web/ui-mode.js"),
            ("t3-workflow", "references/quality-event.schema.json"),
            ("t3-workflow", "communication/cards.py"),
            ("t3-workflow", "communication/group_store.py"),
            ("t3-workflow", "communication/groups.py"),
            ("t3-workflow", "communication/group_receipts.py"),
            ("t3-workflow", "communication/group_commands.py"),
            ("t3-workflow", "communication/group_cli.py"),
            ("t3-workflow", "model-settings/downgrade.py"),
            ("t3-workflow", "references/legacy-coordinator.md"),
            ("t3-workflow", "references/requirement-interview.md"),
            ("t3-workflow", "references/group-command.schema.json"),
            ("t3-workflow", "references/group-notification.schema.json"),
            ("t3-workflow", "references/group-cleanup-receipt.schema.json"),
            ("t3-workflow", "scripts/t3-insights.py"),
            ("t3-workflow", "scripts/t3-retry.py"),
            ("t3-workflow", "retry/store.py"),
            ("t3-workflow", "observability/insights.py"),
            ("t3-workflow", "observability/comparisons.py"),
            ("t3-workflow", "observability/review_evidence.py"),
            ("t3-workflow", "references/insights.md"),
            ("t3-workflow", "references/model-calibration.md"),
            ("t3-tri-plan", "scripts/lib/BlindReport.pm"),
            ("t3-cr-loop", "scripts/CRRound.pm"),
            ("t3-cr-loop", "scripts/CRSeverity.pm"),
            ("t3-cr-loop", "scripts/t3-cr-observe.py"),
            ("t3-tri-plan", "scripts/lib/TriContribution.pm"),
            ("t3-tri-plan", "scripts/lib/TriReviewBudget.pm"),
            ("t3-tri-plan", "scripts/lib/TriVerification.pm"),
            ("t3-workflow", "scripts/t3-contribution.py"),
            ("t3-workflow", "scripts/t3-reporting-guard.py"),
            ("t3-workflow", "policy/invocation_error.py"),
            ("t3-workflow", "policy/stop_debt.py"),
            ("t3-workflow", "policy/stop_guard.py"),
            ("t3-workflow", "policy/hook_installer.py"),
            ("t3-workflow", "communication/cleanup_correction.py"),
            ("t3-workflow", "references/build-outputs.md"),
            ("t3-workflow", "communication/continuation.py"),
            ("t3-workflow", "communication/reconcile.py"),
            ("t3-workflow", "communication/settlement.py"),
            ("t3-workflow", "communication/transport.py"),
            ("t3-workflow", "communication/drift.py"),
            ("t3-workflow", "communication/kenotex_signal.py"),
            ("t3-workflow", "communication/watchdog.py"),
            ("t3-workflow", "communication/host_response.py"),
            ("t3-workflow", "communication/lead_evidence.py"),
            ("t3-workflow", "communication/lead_followup.py"),
            ("t3-workflow", "communication/lead_rotate.py"),
            ("t3-workflow", "communication/lead_turns.py"),
            ("t3-workflow", "references/watchdog-template.md"),
        ):
            with self.subTest(plugin=name, file=file):
                self.install(self.new, name)
                resource = self.new / name / file
                backup = resource.rename(self.home / resource.name)
                try:
                    self.assertIn(file, self.install(self.new, name, "--check", ok=False))
                    self.install(self.new, name, "--uninstall")
                    self.assertIn(file, self.install(self.new, name, ok=False))
                    self.assertEqual(list((self.home / ".agents/skills").iterdir()), [])
                finally:
                    backup.rename(resource)

    def test_independent_reporting_hooks_install_check_uninstall_preserves_skills_and_third_party(self):
        import json
        # Seed a third-party hook in all 3 harnesses
        configs = {
            "claude": self.home / ".claude/settings.json",
            "codex": self.home / ".codex/hooks.json",
            "antigravity": self.home / ".gemini/config/hooks.json",
        }
        for h, path in configs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            entry = {"command": "echo third-party"} if h == "antigravity" else {
                "hooks": [{"type": "command", "command": "echo third-party"}]
            }
            path.write_text(json.dumps({"hooks": {"Stop": [entry]}}))

        # Install skills + test-gate hooks + reporting hooks
        self.install(self.new, "t3-workflow", "--with-hooks")
        self.install(self.new, "t3-workflow", "--check", "--with-hooks")

        # C3 & C4: Antigravity uses named top-level object coexisting with yoyo-t3-test-gate;
        # PreInvocation & Stop use flat handler arrays (no "hooks" wrapper), PostToolUse uses grouped matcher+hooks;
        # and every installed reporting hook command has timeout:10 + fail-open [ -f ... ] || exit 0 guard!
        ag_data = json.loads(configs["antigravity"].read_text())
        self.assertIn("yoyo-t3-test-gate", ag_data)
        self.assertIn("yoyo-t3-reporting-guard", ag_data)
        ag_rep = ag_data["yoyo-t3-reporting-guard"]
        self.assertTrue(ag_rep["enabled"])
        for ev_k in ("PreInvocation", "Stop"):
            h_item = ag_rep[ev_k][0]
            self.assertNotIn("hooks", h_item)
            self.assertEqual(h_item["type"], "command")
            self.assertEqual(h_item["timeout"], 10)
            self.assertIn("|| exit 0;", h_item["command"])
        pt_grp = ag_rep["PostToolUse"][0]
        self.assertEqual(pt_grp["matcher"], "run_command")
        self.assertEqual(pt_grp["hooks"][0]["type"], "command")
        self.assertEqual(pt_grp["hooks"][0]["timeout"], 10)
        self.assertIn("|| exit 0;", pt_grp["hooks"][0]["command"])
        # Verify installed command actually fails open (exit 0) if the script path is deleted!
        claude_data = json.loads(configs["claude"].read_text())
        stop_cmd = [
            h["command"]
            for grp in claude_data["hooks"]["Stop"]
            for h in grp.get("hooks", [])
            if "t3-reporting-guard.py" in h.get("command", "")
        ][0]
        guard_script = self.new / "t3-workflow/scripts/t3-reporting-guard.py"
        guard_bak = self.home / "guard.bak"
        guard_script.rename(guard_bak)
        try:
            res_missing = subprocess.run(["sh", "-c", stop_cmd], input="{}", text=True, capture_output=True, timeout=5)
            self.assertEqual(res_missing.returncode, 0, res_missing.stderr)
        finally:
            guard_bak.rename(guard_script)

        # Uninstall ONLY reporting hooks (--hooks-only --reporting-hooks): skills & test-gate & 3rd-party MUST stay!
        self.install(self.new, "t3-workflow", "--uninstall", "--hooks-only", "--reporting-hooks")
        self.install(self.new, "t3-workflow", "--check", "--test-gate-hooks")
        self.install(self.new, "t3-workflow", "--check", "--hooks-only", "--reporting-hooks", ok=False)
        for h, path in configs.items():
            txt = path.read_text()
            self.assertIn("echo third-party", txt)
            self.assertIn("t3-test-gate.py", txt)
            self.assertNotIn("t3-reporting-guard.py", txt)
            if h == "antigravity":
                self.assertNotIn("yoyo-t3-reporting-guard", json.loads(txt))
