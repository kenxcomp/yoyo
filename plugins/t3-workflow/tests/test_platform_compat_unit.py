"""Blue unit tests for platform_compat primitives and adopted module boundaries."""
import ast
import errno
import itertools
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest
from unittest import mock

from home_isolation import isolate_home
import platform_compat
from platform_compat import (
    FORCE_SIGNAL,
    GRACEFUL_SIGNAL,
    LockBusyError,
    PortableSignal,
    WIN32_PROC,
    Win32AceInfo,
    Win32SecurityInfo,
    WindowsObserveFacts,
    acquire_file_lock,
    atomic_write_bytes,
    build_windows_command_line,
    ensure_anchor_dir,
    ensure_private_dir,
    evaluate_win32_security,
    evaluate_windows_observation,
    executable_basename,
    format_win32_group_identity,
    format_win32_proc_identity,
    is_apple_tooling_supported,
    is_broken_pipe_error,
    is_force_signal,
    is_graceful_signal,
    is_linux,
    is_macos,
    is_posix,
    is_symlink_or_reparse_point,
    is_windows,
    normalize_executable_name,
    open_checked_lock_file,
    parse_win32_group_identity,
    publish_immutable_bytes,
    read_checked_bytes,
    release_file_lock,
    resolve_windows_executable,
    signal_name,
    windows_unverified_run_guidance,
)
from platform_compat.locks import _atomic_replace_with_retry
from platform_compat.security import (
    ACCESS_ALLOWED_ACE_TYPE,
    ACCESS_DENIED_ACE_TYPE,
    DELETE,
    FILE_READ_DATA,
    FILE_WRITE_DATA,
    GENERIC_ALL,
    GENERIC_READ,
    GENERIC_WRITE,
    SID_ADMINISTRATORS,
    SID_OWNER_RIGHTS,
    SID_SYSTEM,
    WRITE_DAC,
    WRITE_OWNER,
)
from policy import heavy_build, invocation_error, pause_fence, process_identity, stale_run, test_gate

ROOT = Path(__file__).resolve().parent.parent


class PlatformCompatUnitBase(unittest.TestCase):
    """Isolated base class calling isolate_home first in setUp."""

    def setUp(self):
        self.home = isolate_home(self)
        self.tmp = Path(tempfile.mkdtemp(dir=self.home))


