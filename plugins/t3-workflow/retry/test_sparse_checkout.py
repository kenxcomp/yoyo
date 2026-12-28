"""Exercise sparse retry snapshots, adoption and worktree removal through the store."""
import errno
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "tests"))

from home_isolation import isolate_home
from retry import store as store_module
from retry.snapshots import AdoptPreMutationError, REF_PREFIX, index_tree_sha_of
from retry.store import RetryStore


class SparseCheckout(unittest.TestCase):
    source_point = dict(type="checkpoint", checkpointId="fixture")

    def setUp(self):
        isolate_home(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.real_git = shutil.which("git")
        self.serial = 0
        env = patch.dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                         GIT_CONFIG_COUNT="0", LC_ALL="C")
        env.start()
        self.addCleanup(env.stop)
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG_PARAMETERS"):
            os.environ.pop(key, None)

    def git(self, where, *args, data=None, expected="fixture command"):
        proc = subprocess.run([self.real_git, *args], cwd=where, input=data,
                              capture_output=True, timeout=30)
        if proc.returncode:
            self.fail(f"{expected}: git {args} failed: {proc.stderr!r}")
        return proc.stdout

    def put(self, where, name, data):
        path = where / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def init(self, where):
        where.mkdir(parents=True, exist_ok=True)
        self.git(where, "init", "-q", "-b", "base")
        for key, value in (("user.name", "Fixture"), ("user.email", "fixture@example.invalid"),
                           ("core.autocrlf", "false"), ("core.filemode", "true"),
                           ("commit.gpgsign", "false")):
            self.git(where, "config", key, value)

    def sparse(self, where, mode):
        if mode == "non-cone":
            self.git(where, "sparse-checkout", "set", "--no-cone", "/*", "!/out/", "!/new/")
        elif mode != "full" and mode != "manual":
            option = "--sparse-index" if mode == "sparse-index" else "--no-sparse-index"
            self.git(where, "sparse-checkout", "set", "--cone", option, "in")
        if mode in ("expect", "both", "clear"):
            self.git(where, "config", "--worktree", "sparse.expectFilesOutsideOfPatterns", "true")
        if mode == "manual":
            self.git(where, "update-index", "--skip-worktree", "out/a.txt")
        if mode == "both":
            self.git(where, "update-index", "--assume-unchanged", "out/a.txt")
        if mode == "clear":
            self.git(where, "update-index", "--no-skip-worktree", "out/a.txt")

    def fixture(self, mode="cone", *, gitlink=False):
        self.serial += 1
        repo = self.tmp / f"repo-{self.serial}"
        self.init(repo)
        for name, data in ((".gitignore", b"*.ignored\n"), ("in/a.txt", b"inside\n"),
                           ("in/z.txt", b"second\n"), ("z.txt", b"last\n"), ("out/a.txt", b"old\n"),
                           ("out/keep.txt", b"keep\n")):
            self.put(repo, name, data)
        self.git(repo, "add", "-A")
        if gitlink:
            self.git(repo, "commit", "-qm", "parent")
            oid = self.rev(repo, "HEAD")
            self.git(repo, "update-index", "--add", "--cacheinfo", f"160000,{oid},out/sub")
        self.git(repo, "commit", "-qm", "base")
        self.sparse(repo, mode)
        return repo, RetryStore(repo, "sparse-tests")

    def snapshot(self, store):
        return self.succeeds(store.create_snapshot, source_point=self.source_point)

    def plan(self, store, count=1):
        return store.plan_session(
            mode="worktree", source_point=self.source_point,
            prompt="Exercise retry capture",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort=effort)
                        for effort in ("high", "medium")[:count]],
        )

    def setup_session(self, mode="cone", *, count=1, gitlink=False):
        # Seed from a clean checkout, then exercise the desired private-index state.
        repo, store = self.fixture(mode if mode not in ("clear", "both", "manual") else "full",
                                   gitlink=gitlink)
        session = self.plan(store, count)
        for cand in session["candidates"]:
            wt = Path(cand["worktreePath"])
            self.sparse(wt, mode)
            if mode not in ("full", "manual"):
                self.assertFalse((wt / "out/keep.txt").exists())
            store.bind_candidate(session["id"], cand["id"], status="running")
            store.bind_candidate(session["id"], cand["id"], status="completed")
        if mode in ("clear", "both", "manual"):
            self.sparse(repo, mode)
        return repo, store, session, Path(session["candidates"][0]["worktreePath"])

    def resolve(self, store, session, *, cleanup=True, adopt=False, **kwargs):
        return store.resolve_session(session["id"], outcome="selected",
                                     winner_id=session["candidates"][0]["id"],
                                     cleanup=cleanup, adopt=adopt, record_metrics=False, **kwargs)

    def succeeds(self, operation, *args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            self.fail(f"{operation.__name__} should succeed: {exc}")

    def saved(self, store, session):
        return next(row for row in store.load()["sessions"] if row["id"] == session["id"])

    def diff(self, store, session):
        return store.session_diffs(session["id"])[session["candidates"][0]["id"]]

    def rev(self, repo, name):
        return self.git(repo, "rev-parse", "--verify", name,
                        expected=f"expected reachable revision {name}").decode().strip()

    def show(self, repo, ref, path):
        return self.git(repo, "show", os.fsencode(ref) + b":" + os.fsencode(path),
                        expected=f"expected captured blob for {path!r} at {ref}")

    def raw(self, repo, before, after):
        data = self.git(repo, "diff-tree", "--no-commit-id", "--no-renames", "-r", "--raw",
                        "-z", before, after)
        fields = data.rstrip(b"\0").split(b"\0") if data else []
        return {path: header.split()[-1] for header, path in zip(fields[::2], fields[1::2])}

    def git_path(self, where, name):
        return where / os.fsdecode(self.git(where, "rev-parse", "--git-path", name).strip())

    def ref(self, session, suffix=""):
        return REF_PREFIX + session["id"] + "-" + session["candidates"][0]["id"] + suffix

    def assert_link(self, repo, candidate, field="result"):
        ref = candidate.get(field + "Ref")
        self.assertTrue(ref, f"missing saved {field} ref")
        self.assertEqual(self.rev(repo, ref), candidate.get(field + "Sha"))
        return ref

    def wrapper(self, body, **env):
        """Use real Git for every command except the marked fault."""
        self.serial += 1
        folder = self.tmp / f"bin-{self.serial}"
        folder.mkdir()
        hit = folder / "hit"
        script = folder / "git"
        script.write_text(
            f"#!{sys.executable}\nimport os, pathlib, subprocess, sys\n"
            f"real = {self.real_git!r}\nargs = sys.argv[1:]\n"
            "checkout = pathlib.Path(args[args.index('-C') + 1]) if '-C' in args else pathlib.Path.cwd()\n"
            f"def hit():\n    pathlib.Path({str(hit)!r}).touch()\n"
            + body + "\nos.execv(real, [real, *args])\n",
            encoding="utf-8",
        )
        script.chmod(0o700)
        return patch.dict(os.environ, PATH=f"{folder}{os.pathsep}{os.environ['PATH']}", **env), hit

    def fail_git(self, condition, message):
        return self.wrapper(f"if {condition}:\n    hit()\n"
                            f"    sys.exit({message!r})\n")

    def timed_out(self, *args, **kwargs):
        raise subprocess.TimeoutExpired("git worktree remove", 1)

    def test_excluded_edit_reaches_diff_result_and_cleanup_capture(self):
        for mode in ("cone", "non-cone", "sparse-index", "expect", "manual", "both", "clear"):
            with self.subTest(mode=mode):
                repo, store, session, wt = self.setup_session(mode)
                if mode == "sparse-index":
                    self.assertIn(b"S out/\0", self.git(wt, "ls-files", "-v", "--sparse", "-z"))
                flag = {"expect": b"S", "manual": b"S", "both": b"s", "clear": b"H"}.get(mode)
                if flag:
                    self.assertEqual(self.git(wt, "ls-files", "-v", "--", "out/a.txt")[:1], flag)
                self.put(wt, "out/a.txt", b"first edit\n")
                diff = self.diff(store, session)
                first = self.resolve(store, session, cleanup=False)["session"]["candidates"][0]
                ref = self.assert_link(repo, first)
                first_blob = self.show(repo, ref, "out/a.txt")
                self.put(wt, "out/a.txt", b"second edit\n")
                last = store.cleanup_session_worktrees(session["id"])["session"]["candidates"][0]
                latest = last.get("postCleanupRef") or ref
                self.assertEqual((diff.get("changedCount"), b"+first edit" in diff["patch"].encode(),
                                  first_blob, self.show(repo, latest, "out/a.txt"), wt.exists()),
                                 (1, True, b"first edit\n", b"second edit\n", False))

    def stale_edit(self, wt, *, clear):
        self.git(wt, "sparse-checkout", "disable")
        self.git(wt, "config", "core.trustctime", "false")
        path = wt / "out/a.txt"
        os.utime(path, (946684800, 946684800))
        self.git(wt, "update-index", "--refresh")
        self.git(wt, "config", "--worktree", "sparse.expectFilesOutsideOfPatterns", "true")
        # Activate rules without rewriting the stat cache with sparse-checkout set.
        self.git(wt, "config", "--worktree", "core.sparseCheckout", "true")
        self.git(wt, "config", "--worktree", "core.sparseCheckoutCone", "true")
        rules = self.git_path(wt, "info/sparse-checkout")
        self.put(rules.parent, rules.name, b"/*\n!/*/\n/in/\n")
        self.git(wt, "update-index", "--skip-worktree", "out/keep.txt")
        (wt / "out/keep.txt").unlink()
        if not clear:
            self.git(wt, "update-index", "--skip-worktree", "out/a.txt")
        flags = self.git(wt, "ls-files", "-v", "--", "out/a.txt")
        self.assertEqual(flags[:1], b"H" if clear else b"S")
        stat = path.stat()
        path.write_bytes(b"new\n")
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual((path.stat().st_size, path.stat().st_mtime_ns),
                         (stat.st_size, stat.st_mtime_ns))

    def test_stale_stat_edit_is_captured_with_set_and_cleared_bit(self):
        for clear in (False, True):
            with self.subTest(cleared_bit=clear):
                repo, store, session, wt = self.setup_session("full")
                self.stale_edit(wt, clear=clear)
                diff = self.diff(store, session)
                res = self.resolve(store, session)
                cand = res["session"]["candidates"][0]
                if diff.get("error"):
                    self.assertTrue(wt.is_dir())
                    self.assertTrue(cand.get("snapshotError"))
                else:
                    ref = self.assert_link(repo, cand)
                    self.assertEqual(("+new" in diff["patch"], self.show(repo, ref, "out/a.txt")),
                                     (True, b"new\n"))

    def test_historical_result_keeps_identity_and_rescued_bytes_go_to_post(self):
        repo, store, session, wt = self.setup_session()
        first = self.resolve(store, session, cleanup=False)["session"]["candidates"][0]
        self.put(wt, "out/a.txt", b"rescue\n")
        last = store.cleanup_session_worktrees(session["id"])["session"]["candidates"][0]
        self.assertEqual((last["resultRef"], last["resultSha"]),
                         (first["resultRef"], first["resultSha"]))
        self.assertEqual(self.show(repo, first["resultRef"], "out/a.txt"), b"old\n")
        post = self.assert_link(repo, last, "postCleanup")
        self.assertEqual(self.show(repo, post, "out/a.txt"), b"rescue\n")
        self.assertFalse(wt.exists())

    def test_missing_or_wrong_result_ref_is_pinned_again(self):
        for fault in ("missing", "same trees, wrong commit"):
            with self.subTest(fault=fault):
                repo, store, session, wt = self.setup_session()
                first = self.resolve(store, session, cleanup=False)["session"]["candidates"][0]
                ref = self.assert_link(repo, first)
                if fault == "missing":
                    self.git(repo, "update-ref", "-d", ref)
                else:
                    impostor = self.git(repo, "commit-tree", self.rev(repo, ref + "^{tree}"),
                                        "-p", self.rev(repo, ref + "^1"),
                                        "-p", self.rev(repo, ref + "^2"),
                                        "-m", "same trees, different commit").decode().strip()
                    self.assertNotEqual(impostor, first["resultSha"])
                    self.git(repo, "update-ref", ref, impostor)
                last = store.cleanup_session_worktrees(session["id"])["session"]["candidates"][0]
                self.assertEqual((last["resultRef"], last["resultSha"]),
                                 (ref, first["resultSha"]))
                self.assertEqual(self.show(repo, self.assert_link(repo, last, "postCleanup"),
                                           "out/a.txt"), b"old\n")
                self.assertFalse(wt.exists())

    def test_session_link_is_saved_before_removal(self):
        repo, store, session, wt = self.setup_session()
        self.resolve(store, session, cleanup=False)
        self.put(wt, "in/a.txt", b"rescue\n")
        saved_at_removal = []

        def interrupt(*args, **kwargs):
            saved_at_removal.append(self.saved(store, session)["candidates"][0])
            store_module_remove(*args, **kwargs)
            raise KeyboardInterrupt("after removal")

        store_module_remove = store_module.remove_worktree
        with patch.object(store_module, "remove_worktree", side_effect=interrupt) as remove:
            with self.assertRaises(KeyboardInterrupt):
                store.cleanup_session_worktrees(session["id"])
        remove.assert_called_once()
        self.assertFalse(wt.exists())
        last = store.cleanup_session_worktrees(session["id"])["session"]["candidates"][0]
        saved_ref = self.assert_link(repo, saved_at_removal[0], "postCleanup")
        self.assertEqual(last["postCleanupRef"], saved_ref)
        self.assertEqual(self.show(repo, saved_ref, "in/a.txt"), b"rescue\n")

    def assert_kept(self, result, wt, saved):
        """The directory differs from its saved capture, so it stays and the link does not move."""
        last = result["session"]["candidates"][0]
        self.assertIn(last["id"], result["retainedWorktrees"])
        self.assertIn("differs from its saved", last.get("snapshotError", ""))
        self.assertTrue(wt.is_dir())
        self.assertEqual((last["postCleanupRef"], last["postCleanupSha"]),
                         (saved["postCleanupRef"], saved["postCleanupSha"]))

    def test_partial_removal_keeps_rescued_bytes_reachable(self):
        repo, store, session, wt = self.setup_session()
        self.resolve(store, session, cleanup=False)
        self.put(wt, "out/a.txt", b"rescue\n")
        self.put(wt, "in/a.txt", b"inside rescue\n")

        def partial(*args, **kwargs):
            (wt / "out/a.txt").unlink()
            (wt / "in/a.txt").unlink()
            self.timed_out()

        with patch.object(store_module, "remove_worktree", side_effect=partial) as remove:
            attempt = store.cleanup_session_worktrees(session["id"])["session"]["candidates"][0]
        remove.assert_called_once()
        self.assertTrue(attempt.get("snapshotError"))
        post = self.assert_link(repo, attempt, "postCleanup")
        self.assert_kept(store.cleanup_session_worktrees(session["id"]), wt, attempt)
        # The user has looked at the rest of the directory and deletes it.
        shutil.rmtree(wt)
        done = store.cleanup_session_worktrees(session["id"])
        self.assertEqual(done["retainedWorktrees"], [])
        self.assertEqual(self.assert_link(repo, done["session"]["candidates"][0], "postCleanup"), post)
        self.assertEqual(self.rev(repo, post), attempt["postCleanupSha"])
        self.assertEqual(self.show(repo, post, "out/a.txt"), b"rescue\n")
        self.assertEqual(self.show(repo, post, "in/a.txt"), b"inside rescue\n")

    def test_unsaved_second_cleanup_capture_is_linked_on_retry(self):
        # The first capture is the result, the second one belongs to the deferred cleanup.
        for changed in (False, True):
            with self.subTest(changed=changed):
                repo, store, session, wt = self.setup_session()
                self.resolve(store, session, cleanup=False)
                self.put(wt, "out/a.txt", b"rescue\n")
                with patch.object(store, "_write", side_effect=OSError("session save interrupted")) as save:
                    with patch.object(store_module, "remove_worktree", side_effect=self.timed_out) as remove:
                        with self.assertRaisesRegex(OSError, "session save interrupted"):
                            store.cleanup_session_worktrees(session["id"])
                save.assert_called()
                remove.assert_not_called()
                pinned = self.rev(repo, self.ref(session, "-post"))
                self.assertFalse(self.saved(store, session)["candidates"][0].get("postCleanupSha"))
                if changed:
                    # Now the directory equals the result, which does not hold the rescued bytes.
                    (wt / "out/a.txt").unlink()
                result = store.cleanup_session_worktrees(session["id"])
                post = self.assert_link(repo, self.saved(store, session)["candidates"][0], "postCleanup")
                self.assertEqual(self.rev(repo, post), pinned)
                self.assertEqual(self.show(repo, post, "out/a.txt"), b"rescue\n")
                if changed:
                    self.assert_kept(result, wt, dict(postCleanupRef=post, postCleanupSha=pinned))
                else:
                    self.assertFalse(wt.exists())

    def test_repeated_full_checkout_cleanup_keeps_fields_and_staged_parent(self):
        repo, store, session, wt = self.setup_session("full")
        first = self.resolve(store, session, cleanup=False)["session"]["candidates"][0]

        def change(staged, working):
            self.put(wt, "in/a.txt", staged)
            self.git(wt, "add", "in/a.txt")
            self.put(wt, "in/a.txt", working)

        change(b"stage one\n", b"work one\n")
        with patch.object(store_module, "remove_worktree", side_effect=self.timed_out):
            saved = store.cleanup_session_worktrees(session["id"])["session"]["candidates"][0]
        change(b"stage two\n", b"work two\n")
        result = store.cleanup_session_worktrees(session["id"])
        self.assert_kept(result, wt, saved)
        self.assertEqual((wt / "in/a.txt").read_bytes(), b"work two\n")
        last = result["session"]["candidates"][0]
        post = self.assert_link(repo, last, "postCleanup")
        self.assertEqual(self.show(repo, post, "in/a.txt"), b"work one\n")
        self.assertEqual(self.show(repo, post + "^2", "in/a.txt"), b"stage one\n")
        self.assertEqual(index_tree_sha_of(repo, last["postCleanupSha"]),
                         self.rev(repo, post + "^2^{tree}"))
        self.assertEqual((last["resultRef"], last["resultSha"]),
                         (first["resultRef"], first["resultSha"]))

    def interrupt_adoption(self, store, session, *, after_write=False):
        save = store._write

        def interrupt(data):
            record = next(row for row in data["sessions"] if row["id"] == session["id"])
            pending = record.get("pendingResolution", {})
            if (after_write and record.get("outcome")) or (
                not after_write and pending.get("writeStarted")
            ):
                raise KeyboardInterrupt("interrupted adoption")
            return save(data)

        with patch.object(store, "_write", side_effect=interrupt) as write:
            with self.assertRaisesRegex(KeyboardInterrupt, "interrupted adoption"):
                self.succeeds(self.resolve, store, session, adopt=True)
        write.assert_called()
        pending = self.saved(store, session)["pendingResolution"]
        self.assertIs(pending["writeStarted"], after_write)
        return pending

    def test_repeated_resume_chains_the_earlier_capture(self):
        for mode, path in (("cone", "out/a.txt"), ("full", "in/z.txt")):
            with self.subTest(mode=mode):
                repo, store, session, wt = self.setup_session(mode)
                self.put(wt, "in/a.txt", b"winner\n")
                self.interrupt_adoption(store, session)
                result = self.saved(store, session)["candidates"][0]
                self.put(wt, path, b"first resume\n")
                self.interrupt_adoption(store, session)
                self.put(wt, path, b"second staged\n")
                self.git(wt, "add", *(["--sparse"] if mode == "cone" else []), path)
                self.put(wt, path, b"second resume\n")
                last = self.succeeds(self.resolve, store, session, adopt=True)["session"]["candidates"][0]
                post = self.assert_link(repo, last, "postCleanup")
                self.assertEqual(self.show(repo, post, path), b"second resume\n")
                self.assertEqual(self.show(repo, post + "^2", path), b"second staged\n")
                self.assertEqual(self.show(repo, post + "^2^2", path), b"first resume\n")
                self.assertEqual(last["resultSha"], result["resultSha"])
                self.assertEqual((repo / "in/a.txt").read_bytes(), b"winner\n")
                self.assertFalse(wt.exists())

    def test_cleared_pending_record_keeps_rescue_link(self):
        repo, store, session, wt = self.setup_session("expect")
        self.put(wt, "in/a.txt", b"winner\n")
        self.interrupt_adoption(store, session)
        self.put(wt, "out/a.txt", b"rescue\n")
        self.put(wt, "in/z.txt", b"resume-only\n")
        self.put(repo, "in/a.txt", b"conflicting main change\n")
        with self.assertRaises(AdoptPreMutationError):
            self.resolve(store, session, adopt=True)
        self.assertFalse(self.saved(store, session).get("pendingResolution"))
        pin = self.ref(session, "-post")
        self.rev(repo, pin)
        self.put(wt, "in/z.txt", b"ordinary resolution\n")
        (wt / "out/a.txt").unlink()
        last = self.resolve(store, session)["session"]["candidates"][0]
        self.assertEqual(last.get("postCleanupRef"), pin)
        self.assertEqual(self.show(repo, self.assert_link(repo, last, "postCleanup"),
                                   "out/a.txt"), b"rescue\n")
        self.assertFalse(wt.exists())

    def test_abandoned_adoption_links_existing_rescue_ref(self):
        repo, store, session, wt = self.setup_session()
        self.put(wt, "in/a.txt", b"winner\n")
        self.interrupt_adoption(store, session)
        self.put(wt, "out/a.txt", b"rescued before abandonment\n")
        self.put(wt, "in/z.txt", b"resume-only\n")
        self.put(repo, "in/a.txt", b"conflicting main change\n")
        pin = self.ref(session, "-post")
        with patch.object(store, "_write", side_effect=KeyboardInterrupt("interrupted save")) as save:
            with self.assertRaisesRegex(KeyboardInterrupt, "interrupted save"):
                self.resolve(store, session, adopt=True)
        save.assert_called_once()
        self.rev(repo, pin)
        self.assertFalse(self.saved(store, session)["candidates"][0].get("postCleanupRef"))
        self.assertTrue(self.saved(store, session).get("pendingResolution"))
        (wt / "out/a.txt").unlink()
        res = store.resolve_session(session["id"], outcome="cancelled", confirm_pending="abandon",
                                    record_metrics=False)
        last = res["session"]["candidates"][0]
        self.assertEqual(self.assert_link(repo, last, "postCleanup"), pin)
        self.assertEqual(self.show(repo, pin, "out/a.txt"), b"rescued before abandonment\n")
        self.assertFalse(wt.exists())

    def test_excluded_addition_is_captured_and_ignored_addition_is_not(self):
        repo, store, session, wt = self.setup_session()
        self.put(wt, "out/new.txt", b"new outside\n")
        self.put(wt, "out/secret.ignored", b"ignored\n")
        diff = self.diff(store, session)
        first = self.resolve(store, session, cleanup=False)["session"]["candidates"][0]
        self.assertNotIn("error", diff, "non-ignored excluded addition must be diffable")
        self.assertIn("+new outside", diff["patch"])
        self.assertEqual(self.show(repo, self.assert_link(repo, first), "out/new.txt"), b"new outside\n")
        self.put(wt, "out/new.txt", b"later outside\n")
        last = store.cleanup_session_worktrees(session["id"])["session"]["candidates"][0]
        ref = self.assert_link(repo, last, "postCleanup")
        self.assertEqual(self.show(repo, ref, "out/new.txt"), b"later outside\n")
        self.assertEqual(self.git(repo, "ls-tree", "-r", ref, "--", "out/secret.ignored"), b"")
        self.assertFalse(wt.exists())

    def test_snapshot_and_planning_succeed_with_excluded_addition(self):
        repo, store = self.fixture()
        self.put(repo, "out/new.txt", b"new outside\n")
        for name, operation, ref_key in (("explicit", lambda: self.snapshot(store), "gitRef"),
                                          ("automatic", lambda: self.plan(store), "snapshotRef")):
            with self.subTest(entrypoint=name):
                result = self.succeeds(operation)
                self.assertEqual(self.show(repo, result[ref_key], "out/new.txt"), b"new outside\n")

    def test_absent_excluded_entries_are_never_deletions(self):
        for mode in ("cone", "non-cone", "sparse-index"):
            with self.subTest(mode=mode):
                repo, store, session, wt = self.setup_session(mode)
                self.put(wt, "in/a.txt", b"inside changed\n")
                diff = self.diff(store, session)
                self.assertEqual(self.raw(repo, session["snapshotSha"], diff["snapshotSha"]),
                                 {b"in/a.txt": b"M"})
                result = self.succeeds(self.resolve, store, session, adopt=True)
                backup = result["session"]["preAdoptRef"]
                self.assertEqual(self.raw(repo, "HEAD", backup), {})
                self.assertEqual(self.show(repo, backup, "out/keep.txt"), b"keep\n")
                self.assertFalse((repo / "out/keep.txt").exists())

    def test_in_cone_deletion_is_recorded_next_to_absent_entries(self):
        for mode in ("cone", "non-cone", "sparse-index"):
            with self.subTest(mode=mode):
                repo, store, session, wt = self.setup_session(mode)
                (wt / "in/a.txt").unlink()
                diff = self.diff(store, session)
                self.assertEqual(self.raw(repo, session["snapshotSha"], diff["snapshotSha"]),
                                 {b"in/a.txt": b"D"})
                self.succeeds(self.resolve, store, session, adopt=True)
                self.assertFalse((repo / "in/a.txt").exists())
                self.assertFalse((repo / "out/a.txt").exists())

    def test_missing_index_keeps_excluded_entries(self):
        for delete_inside in (False, True):
            with self.subTest(in_cone_deletion=delete_inside):
                repo, store = self.fixture("sparse-index")
                index = self.git_path(repo, "index")
                index.unlink()
                if delete_inside:
                    (repo / "in/a.txt").unlink()
                snap = self.snapshot(store)
                self.assertEqual(self.raw(repo, "HEAD", snap["gitRef"]),
                                 {b"in/a.txt": b"D"} if delete_inside else {})
                self.assertEqual(self.show(repo, snap["gitRef"], "out/a.txt"), b"old\n")
                self.assertFalse(index.exists())

    def test_staged_changes_and_intent_to_add_are_exact(self):
        repo, store = self.fixture("expect")
        self.put(repo, "out/a.txt", b"staged edit\n")
        for name, data in (("out/added", b"staged addition\n"), ("out/empty", b""),
                           ("out/absent-ita", b"placeholder"), ("out/present-ita", b"working")):
            self.put(repo, name, data)
        self.git(repo, "update-index", "--no-skip-worktree", "out/a.txt")
        self.git(repo, "add", "--sparse", "out/a.txt", "out/added", "out/empty")
        self.git(repo, "rm", "--sparse", "out/keep.txt")
        self.git(repo, "add", "--sparse", "-N", "out/absent-ita", "out/present-ita")
        self.git(repo, "update-index", "--skip-worktree", "out/empty", "out/absent-ita")
        (repo / "out/empty").unlink()
        (repo / "out/absent-ita").unlink()
        snap = self.snapshot(store)
        staged = {b"out/a.txt": b"M", b"out/added": b"A", b"out/empty": b"A", b"out/keep.txt": b"D"}
        self.assertEqual(self.raw(repo, "HEAD", snap["gitRef"] + "^2"), staged)
        self.assertEqual(self.raw(repo, "HEAD", snap["gitRef"]), {**staged, b"out/present-ita": b"A"})
        self.assertEqual(self.show(repo, snap["gitRef"], "out/empty"), b"")
        self.assertEqual(self.show(repo, snap["gitRef"], "out/present-ita"), b"working")

    def test_main_snapshot_captures_hidden_changes_without_side_effects(self):
        repo, store = self.fixture("expect")
        self.put(repo, "out/a.txt", b"hidden\n").chmod(0o755)
        name = "out/tab\tline\nname"
        self.put(repo, name, b"new outside\n")
        (repo / "out/dangling").symlink_to("uncreated")
        index = self.git_path(repo, "index")
        rules = self.git_path(repo, "info/sparse-checkout")

        def state():
            flags = self.git(repo, "--no-optional-locks", "ls-files", "-v", "-z")
            status = self.git(repo, "--no-optional-locks", "status", "--porcelain=v1", "-z")
            config = self.git(repo, "config", "--list", "-z")
            disk = tuple((str(p.relative_to(repo)), p.lstat().st_mode,
                          os.readlink(p) if p.is_symlink() else p.read_bytes())
                         for p in sorted((repo / "out").iterdir()))
            return (index.read_bytes(), rules.read_bytes(), flags, status, config, disk)

        before = state()
        self.assertIn(b"S out/a.txt\0", before[2])
        snap = self.snapshot(store)
        self.assertEqual(state(), before)
        ref = snap["gitRef"]
        self.assertEqual(self.show(repo, ref, name), b"new outside\n")
        self.assertEqual(self.show(repo, ref, "out/a.txt"), b"hidden\n")
        self.assertEqual(self.show(repo, ref, "out/dangling"), b"uncreated")
        self.assertTrue(self.git(repo, "ls-tree", ref, "out/a.txt").startswith(b"100755 "))
        self.assertTrue(self.git(repo, "ls-tree", ref, "out/dangling").startswith(b"120000 "))
        self.assertEqual(snap["dirtyCount"], len(self.raw(repo, "HEAD", ref)))
        self.assertEqual(snap["dirtyCount"], 3)

    def test_unrelated_adoption_keeps_and_backs_up_hidden_bytes(self):
        repo, store, session, wt = self.setup_session("expect")
        self.put(wt, "in/a.txt", b"winner\n")
        hidden = self.put(repo, "out/a.txt", b"local hidden\n")
        index = self.git_path(repo, "index")
        before = index.read_bytes()
        res = self.succeeds(self.resolve, store, session, adopt=True)
        self.assertEqual(hidden.read_bytes(), b"local hidden\n")
        self.assertEqual((repo / "in/a.txt").read_bytes(), b"winner\n")
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(self.show(repo, res["session"]["preAdoptRef"], "out/a.txt"), b"local hidden\n")

    def test_overlapping_hidden_edit_is_never_overwritten(self):
        repo, store, session, wt = self.adopt_targets("expect")
        self.put(wt, "out/a.txt", b"replacement of same line\n")
        hidden = self.put(repo, "out/a.txt", b"conflicting local line\n")
        index = self.git_path(repo, "index")
        before = index.read_bytes()
        with self.assertRaises(AdoptPreMutationError):
            self.resolve(store, session, adopt=True)
        self.assertEqual(hidden.read_bytes(), b"conflicting local line\n")
        self.assertEqual(index.read_bytes(), before)
        self.assertFalse(self.saved(store, session)["outcome"])
        self.assertTrue(wt.exists())

    def test_retry_after_unwritten_adoption_backs_up_newer_hidden_edit(self):
        repo, store, session, wt = self.setup_session("expect")
        self.put(wt, "in/a.txt", b"winner\n")
        hidden = self.put(repo, "out/a.txt", b"older hidden\n")
        pending = self.interrupt_adoption(store, session)
        backup = REF_PREFIX + pending["backupId"]
        older = self.show(repo, backup, "out/a.txt")
        hidden.write_bytes(b"newer hidden\n")
        res = self.succeeds(self.resolve, store, session, adopt=True)
        self.assertEqual(res["session"]["preAdoptRef"], backup)
        self.assertEqual(hidden.read_bytes(), b"newer hidden\n")
        self.assertEqual((older, self.show(repo, backup, "out/a.txt")),
                         (b"older hidden\n", b"newer hidden\n"))

    def adopt_targets(self, mode="cone"):
        repo, store, session, wt = self.setup_session("full")
        self.sparse(repo, mode)
        return repo, store, session, wt

    def test_excluded_edit_and_addition_are_adopted_and_classified(self):
        for mode in ("full", "expect"):
            for after_write in (False, True):
                with self.subTest(mode=mode, after_write=after_write):
                    repo, store, session, wt = self.adopt_targets(mode)
                    self.put(wt, "out/a.txt", b"adopted edit\n")
                    self.put(wt, "new/a.txt", b"adopted addition\n")
                    pending = self.interrupt_adoption(store, session, after_write=after_write)
                    backup = REF_PREFIX + pending["backupId"]
                    original = self.rev(repo, backup)
                    if not after_write:
                        with self.assertRaisesRegex(ValueError, "never entered"):
                            self.resolve(store, session, adopt=True, confirm_pending="finalize")
                    self.succeeds(self.resolve, store, session, adopt=True)
                    if after_write:
                        self.assertEqual(self.rev(repo, backup), original)
                    self.assertEqual((repo / "out/a.txt").read_bytes(), b"adopted edit\n")
                    self.assertEqual((repo / "new/a.txt").read_bytes(), b"adopted addition\n")

    def test_apply_check_failure_leaves_absent_target_and_parents_untouched(self):
        repo, store, session, wt = self.adopt_targets("expect")
        self.put(wt, "out/a.txt", b"winner\n")
        self.put(wt, "z.txt", b"also changed\n")
        # Alter the later path only during the real check, then restore that injected edit.
        env, hit = self.wrapper(
            "if 'apply' in args and '--index' in args and '--cached' not in args:\n"
            "    hit()\n"
            "    other = checkout / 'z.txt'\n"
            "    old = other.read_bytes()\n"
            "    other.write_bytes(b'changed during check\\n')\n"
            "    try:\n"
            "        result = subprocess.run([real, *args])\n"
            "    finally:\n"
            "        other.write_bytes(old)\n"
            "    sys.exit(result.returncode)\n"
        )
        index = self.git_path(repo, "index")
        before = index.read_bytes()
        with env:
            with self.assertRaises(AdoptPreMutationError):
                self.resolve(store, session, adopt=True)
        self.assertTrue(hit.exists(), "real apply check was never exercised")
        self.assertFalse((repo / "out").exists(), "apply check materialized a sparse preimage")
        self.assertEqual((repo / "z.txt").read_bytes(), b"last\n")
        self.assertEqual(index.read_bytes(), before)
        self.assertFalse(self.saved(store, session)["outcome"])

    def write_fault(self, actions):
        return self.wrapper(
            "if 'apply' in args and '--index' in args and '--cached' not in args"
            " and '--check' not in args:\n"
            "    hit()\n" + "".join(f"    {line}\n" for line in actions)
            + "    sys.exit('injected write failure')\n"
        )

    def test_write_failure_restores_leaf_and_keeps_existing_empty_parent(self):
        repo, store, session, wt = self.adopt_targets("expect")
        (repo / "out").mkdir()
        self.put(wt, "out/a.txt", b"winner\n")
        self.put(wt, "out/z.txt", b"second target\n")
        env, hit = self.write_fault(["(checkout / 'out/a.txt').write_bytes(b'winner\\n')"])
        index = self.git_path(repo, "index")
        before = index.read_bytes()
        with env:
            with self.assertRaises(AdoptPreMutationError):
                self.resolve(store, session, adopt=True)
        self.assertTrue(hit.exists())
        self.assertTrue((repo / "out").is_dir())
        self.assertEqual(list((repo / "out").iterdir()), [])
        self.assertEqual(index.read_bytes(), before)
        self.assertFalse(self.saved(store, session)["outcome"])

    def test_write_failure_after_parent_creation_is_exact_or_uncertain(self):
        for existing in (False, True):
            with self.subTest(existing_parent=existing):
                repo, store, session, wt = self.adopt_targets()
                if existing:
                    (repo / "new").mkdir()
                self.put(wt, "new/a.txt", b"winner\n")
                env, hit = self.write_fault(["(checkout / 'new').mkdir(exist_ok=True)"])
                index = self.git_path(repo, "index")
                before = index.read_bytes()
                with env:
                    try:
                        self.resolve(store, session, adopt=True)
                    except AdoptPreMutationError:
                        untouched = True
                    except RuntimeError:
                        untouched = False
                    else:
                        self.fail("injected write failure reported success")
                self.assertTrue(hit.exists())
                saved = self.saved(store, session)
                self.assertFalse(saved["outcome"])
                self.assertFalse((repo / "new/a.txt").exists())
                self.assertEqual(index.read_bytes(), before)
                if untouched:
                    self.assertEqual((repo / "new").is_dir(), existing)
                    self.assertFalse(saved.get("pendingResolution"))
                else:
                    self.assertNotEqual((repo / "new").is_dir(), existing)
                    pending = saved["pendingResolution"]
                    self.assertTrue(pending["writeStarted"])
                    self.assertEqual(self.raw(repo, "HEAD", REF_PREFIX + pending["backupId"]), {})

    def test_unrepresentable_deletion_is_refused_before_first_write(self):
        for mode in ("cone", "expect", "manual", "clear", "missing-index", "rename"):
            with self.subTest(mode=mode):
                repo, store, session, wt = self.adopt_targets(
                    mode if mode not in ("missing-index", "rename") else "cone")
                target = repo / "out/a.txt"
                if mode == "expect":
                    self.put(repo, "out/a.txt", b"old\n")
                if mode == "missing-index":
                    self.git_path(repo, "index").unlink()
                if mode == "rename":
                    self.git(wt, "mv", "out/a.txt", "in/renamed.txt")
                else:
                    (wt / "out/a.txt").unlink()
                self.put(wt, "in/a.txt", b"must not land\n")
                index = self.git_path(repo, "index")
                before = index.read_bytes() if index.exists() else None
                existed = target.exists()
                writes = []
                save = store._write

                def observe(data):
                    writes.extend(row.get("pendingResolution", {}).get("writeStarted")
                                  for row in data["sessions"])
                    return save(data)

                with patch.object(store, "_write", side_effect=observe):
                    with self.assertRaises(AdoptPreMutationError):
                        self.resolve(store, session, adopt=True)
                self.assertNotIn(True, writes)
                self.assertEqual((repo / "in/a.txt").read_bytes(), b"inside\n")
                self.assertEqual(target.exists(), existed)
                self.assertFalse((repo / "in/renamed.txt").exists())
                self.assertEqual(index.read_bytes() if index.exists() else None, before)
                self.assertFalse(self.saved(store, session)["outcome"])
                self.assertEqual(self.raw(repo, session["snapshotSha"], self.ref(session))[b"out/a.txt"], b"D")

    def test_representable_deletions_are_adopted(self):
        for case in ("ordinary", "already staged", "intent-to-add"):
            with self.subTest(case=case):
                if case == "intent-to-add":
                    # Seed the candidate base with working content before the main index
                    # contains an intent-to-add entry or active exclusion rules.
                    repo, store = self.fixture("full")
                    self.put(repo, "out/intent", b"intent\n")
                    session = self.plan(store)
                    cand = session["candidates"][0]
                    wt = Path(cand["worktreePath"])
                    store.bind_candidate(session["id"], cand["id"], status="running")
                    store.bind_candidate(session["id"], cand["id"], status="completed")
                    self.sparse(repo, "expect")
                    self.git(repo, "add", "--sparse", "-N", "out/intent")
                    self.assertFalse(self.git(repo, "ls-tree", self.git(repo, "write-tree").strip(),
                                              "--", "out/intent"))
                    (wt / "out/intent").unlink()
                else:
                    repo, store, session, wt = self.adopt_targets()
                    if case == "ordinary":
                        (wt / "in/a.txt").unlink()
                    else:
                        self.git(repo, "rm", "--sparse", "out/a.txt")
                        (wt / "out/a.txt").unlink()
                self.put(wt, "in/z.txt", b"landed\n")
                self.succeeds(self.resolve, store, session, adopt=True)
                removed = {"ordinary": "in/a.txt", "already staged": "out/a.txt",
                           "intent-to-add": "out/intent"}[case]
                self.assertFalse((repo / removed).exists())
                self.assertEqual((repo / "in/z.txt").read_bytes(), b"landed\n")

    def retained(self, store, session, wt):
        result = self.resolve(store, session)
        cand = result["session"]["candidates"][0]
        self.assertIn(cand["id"], result["retainedWorktrees"])
        self.assertTrue(cand.get("snapshotError"))
        self.assertTrue(wt.is_dir())
        return cand["snapshotError"]

    def test_probe_error_retains_candidate(self):
        repo, store, session, wt = self.setup_session("expect")
        path = self.put(wt, "out/a.txt", b"protected\n")
        lstat = os.lstat
        hits = []

        def fail_leaf(p, *args, **kwargs):
            if not isinstance(p, int) and os.fsdecode(p) == str(path):
                hits.append(p)
                raise PermissionError(errno.EACCES, "injected presence error", p)
            return lstat(p, *args, **kwargs)

        with patch("os.lstat", side_effect=fail_leaf):
            result = self.resolve(store, session)
        self.assertTrue(hits, "capture never probed the protected path")
        cand = result["session"]["candidates"][0]
        self.assertIn(cand["id"], result["retainedWorktrees"])
        self.assertIn("injected presence error", cand.get("snapshotError", ""))
        self.assertEqual(path.read_bytes(), b"protected\n")

    def test_unreadable_directory_retains_candidate(self):
        if os.geteuid() == 0:
            self.skipTest("root bypasses directory permissions")
        for readable in (False, True):
            with self.subTest(readable=readable):
                repo, store, session, wt = self.setup_session()
                path = self.put(wt, "new/private/file", b"only copy\n")
                if not readable:
                    path.parent.chmod(0)
                    try:
                        with self.assertRaises(PermissionError):
                            list(path.parent.iterdir())
                        self.retained(store, session, wt)
                    finally:
                        if path.parent.exists():
                            path.parent.chmod(0o700)
                    self.assertEqual(path.read_bytes(), b"only copy\n")
                else:
                    result = self.resolve(store, session)
                    ref = self.assert_link(repo, result["session"]["candidates"][0])
                    self.assertEqual(self.show(repo, ref, "new/private/file"), b"only copy\n")
                    self.assertFalse(wt.exists())

    def check_rules_fault(self):
        return self.fail_git("'sparse-checkout' in args and 'check-rules' in args",
                             "unknown subcommand: check-rules")

    def test_rules_failure_refuses_only_undecidable_entries(self):
        for missing in (False, True):
            with self.subTest(unflagged_missing=missing):
                repo, store, session, wt = self.setup_session("full")
                self.stale_edit(wt, clear=True)
                if missing:
                    (wt / "in/a.txt").unlink()
                env, hit = self.check_rules_fault()
                with env:
                    diff = self.diff(store, session)
                    result = self.resolve(store, session)
                self.assertTrue(hit.exists(), "capture never checked sparse rules")
                cand = result["session"]["candidates"][0]
                if missing:
                    self.assertIn("error", diff)
                    self.assertTrue(cand.get("snapshotError"))
                    self.assertEqual((wt / "out/a.txt").read_bytes(), b"new\n")
                else:
                    self.assertIn("+new", diff["patch"])
                    self.assertEqual(self.show(repo, self.assert_link(repo, cand), "out/a.txt"), b"new\n")
                    self.assertFalse(wt.exists())

    def test_rules_failure_with_empty_directory_at_in_cone_file_is_refused(self):
        for empty in (True, False):
            with self.subTest(empty_directory=empty):
                repo, store, session, wt = self.setup_session()
                for where in (repo, wt):
                    if empty:
                        (where / "in/a.txt").unlink()
                        (where / "in/a.txt").mkdir()
                    else:
                        self.put(where, "in/a.txt", b"control edit\n")
                env, hit = self.check_rules_fault()
                before = store.load()["snapshots"]
                with env:
                    if empty:
                        try:
                            store.create_snapshot(source_point=self.source_point)
                        except (RuntimeError, OSError):
                            snapshot_refused = True
                        else:
                            snapshot_refused = False
                        diff = self.diff(store, session)
                        result = self.resolve(store, session)
                        candidate = result["session"]["candidates"][0]
                        self.assertTrue(hit.exists(), "capture never checked sparse rules")
                        self.assertTrue(snapshot_refused, "snapshot accepted undecidable empty directory")
                        self.assertEqual(store.load()["snapshots"], before)
                        self.assertIn("error", diff)
                        self.assertTrue(candidate.get("snapshotError"))
                        self.assertTrue(wt.is_dir())
                    else:
                        snap = self.snapshot(store)
                        self.assertEqual(self.show(repo, snap["gitRef"], "in/a.txt"), b"control edit\n")
                        self.assertIn("+control edit", self.diff(store, session)["patch"])
                        res = self.resolve(store, session)
                        ref = self.assert_link(repo, res["session"]["candidates"][0])
                        self.assertEqual(self.show(repo, ref, "in/a.txt"), b"control edit\n")
                        self.assertFalse(wt.exists())
                self.assertTrue(hit.exists(), "capture never checked sparse rules")

    def test_nested_scan_error_retains_candidate(self):
        for nested, fail in ((True, True), (True, False), (False, False)):
            with self.subTest(nested=nested, scan_failure=fail):
                repo, store, session, wt = self.setup_session()
                ignored = wt / "out" / "repo.ignored"
                ignored.mkdir(parents=True)
                if nested:
                    self.init(ignored)
                walk = os.walk
                hits = []

                def scan(top, *args, **kwargs):
                    for base, dirs, files in walk(top, *args, **kwargs):
                        if Path(base) == ignored and fail:
                            hits.append(base)
                            onerror = kwargs.get("onerror")
                            if onerror:
                                onerror(PermissionError(errno.EACCES, "injected scan error", base))
                        else:
                            yield base, dirs, files

                with patch("os.walk", side_effect=scan):
                    result = self.resolve(store, session)
                cand = result["session"]["candidates"][0]
                if fail:
                    self.assertTrue(hits)
                    self.assertIn("injected scan error", cand.get("snapshotError", ""))
                if nested:
                    self.assertIn(cand["id"], result["retainedWorktrees"])
                    self.assertTrue(ignored.is_dir())
                else:
                    self.assertIn(cand["id"], result["cleanedWorktrees"])
                    self.assertFalse(wt.exists())

    def test_capture_or_pin_failure_retains_and_healthy_sibling_is_cleaned(self):
        for failure in ("staging", "pin", "directory warning"):
            with self.subTest(failure=failure):
                repo, store, session, wt = self.setup_session(count=2)
                second = session["candidates"][1]
                self.put(wt, "in/a.txt", b"first candidate\n")
                self.put(Path(second["worktreePath"]), "in/a.txt", b"healthy sibling\n")
                self.resolve(store, session, cleanup=False)
                self.put(wt, "in/z.txt", b"retain me\n")
                if failure == "pin":
                    env, hit = self.fail_git(
                        f"'update-ref' in args and {self.ref(session, '-post')!r} in args",
                        "injected pin error",
                    )
                else:
                    condition = f"str(checkout) == {str(wt)!r} and 'add' in args and '-A' in args"
                    if failure == "staging":
                        env, hit = self.fail_git(condition, "injected staging error")
                    else:
                        env, hit = self.wrapper(
                            f"if {condition}:\n"
                            "    hit()\n"
                            "    result = subprocess.run([real, *args])\n"
                            "    print(\"warning: could not open directory 'new/private/': Permission denied\","
                            " file=sys.stderr)\n"
                            "    sys.exit(result.returncode)\n"
                        )
                with env:
                    res = store.cleanup_session_worktrees(session["id"])
                self.assertTrue(hit.exists())
                bad, good = res["session"]["candidates"]
                self.assertIn(second["id"], res["cleanedWorktrees"])
                self.assertEqual(self.show(repo, self.assert_link(repo, good), "in/a.txt"), b"healthy sibling\n")
                self.assertIn(bad["id"], res["retainedWorktrees"])
                self.assertTrue(bad.get("snapshotError"))
                self.assertEqual((wt / "in/z.txt").read_bytes(), b"retain me\n")

    def test_obstructions_and_gitlinks_follow_presence_table(self):
        for case in ("empty file directory", "populated file directory", "ignored populated directory",
                     "parent symlink", "parent file", "ignored parent symlink", "ignored parent file",
                     "empty gitlink", "populated gitlink", "special file"):
            with self.subTest(case=case):
                gitlink = "gitlink" in case
                repo, store, session, wt = self.setup_session("expect", gitlink=gitlink)
                path = wt / "out/a.txt"
                keep = case.startswith(("empty", "ignored"))
                if case == "special file":
                    path.parent.mkdir(exist_ok=True)
                    os.mkfifo(path)
                elif "parent" in case:
                    if path.parent.is_dir():
                        path.parent.rmdir()
                    if "ignored" in case:
                        # Ignore the untracked obstruction without ignoring its tracked descendants.
                        with (wt / ".gitignore").open("ab") as stream:
                            stream.write(b"/out\n")
                    if "symlink" in case:
                        external = self.tmp / f"external-{self.serial}"
                        self.put(external, "a.txt", b"must not follow\n")
                        path.parent.symlink_to(external)
                    else:
                        path.parent.write_bytes(b"parent file\n")
                elif gitlink:
                    path = wt / "out/sub"
                    path.mkdir(parents=True, exist_ok=True)
                    if "populated" in case:
                        self.put(path, "payload", b"must retain\n")
                else:
                    path.mkdir(parents=True)
                    if "populated" in case:
                        self.put(path, "payload.ignored" if keep else "payload", b"directory content\n")
                if keep:
                    result = self.resolve(store, session)
                    ref = self.assert_link(repo, result["session"]["candidates"][0])
                    self.assertEqual(self.show(repo, ref, "out/a.txt"), b"old\n")
                    if gitlink:
                        self.assertTrue(self.git(repo, "ls-tree", ref, "out/sub").startswith(b"160000 "))
                    self.assertFalse(wt.exists())
                else:
                    self.retained(store, session, wt)
                    self.assertTrue(wt.exists())

    def test_rollback_retains_candidates_with_local_files(self):
        for site in ("worktree add", "session save"):
            for state in ("clean", "partial", "modified"):
                with self.subTest(site=site, state=state):
                    repo, store = self.fixture()
                    visited = []
                    if site == "worktree add":
                        hook = repo / ".git/hooks/post-checkout"
                        hook.write_text(
                            "#!/bin/sh\n"
                            f"pwd > '{self.tmp / 'hook-hit'}'\n"
                            + {"clean": "", "partial": "rm in/a.txt\n",
                               "modified": "mkdir -p out\nprintf 'only copy' > out/a.txt\n"}[state]
                            + "exit 1\n", encoding="utf-8",
                        )
                        hook.chmod(0o700)
                        (self.tmp / "hook-hit").unlink(missing_ok=True)
                        scope = patch.dict(os.environ, {})
                    else:
                        def fail_save(data):
                            path = Path(data["sessions"][0]["candidates"][0]["worktreePath"])
                            visited.extend(Path(c["worktreePath"]) for c in data["sessions"][0]["candidates"])
                            if state == "partial":
                                (path / "in/a.txt").unlink()
                            if state == "modified":
                                self.put(path, "out/a.txt", b"only copy")
                            raise OSError("injected session save")

                        scope = patch.object(store, "_write", side_effect=fail_save)
                    with scope:
                        with self.assertRaises((OSError, RuntimeError)) as error:
                            self.plan(store, count=2 if site == "session save" else 1)
                    if site == "worktree add":
                        hit = self.tmp / "hook-hit"
                        self.assertTrue(hit.exists())
                        wt = Path(hit.read_text().strip()).resolve()
                    else:
                        self.assertEqual(len(visited), 2)
                        wt, healthy = visited
                        self.assertFalse(healthy.exists(), "rollback should remove the healthy sibling")
                    self.assertEqual(store.load()["sessions"], [])
                    if state == "modified":
                        self.assertTrue(wt.exists(), "unpublished rollback deleted local content")
                        self.assertEqual((wt / "out/a.txt").read_bytes(), b"only copy")
                        self.assertIn(wt.name, str(error.exception))
                        self.assertIn("retain", str(error.exception).lower())
                    else:
                        self.assertFalse(wt.exists())

    def test_harmless_counterparts_still_succeed(self):
        for case in ("missing patterns", "line-ending advice", "dirty gitlink"):
            with self.subTest(case=case):
                repo, store = self.fixture("expect", gitlink=case == "dirty gitlink")
                if case == "missing patterns":
                    self.git_path(repo, "info/sparse-checkout").unlink()
                    self.put(repo, "out/new.txt", b"now in scope\n")
                elif case == "line-ending advice":
                    self.git(repo, "config", "core.autocrlf", "true")
                    self.put(repo, "in/new.txt", b"normalize me\n")
                else:
                    child = repo / "out/sub"
                    self.init(child)
                    # Use the exact registered commit so only the child worktree is dirty.
                    self.git(child, "fetch", str(repo), self.rev(repo, "HEAD^"))
                    self.git(child, "checkout", "-q", "--detach", "FETCH_HEAD")
                    self.put(child, "in/a.txt", b"dirty child\n")
                snap = self.snapshot(store)
                ref = snap["gitRef"]
                if case == "missing patterns":
                    self.assertEqual(self.show(repo, ref, "out/new.txt"), b"now in scope\n")
                elif case == "line-ending advice":
                    self.assertEqual(self.show(repo, ref, "in/new.txt"), b"normalize me\n")
                else:
                    self.assertEqual(self.git(repo, "ls-tree", ref, "out/sub"),
                                     self.git(repo, "ls-tree", "HEAD", "out/sub"))
                    self.assertEqual((repo / "out/sub/in/a.txt").read_bytes(), b"dirty child\n")
