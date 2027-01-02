"""Exercise pre-execution evidence through the native Python API."""
import hashlib
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from home_isolation import isolate_home
from platform_compat import is_symlink_or_reparse_point
from policy import invocation_error


class NativeInvocationEvidence(unittest.TestCase):
    def setUp(self):
        self.home = isolate_home(self)

    def test_pre_exec_evidence_analyzer_distinguishes_spawn_and_started_tests(self):
        # 1. ENOENT -> positive preExecUsageRejected
        ev_enoent = invocation_error.analyze_pre_exec_evidence(
            "", "No such file", exit_code=127, duration_ms=5, spawn_failure_kind="exec-not-found"
        )
        self.assertTrue(ev_enoent["preExecUsageRejected"])

        # 2. PermissionError / OSError -> rejected
        ev_perm = invocation_error.analyze_pre_exec_evidence(
            "", "Permission denied", exit_code=126, duration_ms=5, spawn_failure_kind="exec-permission"
        )
        self.assertFalse(ev_perm["preExecUsageRejected"])

        # 3. Started tests + usage text in stderr -> rejected!
        ev_started = invocation_error.analyze_pre_exec_evidence(
            "collected 42 items\ntest_a.py FAILED", "usage: pytest --bad-flag", exit_code=2, duration_ms=500
        )
        self.assertFalse(ev_started["preExecUsageRejected"])

        # 4. Pre-exec unrecognized arguments with zero test start -> accepted for matching runner
        ev_cli = invocation_error.analyze_pre_exec_evidence(
            "", "pytest: error: unrecognized arguments: --bogus-flag", exit_code=2, duration_ms=120,
            runner="pytest",
        )
        self.assertTrue(ev_cli["preExecUsageRejected"])

    def test_detect_runner(self):
        for argv, expected in (
            (["pytest", "tests/test_a.py"], "pytest"),
            (["python", "-m", "unittest"], "unittest"),
            (["python", "-m", "pytest"], "pytest"),
            (["cargo", "test"], "cargo"),
            (["custom-runner", "test"], "wrapper"),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(invocation_error.detect_runner(exec_argv=argv), expected)

    def test_verify_legacy_evidence_file_rejects_linked_leaf(self):
        evidence = self.home / "usage.txt"
        raw = b"pytest: error: unrecognized arguments: --bad-flag\n"
        evidence.write_bytes(raw)
        options = dict(exit_code=2, duration_ms=100, runner="pytest")
        verify = invocation_error.verify_legacy_evidence_file
        self.assertEqual(verify(evidence, **options), hashlib.sha256(raw).hexdigest())
        alias = self.home / "alias.txt"
        created_junction = False
        try:
            alias.symlink_to(evidence)
        except OSError as exc:
            if sys.platform != "win32" or getattr(exc, "winerror", None) != 1314:
                raise
            subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(self.home)],
                check=True,
                capture_output=True,
                timeout=10,
            )
            created_junction = True
        try:
            self.assertTrue(is_symlink_or_reparse_point(alias))
            with self.assertRaisesRegex(ValueError, "LEGACY_EVIDENCE_INVALID"):
                verify(alias, **options)
            if created_junction:
                with patch.object(invocation_error, "is_symlink_or_reparse_point", return_value=True):
                    with self.assertRaisesRegex(ValueError, "LEGACY_EVIDENCE_INVALID"):
                        verify(evidence, **options)
        finally:
            if created_junction:
                alias.rmdir()
            else:
                alias.unlink(missing_ok=True)