class PlatformInfoUnitTests(PlatformCompatUnitBase):
    def test_platform_predicates_and_apple_gate(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(os, "name", "nt"):
            self.assertTrue(is_windows())
            self.assertFalse(is_macos())
            self.assertFalse(is_linux())
            self.assertFalse(is_posix())
            self.assertFalse(is_apple_tooling_supported())
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(os, "name", "posix"):
            self.assertFalse(is_windows())
            self.assertTrue(is_macos())
            self.assertFalse(is_linux())
            self.assertTrue(is_posix())
            self.assertTrue(is_apple_tooling_supported())
        with mock.patch.object(sys, "platform", "linux"), mock.patch.object(os, "name", "posix"):
            self.assertFalse(is_windows())
            self.assertFalse(is_macos())
            self.assertTrue(is_linux())
            self.assertTrue(is_posix())
            self.assertFalse(is_apple_tooling_supported())

    def test_executable_basename_and_normalization(self):
        self.assertEqual(executable_basename(r"C:\Python312\python.exe"), "python.exe")
        self.assertEqual(executable_basename("/usr/local/bin/pytest"), "pytest")
        self.assertEqual(executable_basename(r"C:\Program Files\Tools/pytest.CMD"), "pytest.CMD")
        self.assertEqual(executable_basename("C:xcodebuild.exe"), "xcodebuild.exe")
        self.assertEqual(executable_basename("/usr/bin/"), "bin")
        self.assertEqual(executable_basename(""), "")
        self.assertEqual(executable_basename(None), "")

        self.assertEqual(normalize_executable_name(r"C:\Python312\python.exe"), "python")
        self.assertEqual(normalize_executable_name(r"C:\Python312\Python3.12.EXE"), "python3.12")
        self.assertEqual(normalize_executable_name(r"C:\Tools\pytest.CMD"), "pytest")
        self.assertEqual(normalize_executable_name(r"C:\Tools\run.bat"), "run")
        self.assertEqual(normalize_executable_name(r"C:\Tools\pytest.exe", strip_extensions=False), "pytest.exe")
        self.assertEqual(normalize_executable_name("/usr/bin/py.test"), "py.test")
        self.assertEqual(normalize_executable_name(".exe"), ".exe")

    def test_broken_pipe_classification(self):
        self.assertTrue(is_broken_pipe_error(BrokenPipeError()))
        self.assertTrue(is_broken_pipe_error(OSError(errno.EPIPE, "broken pipe")))
        win_109 = OSError("pipe ended")
        win_109.winerror = 109
        win_232 = OSError("pipe closing")
        win_232.winerror = 232
        self.assertTrue(is_broken_pipe_error(win_109))
        self.assertTrue(is_broken_pipe_error(win_232))
        einval = OSError(errno.EINVAL, "invalid argument")
        self.assertFalse(is_broken_pipe_error(einval, closed_pipe_context=False))
        self.assertTrue(is_broken_pipe_error(einval, closed_pipe_context=True))
        self.assertFalse(is_broken_pipe_error(OSError(errno.ENOENT, "missing"), closed_pipe_context=True))
        self.assertFalse(is_broken_pipe_error(ValueError("not os error"), closed_pipe_context=True))

    def test_portable_signals(self):
        self.assertEqual(signal_name(GRACEFUL_SIGNAL), "SIGTERM")
        self.assertEqual(signal_name(FORCE_SIGNAL), "SIGKILL")
        self.assertTrue(is_graceful_signal(GRACEFUL_SIGNAL))
        self.assertFalse(is_force_signal(GRACEFUL_SIGNAL))
        self.assertTrue(is_force_signal(FORCE_SIGNAL))
        self.assertFalse(is_graceful_signal(FORCE_SIGNAL))
        p_kill = PortableSignal("SIGKILL", 9)
        self.assertEqual(signal_name(p_kill), "SIGKILL")
        self.assertTrue(is_force_signal(p_kill))
        self.assertEqual(p_kill, FORCE_SIGNAL)

    def test_leaf_package_has_no_policy_or_communication_imports(self):
        pkg_dir = ROOT / "platform_compat"
        for py_file in sorted(pkg_dir.glob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, ("policy", "communication"), f"{py_file.name} imports {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(top, ("policy", "communication"), f"{py_file.name} imports {node.module}")


class Win32SecurityEvaluationUnitTests(PlatformCompatUnitBase):
    USER = "S-1-5-21-1000-2000-3000-1001"
    OTHER = "S-1-5-21-1000-2000-3000-1002"
    EVERYONE = "S-1-1-0"
    AUTH_USERS = "S-1-5-11"
    BUILTIN_USERS = "S-1-5-32-545"
    INTERACTIVE = "S-1-5-4"

    def _valid_aces(self):
        return (
            Win32AceInfo(ACCESS_ALLOWED_ACE_TYPE, self.USER, GENERIC_ALL, False),
            Win32AceInfo(ACCESS_ALLOWED_ACE_TYPE, SID_SYSTEM, GENERIC_ALL, False),
            Win32AceInfo(ACCESS_ALLOWED_ACE_TYPE, SID_ADMINISTRATORS, GENERIC_ALL, False),
        )

    def test_valid_strict_private_security(self):
        info = Win32SecurityInfo(self.USER, self.USER, True, True, self._valid_aces(), True)
        ok, _ = evaluate_win32_security(info, require_strict_private=True)
        self.assertTrue(ok)

    def test_rejects_non_local_ntfs_and_missing_or_unprotected_dacl(self):
        for label, info in (
            ("non-ntfs", Win32SecurityInfo(self.USER, self.USER, True, True, self._valid_aces(), False)),
            ("no-dacl", Win32SecurityInfo(self.USER, self.USER, False, True, self._valid_aces(), True)),
            ("unprotected", Win32SecurityInfo(self.USER, self.USER, True, False, self._valid_aces(), True)),
            ("none-aces", Win32SecurityInfo(self.USER, self.USER, True, True, None, True)),
        ):
            with self.subTest(label=label):
                ok, _ = evaluate_win32_security(info, require_strict_private=True)
                self.assertFalse(ok)

    def test_rejects_owner_mismatch_even_for_administrators_in_strict_mode(self):
        for owner in (SID_ADMINISTRATORS, SID_SYSTEM, self.OTHER, ""):
            with self.subTest(owner=owner):
                info = Win32SecurityInfo(owner, self.USER, True, True, self._valid_aces(), True)
                ok, _ = evaluate_win32_security(info, require_strict_private=True)
                self.assertFalse(ok)

    def test_owner_rights_s_1_3_4_policy(self):
        # Accepted ONLY when paired with SE_DACL_PROTECTED and zero untrusted allow ACEs.
        safe_owner_rights = Win32SecurityInfo(
            self.USER, self.USER, True, True,
            (*self._valid_aces(), Win32AceInfo(ACCESS_ALLOWED_ACE_TYPE, SID_OWNER_RIGHTS, GENERIC_ALL, False)),
            True,
        )
        self.assertTrue(evaluate_win32_security(safe_owner_rights, require_strict_private=True)[0])

        # Rejected when SE_DACL_PROTECTED is False (even in non-strict mode).
        unprotected = safe_owner_rights._replace(dacl_protected=False)
        self.assertFalse(evaluate_win32_security(unprotected, require_strict_private=True)[0])
        self.assertFalse(evaluate_win32_security(unprotected, require_strict_private=False)[0])

        # Rejected when paired with any untrusted allow ACE (even read-only in non-strict mode).
        with_untrusted = safe_owner_rights._replace(
            aces=(*safe_owner_rights.aces, Win32AceInfo(ACCESS_ALLOWED_ACE_TYPE, self.BUILTIN_USERS, FILE_READ_DATA, False))
        )
        self.assertFalse(evaluate_win32_security(with_untrusted, require_strict_private=True)[0])
        self.assertFalse(evaluate_win32_security(with_untrusted, require_strict_private=False)[0])

    def test_rejects_untrusted_aces_unknown_types_inheritance_and_deny_excuse(self):
        for sid in (self.EVERYONE, self.AUTH_USERS, self.BUILTIN_USERS, self.INTERACTIVE, self.OTHER):
            with self.subTest(sid=sid):
                # Strict mode rejects read-only grant.
                read_info = Win32SecurityInfo(
                    self.USER, self.USER, True, True,
                    (*self._valid_aces(), Win32AceInfo(ACCESS_ALLOWED_ACE_TYPE, sid, FILE_READ_DATA, False)),
                    True,
                )
                self.assertFalse(evaluate_win32_security(read_info, require_strict_private=True)[0])
                # Non-strict mode permits read-only grant, rejects write/delete/control grants.
                self.assertTrue(evaluate_win32_security(read_info, require_strict_private=False)[0])
                for bad_mask in (FILE_WRITE_DATA, DELETE, WRITE_DAC, WRITE_OWNER, GENERIC_WRITE, GENERIC_ALL):
                    bad_info = Win32SecurityInfo(
                        self.USER, self.USER, True, True,
                        (
                            Win32AceInfo(ACCESS_DENIED_ACE_TYPE, sid, bad_mask, False),
                            *self._valid_aces(),
                            Win32AceInfo(ACCESS_ALLOWED_ACE_TYPE, sid, bad_mask, False),
                        ),
                        True,
                    )
                    self.assertFalse(evaluate_win32_security(bad_info, require_strict_private=False)[0])

        # Inherited ACE rejected in strict mode.
        inh = Win32SecurityInfo(
            self.USER, self.USER, True, True,
            (Win32AceInfo(ACCESS_ALLOWED_ACE_TYPE, self.USER, GENERIC_ALL, True),),
            True,
        )
        self.assertFalse(evaluate_win32_security(inh, require_strict_private=True)[0])

        # Unknown ACE type rejected.
        unk = Win32SecurityInfo(
            self.USER, self.USER, True, True,
            (*self._valid_aces(), Win32AceInfo(99, self.USER, GENERIC_ALL, False)),
            True,
        )
        self.assertFalse(evaluate_win32_security(unk, require_strict_private=True)[0])

        # Missing owner write access rejected in strict mode.
        read_only_owner = Win32SecurityInfo(
            self.USER, self.USER, True, True,
            (Win32AceInfo(ACCESS_ALLOWED_ACE_TYPE, self.USER, GENERIC_READ, False),),
            True,
        )
        self.assertFalse(evaluate_win32_security(read_only_owner, require_strict_private=True)[0])


class WindowsObserveTableUnitTests(PlatformCompatUnitBase):
    def test_exhaustive_8_row_priority_table(self):
        # Exhaustively test all combinations of the 8-row total Windows observe() table (I-104).
        for (
            is_pre, job_lookup, job_non_empty, job_owner_ok, caller_overlap, same_session, runner_state, leader_state
        ) in itertools.product(
            (False, True),
            ("open", "not_found", "access_denied", "invalid"),
            (False, True),
            (False, True),
            (False, True),
            (False, True),
            ("gone", "reused", "living", "unknown"),
            ("gone", "reused", "living", "unknown"),
        ):
            facts = WindowsObserveFacts(
                is_pre, job_lookup, job_non_empty, job_owner_ok, caller_overlap, same_session, runner_state, leader_state
            )
            status, reused, group_ended, is_pending, reason = evaluate_windows_observation(facts)
            self.assertIn(status, ("owned-live", "proven-gone", "unknown"))
            self.assertTrue(reason)

            if is_pre:
                if runner_state in ("gone", "reused"):
                    self.assertEqual((status, reused, group_ended, is_pending), ("proven-gone", runner_state == "reused", True, False))
                else:
                    self.assertEqual((status, reused, group_ended, is_pending), ("unknown", False, True, True))
            elif job_lookup == "open" and job_owner_ok and not caller_overlap:
                if job_non_empty:
                    self.assertEqual((status, reused, group_ended, is_pending), ("owned-live", False, False, False))
                elif runner_state in ("gone", "reused"):
                    self.assertEqual((status, reused, group_ended, is_pending), ("proven-gone", runner_state == "reused", True, False))
                else:
                    self.assertEqual((status, reused, group_ended, is_pending), ("unknown", False, True, True))
            elif same_session and job_lookup == "not_found" and not caller_overlap:
                exp_reused = "reused" in (runner_state, leader_state)
                if runner_state in ("gone", "reused") and leader_state in ("gone", "reused"):
                    self.assertEqual((status, reused, group_ended, is_pending), ("proven-gone", exp_reused, True, False))
                else:
                    self.assertEqual((status, reused, group_ended, is_pending), ("unknown", exp_reused, leader_state in ("gone", "reused"), True))
            else:
                self.assertEqual((status, reused, group_ended, is_pending), ("unknown", False, False, False))

    def test_identity_formatting_parsing_and_guidance(self):
        self.assertEqual(format_win32_proc_identity(133500000000000000), f"{WIN32_PROC}133500000000000000")
        gid = format_win32_group_identity(133500000000000000, 2, "0123456789ABCDEF")
        self.assertEqual(gid, "win32-proc:133500000000000000:s2:job:0123456789abcdef")
        parsed = parse_win32_group_identity(gid)
        self.assertEqual(parsed["filetime"], 133500000000000000)
        self.assertEqual(parsed["session_id"], 2)
        self.assertEqual(parsed["job_hex"], "0123456789abcdef")
        self.assertEqual(parsed["job_name"], r"Local\yoyo-run-0123456789abcdef")
        self.assertEqual(parsed["leader_identity"], "win32-proc:133500000000000000")
        for bad in ("", None, "darwin-bsdinfo:1.0", "win32-proc:123", "win32-proc:123:s1:job:short"):
            self.assertIsNone(parse_win32_group_identity(bad))

        guidance = windows_unverified_run_guidance(1234, 5678)
        self.assertIn("Get-Process", guidance)
        self.assertIn("tasklist", guidance)
        self.assertIn("1234", guidance)
        self.assertIn("5678", guidance)
        self.assertIn("session", guidance.lower())


class WindowsResolverAndQuotingUnitTests(PlatformCompatUnitBase):
    def test_build_windows_command_line_quoting(self):
        self.assertEqual(
            build_windows_command_line([r"C:\Program Files\Python312\python.exe", "-m", "pytest", "a b\\"]),
            '"C:\\Program Files\\Python312\\python.exe" -m pytest "a b\\\\"',
        )
        self.assertEqual(build_windows_command_line(["cmd", "", 'a"b', r'c\"d']), r'cmd "" a\"b c\\\"d')
        self.assertEqual(build_windows_command_line(["simple", "arg\twith\ttab"]), 'simple "arg\twith\ttab"')

    def test_resolve_windows_executable_pf1_and_pathext(self):
        bin_dir = self.tmp / "bin"
        rel_dir = self.tmp / "relbin"
        bin_dir.mkdir()
        rel_dir.mkdir()
        exe_file = bin_dir / "tool.exe"
        exe_file.write_bytes(b"MZ")
        bat_file = bin_dir / "pytest.cmd"
        bat_file.write_text("@echo off\n", encoding="utf-8")
        cwd_decoy = self.tmp / "decoy.exe"
        cwd_decoy.write_bytes(b"MZ")
        rel_exe = rel_dir / "reltool.exe"
        rel_exe.write_bytes(b"MZ")
        upper_exe = bin_dir / "uppertool.EXE"
        upper_exe.write_bytes(b"MZ")

        env = {"PATH": f"{bin_dir};relbin", "PATHEXT": ".EXE;.CMD;.BAT"}

        # Native executable resolved via PATH + PATHEXT (preserving on-disk casing).
        self.assertEqual(resolve_windows_executable(["tool"], cwd=self.tmp, env=env), str(exe_file))
        self.assertEqual(resolve_windows_executable(["uppertool"], cwd=self.tmp, env=env), str(upper_exe))
        # Relative PATH entry resolved against cwd.
        self.assertEqual(resolve_windows_executable(["reltool"], cwd=self.tmp, env=env), str(rel_exe))
        # Explicit relative path resolved against cwd.
        self.assertEqual(resolve_windows_executable(["./decoy.exe"], cwd=self.tmp, env=env), str(self.tmp / "./decoy.exe"))
        # No implicit CWD search for bare names.
        with self.assertRaises(FileNotFoundError):
            resolve_windows_executable(["decoy"], cwd=self.tmp, env=env)
        # Directory target raises PermissionError.
        with self.assertRaises(PermissionError):
            resolve_windows_executable(["./bin"], cwd=self.tmp, env=env)
        # PF-1: explicit .cmd/.bat rejected case-insensitively with actionable OSError.
        for bad in (r"C:\tools\run.CMD", r".\script.BaT", "pytest.cmd"):
            with self.subTest(bad=bad), self.assertRaises(OSError) as ctx:
                resolve_windows_executable([bad], cwd=self.tmp, env=env)
            self.assertNotIsInstance(ctx.exception, (FileNotFoundError, PermissionError))
            self.assertIn("python.exe -m pytest", str(ctx.exception))
        # PF-1: bare name resolving via PATHEXT to .cmd/.bat rejected with actionable OSError.
        with self.assertRaises(OSError) as ctx:
            resolve_windows_executable(["pytest"], cwd=self.tmp, env=env)
        self.assertNotIsInstance(ctx.exception, (FileNotFoundError, PermissionError))
        self.assertIn("python.exe -m pytest", str(ctx.exception))


class LocksAndSecurityPosixUnitTests(PlatformCompatUnitBase):
    def test_atomic_replace_retry_backoff_revalidation_and_exhaustion(self):
        src = self.tmp / "a.tmp"
        dst = self.tmp / "target.json"
        src.write_bytes(b"new")
        dst.write_bytes(b"old")

        now = [0.0]
        sleeps = []
        validations = []
        attempts = [0]

        def fake_monotonic():
            return now[0]

        def fake_sleep(dt):
            sleeps.append(dt)
            now[0] += dt

        def transient_then_ok(s, d):
            attempts[0] += 1
            if attempts[0] < 3:
                err = OSError("sharing violation")
                err.winerror = 32
                raise err
            os.replace(s, d)

        _atomic_replace_with_retry(
            src, dst,
            verify_dir=lambda: validations.append(attempts[0]),
            timeout=5.0,
            monotonic=fake_monotonic,
            sleep=fake_sleep,
            replace_fn=transient_then_ok,
            jitter_fn=lambda: 1.0,
        )
        self.assertEqual(dst.read_bytes(), b"new")
        self.assertEqual(attempts[0], 3)
        self.assertEqual(len(validations), 3)
        self.assertEqual(len(sleeps), 2)

        # Exhaustion caps retry duration at min(1.0, timeout) and preserves original file.
        src2 = self.tmp / "b.tmp"
        src2.write_bytes(b"newer")
        now[0] = 0.0
        sleeps.clear()
        with self.assertRaises(PermissionError):
            _atomic_replace_with_retry(
                src2, dst,
                timeout=10.0,
                monotonic=fake_monotonic,
                sleep=fake_sleep,
                replace_fn=lambda s, d: (_ for _ in ()).throw(PermissionError("locked")),
                jitter_fn=lambda: 1.0,
            )
        self.assertLessEqual(now[0], 1.01)
        self.assertEqual(dst.read_bytes(), b"new")

        # Non-transient error propagates immediately without retry.
        sleeps.clear()
        with self.assertRaises(FileNotFoundError):
            _atomic_replace_with_retry(
                src2, dst,
                monotonic=fake_monotonic,
                sleep=fake_sleep,
                replace_fn=lambda s, d: (_ for _ in ()).throw(FileNotFoundError("gone")),
            )
        self.assertEqual(sleeps, [])

    def test_locks_atomic_write_immutable_publish_and_checked_read(self):
        priv = ensure_private_dir(self.tmp / "priv", create=True, anchor=self.tmp)
        target = priv / "item.json"
        atomic_write_bytes(target, b'{"ok":1}', anchor=self.tmp)
        self.assertEqual(target.read_bytes(), b'{"ok":1}')

        # Immutable publish creates once and returns False on duplicate without overwriting.
        imm = priv / "cmd.json"
        self.assertTrue(publish_immutable_bytes(imm, b'{"id":1}', anchor=self.tmp))
        self.assertFalse(publish_immutable_bytes(imm, b'{"id":2}', anchor=self.tmp))
        self.assertEqual(imm.read_bytes(), b'{"id":1}')

        # Anchor creation and checked relative path allowlist.
        anchor = ensure_anchor_dir(self.tmp / ".config")
        state_file = anchor / "t3-workflow-state.json"
        state_file.write_bytes(b"{}")
        allowed = ("t3-workflow-state.json", "worktrees/*/t3-workflow-state.json")
        self.assertEqual(read_checked_bytes(state_file, anchor=anchor, allowed_relative_paths=allowed), b"{}")
        other = anchor / "other.json"
        other.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            read_checked_bytes(other, anchor=anchor, allowed_relative_paths=allowed)
        self.assertFalse(is_symlink_or_reparse_point(self.tmp / "does-not-exist"))

        # Lock acquire/release works cleanly.
        lock_file = priv / "test.lock"
        with open_checked_lock_file(lock_file, write=True, anchor=self.tmp, private_dir=True) as fh:
            acquire_file_lock(fh, exclusive=True, blocking=False)
            release_file_lock(fh)


class AdoptedModulesUnitTests(PlatformCompatUnitBase):
    def test_classifier_and_runner_normalize_windows_paths_and_extensions(self):
        policy = test_gate.DEFAULT_POLICY

        # D12: python.exe -m pytest focused
        tier, fw, cnt, _ = test_gate.classify_segment(
            r"C:\Python312\python.exe -m pytest tests/test_a.py",
            [r"C:\Python312\python.exe", "-m", "pytest", "tests/test_a.py"],
            policy,
        )
        self.assertEqual((tier, fw, cnt), ("focused", "pytest", 1))
        self.assertEqual(
            invocation_error.detect_runner(exec_argv=[r"C:\Python312\python.exe", "-m", "pytest", "tests/test_a.py"]),
            "pytest",
        )
        self.assertEqual(
            invocation_error.detect_runner(command=r"C:\Python312\python.exe -m pytest tests/test_a.py"),
            "pytest",
        )

        # D12: pytest.exe repo-wide
        tier, fw, _, _ = test_gate.classify_segment(r"C:\Tools\pytest.exe", [r"C:\Tools\pytest.exe"], policy)
        self.assertEqual((tier, fw), ("repo-wide", "pytest"))
        self.assertEqual(invocation_error.detect_runner(exec_argv=[r"C:\Tools\pytest.exe"]), "pytest")

        # D12: xcodebuild.exe archive heavy BUILD
        dec = test_gate.decide_segment(
            r"C:\Xcode\xcodebuild.exe archive -scheme Demo",
            [r"C:\Xcode\xcodebuild.exe", "archive", "-scheme", "Demo"],
            policy,
        )
        self.assertEqual(dec.heavy_reason, heavy_build.XCODE)
        self.assertEqual(dec.evidence_kind, test_gate.BUILD)
        self.assertEqual(
            invocation_error.detect_runner(exec_argv=[r"C:\Xcode\xcodebuild.exe", "archive", "-scheme", "Demo"]),
            "xcodebuild",
        )

        # D12: python.exe state mutation detection
        self.assertTrue(
            test_gate._segment_mutates_state_file(
                r'''C:\Python312\python.exe -c "open('t3-workflow-state.json', 'w')"''',
                [r"C:\Python312\python.exe", "-c", "open('t3-workflow-state.json', 'w')"],
            )
        )

    def test_pause_fence_treats_unreadable_owner_as_still_held(self):
        class FakeSystem(process_identity.System):
            def own_pid(self):
                return 100

            def own_uid(self):
                return "S-1-5-21-1"

            def snapshot(self, timeout=None):
                return {
                    100: process_identity.Process(1, 100, "S-1-5-21-1", "R"),
                    200: process_identity.Process(1, 200, None, "R"),
                }

            def start_identity(self, pid):
                return None

        pause = {"holderPid": 200, "holderStart": "win32-proc:999"}
        self.assertTrue(pause_fence._is_held_by_another(pause, FakeSystem(), 1.0))

    def test_stale_run_unavailable_delivery_skips_graceful_wait(self):
        live = process_identity.Observation(process_identity.OWNED_LIVE, False, ((2, "s"),), "live")
        gone = process_identity.Observation(process_identity.PROVEN_GONE, False, (), "gone", group_ended=True)

        class ClockSystem(process_identity.System):
            def __init__(self):
                self.now = 100.0
                self.calls = []

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

            def signal_verified_group(self, run, signum, *, members=(), timeout=None):
                self.calls.append((signal_name(signum), self.now))
                if is_graceful_signal(signum):
                    return live, "unavailable"
                return gone, "delivered"

        sys_obj = ClockSystem()
        gate = stale_run.Limit(6.0, sys_obj)
        sent = []
        seen, _ = stale_run.end_group(gate, {"pid": 1, "pgid": 2}, (), sent)
        self.assertTrue(seen.group_ended)
        # Graceful unavailable omits SIGTERM and skips TERM_SECONDS wait before SIGKILL.
        self.assertEqual(sent, ["SIGKILL"])
        self.assertEqual(sys_obj.calls, [("SIGTERM", 100.0), ("SIGKILL", 100.0)])
        self.assertEqual(stale_run.outcome_of(sent), stale_run.KILLED)

        # Unmanaged own_child returning False also skips TERM_SECONDS wait.
        sys_obj2 = ClockSystem()
        sys_obj2.signal_verified_group = lambda run, signum, **kw: (
            process_identity.Observation(process_identity.UNKNOWN, False, (), "unmanaged"), "not_attempted"
        )
        gate2 = stale_run.Limit(6.0, sys_obj2)
        own_calls = []

        def own_child(signum):
            own_calls.append((signal_name(signum), sys_obj2.now))
            return False if is_graceful_signal(signum) else True

        with mock.patch.object(process_identity, "observe", return_value=gone):
            sent2 = []
            seen2, _ = stale_run.end_group(gate2, {"pid": 1, "pgid": 2}, (), sent2, own_child=own_child)
        self.assertEqual(sent2, ["SIGKILL"])
        self.assertEqual(own_calls, [("SIGTERM", 100.0), ("SIGKILL", 100.0)])


if __name__ == "__main__":
    unittest.main()
