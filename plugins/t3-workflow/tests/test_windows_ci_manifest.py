"""Verify native Windows CI target manifest completeness and workflow integrity (I-101 / D10)."""
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from home_isolation import isolate_home
import windows_ci_manifest as manifest


class WindowsCiManifest(unittest.TestCase):
    def setUp(self):
        self.home = isolate_home(self, metrics=None)

    def test_windows_ci_target_manifest_completeness(self):
        # 1. Verify home isolation matches Path.home() and keeps T3_WORKFLOW_METRICS unset for file-backed opt-in.
        self.assertEqual(Path.home(), self.home)
        self.assertNotIn("T3_WORKFLOW_METRICS", os.environ)
        self.assertEqual(os.environ.get("USERPROFILE"), str(self.home))

        # 2. Verify zero listed native Windows test modules import fcntl at module top level,
        # and zero tests selected for win32 carry win32 skipIf decorators or skipTest() calls.
        self.assertEqual(manifest.check_no_top_level_fcntl(), [])
        self.assertEqual(manifest.check_no_win32_skipped_targets(), [])

        # 3. Verify every listed manifest target resolves with non-zero tests and zero load errors
        # on both current platform and win32 selection.
        suite, counts = manifest.build_suite()
        win32_suite, win32_counts = manifest.build_suite(platform="win32")
        self.assertGreater(suite.countTestCases(), 0)
        self.assertGreater(win32_suite.countTestCases(), 0)
        win32_ids = {t.id() for t in manifest._iter_tests(win32_suite)}
        self.assertFalse(
            any(tid.endswith(".test_posix_private_modes_and_symlink_rejection") for tid in win32_ids),
            "POSIX-only mode-bit test must be excluded on win32",
        )
        expected_modules = {
            "test_platform_compat_security",
            "test_platform_compat_locks",
            "test_platform_compat_process",
            "test_platform_compat_core",
            "test_platform_compat_unit",
            "test_run_diagnostics_unit",
            "test_cleanup_preferences_unit",
            "test_process_identity_native",
            "test_invocation_error_native",
            "test_preferences_native",
            "test_test_gate.ClassifierTests",
            "test_heavy_build_unit.Recognition",
            "test_heavy_build_unit.PolicyOrder",
            "test_heavy_build_unit.RunLimits",
            "test_heavy_build_unit.Evidence",
            "test_stale_run_unit.LeaseRules",
            "test_stale_run_unit.TimeLimits",
            "test_stale_run_unit.PauseSlots",
            "test_stale_run_unit.EndedLeader",
            "test_stale_run_unit.PlatformParsers",
            "test_stale_run_unit.Structure",
            "test_run_watchdog_unit.LimitSources",
            "test_run_watchdog_unit.Activity",
            "test_run_watchdog_unit.Report",
            "test_run_watchdog_unit.Supervision",
            "test_run_watchdog_unit.Publication",
            "test_run_watchdog_unit.Records",
            "test_run_watchdog_unit.Recovery",
            "test_run_watchdog_unit.Writers",
            "test_run_watchdog_unit.EndOfRun",
        }
        self.assertTrue(expected_modules <= set(counts), f"Missing targets: {expected_modules - set(counts)}")
        for target, count in counts.items():
            self.assertGreater(count, 0, f"Target {target} resolved 0 tests")

        # 4. Verify .github/workflows/windows-tests.yml exists and encodes required native Windows + POSIX CI contract.
        workflow_path = REPO_ROOT / ".github" / "workflows" / "windows-tests.yml"
        self.assertTrue(workflow_path.is_file(), f"Missing CI workflow: {workflow_path}")
        workflow_text = workflow_path.read_text(encoding="utf-8")
        for needle in (
            "workflow_dispatch:",
            "contents: read",
            "windows-latest",
            "pwsh",
            '"3.9"',
            '"3.13"',
            '$env:PYTHONPATH = ".;tests"',
            "tests/windows_ci_manifest.py",
            "--strict-no-skips",
            "ubuntu-latest",
            "macos-latest",
            "fetch-depth: 0",
            "install-skills.sh",
            "timeout-minutes:",
        ):
            self.assertIn(needle, workflow_text, f"Workflow missing required contract clause: {needle}")
