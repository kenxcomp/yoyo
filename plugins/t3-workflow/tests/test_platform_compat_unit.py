"""Blue unit tests for platform_compat primitives and adopted module boundaries."""
import ast
from contextlib import contextmanager
import ctypes
import errno
import itertools
import json
import os
from pathlib import Path
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from communication import state as comm_state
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
from platform_compat import _win32_launch, _win32_security, locks, process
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
from policy import heavy_build, invocation_error, pause_fence, preferences, process_identity, stale_run, test_gate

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

    def test_resolve_windows_executable_env_none_and_explicit_extensionless_pathext_order(self):
        # C12: env=None falls back to os.environ PATH/PATHEXT.
        bin_dir = self.tmp / "envbin"
        bin_dir.mkdir()
        exe_file = bin_dir / "tool.exe"
        exe_file.write_bytes(b"MZ")
        with mock.patch.dict(os.environ, {"PATH": str(bin_dir), "PATHEXT": ".EXE;.CMD;.BAT"}):
            self.assertEqual(resolve_windows_executable(["tool"], cwd=self.tmp, env=None), str(exe_file))

        # C13: explicit extensionless path with both bare POSIX shim and .cmd sibling selects .cmd and raises PF-1.
        nm_bin = self.tmp / "node_modules" / ".bin"
        nm_bin.mkdir(parents=True)
        (nm_bin / "jest").write_text("#!/bin/sh\n", encoding="utf-8")
        (nm_bin / "jest.cmd").write_text("@echo off\n", encoding="utf-8")
        env = {"PATH": str(bin_dir), "PATHEXT": ".COM;.EXE;.BAT;.CMD"}
        with self.assertRaises(OSError) as ctx:
            resolve_windows_executable(["node_modules/.bin/jest"], cwd=self.tmp, env=env)
        self.assertNotIsInstance(ctx.exception, (FileNotFoundError, PermissionError))
        self.assertIn("PF-1", str(ctx.exception))

    def test_resolve_windows_executable_root_relative_cwd_drive_and_dotted_explicit(self):
        # C17: root-relative explicit paths and root-relative PATH entries bind to cwd's volume root
        # (drive, standard UNC, extended-length drive, extended-length UNC), not the caller's process drive;
        # explicit dotted non-PATHEXT paths also probe PATHEXT.
        virtual_files = {
            r"C:\tools\python.exe",
            r"C:\bin\tool.exe",
            r"D:\tools\python.exe",
            r"D:\bin\tool.exe",
            r"D:\work\Scripts\python3.13.exe",
            r"D:\work\sub\app.exe",
            r"\\srv\share\tool.exe",
            r"\\fileserver\repo\tools\python.exe",
            r"\\fileserver\repo\python.exe",
            r"\\fileserver\repo\bin\tool.exe",
            r"\\?\D:\tools\python.exe",
            r"\\?\D:\python.exe",
            r"\\?\D:\bin\tool.exe",
            r"\\?\D:\work\sub\child\app.exe",
            r"\\?\UNC\fileserver\repo\tools\python.exe",
            r"\\?\UNC\fileserver\repo\python.exe",
            r"\\?\UNC\fileserver\repo\bin\tool.exe",
        }
        probed = []

        def fake_check(cand):
            probed.append(cand)
            return "file" if cand in virtual_files else "missing"

        env = {"PATH": r"\bin", "PATHEXT": ".EXE;.CMD;.BAT"}
        with mock.patch.object(process, "_check_candidate_file", side_effect=fake_check), \
                mock.patch.object(os, "listdir", side_effect=OSError("virtual")):
            # Explicit root-relative executable binds to D: (cwd's drive), never C:.
            probed.clear()
            self.assertEqual(
                resolve_windows_executable([r"\tools\python.exe"], cwd=r"D:\work", env=env),
                r"D:\tools\python.exe",
            )
            self.assertEqual(probed, [r"D:\tools\python.exe"])

            # Root-relative PATH entry binds to D: (cwd's drive), never C:.
            probed.clear()
            self.assertEqual(
                resolve_windows_executable(["tool"], cwd=r"D:\work", env=env),
                r"D:\bin\tool.exe",
            )
            self.assertIn(r"D:\bin\tool.exe", probed)
            self.assertFalse(any(p.startswith("C:") or p.startswith("\\bin") for p in probed))

            # C17 extended matrix: standard UNC, extended-length drive, and extended-length UNC roots.
            for cwd_str, root in (
                (r"\\fileserver\repo\sub", r"\\fileserver\repo"),
                (r"\\?\D:\work\sub", r"\\?\D:"),
                (r"\\?\UNC\fileserver\repo\sub", r"\\?\UNC\fileserver\repo"),
            ):
                with self.subTest(cwd=cwd_str):
                    probed.clear()
                    self.assertEqual(
                        resolve_windows_executable([r"\tools\python.exe"], cwd=cwd_str, env=env),
                        f"{root}\\tools\\python.exe",
                    )
                    self.assertEqual(probed, [f"{root}\\tools\\python.exe"])

                    probed.clear()
                    self.assertEqual(
                        resolve_windows_executable(["/tools/python.exe"], cwd=cwd_str, env=env),
                        f"{root}\\tools\\python.exe",
                    )
                    self.assertEqual(probed, [f"{root}\\tools\\python.exe"])

                    probed.clear()
                    self.assertEqual(
                        resolve_windows_executable([r"\python.exe"], cwd=cwd_str, env=env),
                        f"{root}\\python.exe",
                    )
                    self.assertEqual(probed, [f"{root}\\python.exe"])

                    probed.clear()
                    self.assertEqual(
                        resolve_windows_executable(["tool"], cwd=cwd_str, env=env),
                        f"{root}\\bin\\tool.exe",
                    )
                    self.assertIn(f"{root}\\bin\\tool.exe", probed)
                    self.assertTrue(all(p.startswith(root + "\\") for p in probed))

            # Drive-relative against extended-length drive cwd preserves \\?\D: prefix.
            self.assertEqual(
                resolve_windows_executable([r"d:child\app.exe"], cwd=r"\\?\D:\work\sub", env=env),
                r"\\?\D:\work\sub\child\app.exe",
            )

            # Explicit dotted non-PATHEXT path probes exact then PATHEXT variants.
            probed.clear()
            self.assertEqual(
                resolve_windows_executable([r"Scripts\python3.13"], cwd=r"D:\work", env=env),
                r"D:\work\Scripts\python3.13.exe",
            )
            self.assertEqual(probed[0], r"D:\work\Scripts\python3.13")
            self.assertIn(r"D:\work\Scripts\python3.13.exe", probed)

            # Same-drive drive-relative joins onto cwd; UNC stays untouched.
            self.assertEqual(
                resolve_windows_executable([r"d:sub\app.exe"], cwd=r"D:\work", env=env),
                r"D:\work\sub\app.exe",
            )
            self.assertEqual(
                resolve_windows_executable([r"\\srv\share\tool.exe"], cwd=r"D:\work", env=env),
                r"\\srv\share\tool.exe",
            )

        # Real filesystem check for explicit dotted non-PATHEXT path (e.g. Scripts/python3.13 -> .exe).
        scripts_dir = self.tmp / "Scripts"
        scripts_dir.mkdir()
        py313 = scripts_dir / "python3.13.exe"
        py313.write_bytes(b"MZ")
        self.assertEqual(
            resolve_windows_executable(["Scripts/python3.13"], cwd=self.tmp, env={"PATH": "", "PATHEXT": ".EXE;.CMD"}),
            str(py313),
        )

    def test_windows_env_case_insensitive_last_wins_resolver_and_env_block(self):
        # C18: mixed-case PATH/Path (e.g. {**os.environ, **exec_env}) uses case-insensitive
        # last-wins semantics in both resolve_windows_executable and _win32_launch._build_env_block.
        global_dir = self.tmp / "global_bin"
        venv_dir = self.tmp / "venv_bin"
        global_dir.mkdir()
        venv_dir.mkdir()
        (global_dir / "python.exe").write_bytes(b"MZ")
        venv_py = venv_dir / "python.exe"
        venv_py.write_bytes(b"MZ")

        env = {
            "PATH": str(global_dir),
            "PATHEXT": ".COM",
            "Path": str(venv_dir),
            "pathext": ".EXE;.CMD",
        }
        self.assertEqual(
            process.normalize_windows_env(env),
            {"Path": str(venv_dir), "pathext": ".EXE;.CMD"},
        )
        self.assertEqual(process._env_ci(env, "PATH"), str(venv_dir))
        self.assertEqual(process._env_ci(env, "PATHEXT"), ".EXE;.CMD")
        self.assertEqual(resolve_windows_executable(["python"], cwd=self.tmp, env=env), str(venv_py))

        env_buf = _win32_launch._build_env_block(env)
        entries = [entry for entry in env_buf[:].split("\0") if entry]
        path_entries = [entry for entry in entries if entry.split("=", 1)[0].lower() == "path"]
        pathext_entries = [entry for entry in entries if entry.split("=", 1)[0].lower() == "pathext"]
        self.assertEqual(path_entries, [f"Path={venv_dir}"])
        self.assertEqual(pathext_entries, ["pathext=.EXE;.CMD"])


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

    @unittest.skipIf(sys.platform == "win32", "POSIX-only immutable link failure test")
    def test_publish_immutable_bytes_posix_link_error_leaves_destination_absent(self):
        # C9: on POSIX, os.link EPERM raises directly without falling back to O_CREAT|O_EXCL.
        priv = ensure_private_dir(self.tmp / "imm_priv", create=True, anchor=self.tmp)
        dst = priv / "cmd.json"
        with mock.patch.object(os, "link", side_effect=OSError(errno.EPERM, "operation not permitted")):
            with self.assertRaises(OSError) as ctx:
                publish_immutable_bytes(dst, b'{"id":1}', anchor=self.tmp)
        self.assertEqual(ctx.exception.errno, errno.EPERM)
        self.assertFalse(dst.exists())

    @unittest.skipIf(sys.platform == "win32", "POSIX-only FIFO non-blocking read test")
    def test_read_checked_bytes_rejects_fifo_without_blocking(self):
        # C10: FIFO with no writer fails promptly via O_NONBLOCK + S_ISREG rejection.
        fifo = self.tmp / "pipe.fifo"
        os.mkfifo(fifo)
        with self.assertRaisesRegex(ValueError, "missing or unsafe file"):
            read_checked_bytes(fifo, anchor=self.tmp)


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

    @unittest.skipIf(sys.platform == "win32", "POSIX file mode regression")
    def test_manage_hooks_preserves_0600_mode_on_install_and_uninstall(self):
        # C1: hook config writes must keep 0o600 mode (never widen to 0o644).
        claude_dir = self.home / ".claude"
        claude_dir.mkdir(mode=0o700)
        cfg = claude_dir / "settings.json"
        cfg.write_text('{"apiKeyHelper": "secret"}\n', encoding="utf-8")
        os.chmod(cfg, 0o600)
        script = self.tmp / "t3-test-gate.py"
        script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

        res_in = test_gate.manage_hooks(harnesses=["claude"], mode="install", home_dir=self.home, script_path=script)
        self.assertTrue(res_in["ok"])
        self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o600)

        res_un = test_gate.manage_hooks(harnesses=["claude"], mode="uninstall", home_dir=self.home, script_path=script)
        self.assertTrue(res_un["ok"])
        self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o600)

    @unittest.skipIf(sys.platform == "win32", "POSIX symlink ancestor regressions")
    def test_posix_symlinked_ancestors_and_windows_mode_rejection(self):
        # C2(a): POSIX allows symlinked ~/.config for preferences read/save/inherit.
        real_cfg = self.tmp / "real_config"
        real_cfg.mkdir()
        (self.home / ".config").symlink_to(real_cfg, target_is_directory=True)
        keys = {"project": "e" * 64, "thread": "a" * 64, "task": "f" * 64}
        view0 = preferences.read_preferences(keys)
        saved = preferences.save_preferences(keys, revision=view0["revision"], scope="thread", tier="deep")
        self.assertEqual(saved["effective"]["tier"], "deep")
        dst_thread = "b" * 64
        self.assertTrue(preferences.copy_scope_layer_if_absent("thread", keys["thread"], dst_thread))
        self.assertEqual(preferences.read_preferences(dict(keys, thread=dst_thread))["effective"]["tier"], "deep")

        # C2(b): POSIX allows symlinked ~/.claude for manage_hooks install.
        real_claude = self.tmp / "real_claude"
        real_claude.mkdir()
        (self.home / ".claude").symlink_to(real_claude, target_is_directory=True)
        script = self.tmp / "t3-test-gate.py"
        script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        res = test_gate.manage_hooks(harnesses=["claude"], mode="install", home_dir=self.home, script_path=script)
        self.assertTrue(res["ok"])
        self.assertTrue((real_claude / "settings.json").is_file())

        # C2(c): POSIX allows symlinked .git directory for discover_context.
        real_repo = self.tmp / "real_repo"
        real_repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(real_repo)], check=True, capture_output=True, timeout=10)
        subprocess.run(["git", "-C", str(real_repo), "config", "user.email", "t@e.invalid"], check=True, capture_output=True, timeout=10)
        subprocess.run(["git", "-C", str(real_repo), "config", "user.name", "T"], check=True, capture_output=True, timeout=10)
        (real_repo / "a.txt").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(real_repo), "add", "."], check=True, capture_output=True, timeout=10)
        subprocess.run(["git", "-C", str(real_repo), "commit", "-qm", "init"], check=True, capture_output=True, timeout=10)
        linked_wt = self.tmp / "linked_repo"
        linked_wt.mkdir()
        (linked_wt / ".git").symlink_to(real_repo / ".git", target_is_directory=True)
        state_file = real_repo / ".git" / "t3-workflow-state.json"
        state_file.write_text(json.dumps({
            "schemaVersion": 1,
            "stage": "stage2-implementing",
            "worktreeRoot": str(linked_wt.resolve()),
            "taskBranch": "main",
            "testGate": test_gate.default_test_gate(),
        }), encoding="utf-8")
        ctx = test_gate.discover_context(linked_wt)
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx["role"], "host")

        # C2(d) + C15: Windows-mode rejects reparse ~/.config and normalizes unsafe lock-file ValueError
        # without swallowing ValueError raised inside the `with` body.
        with mock.patch.object(preferences, "is_windows", return_value=True), \
                mock.patch.object(preferences, "is_symlink_or_reparse_point", side_effect=lambda p: p.name == ".config"):
            with self.assertRaisesRegex(ValueError, "unsafe strategy path"):
                preferences.read_preferences(keys)
            with self.assertRaisesRegex(ValueError, "unsafe strategy path"):
                preferences.copy_scope_layer_if_absent("thread", keys["thread"], "c" * 64)

        @contextmanager
        def failing_lock(*_a, **_kw):
            raise ValueError("unsafe lock permissions: strategy.lock")
            yield  # pragma: no cover

        with mock.patch.object(preferences, "open_checked_lock_file", side_effect=failing_lock):
            with self.assertRaisesRegex(ValueError, "unsafe strategy directory"):
                with preferences.locked_strategy():
                    pass

        with self.assertRaisesRegex(ValueError, "caller body boom"):
            with preferences.locked_strategy():
                raise ValueError("caller body boom")

    def test_windows_path_command_strings_match_argv_classification_and_runner(self):
        # C3 + C16: explicit POSIX vs Windows dialect parity across split_shell_tokens,
        # classify_command, detect_runner, and parse_final_gate_invocation (runs on every host).
        policy = test_gate.DEFAULT_POLICY

        # 1) POSIX dialect: zero Windows heuristics; exact parity with shlex.split(..., posix=True).
        posix_cases = (
            r"pytest test_a\.py",
            r"pytest test_用例\.py",
            r"pytest -k foo\.bar\.baz",
            r"gradle test --tests com\.foo\.Bar",
            r"echo a\ b a\;b",
        )
        for cmd in posix_cases:
            with self.subTest(dialect="posix", cmd=cmd):
                expected_argv = shlex.split(cmd, posix=True)
                self.assertEqual(invocation_error.split_shell_tokens(cmd, dialect="posix"), expected_argv)
                self.assertEqual(test_gate._safe_split_tokens(cmd, dialect="posix"), expected_argv)
                self.assertEqual(test_gate._read_shell(cmd, dialect="posix")[1], expected_argv)
                spec = test_gate.parse_final_gate_invocation(cmd, None, str(self.tmp), dialect="posix")
                self.assertEqual(spec["exec_argv"], expected_argv)

        # 2) Windows dialect: full parity between command strings and argv across all path shapes.
        win_cases = (
            (
                r"C:\Python313\python.exe -m pytest tests/test_a.py",
                [r"C:\Python313\python.exe", "-m", "pytest", "tests/test_a.py"],
                "focused", "pytest",
            ),
            (
                r"C:\工具[1]\Scripts\python.exe -m pytest tests\unit",
                [r"C:\工具[1]\Scripts\python.exe", "-m", "pytest", r"tests\unit"],
                "task-full", "pytest",
            ),
            (
                r"C:\dir=1\#2\{3}\!4\python.exe -m pytest tests\test_a.py",
                [r"C:\dir=1\#2\{3}\!4\python.exe", "-m", "pytest", r"tests\test_a.py"],
                "focused", "pytest",
            ),
            (
                r".venv/Scripts\python.exe -m pytest tests\test_a.py",
                [r".venv/Scripts\python.exe", "-m", "pytest", r"tests\test_a.py"],
                "focused", "pytest",
            ),
            (
                r".venv\Scripts\python.exe -m pytest tests/test_a.py",
                [r".venv\Scripts\python.exe", "-m", "pytest", "tests/test_a.py"],
                "focused", "pytest",
            ),
            (
                r".\.venv\Scripts\pytest.exe tests/test_a.py",
                [r".\.venv\Scripts\pytest.exe", "tests/test_a.py"],
                "focused", "pytest",
            ),
            (
                r"..\tools\python.exe -m pytest tests/test_a.py",
                [r"..\tools\python.exe", "-m", "pytest", "tests/test_a.py"],
                "focused", "pytest",
            ),
            (
                r"Scripts\python -m pytest tests\test_a.py",
                [r"Scripts\python", "-m", "pytest", r"tests\test_a.py"],
                "focused", "pytest",
            ),
            (
                r"\tools\python.exe -m pytest tests\test_a.py",
                [r"\tools\python.exe", "-m", "pytest", r"tests\test_a.py"],
                "focused", "pytest",
            ),
            (
                r"\\server\share\python.exe -m pytest tests/test_a.py",
                [r"\\server\share\python.exe", "-m", "pytest", "tests/test_a.py"],
                "focused", "pytest",
            ),
            (
                r'"C:\Program Files\Python313\python.exe" -m pytest tests/test_a.py',
                [r"C:\Program Files\Python313\python.exe", "-m", "pytest", "tests/test_a.py"],
                "focused", "pytest",
            ),
            (
                r"'C:\Program Files\Python313\python.exe' -m pytest tests/test_a.py",
                [r"C:\Program Files\Python313\python.exe", "-m", "pytest", "tests/test_a.py"],
                "focused", "pytest",
            ),
            (
                r'"\\服务器\共享[1]\python.exe" -m pytest tests\test_a.py',
                [r"\\服务器\共享[1]\python.exe", "-m", "pytest", r"tests\test_a.py"],
                "focused", "pytest",
            ),
            (
                r"\\服务器\共享[1]\python.exe -m pytest tests\test_a.py",
                [r"\\服务器\共享[1]\python.exe", "-m", "pytest", r"tests\test_a.py"],
                "focused", "pytest",
            ),
            (
                r'"\\服务器\共享 目录\python.exe" -m pytest tests/test_a.py',
                [r"\\服务器\共享 目录\python.exe", "-m", "pytest", "tests/test_a.py"],
                "focused", "pytest",
            ),
        )
        for cmd, argv, expected_tier, expected_runner in win_cases:
            with self.subTest(dialect="windows", cmd=cmd):
                self.assertEqual(invocation_error.split_shell_tokens(cmd, dialect="windows"), argv)
                cls_cmd = test_gate.classify_command(cmd, str(self.tmp), policy, dialect="windows")
                cls_argv = test_gate.classify_segment(cmd, argv, policy)
                self.assertEqual(cls_cmd["tier"], expected_tier)
                self.assertEqual(cls_argv[0], expected_tier)
                self.assertEqual(cls_cmd["framework"], cls_argv[1])
                self.assertEqual(invocation_error.detect_runner(command=cmd, dialect="windows"), expected_runner)
                self.assertEqual(invocation_error.detect_runner(exec_argv=argv), expected_runner)
                spec_cmd = test_gate.parse_final_gate_invocation(cmd, None, str(self.tmp), dialect="windows")
                spec_argv = test_gate.parse_final_gate_invocation(None, argv, str(self.tmp))
                self.assertEqual(spec_cmd["argv"], spec_argv["argv"])
                self.assertEqual(spec_cmd["exec_argv"], spec_argv["exec_argv"])
                self.assertEqual(spec_cmd["exec_argv"][0], argv[0])

        # Quoted trailing backslash with && splits cleanly into 2 segments and classifies as focused.
        for cd_cmd in (
            r'cd "C:\repo\" && python -m pytest tests\test_a.py',
            r'cd "C:\repo\\" && python -m pytest tests\test_a.py',
        ):
            with self.subTest(cd_cmd=cd_cmd):
                cd_segs = test_gate.split_shell_segments_with_ops(cd_cmd, dialect="windows")
                self.assertEqual(len(cd_segs), 2)
                self.assertEqual(cd_segs[0][3], "&&")
                self.assertEqual(cd_segs[1][0], r"python -m pytest tests\test_a.py")
                cd_cls = test_gate.classify_command(cd_cmd, str(self.tmp), policy, dialect="windows")
                self.assertEqual((cd_cls["tier"], cd_cls["framework"]), ("focused", "pytest"))
                self.assertEqual(invocation_error.detect_runner(command=cd_cmd, dialect="windows"), "pytest")
                cd_spec = test_gate.parse_final_gate_invocation(cd_cmd, None, str(self.tmp), dialect="windows")
                self.assertEqual(cd_spec["exec_argv"], ["python", "-m", "pytest", r"tests\test_a.py"])

        # Internal escaped double quote remains escaped in Windows dialect.
        self.assertEqual(
            invocation_error.split_shell_tokens(r'python.exe -c "print(\"hi\")"', dialect="windows"),
            ["python.exe", "-c", 'print("hi")'],
        )
        self.assertEqual(
            test_gate._read_shell(r'python.exe -c "print(\"hi\")"', dialect="windows")[1],
            ["python.exe", "-c", 'print("hi")'],
        )

        # C3: Microsoft CommandLineToArgvW (2n/2n+1) round-trip via subprocess.list2cmdline.
        list2cmdline_cases = (
            (["pytest", "-m", 'device(name="gpu")', r"tests\test_a.py"], "focused", "pytest"),
            (["pytest", "-m", 'device(name=" gpu")', r"tests\test_a.py"], "focused", "pytest"),
            (
                [r"C:\工具[1]\Scripts\python.exe", "-m", "pytest", "-m", 'device(name=" gpu")', r"tests\unit"],
                "task-full",
                "pytest",
            ),
            (["cd", r"C:\repo\\"], "non-test", "wrapper"),
            (["cd", r"C:\my repo\\"], "non-test", "wrapper"),
        )
        for argv, expected_tier, expected_runner in list2cmdline_cases:
            cmd = subprocess.list2cmdline(argv)
            with self.subTest(list2cmdline_argv=argv, cmd=cmd):
                self.assertEqual(invocation_error.split_shell_tokens(cmd, dialect="windows"), argv)
                self.assertEqual(test_gate._read_shell(cmd, dialect="windows")[1], argv)
                cls_cmd = test_gate.classify_command(cmd, str(self.tmp), policy, dialect="windows")
                self.assertEqual(cls_cmd["tier"], expected_tier)
                self.assertEqual(invocation_error.detect_runner(command=cmd, dialect="windows"), expected_runner)
                spec_cmd = test_gate.parse_final_gate_invocation(cmd, None, str(self.tmp), dialect="windows")
                self.assertEqual(spec_cmd["exec_argv"], argv)

        # C16: on POSIX (dialect=None), Windows paths in env assignments or arguments stay POSIX dialect;
        # only an unambiguous leading Windows drive/UNC executable auto-selects Windows dialect.
        with mock.patch.object(invocation_error, "is_windows", return_value=False):
            posix_auto_cases = (
                (
                    r"ARTIFACT_DIR='C:\temp' pytest tests/test_a\.py",
                    ["pytest", "tests/test_a.py"],
                    {"ARTIFACT_DIR": r"C:\temp"},
                ),
                (
                    r'ARTIFACT_DIR="C:\temp" pytest tests/test_用例\.py',
                    ["pytest", "tests/test_用例.py"],
                    {"ARTIFACT_DIR": r"C:\temp"},
                ),
                (
                    r"pytest --root='C:\temp' tests/test_a\.py",
                    ["pytest", "--root=C:\\temp", "tests/test_a.py"],
                    {},
                ),
                (
                    r'pytest -k "C:\foo" tests/test_a\.py',
                    ["pytest", "-k", r"C:\foo", "tests/test_a.py"],
                    {},
                ),
            )
            for cmd, expected_exec_argv, expected_env in posix_auto_cases:
                with self.subTest(c16_posix_cmd=cmd):
                    self.assertEqual(invocation_error.resolve_command_dialect(cmd), "posix")
                    self.assertEqual(invocation_error.split_shell_tokens(cmd), shlex.split(cmd, posix=True))
                    spec = test_gate.parse_final_gate_invocation(cmd, None, str(self.tmp))
                    self.assertEqual(spec["exec_argv"], expected_exec_argv)
                    self.assertEqual(spec["exec_env"], expected_env)

            win_auto_cases = (
                r"C:\Python312\python.exe -m pytest tests/test_a.py",
                r'"C:\Program Files\Python312\python.exe" -m pytest',
                r'"\\server\share\python.exe" -m pytest',
                r"FOO=1 C:\Python312\python.exe -m pytest",
                r'"\\服务器\共享[1]\python.exe" -m pytest tests\test_a.py',
            )
            for cmd in win_auto_cases:
                with self.subTest(c16_win_cmd=cmd):
                    self.assertEqual(invocation_error.resolve_command_dialect(cmd), "windows")

        # Auto-detection preserves cross-platform drive/UNC commands and rejects invalid dialect names.
        unc_spec = test_gate.parse_final_gate_invocation(
            r'"\\服务器\共享[1]\python.exe" -m pytest tests\test_a.py', None, str(self.tmp)
        )
        self.assertEqual(unc_spec["exec_argv"][0], r"\\服务器\共享[1]\python.exe")
        with self.assertRaises(ValueError):
            invocation_error.resolve_command_dialect("pytest", dialect="invalid")

    def test_executable_normalization_shells_push_trace_and_tampering(self):
        # C4: reject POSIX and native Windows shells (cmd, powershell, pwsh) by bare name,
        # full Windows path, and behind wrappers, via both argv and command-string input.
        policy = test_gate.DEFAULT_POLICY
        bad_invocations = [
            (r"C:\Git\bin\bash.exe -c 'pytest'", None),
            (None, [r"C:\Git\bin\bash.exe", "-c", "pytest"]),
            (r"command.exe -p pytest", None),
        ]
        for shell_name in ("cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe"):
            bad_invocations.append((f"{shell_name} /c pytest", None))
            bad_invocations.append((None, [shell_name, "/c", "pytest"]))
            bad_invocations.append((f"env FOO=1 timeout 60 {shell_name} /c pytest", None))
            bad_invocations.append((None, ["env", "FOO=1", "timeout", "60", shell_name, "/c", "pytest"]))
        for full_shell in (
            r"C:\Windows\System32\cmd.exe",
            r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            r"C:\Program Files\PowerShell\7\pwsh.exe",
        ):
            quoted = f'"{full_shell}"' if " " in full_shell else full_shell
            bad_invocations.append((f"{quoted} /c pytest", None))
            bad_invocations.append((None, [full_shell, "/c", "pytest"]))
            bad_invocations.append((f"FOO=1 timeout 30 {quoted} /c pytest", None))
            bad_invocations.append((None, ["FOO=1", "timeout", "30", full_shell, "/c", "pytest"]))

        for bad_cmd, bad_argv in bad_invocations:
            with self.subTest(bad_cmd=bad_cmd, bad_argv=bad_argv):
                with self.assertRaisesRegex(ValueError, "UNSAFE_FINAL_GATE_SHELL"):
                    test_gate.parse_final_gate_invocation(bad_cmd, bad_argv, str(self.tmp), dialect="windows")

        trace = test_gate.PushTrace(self.tmp)
        trace.segment(r"C:\Git\cmd\git.exe push origin main")
        self.assertEqual(len(trace.pushes), 1)
        self.assertEqual(trace.pushes[0]["args"], ["origin", "main"])

        nested = test_gate.classify_command(r"C:\Git\bin\bash.exe -c 'pytest tests/a.py'", str(self.tmp), policy)
        self.assertEqual(nested["tier"], "focused")
        self.assertEqual(nested["framework"], "pytest")

        child_ctx = {"role": "child-delegate", "stateFile": self.tmp / "t3-workflow-state.json"}
        tamper_cmd = r"python.exe plugins\t3-workflow\scripts\t3-test-gate.py unlock-final"
        tamper_toks = test_gate._read_shell(tamper_cmd, dialect="windows")[1]
        self.assertEqual(test_gate._detect_segment_tampering(tamper_cmd, tamper_toks, child_ctx)[0],
                         "CHILD_WORKTREE_CANNOT_UNLOCK")
        sh_cmd = r"bash.exe plugins\t3-workflow\scripts\t3-workflow-state.sh update-test-gate"
        sh_toks = test_gate._read_shell(sh_cmd, dialect="windows")[1]
        self.assertEqual(test_gate._detect_segment_tampering(sh_cmd, sh_toks, child_ctx)[0],
                         "CHILD_WORKTREE_CANNOT_UNLOCK")

    def test_communication_state_git_scopes_quotepath_to_rev_parse_and_decodes_status(self):
        # C19: communication/state.py:git() passes -c core.quotepath=false only for rev-parse,
        # keeping Git's default octal escaping on status --porcelain so non-UTF-8 paths never fail decoding.
        repo = self.tmp / "c19_repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True, timeout=10)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@e.invalid"], check=True, capture_output=True, timeout=10)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True, capture_output=True, timeout=10)
        (repo / "init.txt").write_text("ok\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True, timeout=10)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True, capture_output=True, timeout=10)

        seen_cmds = []
        real_run = subprocess.run

        def spy_run(cmd, *args, **kwargs):
            seen_cmds.append(tuple(cmd))
            return real_run(cmd, *args, **kwargs)

        with mock.patch.object(comm_state.subprocess, "run", side_effect=spy_run):
            top = comm_state.git(repo, "rev-parse", "--show-toplevel")
            self.assertEqual(Path(top).resolve(), repo.resolve())
            self.assertEqual(seen_cmds[-1][:4], ("git", "-c", "core.quotepath=false", "rev-parse"))

            clean = comm_state.git(repo, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
            self.assertEqual(clean, "")
            self.assertNotIn("core.quotepath=false", seen_cmds[-1])
            self.assertEqual(seen_cmds[-1][:2], ("git", "status"))

            # On filesystems that allow raw non-UTF-8 bytes (e.g. Linux POSIX), verify live status decoding.
            raw_non_utf8 = None
            if os.name == "posix":
                candidate_bytes = os.fsencode(repo) + b"/legacy-\xff.txt"
                try:
                    fd = os.open(candidate_bytes, os.O_CREAT | os.O_WRONLY, 0o600)
                    os.close(fd)
                    raw_non_utf8 = candidate_bytes
                except (OSError, ValueError):
                    raw_non_utf8 = None
            if raw_non_utf8 is not None:
                try:
                    dirty_raw = comm_state.git(
                        repo, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"
                    )
                    self.assertTrue(dirty_raw)
                    self.assertIn(r"\377", dirty_raw)
                    self.assertNotIn("core.quotepath=false", seen_cmds[-1])
                finally:
                    os.unlink(raw_non_utf8)

            # Verify live dirty detection on a non-ASCII UTF-8 filename without core.quotepath=false.
            utf8_file = repo / "状态.txt"
            utf8_file.write_text("dirty\n", encoding="utf-8")
            dirty_utf8 = comm_state.git(
                repo, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"
            )
            self.assertTrue(dirty_utf8)
            self.assertNotIn("core.quotepath=false", seen_cmds[-1])

        # Verify octal-escaped non-UTF-8 porcelain output decodes cleanly and reports dirty on every OS.
        mocked_cmds = []

        def fake_status_run(cmd, *args, **kwargs):
            mocked_cmds.append(tuple(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout='?? "legacy-\\377.txt"\n', stderr="")

        with mock.patch.object(comm_state.subprocess, "run", side_effect=fake_status_run):
            dirty_octal = comm_state.git(repo, "status", "--porcelain")
        self.assertEqual(dirty_octal, '?? "legacy-\\377.txt"')
        self.assertNotIn("core.quotepath=false", mocked_cmds[-1])
        self.assertEqual(mocked_cmds[-1], ("git", "status", "--porcelain"))


class Win32BackendContractUnitTests(PlatformCompatUnitBase):
    def test_win32_security_leaf_acl_anchor_equal_walk_bounds_share_flags_and_error_file_exists(self):
        # C5a: _pin_directory_chain with dir_path == anchor and require_leaf_private=True rejects unsafe ACL.
        closed = []
        fake_k32 = mock.MagicMock()
        fake_k32.CloseHandle.side_effect = lambda h: closed.append(h) or 1
        unsafe_info = Win32SecurityInfo("S-1-5-21-1", "S-1-5-21-1", True, False, (), True)
        with mock.patch.object(_win32_security, "_dlls", return_value=(fake_k32, mock.MagicMock())), \
                mock.patch.object(_win32_security, "_open_pinned_dir", return_value=101), \
                mock.patch.object(_win32_security, "inspect_handle_security", return_value=unsafe_info):
            with self.assertRaisesRegex(ValueError, "unsafe directory permissions"):
                with _win32_security._pin_directory_chain(self.tmp, anchor=self.tmp, require_leaf_private=True):
                    pass
        self.assertEqual(closed, [101])

        # C5b: _resolve_walk_bounds with anchor=None walks up to deepest existing ancestor when create=True.
        nested_missing = self.tmp / "a" / "b" / "c"
        self.assertEqual(_win32_security._resolve_walk_bounds(nested_missing, None, create=True),
                         (self.tmp, ("a", "b", "c")))
        self.assertEqual(_win32_security._resolve_walk_bounds(nested_missing, None, create=False),
                         (self.tmp / "a" / "b", ("c",)))

        # C8: _open_pinned_dir requests FILE_LIST_DIRECTORY (0x0001) and omits FILE_SHARE_DELETE.
        desired_accesses = []
        share_modes = []
        k32_open = mock.MagicMock()

        def fake_create_file(path, access, share, sa, disp, flags, tmpl):
            desired_accesses.append(access)
            share_modes.append(share)
            return 202

        def fake_get_info(h, info_ptr):
            info_ptr._obj.dwFileAttributes = _win32_security.FILE_ATTRIBUTE_DIRECTORY
            return 1

        k32_open.CreateFileW.side_effect = fake_create_file
        k32_open.GetFileInformationByHandle.side_effect = fake_get_info
        with mock.patch.object(_win32_security, "_dlls", return_value=(k32_open, mock.MagicMock())):
            h = _win32_security._open_pinned_dir(self.tmp)
        self.assertEqual(h, 202)
        self.assertEqual(len(desired_accesses), 1)
        self.assertEqual(desired_accesses[0] & _win32_security.FILE_LIST_DIRECTORY, 0x0001)
        self.assertEqual(share_modes, [_win32_security.FILE_SHARE_READ | _win32_security.FILE_SHARE_WRITE])
        self.assertEqual(share_modes[0] & _win32_security.FILE_SHARE_DELETE, 0)

        # C8 in locks: atomic_replace holds win32_pin_directory open across os.replace.
        src = self.tmp / "pin.tmp"
        dst = self.tmp / "pin.dst"
        src.write_bytes(b"v2")
        dst.write_bytes(b"v1")
        pin_events = []

        @contextmanager
        def fake_pin(dir_path, *, anchor=None, require_leaf_private=False):
            pin_events.append(("enter", dir_path, anchor, require_leaf_private))
            try:
                yield 303
            finally:
                pin_events.append(("exit", dir_path))

        real_replace = os.replace

        def tracking_replace(s, d):
            pin_events.append(("replace", s, d))
            return real_replace(s, d)

        with mock.patch.object(locks, "is_windows", return_value=True), \
                mock.patch.object(locks, "is_symlink_or_reparse_point", return_value=False), \
                mock.patch.object(_win32_security, "win32_pin_directory", side_effect=fake_pin), \
                mock.patch.object(os, "replace", side_effect=tracking_replace):
            locks.atomic_replace(src, dst, anchor=self.tmp, replace_fn=os.replace)
        self.assertEqual([e[0] for e in pin_events], ["enter", "replace", "exit"])
        self.assertEqual(pin_events[0][3], True)

        # C14: win32_create_private_temp_file retries on ERROR_FILE_EXISTS (80).
        k32_tmp = mock.MagicMock()
        attempts = [0]

        def create_temp_file(*_a):
            attempts[0] += 1
            return _win32_security.INVALID_HANDLE_VALUE if attempts[0] == 1 else 404

        k32_tmp.CreateFileW.side_effect = create_temp_file
        dummy_file = mock.MagicMock()

        @contextmanager
        def fake_sa(**_kw):
            yield _win32_security._SECURITY_ATTRIBUTES(), None, None

        @contextmanager
        def fake_chain(*_a, **_kw):
            yield 1

        with mock.patch.object(_win32_security, "_dlls", return_value=(k32_tmp, mock.MagicMock())), \
                mock.patch.object(_win32_security, "_pin_directory_chain", side_effect=fake_chain), \
                mock.patch.object(_win32_security, "build_private_security_attributes", side_effect=fake_sa), \
                mock.patch.object(_win32_security, "_handle_to_file_obj", return_value=dummy_file), \
                mock.patch.object(ctypes, "get_last_error", return_value=_win32_security.ERROR_FILE_EXISTS, create=True):
            cand, fobj = _win32_security.win32_create_private_temp_file(self.tmp)
        self.assertEqual(attempts[0], 2)
        self.assertIs(fobj, dummy_file)
        self.assertEqual(cand.parent, self.tmp)

        # C8: win32_create_private_temp_file skips _pin_directory_chain when _already_pinned=True.
        k32_pinned = mock.MagicMock()
        k32_pinned.CreateFileW.return_value = 505
        with mock.patch.object(_win32_security, "_dlls", return_value=(k32_pinned, mock.MagicMock())), \
                mock.patch.object(_win32_security, "_pin_directory_chain", side_effect=AssertionError("must not re-pin")), \
                mock.patch.object(_win32_security, "build_private_security_attributes", side_effect=fake_sa), \
                mock.patch.object(_win32_security, "_handle_to_file_obj", return_value=dummy_file):
            cand_pinned, fobj_pinned = _win32_security.win32_create_private_temp_file(self.tmp, _already_pinned=True)
        self.assertIs(fobj_pinned, dummy_file)
        self.assertEqual(cand_pinned.parent, self.tmp)

    def test_win32_continuous_single_pin_across_staging_retry_publication_and_cleanup(self):
        # C8 regression prevention: atomic_write_bytes (retry->success and exhaustion->cleanup),
        # atomic_replace (across retry backoff), and publish_immutable_bytes (create, duplicate, error)
        # must enter win32_pin_directory exactly once and hold it continuously through cleanup.
        real_replace = os.replace
        real_link = os.link
        real_unlink = Path.unlink

        def make_harness():
            state = {"enter_count": 0, "active": False, "events": [], "staged": set(), "pin_args": []}

            @contextmanager
            def fake_pin(dir_path, *, anchor=None, require_leaf_private=False):
                self.assertFalse(state["active"], "nested win32_pin_directory enter detected")
                state["enter_count"] += 1
                state["active"] = True
                state["pin_args"].append((dir_path, anchor, require_leaf_private))
                state["events"].append("pin_enter")
                try:
                    yield 901
                finally:
                    state["active"] = False
                    state["events"].append("pin_exit")

            def fake_create_temp(directory, *, anchor=None, prefix=".tmp-", _already_pinned=False):
                self.assertTrue(_already_pinned, "caller must hold pin before staging temp file")
                self.assertTrue(state["active"], "pin must be active during staging")
                state["events"].append("stage")
                fd, name = tempfile.mkstemp(dir=directory, prefix=prefix)
                tmp_path = Path(name)
                state["staged"].add(tmp_path)
                return tmp_path, os.fdopen(fd, "wb")

            def tracking_unlink(path_self, missing_ok=False):
                if path_self in state["staged"]:
                    self.assertTrue(state["active"], "pin must stay active during temp cleanup")
                    state["events"].append("unlink")
                return real_unlink(path_self, missing_ok=missing_ok)

            return state, fake_pin, fake_create_temp, tracking_unlink

        # 1) atomic_write_bytes: transient retry -> backoff sleep -> success -> cleanup under ONE pin.
        dst = self.tmp / "continuous-ok.json"
        dst.write_bytes(b"v1")
        state, fake_pin, fake_create_temp, tracking_unlink = make_harness()
        now = [0.0]
        attempts = [0]

        def fake_sleep(dt):
            self.assertTrue(state["active"], "pin must remain held across retry backoff sleep")
            state["events"].append("sleep")
            now[0] += dt

        def transient_replace(s, d):
            self.assertTrue(state["active"], "pin must remain held across every replace attempt")
            state["events"].append("replace")
            attempts[0] += 1
            if attempts[0] == 1:
                err = PermissionError("sharing violation")
                err.winerror = 32
                raise err
            return real_replace(s, d)

        with mock.patch.object(locks, "is_windows", return_value=True), \
                mock.patch.object(locks, "is_symlink_or_reparse_point", return_value=False), \
                mock.patch.object(_win32_security, "win32_pin_directory", side_effect=fake_pin), \
                mock.patch.object(_win32_security, "win32_create_private_temp_file", side_effect=fake_create_temp), \
                mock.patch.object(os, "replace", side_effect=transient_replace), \
                mock.patch.object(Path, "unlink", new=tracking_unlink):
            locks.atomic_write_bytes(
                dst, b"v2", anchor=self.tmp, timeout=0.5, monotonic=lambda: now[0], sleep=fake_sleep
            )
        self.assertEqual(state["enter_count"], 1)
        self.assertFalse(state["active"])
        self.assertEqual(dst.read_bytes(), b"v2")
        self.assertEqual(state["events"], ["pin_enter", "stage", "replace", "sleep", "replace", "unlink", "pin_exit"])

        # 2) atomic_write_bytes: retry exhaustion -> failure cleanup unlinks staged temp under SAME single pin.
        dst_fail = self.tmp / "continuous-fail.json"
        dst_fail.write_bytes(b"stable")
        state, fake_pin, fake_create_temp, tracking_unlink = make_harness()
        now[0] = 0.0

        def always_fail_replace(s, d):
            self.assertTrue(state["active"], "pin must remain held across failing replace attempts")
            state["events"].append("replace")
            err = PermissionError("persistent lock")
            err.winerror = 32
            raise err

        with mock.patch.object(locks, "is_windows", return_value=True), \
                mock.patch.object(locks, "is_symlink_or_reparse_point", return_value=False), \
                mock.patch.object(_win32_security, "win32_pin_directory", side_effect=fake_pin), \
                mock.patch.object(_win32_security, "win32_create_private_temp_file", side_effect=fake_create_temp), \
                mock.patch.object(os, "replace", side_effect=always_fail_replace), \
                mock.patch.object(Path, "unlink", new=tracking_unlink):
            with self.assertRaises(PermissionError):
                locks.atomic_write_bytes(
                    dst_fail, b"failed", anchor=self.tmp, timeout=0.05, monotonic=lambda: now[0], sleep=fake_sleep
                )
        self.assertEqual(state["enter_count"], 1)
        self.assertFalse(state["active"])
        self.assertEqual(dst_fail.read_bytes(), b"stable")
        self.assertEqual(len(state["staged"]), 1)
        self.assertFalse(next(iter(state["staged"])).exists())
        self.assertEqual(state["events"][:3], ["pin_enter", "stage", "replace"])
        self.assertIn("sleep", state["events"])
        self.assertEqual(state["events"][-2:], ["unlink", "pin_exit"])

        # 3) atomic_replace direct: single continuous pin across retry backoff sleep.
        src_rep = self.tmp / "direct-src.tmp"
        dst_rep = self.tmp / "direct-dst.json"
        src_rep.write_bytes(b"next")
        dst_rep.write_bytes(b"prev")
        state, fake_pin, _, _ = make_harness()
        now[0] = 0.0
        attempts[0] = 0
        with mock.patch.object(locks, "is_windows", return_value=True), \
                mock.patch.object(locks, "is_symlink_or_reparse_point", return_value=False), \
                mock.patch.object(_win32_security, "win32_pin_directory", side_effect=fake_pin), \
                mock.patch.object(os, "replace", side_effect=transient_replace):
            locks.atomic_replace(
                src_rep, dst_rep, anchor=self.tmp, timeout=0.5, monotonic=lambda: now[0], sleep=fake_sleep
            )
        self.assertEqual(state["enter_count"], 1)
        self.assertFalse(state["active"])
        self.assertEqual(dst_rep.read_bytes(), b"next")
        self.assertEqual(state["events"], ["pin_enter", "replace", "sleep", "replace", "pin_exit"])

        # 4) publish_immutable_bytes: create, duplicate (FileExistsError), and failure cleanup under ONE pin.
        imm = self.tmp / "continuous-imm.json"
        for label, link_mode, expected_res in (
            ("create", "real", True),
            ("duplicate", "real", False),
            ("error", "enospc", "raises"),
        ):
            with self.subTest(publish_case=label):
                state, fake_pin, fake_create_temp, tracking_unlink = make_harness()

                def tracking_link(s, d):
                    self.assertTrue(state["active"], "pin must remain held during os.link")
                    state["events"].append("link")
                    if link_mode == "enospc":
                        raise OSError(errno.ENOSPC, "no space left")
                    return real_link(s, d)

                with mock.patch.object(locks, "is_windows", return_value=True), \
                        mock.patch.object(locks, "is_symlink_or_reparse_point", return_value=False), \
                        mock.patch.object(_win32_security, "win32_pin_directory", side_effect=fake_pin), \
                        mock.patch.object(_win32_security, "win32_create_private_temp_file", side_effect=fake_create_temp), \
                        mock.patch.object(os, "link", side_effect=tracking_link), \
                        mock.patch.object(Path, "unlink", new=tracking_unlink):
                    if expected_res == "raises":
                        with self.assertRaises(OSError):
                            locks.publish_immutable_bytes(imm, b"imm-err", anchor=self.tmp)
                    else:
                        self.assertEqual(locks.publish_immutable_bytes(imm, b"imm-v1", anchor=self.tmp), expected_res)
                self.assertEqual(state["enter_count"], 1)
                self.assertFalse(state["active"])
                self.assertEqual(state["events"], ["pin_enter", "stage", "link", "unlink", "pin_exit"])
                self.assertFalse(next(iter(state["staged"])).exists())
        self.assertEqual(imm.read_bytes(), b"imm-v1")

    def test_win32_launch_requires_job_list_and_closes_pipes_without_leaks(self):
        # C7: JOB_LIST attribute failure propagates before CreateProcessW is ever called.
        def make_fake_k32(*, fail_job_list=False):
            k32 = mock.MagicMock()
            k32.closed_handles = []
            k32.deleted_attr_lists = 0
            k32.next_handle = 1000

            def alloc():
                k32.next_handle += 1
                return k32.next_handle

            k32.CreateJobObjectW.side_effect = lambda *_a: alloc()
            k32.SetInformationJobObject.return_value = 1
            k32.CreatePipe.side_effect = lambda r_p, w_p, *_a: (
                setattr(r_p._obj, "value", alloc()) or setattr(w_p._obj, "value", alloc()) or 1
            )
            k32.SetHandleInformation.return_value = 1
            k32.GetStdHandle.return_value = 500
            k32.GetCurrentProcess.return_value = 1
            k32.DuplicateHandle.side_effect = lambda _a, _b, _c, dup_p, *_r: (
                setattr(dup_p._obj, "value", alloc()) or 1
            )

            def init_attr(buf, count, _f, size_p):
                if buf is None:
                    size_p._obj.value = 64
                    return 0
                return 1

            k32.InitializeProcThreadAttributeList.side_effect = init_attr

            def upd_attr(_buf, _f, attr, *_r):
                if fail_job_list and attr == _win32_launch.PROC_THREAD_ATTRIBUTE_JOB_LIST:
                    return 0
                return 1

            k32.UpdateProcThreadAttribute.side_effect = upd_attr
            k32.DeleteProcThreadAttributeList.side_effect = lambda _b: setattr(
                k32, "deleted_attr_lists", k32.deleted_attr_lists + 1
            )

            def create_proc(*args):
                pi = args[-1]._obj
                pi.hProcess = alloc()
                pi.hThread = alloc()
                pi.dwProcessId = 4242
                return 1

            k32.CreateProcessW.side_effect = create_proc
            k32.IsProcessInJob.side_effect = lambda _p, _j, flag_p: (setattr(flag_p._obj, "value", 1) or 1)
            k32.TerminateJobObject.return_value = 1
            k32.TerminateProcess.return_value = 1
            k32.CloseHandle.side_effect = lambda h: k32.closed_handles.append(
                h.value if hasattr(h, "value") else h
            ) or 1
            return k32

        @contextmanager
        def fake_sa(**_kw):
            yield _win32_security._SECURITY_ATTRIBUTES(), None, None

        k32_c7 = make_fake_k32(fail_job_list=True)
        with mock.patch.object(_win32_launch, "_k32", return_value=k32_c7), \
                mock.patch.object(_win32_launch, "resolve_windows_executable", return_value=r"C:\Python\python.exe"), \
                mock.patch.object(_win32_security, "build_private_security_attributes", side_effect=fake_sa), \
                mock.patch.object(ctypes, "get_last_error", return_value=87, create=True), \
                mock.patch.object(ctypes, "WinError", side_effect=lambda err=0: OSError(f"WinError {err}"), create=True):
            with self.assertRaisesRegex(OSError, "WinError 87"):
                _win32_launch.WindowsLaunch(["python.exe"], cwd=self.tmp, env={})
        self.assertEqual(k32_c7.CreateProcessW.call_count, 0)
        self.assertEqual(k32_c7.deleted_attr_lists, 1)

        # C11(a): failure in second open_osfhandle closes stdout stream and err_r handle each exactly once.
        k32_c11a = make_fake_k32()
        opened_streams = []
        closed_fds = []
        osf_calls = [0]

        def fake_open_osfhandle(hval, _flags):
            osf_calls[0] += 1
            if osf_calls[0] == 1:
                return 701
            raise OSError("second open_osfhandle failed")

        class DummyStream:
            def __init__(self, fd):
                self.fd = fd
                self.close_count = 0

            def close(self):
                self.close_count += 1

        def fake_fdopen(fd, *_a, **_kw):
            s = DummyStream(fd)
            opened_streams.append(s)
            return s

        fake_msvcrt = types.SimpleNamespace(open_osfhandle=fake_open_osfhandle)
        with mock.patch.dict(sys.modules, {"msvcrt": fake_msvcrt}), \
                mock.patch.object(_win32_launch, "_k32", return_value=k32_c11a), \
                mock.patch.object(_win32_launch, "resolve_windows_executable", return_value=r"C:\Python\python.exe"), \
                mock.patch.object(_win32_security, "build_private_security_attributes", side_effect=fake_sa), \
                mock.patch.object(os, "fdopen", side_effect=fake_fdopen), \
                mock.patch.object(os, "close", side_effect=lambda fd: closed_fds.append(fd)), \
                mock.patch.object(ctypes, "get_last_error", return_value=0, create=True):
            with self.assertRaisesRegex(OSError, "second open_osfhandle failed"):
                _win32_launch.WindowsLaunch(["python.exe"], cwd=self.tmp, env={})
        self.assertEqual(len(opened_streams), 1)
        self.assertEqual(opened_streams[0].close_count, 1)
        self.assertEqual(closed_fds, [])
        # Every Win32 handle allocated except the adopted out_r (1002) is closed exactly once.
        self.assertEqual(len(k32_c11a.closed_handles), len(set(k32_c11a.closed_handles)))
        self.assertNotIn(1002, k32_c11a.closed_handles)  # transferred to CRT fd 701 -> DummyStream
        self.assertIn(1004, k32_c11a.closed_handles)     # err_r closed once on open_osfhandle error

        # C11(b): failure in second os.fdopen closes stdout stream once and err_fd once (never CloseHandle(err_r)).
        k32_c11b = make_fake_k32()
        opened_streams.clear()
        closed_fds.clear()
        fd_seq = iter([801, 802])

        def fake_fdopen_second_fail(fd, *_a, **_kw):
            if fd == 802:
                raise OSError("second fdopen failed")
            s = DummyStream(fd)
            opened_streams.append(s)
            return s

        fake_msvcrt_b = types.SimpleNamespace(open_osfhandle=lambda _h, _f: next(fd_seq))
        with mock.patch.dict(sys.modules, {"msvcrt": fake_msvcrt_b}), \
                mock.patch.object(_win32_launch, "_k32", return_value=k32_c11b), \
                mock.patch.object(_win32_launch, "resolve_windows_executable", return_value=r"C:\Python\python.exe"), \
                mock.patch.object(_win32_security, "build_private_security_attributes", side_effect=fake_sa), \
                mock.patch.object(os, "fdopen", side_effect=fake_fdopen_second_fail), \
                mock.patch.object(os, "close", side_effect=lambda fd: closed_fds.append(fd)), \
                mock.patch.object(ctypes, "get_last_error", return_value=0, create=True):
            with self.assertRaisesRegex(OSError, "second fdopen failed"):
                _win32_launch.WindowsLaunch(["python.exe"], cwd=self.tmp, env={})
        self.assertEqual(len(opened_streams), 1)
        self.assertEqual(opened_streams[0].close_count, 1)
        self.assertEqual(closed_fds, [802])
        self.assertEqual(len(k32_c11b.closed_handles), len(set(k32_c11b.closed_handles)))
        self.assertNotIn(1002, k32_c11b.closed_handles)
        self.assertNotIn(1004, k32_c11b.closed_handles)

    def test_win32_create_private_temp_file_unlinks_staged_file_on_handle_conversion_failure(self):
        # C20: if _handle_to_file_obj raises after CreateFileW succeeds, the handle/fd is closed
        # first and the newly created temp file is unlinked while the directory pin is still held.
        @contextmanager
        def fake_sa(**_kw):
            yield _win32_security._SECURITY_ATTRIBUTES(), None, None

        # Case 1: msvcrt.open_osfhandle fails -> CloseHandle(handle) runs, then cand.unlink inside pin.
        events = []
        pin_active = [False]
        created_paths = []
        k32 = mock.MagicMock()

        def fake_create_file(path, *_a):
            created_paths.append(Path(path))
            return 606

        def fake_close_handle(h):
            events.append(("close_handle", h, pin_active[0]))
            return 1

        k32.CreateFileW.side_effect = fake_create_file
        k32.CloseHandle.side_effect = fake_close_handle

        @contextmanager
        def fake_pin(*_a, **_kw):
            pin_active[0] = True
            events.append("pin_enter")
            try:
                yield 99
            finally:
                pin_active[0] = False
                events.append("pin_exit")

        real_unlink = Path.unlink

        def tracking_unlink(path_self, missing_ok=False):
            events.append(("unlink", path_self, pin_active[0], missing_ok))
            return real_unlink(path_self, missing_ok=missing_ok)

        fake_msvcrt_fail = types.SimpleNamespace(
            open_osfhandle=mock.Mock(side_effect=OSError("osf conversion failed"))
        )
        with mock.patch.dict(sys.modules, {"msvcrt": fake_msvcrt_fail}), \
                mock.patch.object(_win32_security, "_dlls", return_value=(k32, mock.MagicMock())), \
                mock.patch.object(_win32_security, "_pin_directory_chain", side_effect=fake_pin), \
                mock.patch.object(_win32_security, "build_private_security_attributes", side_effect=fake_sa), \
                mock.patch.object(Path, "unlink", new=tracking_unlink):
            with self.assertRaisesRegex(OSError, "osf conversion failed"):
                _win32_security.win32_create_private_temp_file(self.tmp)
        self.assertEqual(len(created_paths), 1)
        self.assertEqual(
            events,
            ["pin_enter", ("close_handle", 606, True), ("unlink", created_paths[0], True, True), "pin_exit"],
        )

        # Case 2: os.fdopen fails after open_osfhandle transfers ownership -> os.close(fd), then unlink inside pin.
        events.clear()
        created_paths.clear()
        fake_msvcrt_ok = types.SimpleNamespace(open_osfhandle=mock.Mock(return_value=777))
        with mock.patch.dict(sys.modules, {"msvcrt": fake_msvcrt_ok}), \
                mock.patch.object(_win32_security, "_dlls", return_value=(k32, mock.MagicMock())), \
                mock.patch.object(_win32_security, "_pin_directory_chain", side_effect=fake_pin), \
                mock.patch.object(_win32_security, "build_private_security_attributes", side_effect=fake_sa), \
                mock.patch.object(os, "fdopen", side_effect=OSError("fdopen failed")), \
                mock.patch.object(os, "close", side_effect=lambda fd: events.append(("close_fd", fd, pin_active[0]))), \
                mock.patch.object(Path, "unlink", new=tracking_unlink):
            with self.assertRaisesRegex(OSError, "fdopen failed"):
                _win32_security.win32_create_private_temp_file(self.tmp)
        self.assertEqual(len(created_paths), 1)
        self.assertEqual(
            events,
            ["pin_enter", ("close_fd", 777, True), ("unlink", created_paths[0], True, True), "pin_exit"],
        )

    @unittest.skipUnless(sys.platform == "win32", "Windows kernel delete sharing")
    def test_win32_pin_directory_blocks_empty_directory_rename_until_released(self):
        # C8 live kernel verification: holding win32_pin_directory on an empty directory
        # with no open child handles prevents rename/delete until the pin is released.
        pinned_dir = self.tmp / "empty_pin_dir"
        renamed_dir = self.tmp / "empty_pin_dir_renamed"
        pinned_dir.mkdir()
        with _win32_security.win32_pin_directory(pinned_dir, anchor=self.tmp):
            with self.assertRaises(PermissionError):
                os.rename(pinned_dir, renamed_dir)
        os.rename(pinned_dir, renamed_dir)
        self.assertTrue(renamed_dir.is_dir())
        self.assertFalse(pinned_dir.exists())


if __name__ == "__main__":
    unittest.main()
