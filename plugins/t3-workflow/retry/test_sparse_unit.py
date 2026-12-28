"""Unit tests for sparse-checkout handling in retry captures, adoption and candidate removal."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "tests"))

from home_isolation import isolate_home
from retry import snapshots as snap
from retry.snapshots import CONTENT, GITLINK, MISSING, OBSTRUCTED, REF_PREFIX, _git, _git_bytes
from retry.store import RetryStore

OID = b"1" * 40


class SparseUnit(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.make_repo("repo")

    # --- fixtures

    def make_repo(self, name):
        repo = self.home / name
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        for path in ("in/keep.txt", "in/gone.txt", "out/a.txt", "out/b.txt", "top.txt"):
            self.write(repo, path, f"base {path}\n")
        (repo / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
        self.commit(repo)
        return repo

    def commit(self, repo, *add):
        _git(repo, "add", *(add or ("-A",)))
        _git(repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid", "commit", "--no-gpg-sign", "-qm", "c")

    def write(self, repo, path, text):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")

    def cone(self, repo=None):
        _git(repo or self.repo, "sparse-checkout", "set", "in")

    def clear_bit(self, *paths):
        _git(self.repo, "-c", "core.sparseCheckout=false", "update-index", "--no-skip-worktree", *paths)

    def names(self, a, b):
        return {p: entry[4] for p, entry in snap._diff_tree_raw(self.repo, a, b).items()}

    def broken_rules(self, stdout=b"", code=129):
        real = snap._git_bytes

        def fake(cwd, *args, **kwargs):
            if "check-rules" in args:
                return subprocess.CompletedProcess(args, code, stdout, b"usage: git sparse-checkout")
            return real(cwd, *args, **kwargs)
        return patch.object(snap, "_git_bytes", side_effect=fake)

    # --- parsing and classification

    def test_class_table(self):
        root = self.home / "classes"
        root.mkdir()
        for path in ("file", "full/x", "sub/.git/HEAD", "stray/x", "real/leaf"):
            self.write(root, path, "x")
        (root / "empty").mkdir()
        os.symlink("nowhere", root / "dangling")
        os.symlink("real", root / "via")
        for path, blob, link in (
            ("file", CONTENT, CONTENT),
            ("dangling", CONTENT, CONTENT),
            ("absent", MISSING, MISSING),
            ("absent/deep/leaf", MISSING, MISSING),
            ("via/leaf", MISSING, MISSING),
            ("file/leaf", MISSING, MISSING),
            ("empty", MISSING, GITLINK),
            ("full", OBSTRUCTED, OBSTRUCTED),
            ("sub", OBSTRUCTED, GITLINK),
            ("stray", OBSTRUCTED, OBSTRUCTED),
            ("real/leaf", CONTENT, CONTENT),
        ):
            for mode, expected in ((b"100644", blob), (b"160000", link)):
                with self.subTest(path=path, mode=mode):
                    self.assertEqual(snap._classify_entry(os.fsencode(root), path.encode(), mode, {}), expected)

        os.mkfifo(root / "pipe")
        with self.assertRaisesRegex(RuntimeError, "pipe"):
            snap._classify_entry(os.fsencode(root), b"pipe", b"100644", {})
        with patch("os.lstat", side_effect=PermissionError(13, "denied")):
            with self.assertRaisesRegex(RuntimeError, "cannot inspect real/leaf"):
                snap._classify_entry(os.fsencode(root), b"real/leaf", b"100644", {})

    def test_stage_records_keep_raw_names_and_reject_malformed_output(self):
        raw = (b"S 100644 " + OID + b" 0\tout/tab\tline\n\xff\0" b"h 160000 " + OID + b" 0\tsub\0")
        self.assertEqual(snap._parse_stage_entries(raw), {
            b"out/tab\tline\n\xff": (b"S", b"100644", OID), b"sub": (b"h", b"160000", OID)})
        self.assertEqual(snap._parse_stage_entries(b""), {})
        good = b"H 100644 " + OID + b" 0\ta\0"
        for bad in (good[:-1], good + b"\0", good + good, good.replace(b"\t", b" "), good.replace(b" 0\t", b"\t"),
                    good.replace(b"H ", b""), good.replace(b"100644", b"644")):
            with self.subTest(bad=bad), self.assertRaisesRegex(RuntimeError, "malformed"):
                snap._parse_stage_entries(bad)

    def test_malformed_diff_is_not_an_empty_diff(self):
        meta = b":100644 100644 " + OID + b" " + OID + b" M"
        for bad in (meta + b"\0a", meta + b"\0", b"100644\0a\0"):
            with self.subTest(bad=bad), patch.object(snap, "_git_bytes") as run:
                run.return_value.stdout = bad
                with self.assertRaisesRegex(RuntimeError, "malformed"):
                    snap._diff_tree_raw(self.repo, "a", "b")

    # --- detection and selection

    def test_sparse_path_detection(self):
        self.assertEqual(snap._sparse_view(self.repo), (False, set()))
        with patch.object(snap, "_collect_sparse_tree", side_effect=AssertionError("full checkout")):
            snap.capture_tree_commit(self.repo)

        _git(self.repo, "update-index", "--skip-worktree", "top.txt")
        _git(self.repo, "update-index", "--skip-worktree", "in/keep.txt")
        _git(self.repo, "update-index", "--assume-unchanged", "in/keep.txt")
        self.assertEqual(snap._sparse_view(self.repo), (False, {b"top.txt", b"in/keep.txt"}))
        _git(self.repo, "update-index", "--no-skip-worktree", "top.txt", "in/keep.txt")

        self.cone()
        self.assertEqual(snap._sparse_view(self.repo), (True, {b"out/a.txt", b"out/b.txt"}))
        # The bit counts as set, although Git clears it in memory for a path that is present.
        self.write(self.repo, "out/a.txt", "edit\n")
        self.assertIn(b"out/a.txt", snap._sparse_view(self.repo)[1])

        rules = snap._git_path(self.repo, "info/sparse-checkout")
        saved = rules.read_bytes()
        rules.unlink()
        self.assertEqual(snap._sparse_state(self.repo), (True, False))
        rules.mkdir()
        with self.assertRaises(OSError):
            snap._sparse_state(self.repo)
        rules.rmdir()
        rules.write_bytes(saved)
        _git(self.repo, "config", "--worktree", "core.sparseCheckout", "false")
        self.assertEqual(snap._sparse_state(self.repo), (False, False))
        _git(self.repo, "config", "--worktree", "core.sparseCheckout", "maybe")
        with self.assertRaises(RuntimeError):
            snap._sparse_state(self.repo)

    def test_exclusion_by_bit_and_by_rules(self):
        self.cone()
        entries = {b"in/keep.txt": (True, MISSING), b"in/gone.txt": (False, MISSING),
                   b"out/a.txt": (False, MISSING), b"out/b.txt": (True, CONTENT)}
        expected = {b"in/keep.txt", b"out/a.txt", b"out/b.txt"}
        self.assertEqual(snap._select_excluded(self.repo, entries, True), (expected, expected))
        flagged = {b"in/keep.txt", b"out/b.txt"}
        self.assertEqual(snap._select_excluded(self.repo, entries, False), (flagged, flagged))

    def test_failed_rules_only_widen_the_reread(self):
        decided = {b"in/a": (False, CONTENT), b"sub": (False, GITLINK), b"out/x": (True, MISSING)}
        for stdout, code in ((b"", 129), (b"in/a\0out/other\0", 0), (b"in/a", 0)):
            with self.subTest(stdout=stdout, code=code), self.broken_rules(stdout, code):
                self.assertEqual(snap._select_excluded(self.repo, decided, True), ({b"out/x"}, set(decided)))
                for cls in (MISSING, OBSTRUCTED):
                    with self.assertRaisesRegex(RuntimeError, "Git 2.41.*in/gone"):
                        snap._select_excluded(self.repo, {**decided, b"in/gone": (False, cls)}, True)

    # --- capture

    def test_capture_in_each_sparse_setup(self):
        def manual(repo):
            _git(repo, "update-index", "--skip-worktree", "out/a.txt", "out/b.txt")
            (repo / "out/b.txt").unlink()

        def both_flags(repo):
            manual(repo)
            _git(repo, "update-index", "--assume-unchanged", "out/a.txt")

        def expected_outside(repo):
            self.cone(repo)
            _git(repo, "config", "sparse.expectFilesOutsideOfPatterns", "true")

        setups = dict(
            cone=self.cone, manual=manual, both_flags=both_flags, expected_outside=expected_outside,
            patterns=lambda repo: _git(repo, "sparse-checkout", "set", "--no-cone", "/*", "!/out/"),
            sparse_index=lambda repo: _git(repo, "sparse-checkout", "set", "--sparse-index", "in"),
        )
        for name, setup in setups.items():
            with self.subTest(setup=name):
                self.repo = self.make_repo(f"setup-{name}")
                setup(self.repo)
                self.write(self.repo, "out/a.txt", "hidden edit\n")
                self.write(self.repo, "out/new.txt", "hidden addition\n")
                self.write(self.repo, "out/x.ignored", "ignored\n")
                (self.repo / "in/gone.txt").unlink()
                index = (self.repo / ".git/index").read_bytes()
                info = snap.capture_tree_commit(self.repo)
                changes = self.names("HEAD", info["treeSha"])
                self.assertEqual(changes, {b"out/a.txt": "M", b"out/new.txt": "A", b"in/gone.txt": "D"})
                self.assertEqual(info["dirtyCount"], len(changes))
                self.assertEqual(_git(self.repo, "show", f"{info['snapshotSha']}:out/a.txt").stdout, "hidden edit\n")
                self.assertEqual(self.names("HEAD", info["indexTreeSha"]), {})
                self.assertEqual((self.repo / ".git/index").read_bytes(), index)

    def test_missing_index_and_intent_to_add(self):
        self.cone()
        (self.repo / "in/gone.txt").unlink()
        self.write(self.repo, "in/planned.txt", "x")
        self.write(self.repo, "in/present.txt", "content\n")
        _git(self.repo, "add", "-N", "in/planned.txt", "in/present.txt")
        _git(self.repo, "update-index", "--skip-worktree", "in/planned.txt")
        (self.repo / "in/planned.txt").unlink()
        info = snap.capture_tree_commit(self.repo)
        self.assertEqual(self.names("HEAD", info["treeSha"]), {b"in/gone.txt": "D", b"in/present.txt": "A"})

        (self.repo / ".git/index").unlink()
        info = snap.capture_tree_commit(self.repo)
        self.assertEqual(self.names("HEAD", info["treeSha"]), {b"in/gone.txt": "D", b"in/present.txt": "A"})
        self.assertFalse((self.repo / ".git/index").exists())

    def test_unborn_sparse_checkout_counts_every_path(self):
        repo = self.home / "unborn"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        self.cone(repo)
        self.write(repo, "in/a", "a")
        self.write(repo, "out/b", "b")
        self.assertEqual(snap.capture_tree_commit(repo)["dirtyCount"], 2)

    def test_obstructions_are_refused_unless_ignored(self):
        head = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        _git(self.repo, "update-index", "--add", "--cacheinfo", f"160000,{head},out/sub")
        self.commit(self.repo, ".gitignore")
        self.cone()
        elsewhere = self.home / "elsewhere"
        self.write(elsewhere, "a.txt", "not ours\n")

        def populated():
            self.write(self.repo, "out/a.txt/inner.txt", "x")
            return "/out/a.txt/"

        def linked_parent():
            os.symlink(elsewhere, self.repo / "out")
            return "/out"

        for obstruct in (populated, linked_parent):
            with self.subTest(obstruct=obstruct.__name__):
                pattern = obstruct()
                with self.assertRaisesRegex(RuntimeError, "take the place of .*out/a.txt"):
                    snap.capture_tree_commit(self.repo)
                exclude = self.repo / ".git/info/exclude"
                exclude.write_text(pattern + "\n", encoding="utf-8")
                self.assertEqual(self.names("HEAD", snap.capture_tree_commit(self.repo)["treeSha"]), {})
                exclude.write_text("", encoding="utf-8")
                (self.repo / "out").rename(self.home / f"used-{obstruct.__name__}")

        (self.repo / "out/sub").mkdir(parents=True)
        self.assertEqual(self.names("HEAD", snap.capture_tree_commit(self.repo)["treeSha"]), {})
        self.write(self.repo, "out/sub/lost.txt", "x")
        with self.assertRaisesRegex(RuntimeError, "submodule directory.*out/sub"):
            snap.capture_tree_commit(self.repo)

    def test_hidden_submodule_is_still_reported_as_dirty(self):
        sub = self.make_repo("repo/out/sub")
        self.commit(self.repo)
        for flag in ("--skip-worktree", "--assume-unchanged"):
            _git(self.repo, "update-index", flag, "out/sub")
        self.assertEqual(snap._sparse_view(self.repo), (False, {b"out/sub"}))
        self.assertFalse(snap.capture_tree_commit(self.repo)["submoduleDirty"])
        self.write(sub, "top.txt", "edit\n")
        info = snap.capture_tree_commit(self.repo)
        self.assertEqual((info["dirtySubmodules"], info["dirtyCount"]), (["out/sub"], 0))

    def test_incomplete_collection_is_refused(self):
        self.cone()
        real = snap._git_bytes

        def leftover(cwd, *args, **kwargs):
            proc = real(cwd, *args, **kwargs)
            if "-o" in args:
                proc.stdout = b"left.txt\0"
            return proc
        with patch.object(snap, "_git_bytes", side_effect=leftover):
            with self.assertRaisesRegex(RuntimeError, "did not stage: left.txt"):
                snap.capture_tree_commit(self.repo)

        if os.geteuid() == 0:
            self.skipTest("root ignores directory modes")
        for name, expected in (("closed", "could not open directory"), ("closed.ignored", "Permission denied")):
            closed = self.repo / name
            closed.mkdir()
            closed.chmod(0)
            try:
                with self.subTest(name=name), self.assertRaisesRegex((RuntimeError, OSError), expected):
                    snap.capture_tree_commit(self.repo, check_nested_git=True)
            finally:
                closed.chmod(0o700)
                closed.rmdir()

    # --- adoption

    def test_preflight_selects_deletions_that_would_be_read_as_absent(self):
        self.write(self.repo, "in/staged.txt", "x")
        self.commit(self.repo)
        deletions = {b"in/gone.txt", b"in/staged.txt", b"in/planned.txt", b"out/a.txt", b"out/b.txt", b"top.txt"}
        tree = _git(self.repo, "write-tree").stdout.strip()
        self.assertEqual(snap._unrepresentable_deletions(self.repo, deletions, tree), [])
        self.cone()
        self.clear_bit("out/a.txt")
        _git(self.repo, "rm", "-q", "--cached", "in/staged.txt")
        self.write(self.repo, "in/planned.txt", "x")
        _git(self.repo, "add", "-N", "in/planned.txt")
        # Last, because Git clears the bits of present paths whenever it writes this index.
        _git(self.repo, "update-index", "--skip-worktree", "in/planned.txt", "top.txt")
        tree = _git(self.repo, "write-tree").stdout.strip()
        select = snap._unrepresentable_deletions
        self.assertEqual(select(self.repo, deletions, tree), [b"out/a.txt", b"out/b.txt", b"top.txt"])
        self.assertEqual(select(self.repo, {b"in/gone.txt"}, tree), [])
        self.assertEqual(select(self.repo, set(), tree), [])
        with self.broken_rules():
            self.assertEqual(select(self.repo, {b"out/b.txt"}, tree), [b"out/b.txt"])
            with self.assertRaises(RuntimeError):
                select(self.repo, {b"in/gone.txt"}, tree)
        (self.repo / ".git/index").unlink()
        head = _git(self.repo, "rev-parse", "HEAD^{tree}").stdout.strip()
        self.assertEqual(select(self.repo, deletions, head), [b"out/a.txt", b"out/b.txt"])

    def result(self, changes):
        """Commit HEAD plus {path: text} without touching the checkout; returns (result, base)."""
        env = {"GIT_INDEX_FILE": str(self.home / "result.idx")}
        base = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        _git(self.repo, "read-tree", base, extra_env=env)
        for path, text in changes.items():
            oid = _git(self.repo, "hash-object", "-w", "--stdin", input_text=text).stdout.strip()
            _git(self.repo, "update-index", "--add", "--cacheinfo", f"100644,{oid},{path}", extra_env=env)
        tree = _git(self.repo, "write-tree", extra_env=env).stdout.strip()
        return snap._commit_capture(self.repo, base, tree, tree, "result")[0], base

    def test_parent_record(self):
        self.write(self.repo, "blocked", "file\n")
        (self.repo / "blocked").chmod(0o640)
        (self.repo / "in").chmod(0o750)
        info = (self.repo / "in").stat()
        self.assertEqual(snap._parent_entries(self.repo, [b"in/keep.txt", b"new/deep/x", b"blocked/x", b"top.txt"]),
                         {b"in": ("dir", (info.st_uid, info.st_gid), 0o750), b"new": ("missing", None, None),
                          b"new/deep": ("missing", None, None), b"blocked": ("file", b"file\n", 0o640)})

    def test_failed_write_restores_leaves_and_parents(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores directory modes")
        self.write(self.repo, "zz/last.txt", "base\n")
        self.commit(self.repo)
        _git(self.repo, "sparse-checkout", "set", "in", "zz")
        (self.repo / "out").mkdir()
        result, base = self.result({"out/a.txt": "new\n", "fresh/deep/x.txt": "new\n", "zz/last.txt": "new\n"})
        (self.repo / "zz").chmod(0o555)
        try:
            with self.assertRaisesRegex(snap.AdoptPreMutationError, "rolled back cleanly"):
                snap.adopt_worktree(self.repo, result, base, "backup")
        finally:
            (self.repo / "zz").chmod(0o755)
        self.assertEqual(list((self.repo / "out").iterdir()), [])
        self.assertFalse((self.repo / "fresh").exists())

        # Only a parent was created, and it cannot be removed: the result is uncertain and the backup stays.
        def half_applied(*_args):
            self.write(self.repo, "fresh/deep/foreign.txt", "theirs\n")
            return False, "unable to write file", []
        with patch.object(snap, "_run_temp_index_apply", side_effect=half_applied):
            with self.assertRaisesRegex(RuntimeError, "failed mid-write") as caught:
                snap.adopt_worktree(self.repo, result, base, "backup")
        self.assertNotIsInstance(caught.exception, snap.AdoptPreMutationError)
        self.assertTrue(snap.read_snapshot_ref(self.repo, REF_PREFIX + "backup"))
        self.assertTrue((self.repo / "fresh/deep/foreign.txt").exists())

    def private_parents(self, modes):
        """Commit the only file below private/deep and set {directory: mode}; returns (result, base).
        The result deletes that file and then edits zz/last.txt."""
        self.write(self.repo, "private/deep/only.txt", "base\n")
        self.write(self.repo, "zz/last.txt", "base\n")
        self.commit(self.repo)
        base = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        (self.repo / "private/deep/only.txt").unlink()
        self.write(self.repo, "zz/last.txt", "new\n")
        result = snap.capture_tree_commit(self.repo)["snapshotSha"]
        _git(self.repo, "reset", "-q", "--hard", base)

        def reset_modes():
            for name in ("private", "private/deep", "zz"):
                if (self.repo / name).is_dir():
                    (self.repo / name).chmod(0o755)
        self.addCleanup(reset_modes)
        for name, mode in sorted(modes.items(), reverse=True):
            (self.repo / name).chmod(mode)
        return result, base

    def modes(self, *names):
        return {name: (self.repo / name).stat().st_mode & 0o7777 for name in names}

    def assert_uncertain(self, result, base):
        with self.assertRaisesRegex(RuntimeError, "failed mid-write") as caught:
            snap.adopt_worktree(self.repo, result, base, "backup")
        self.assertNotIsInstance(caught.exception, snap.AdoptPreMutationError)
        self.assertTrue(snap.read_snapshot_ref(self.repo, REF_PREFIX + "backup"))

    def test_failed_write_restores_modes_of_removed_parents(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores directory modes")
        modes = {"private": 0o700, "private/deep": 0o750, "zz": 0o555}
        result, base = self.private_parents(modes)
        with self.assertRaisesRegex(snap.AdoptPreMutationError, "rolled back cleanly"):
            snap.adopt_worktree(self.repo, result, base, "backup")
        self.assertEqual(self.modes(*modes), modes)
        self.assertEqual((self.repo / "private/deep/only.txt").read_text(encoding="utf-8"), "base\n")
        self.assertEqual(snap.read_snapshot_ref(self.repo, REF_PREFIX + "backup"), "")

    def test_failed_write_restores_leaves_before_read_only_parents(self):
        modes = {"private": 0o500, "private/deep": 0o500}
        result, base = self.private_parents(modes)

        # Git cannot empty a read-only directory itself, so remove the parents in its place.
        def removed(*_args):
            (self.repo / "private").chmod(0o700)
            (self.repo / "private/deep").chmod(0o700)
            (self.repo / "private/deep/only.txt").unlink()
            (self.repo / "private/deep").rmdir()
            (self.repo / "private").rmdir()
            return False, "unable to write file", []
        with patch.object(snap, "_run_temp_index_apply", side_effect=removed):
            with self.assertRaisesRegex(snap.AdoptPreMutationError, "rolled back cleanly"):
                snap.adopt_worktree(self.repo, result, base, "backup")
        self.assertEqual(self.modes(*modes), modes)
        self.assertEqual((self.repo / "private/deep/only.txt").read_text(encoding="utf-8"), "base\n")

    def test_failed_write_is_uncertain_if_a_parent_mode_cannot_be_restored(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores directory modes")
        result, base = self.private_parents({"private": 0o711, "private/deep": 0o750, "zz": 0o555})
        real = os.chmod

        def chmod(path, *args, **kwargs):
            if Path(path) == self.repo / "private":
                raise PermissionError("chmod")
            return real(path, *args, **kwargs)
        with patch.object(snap.os, "chmod", side_effect=chmod):
            self.assert_uncertain(result, base)
        self.assertEqual((self.repo / "private/deep/only.txt").read_text(encoding="utf-8"), "base\n")
        self.assertEqual(self.modes("private"), {"private": 0o700})

    def test_failed_write_restores_the_group_of_a_removed_parent_or_is_uncertain(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores directory modes")
        private = self.repo / "private"
        result, base = self.private_parents({"private": 0o750, "zz": 0o555})
        default = private.stat().st_gid
        for group in os.getgroups():
            if group != default:
                try:
                    os.chown(private, -1, group)
                    break
                except OSError:
                    continue
        else:
            self.skipTest("needs a second group that this user can assign")
        private.chmod(0o750)
        with self.assertRaisesRegex(snap.AdoptPreMutationError, "rolled back cleanly"):
            snap.adopt_worktree(self.repo, result, base, "backup")
        self.assertEqual((private.stat().st_gid, self.modes("private")), (group, {"private": 0o750}))

        # Without the old group, the directory stays closed to others.
        with patch.object(snap.os, "chown", side_effect=PermissionError("chown")):
            self.assert_uncertain(result, base)
        self.assertEqual((private.stat().st_gid, self.modes("private")), (default, {"private": 0o700}))
        self.assertEqual((private / "deep/only.txt").read_text(encoding="utf-8"), "base\n")

    def failing_change(self, name, changes, modes, *, made=(), sparse=False):
        """Set self.repo to a new repository for a change whose write below the read-only zz fails after all others.
        changes: {path: new text, link target as a Path, or None to delete}. modes: {path: mode} before the adoption.
        made: directories and ignored files to add before it. sparse: only zz is checked out. Returns (result, base)."""
        if os.geteuid() == 0:
            self.skipTest("root ignores directory modes")
        self.addCleanup(os.umask, os.umask(0o022))
        self.repo = repo = self.make_repo(name)
        for path in ("private/old.txt", "outer/deep/old.txt", "zz/last.txt"):
            self.write(repo, path, "base\n")
        self.commit(repo)
        base = _git(repo, "rev-parse", "HEAD").stdout.strip()
        for path in changes:
            if changes[path] is None or isinstance(changes[path], Path):
                _git(repo, "rm", "-q", "--ignore-unmatch", path)
        for path, new in {**changes, "zz/last.txt": "new\n"}.items():
            if isinstance(new, Path):
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                os.symlink(new, repo / path)
            elif new is not None:
                self.write(repo, path, new)
        result = snap.capture_tree_commit(repo)["snapshotSha"]
        _git(repo, "reset", "-q", "--hard", base)
        _git(repo, "clean", "-fdq")
        if sparse:
            _git(repo, "sparse-checkout", "set", "zz")
        for path in made:
            if path.endswith(".ignored"):
                self.write(repo, path, "mine\n")
            else:
                (repo / path).mkdir(parents=True)
        for path, mode in {**modes, "zz": 0o555}.items():
            (repo / path).chmod(mode)
        self.addCleanup((repo / "zz").chmod, 0o755)
        return result, base

    def checkout_state(self):
        return {str(path.relative_to(self.repo)): snap._capture_disk_entry(path)
                for path in self.repo.rglob("*") if ".git" not in path.relative_to(self.repo).parts}

    def test_failed_write_restores_every_directory_that_git_changed(self):
        closed, old = {"private": 0o700}, {"private/old.txt": None}
        nested, nested_old = {"outer": 0o700, "outer/deep": 0o710}, {"outer/deep/old.txt": None}
        for number, (name, changes, modes, options) in enumerate((
            ("only file deleted", old, closed, {}),
            ("only file renamed", {**old, "private/new.txt": "base\n"}, closed, {}),
            ("only file moved down", {**old, "private/deep/new.txt": "base\n"}, closed, {}),
            ("only file becomes a link", {"private/old.txt": Path("elsewhere")}, closed, {}),
            ("nested: deleted", nested_old, nested, {}),
            ("nested: renamed", {**nested_old, "outer/deep/new.txt": "base\n"}, nested, {}),
            ("nested: moved up", {**nested_old, "outer/new.txt": "base\n"}, nested, {}),
            ("replaced by a file", {**old, "private": "new\n"}, closed, {}),
            ("nested: replaced by a file", {**nested_old, "outer": "new\n"}, nested, {}),
            ("replaced by a link to its copy",
             {**nested_old, "copy/old.txt": "base\n", "outer/deep": Path("../copy")}, nested, {}),
            ("replaced by a link to a differing copy",
             {**nested_old, "copy/old.txt": "new\n", "outer/deep": Path("../copy")}, nested, {}),
            ("kept by another file", {**old, "private/new.txt": "base\n"}, closed, {"made": ["private/x.ignored"]}),
            ("new parent", {"fresh/deep/new.txt": "new\n"}, {}, {}),
            ("empty parent", {"private/old.txt": "new\n"}, closed, {"made": ["private"], "sparse": True}),
            ("empty directory at an excluded file", {"private/old.txt": "new\n"}, {**closed, "private/old.txt": 0o700},
             {"made": ["private/old.txt"], "sparse": True}),
        )):
            with self.subTest(name):
                result, base = self.failing_change(f"change-{number}", changes, modes, **options)
                before, applied, real = self.checkout_state(), [], snap._run_temp_index_apply

                def apply(*args):
                    outcome = real(*args)
                    applied.append(self.checkout_state() != before)
                    return outcome
                with patch.object(snap, "_run_temp_index_apply", side_effect=apply):
                    with self.assertRaisesRegex(snap.AdoptPreMutationError, "rolled back cleanly"):
                        snap.adopt_worktree(self.repo, result, base, "backup")
                self.assertEqual(applied, [True])
                self.assertEqual(self.checkout_state(), before)

    def test_failed_write_keeps_a_remade_directory_closed_without_its_old_owner(self):
        """The record names another group, so that the test needs no second group. chown fails or has no effect."""
        for number, error in enumerate((PermissionError("chown"), None)):
            with self.subTest(error=error):
                result, base = self.failing_change(
                    f"owner-{number}", {"private/old.txt": None, "private/new.txt": "new\n"}, {"private": 0o750})
                parents, restore, seen = snap._parent_entries, snap._restore_disk_entry, []

                def other_group(top, paths):
                    entries = parents(top, paths)
                    kind, (uid, gid), mode = entries[b"private"]
                    return {**entries, b"private": (kind, (uid, gid + 1), mode)}

                def restore_leaf(*args):
                    seen.append(self.modes("private")["private"])
                    return restore(*args)
                with patch.object(snap, "_parent_entries", side_effect=other_group), \
                        patch.object(snap, "_restore_disk_entry", side_effect=restore_leaf), \
                        patch.object(snap.os, "chown", side_effect=error) as chown:
                    self.assert_uncertain(result, base)
                info = (self.repo / "private").stat()
                chown.assert_called_once_with(self.repo / "private", info.st_uid, info.st_gid + 1)
                self.assertEqual(set(seen), {0o700})
                self.assertEqual(self.modes("private"), {"private": 0o700})
                self.assertEqual([path.name for path in (self.repo / "private").iterdir()], ["old.txt"])
                self.assertEqual((self.repo / "private/old.txt").read_text(encoding="utf-8"), "base\n")

    def test_failed_rollback_step_neither_opens_a_directory_nor_writes_through_a_link(self):
        renamed = {"private/old.txt": None, "private/new.txt": "new\n"}

        def failing(name, path):
            real = getattr(os, name)

            def action(target, *args, **kwargs):
                if Path(target) == self.repo / path:
                    raise PermissionError(name)
                return real(target, *args, **kwargs)
            return patch.object(snap.os, name, side_effect=action)

        result, base = self.failing_change("leaf", renamed, {"private": 0o750})
        with patch.object(snap, "_restore_disk_entry", side_effect=PermissionError("write")):
            self.assert_uncertain(result, base)
        self.assertEqual(self.modes("private"), {"private": 0o700})

        # Git made the directory again with 0755. If it cannot be closed, the old file is not written back.
        result, base = self.failing_change("open", renamed, {"private": 0o700})
        with failing("chmod", "private"):
            self.assert_uncertain(result, base)
        self.assertFalse((self.repo / "private/old.txt").exists())

        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        result, base = self.failing_change("link", {"private/old.txt": None, "private": elsewhere}, {"private": 0o700})
        with failing("unlink", "private"):
            self.assert_uncertain(result, base)
        self.assertTrue((self.repo / "private").is_symlink())
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertEqual(elsewhere.stat().st_mode & 0o777, 0o755)

    def test_failed_write_leaves_another_change_of_a_parent_mode_alone(self):
        result, base = self.private_parents({"private": 0o700})

        def changed(*_args):
            (self.repo / "private").chmod(0o711)
            return False, "unable to write file", []
        with patch.object(snap, "_run_temp_index_apply", side_effect=changed):
            self.assert_uncertain(result, base)
        self.assertEqual(self.modes("private"), {"private": 0o711})

    def test_absent_target_is_added_but_never_through_a_symlink(self):
        self.cone()
        elsewhere = self.home / "elsewhere"
        self.write(elsewhere, "a.txt", "not ours\n")
        (self.repo / ".git/info/exclude").write_text("/out\n", encoding="utf-8")
        os.symlink(elsewhere, self.repo / "out")
        result, base = self.result({"out/a.txt": "new\n"})
        started = []
        with self.assertRaisesRegex(snap.AdoptPreMutationError, "parent directory is replaced.*out"):
            snap.adopt_worktree(self.repo, result, base, "backup", on_before_apply=lambda: started.append(1))
        self.assertEqual((elsewhere / "a.txt").read_text(encoding="utf-8"), "not ours\n")
        self.assertEqual(started, [])

        (self.repo / "out").unlink()
        self.assertTrue(snap.adopt_worktree(self.repo, result, base, "backup")["applied"])
        self.assertEqual((self.repo / "out/a.txt").read_text(encoding="utf-8"), "new\n")

    # --- refs and removal

    def test_rescue_ref_chain_with_and_without_head(self):
        unborn = self.home / "unborn"
        unborn.mkdir()
        _git(unborn, "init", "-q", "-b", "main")
        for repo, index_parent in ((self.repo, "^2"), (unborn, "^1")):
            with self.subTest(repo=repo.name):
                captures = []
                for text in ("one\n", "two\n"):
                    self.write(repo, "work.txt", "staged " + text)
                    _git(repo, "add", "work.txt")
                    self.write(repo, "work.txt", text)
                    info = snap.capture_tree_commit(repo)
                    ref, sha = snap.pin_rescue_ref(repo, "s-c1-post", info, "rescue")
                    self.assertEqual(snap.pin_rescue_ref(repo, "s-c1-post", info, "rescue"), (ref, sha))
                    captures.append(sha)
                    self.assertEqual(snap.read_snapshot_ref(repo, ref), sha)
                    self.assertEqual(snap.tree_sha_of(repo, ref), info["treeSha"])
                    self.assertEqual(snap.index_tree_sha_of(repo, ref), info["indexTreeSha"])
                    self.assertEqual(_git(repo, "show", f"{ref}{index_parent}:work.txt").stdout, "staged " + text)
                self.assertEqual(snap.commit_sha_of(repo, f"{ref}{index_parent}{index_parent}"), captures[0])
                if info["headSha"]:
                    self.assertEqual(snap.commit_sha_of(repo, f"{ref}^1"), info["headSha"])
                    self.assertEqual(snap.commit_sha_of(repo, f"{ref}^2^1"), info["headSha"])

    def test_unreadable_ref_is_not_a_missing_ref(self):
        ref = REF_PREFIX + "s-c1-post"
        for absent in (ref, "", None, "--all", "refs/heads/main"):
            self.assertEqual(snap.read_snapshot_ref(self.repo, absent), "")
        self.write(self.repo, ".git/" + ref, "garbage\n")
        with self.assertRaisesRegex(RuntimeError, "s-c1-post"):
            snap.read_snapshot_ref(self.repo, ref)
        cand = dict(id="c1", worktreePath=str(self.home / "gone"), resultSha="")
        store = RetryStore(self.repo, "thread")
        self.assertFalse(store._snapshot_candidate_worktree("s", cand))
        self.assertIn("s-c1-post", cand["snapshotError"])

    def test_unpublished_worktree_is_removable_only_without_local_content(self):
        base = snap.capture_tree_commit(self.repo)["snapshotSha"]
        full = Path(snap.create_candidate_worktree(self.repo, base, "full", "c1"))
        self.write(full, "in/keep.txt", "edit\n")
        snap.check_unpublished_worktree(self.repo, str(full), base)

        self.cone()
        wt = Path(snap.create_candidate_worktree(self.repo, base, "sparse", "c1"))
        check = lambda: snap.check_unpublished_worktree(self.repo, str(wt), base)
        check()
        (wt / "in/gone.txt").unlink()
        self.write(wt, "in/x.ignored", "ignored\n")
        check()
        self.write(wt, "out/a.txt", "hidden\n")
        with self.assertRaisesRegex(snap.WorktreeRetainedError, "sparse/c1.*out/a.txt") as caught:
            check()
        self.assertEqual(caught.exception.worktree_path, str(wt))
        _git(wt, "add", "--sparse", "out/a.txt")
        (wt / "out/a.txt").unlink()
        with self.assertRaises(snap.WorktreeRetainedError):
            check()

        link = (wt / ".git").read_bytes()
        (wt / ".git").unlink()
        with self.assertRaises(snap.WorktreeRetainedError):
            check()
        bare = self.home / "bare"
        bare.mkdir()
        (bare / ".git").write_bytes(link)
        snap.check_unpublished_worktree(self.repo, str(bare), base)
        snap.check_unpublished_worktree(self.repo, str(self.home / "absent"), base)
        self.assertTrue(issubclass(snap.NestedGitRetainedError, snap.WorktreeRetainedError))

    def sparse_edit_without_link(self, wt):
        _git(wt, "sparse-checkout", "set", "in")
        self.write(wt, "out/a.txt", "only copy\n")
        (wt / ".git").unlink()

    def assert_unidentified_retained(self, caught, wt, cause):
        self.assertTrue((wt / "out/a.txt").is_file(), "the only copy of the edit was deleted")
        self.assertEqual((wt / "out/a.txt").read_text(encoding="utf-8"), "only copy\n")
        self.assertRegex(str(caught.exception), f"^{cause}; retained worktree .*{wt.parent.name}/c1: "
                                                "Git does not identify .* worktree of its own: fatal: ")

    def test_failed_creation_keeps_a_worktree_that_git_cannot_identify(self):
        base = snap.capture_tree_commit(self.repo)["snapshotSha"]
        wt = Path(snap.candidate_worktree_path(self.repo, "add", "c1"))
        real = snap._git

        def failing_add(cwd, *args, **kwargs):
            proc = real(cwd, *args, **kwargs)
            if args[:2] == ("worktree", "add"):
                self.sparse_edit_without_link(wt)
                raise RuntimeError("injected add failure")
            return proc
        with patch.object(snap, "_git", side_effect=failing_add):
            with self.assertRaises(RuntimeError) as caught:
                snap.create_candidate_worktree(self.repo, base, "add", "c1")
        self.assert_unidentified_retained(caught, wt, "injected add failure")

    def test_failed_plan_keeps_a_worktree_that_git_cannot_identify(self):
        store, made = RetryStore(self.repo, "thread"), []

        def failing_save(data):
            made.append(Path(data["sessions"][0]["candidates"][0]["worktreePath"]))
            self.sparse_edit_without_link(made[0])
            raise OSError("injected save failure")
        with patch.object(store, "_write", side_effect=failing_save):
            with self.assertRaises((OSError, RuntimeError)) as caught:
                store.plan_session(mode="worktree", prompt="p", source_point=dict(type="checkpoint", checkpointId="unit"),
                                   candidates=[dict(provider="codex", model="m", effort="high")])
        self.assertEqual(len(made), 1)
        self.assert_unidentified_retained(caught, made[0], "injected save failure")


if __name__ == "__main__":
    unittest.main()
