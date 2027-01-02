"""Exercise private strategy, dispatch and workflow-state path boundaries."""
import json
import stat
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from communication import state, store
from communication.contracts import digest
from home_isolation import isolate_home
from platform_compat import (
    Win32AceInfo,
    Win32SecurityInfo,
    atomic_write_bytes,
    ensure_private_dir,
    evaluate_win32_security,
    is_symlink_or_reparse_point,
    read_private_bytes,
    verify_private_file,
)
from policy import preferences, test_gate


class PlatformSecurity(unittest.TestCase):
    def setUp(self):
        self.home = isolate_home(self)

    def git(self, cwd, *args):
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, encoding="utf-8", timeout=15
        ).stdout.strip()

    def alias_directory(self, alias, target):
        if sys.platform == "win32":
            subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(target)],
                check=True, capture_output=True, timeout=10,
            )
            def remove_junction():
                try:
                    attrs = alias.lstat().st_file_attributes
                except FileNotFoundError:
                    return
                if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    alias.rmdir()

            self.addCleanup(remove_junction)
        else:
            alias.symlink_to(target, target_is_directory=True)
            self.addCleanup(lambda: alias.unlink() if alias.is_symlink() else None)

    def private_json(self, path, data):
        if sys.platform == "win32":
            atomic_write_bytes(path, json.dumps(data).encode("utf-8"))
        else:
            path.write_text(json.dumps(data), encoding="utf-8")
            path.chmod(0o600)

    def private_dir(self, path):
        if sys.platform == "win32":
            ensure_private_dir(path, create=True)
        else:
            path.mkdir(mode=0o700)

    def rewrite_file(self, path, data):
        if sys.platform == "win32" and path.exists():
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
            kernel32.GetFileAttributesW.restype = ctypes.c_uint32
            kernel32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
            kernel32.SetFileAttributesW.restype = ctypes.c_int
            attrs = kernel32.GetFileAttributesW(str(path))
            if attrs != 0xFFFFFFFF:
                cleared = attrs & ~(0x1 | 0x2 | 0x4)  # READONLY | HIDDEN | SYSTEM
                if cleared != attrs:
                    kernel32.SetFileAttributesW(str(path), cleared or 0x80)  # FILE_ATTRIBUTE_NORMAL
        if path.exists():
            with open(path, "r+b") as handle:
                handle.seek(0)
                handle.write(data)
                handle.truncate()
        else:
            path.write_bytes(data)

    def test_preferences_fresh_home_anchor_creation_and_unsafe_anchor_rejection(self):
        anchor = self.home / ".config"
        strategy = anchor / "t3-workflow"
        initial = preferences.read_preferences({})
        self.assertFalse(anchor.exists(), "Reading absent preferences must leave HOME untouched")
        updated = preferences.save_preferences({}, scope="global", revision=initial["revision"], tier="deep")
        self.assertEqual(updated["effective"]["tier"], "deep")
        self.assertTrue(anchor.is_dir())

        displaced = self.home / "displaced-config"
        anchor.rename(displaced)
        self.alias_directory(anchor, displaced)
        if sys.platform == "win32":
            for operation in (
                lambda: preferences.read_preferences({}),
                lambda: preferences.save_preferences({}, scope="global", revision=updated["revision"], tier="standard"),
            ):
                with self.subTest(operation=operation):
                    with self.assertRaisesRegex((ValueError, OSError), "unsafe strategy (path|directory)"):
                        operation()
        else:
            # POSIX retains its existing symlink policy for ~/.config dotfiles layouts,
            # while Windows mode rejects reparse-point ~/.config anchors fail-closed.
            linked = preferences.read_preferences({})
            self.assertEqual(linked["effective"]["tier"], "deep")
            saved = preferences.save_preferences({}, scope="global", revision=linked["revision"], tier="standard")
            self.assertEqual(saved["effective"]["tier"], "standard")
            restored = preferences.save_preferences({}, scope="global", revision=saved["revision"], tier="deep")
            self.assertEqual(restored["effective"]["tier"], "deep")
            with patch.object(preferences, "is_windows", return_value=True):
                for operation in (
                    lambda: preferences.read_preferences({}),
                    lambda: preferences.save_preferences({}, scope="global", revision=restored["revision"], tier="standard"),
                ):
                    with self.subTest(windows_mode=operation):
                        with self.assertRaisesRegex((ValueError, OSError), "unsafe strategy (path|directory)"):
                            operation()
        if sys.platform == "win32":
            anchor.rmdir()
        else:
            anchor.unlink()
        displaced.rename(anchor)
        self.assertEqual(preferences.read_preferences({})["effective"]["tier"], "deep")

        self.assertFalse(is_symlink_or_reparse_point(anchor))
        ensure_private_dir(strategy, anchor=anchor)
        for leaf in ("strategy.json", "strategy.lock"):
            verify_private_file(strategy / leaf, anchor=anchor)

        moved_strategy = anchor / "other-strategy"
        strategy.rename(moved_strategy)
        self.alias_directory(strategy, moved_strategy)
        with self.assertRaisesRegex((ValueError, OSError), "unsafe strategy (path|directory)"):
            preferences.read_preferences({})
        self.assertEqual(json.loads((moved_strategy / "strategy.json").read_bytes())["global_layer"]["tier"], "deep")

    def test_junction_rejection_across_store_markers_and_discovery(self):
        repo = self.home / "repo"
        self.git(self.home, "init", "-q", str(repo))
        self.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--allow-empty", "-qm", "seed")
        issued = time.time()
        child = self.home / "child"
        self.git(repo, "worktree", "add", "-q", "-b", "child", str(child))
        common = state.common(repo)
        child_git = common / "worktrees" / child.name
        head = self.git(repo, "rev-parse", "HEAD")

        foreign_flow = self.home / "foreign-flow"
        self.private_dir(foreign_flow)
        self.private_json(foreign_flow / (digest(["lead", "task"]) + ".json"),
                          dict(version=1, coordinator="lead", task="task"))
        self.alias_directory(common / "t3-flow-v1", foreign_flow)
        self.assertFalse(store.is_absent(repo, "lead", "task"))
        for read in (store.peek, store.read):
            with self.subTest(operation=read.__name__):
                with self.assertRaisesRegex((ValueError, OSError), "unsafe dispatch directory"):
                    read(repo, "lead", "task")
        self.assertFalse(store.is_absent(repo, "lead", "absent-task"),
                         "A reparse-point directory cannot prove record absence")

        ordinary = dict(schemaVersion=1, stage="stage2-implementing", worktreeRoot=str(repo),
                        taskBranch=self.git(repo, "branch", "--show-current"))
        forbidden = self.home / "forbidden"
        forbidden.mkdir()
        outside_state = forbidden / "t3-workflow-state.json"
        outside_state.write_text(json.dumps(ordinary), encoding="utf-8")
        inside_state = common / "t3-workflow-state.json"
        inside_state.write_text(json.dumps(ordinary), encoding="utf-8")
        self.assertEqual(test_gate.discover_context(repo)["role"], "host")
        info = dict(worktreeRoot=child, gitDir=child_git, gitCommonDir=common, head=head, branch="child")

        marker_dir = common / "t3-test-gate-delegates"
        foreign_markers = self.home / "foreign-markers"
        self.private_dir(foreign_markers)
        marker = dict(parentHead=head, parentStateFile=str(inside_state), issuedEpoch=issued)
        self.private_json(foreign_markers / "claim.json", marker)
        self.alias_directory(marker_dir, foreign_markers)
        with self.subTest(branch="marker directory"):
            self.assertIsNone(test_gate._active_delegate_marker_matches(common, info))
        if sys.platform == "win32":
            marker_dir.rmdir()
        else:
            marker_dir.unlink()
        self.private_dir(marker_dir)
        entry = marker_dir / "claim.json"
        self.private_json(entry, marker)
        self.assertEqual(test_gate.discover_context(child)["matchedBy"], "dispatch-marker")

        entry.unlink()
        try:
            entry.symlink_to(foreign_markers / "claim.json")
        except OSError as exc:
            if sys.platform != "win32" or getattr(exc, "winerror", None) != 1314:
                raise
            self.alias_directory(entry, foreign_markers)
        with self.subTest(branch="marker entry"):
            self.assertIsNone(test_gate._active_delegate_marker_matches(common, info))
        if entry.is_symlink():
            entry.unlink()
        else:
            entry.rmdir()

        bad_candidate_dir = common / "worktrees" / "alias"
        self.alias_directory(bad_candidate_dir, forbidden)
        with self.subTest(branch="escaping marker state"):
            self.private_json(entry, dict(marker, parentStateFile=str(outside_state)))
            self.assertIsNone(test_gate.discover_context(child))
        with self.subTest(branch="marker state under junction"):
            self.private_json(entry, dict(marker, parentStateFile=str(bad_candidate_dir / outside_state.name)))
            self.assertIsNone(test_gate.discover_context(child))
        entry.unlink(missing_ok=True)

        # Git can read this checkout through the alias, but its raw gitDir
        # must not govern the checkout as a direct-host workflow.
        git_pointer = child / ".git"
        pointer_bytes = git_pointer.read_bytes()
        alias = common / "worktrees" / "linked-gitdir"
        self.alias_directory(alias, child_git)
        child_state = child_git / outside_state.name
        child_state.write_text(json.dumps(dict(ordinary, worktreeRoot=str(child), taskBranch="child")),
                               encoding="utf-8")
        self.assertEqual(test_gate.discover_context(child)["role"], "host")
        try:
            self.rewrite_file(git_pointer, f"gitdir: {alias.as_posix()}\n".encode("utf-8"))
            self.assertEqual(self.git(child, "rev-parse", "HEAD"), head)
            with self.subTest(branch="direct host gitDir"):
                self.assertIsNone(test_gate.discover_context(child))
        finally:
            self.rewrite_file(git_pointer, pointer_bytes)
            child_state.unlink(missing_ok=True)

        # Give the linked candidate a valid registration that would win if the reader followed the alias.
        delegates = [dict(terminalState="active", canonicalWorktreePath=str(child))]
        outside_state.write_text(json.dumps(dict(ordinary, ownership=dict(allDelegates=delegates))),
                                 encoding="utf-8")
        with self.subTest(branch="candidate scan"):
            self.assertIsNone(test_gate.discover_context(child))

    def test_win32_acl_policy_rejects_untrusted_or_unverifiable_access(self):
        user = "S-1-5-21-1-2-3-1001"
        owner = Win32AceInfo(0, user, 0x1F01FF)
        owner_rights = Win32AceInfo(0, "S-1-3-4", 0x1F01FF)
        clean = Win32SecurityInfo(user, user, True, True, (owner,))
        cases = [
            ("TokenUser", clean, True),
            ("protected owner rights", clean._replace(aces=(owner_rights,)), True),
            ("foreign owner", clean._replace(owner_sid="S-1-5-32-544"), False),
            ("non-NTFS", clean._replace(is_local_ntfs=False), False),
            ("missing DACL", clean._replace(dacl_present=False), False),
            ("no owner access", clean._replace(aces=()), False),
            ("unprotected DACL", clean._replace(dacl_protected=False), False),
            ("unprotected owner rights", clean._replace(dacl_protected=False, aces=(owner_rights,)), False),
            ("unknown ACE", clean._replace(aces=(owner, Win32AceInfo(9, user, 1))), False),
            ("unexpected inheritance", clean._replace(aces=(owner._replace(inherited=True),)), False),
        ]
        for sid in ("S-1-1-0", "S-1-5-11", "S-1-5-32-545", "S-1-5-4", "S-1-5-21-1-2-3-1002"):
            for mask in (0x1, 0x2, 0x10000, 0x40000):
                deny = Win32AceInfo(1, sid, mask)
                allow = Win32AceInfo(0, sid, mask)
                cases.append(((sid, mask), clean._replace(aces=(deny, owner, owner_rights, allow)), False))
        for name, info, expected in cases:
            with self.subTest(case=name):
                ok, reason = evaluate_win32_security(info)
                self.assertEqual(ok, expected, reason)

    @unittest.skipIf(sys.platform == "win32", "POSIX mode bits")
    def test_posix_private_modes_and_symlink_rejection(self):
        directory = self.home / "private"
        ensure_private_dir(directory, create=True)
        file = directory / "body"
        atomic_write_bytes(file, b"private")
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        alias = directory / "alias"
        alias.symlink_to(file)
        with self.assertRaises((ValueError, OSError)):
            read_private_bytes(alias, anchor=directory)
        file.chmod(0o644)
        with self.assertRaises((ValueError, OSError)):
            verify_private_file(file)
        directory.chmod(0o755)
        with self.assertRaises((ValueError, OSError)):
            ensure_private_dir(directory)

    @unittest.skipUnless(sys.platform == "win32", "Windows NTFS ACLs")
    def test_native_ntfs_rejects_acl_grant_and_directory_junction(self):
        directory = self.home / "private"
        ensure_private_dir(directory, create=True)
        file = directory / "body"
        atomic_write_bytes(file, b"private")
        self.assertEqual(read_private_bytes(file, anchor=directory), b"private")
        alias = self.home / "alias"
        self.alias_directory(alias, directory)
        self.assertTrue(is_symlink_or_reparse_point(alias))
        with self.assertRaises((ValueError, OSError)):
            read_private_bytes(alias / "body", anchor=self.home)
        subprocess.run(["icacls.exe", str(file), "/grant", "*S-1-1-0:(R)"],
                       check=True, capture_output=True, timeout=10)
        with self.assertRaises((ValueError, OSError)):
            verify_private_file(file, anchor=directory)
