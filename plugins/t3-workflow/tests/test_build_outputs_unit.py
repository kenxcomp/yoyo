"""Unit tests of the build output registry, the settlement check and the disk audit."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
from functools import partial
import json
import os
from pathlib import Path
import random
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

from buildoutputs import audit, audit_text, detect, observe, paths, reconcile, register, scan, shell  # noqa: E402
from communication import (  # noqa: E402
    cleanup_correction, contracts, group_commands, group_store, groups, state as snapshots, transport,
)
from policy import invocation_error, test_gate  # noqa: E402
from retirement import execute, facts, ledger, phases  # noqa: E402

FLOW = ROOT / "scripts/t3-flow.py"
STATE = ROOT / "scripts/t3-workflow-state.sh"
GATE = ROOT / "scripts/t3-test-gate.py"
OLD_ID, NEW_ID = "a" * 32, "b" * 32


def row(path, disposition="active", kind="other", **more):
    return {"path": str(path), "kind": kind, "disposition": disposition, **more}


class Fixture(unittest.TestCase):
    """A temporary HOME and one repository with a managed worktree."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "T3_WF_"))}
        env.update(HOME=str(self.home), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.repo = self.tmp / "repo"
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.repo))
        self.commit(self.repo)
        self.worktree = self.add_worktree("feat/one", "wt")
        self.state("init")

    def git(self, cwd, *args):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, cwd, name="file"):
        (cwd / name).write_text("x")
        self.git(cwd, "add", ".")
        self.git(cwd, "commit", "-qm", name)

    def add_worktree(self, branch, name):
        path = self.tmp / name
        self.git(self.repo, "worktree", "add", "-q", "-b", branch, str(path), "main")
        return path

    def state(self, *args, cwd=None, code=0, env=None):
        proc = subprocess.run(["bash", str(STATE), *args], cwd=cwd or self.worktree, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, env={**os.environ, **(env or {})})
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc.stdout

    def git_dir(self, cwd=None):
        return Path(self.git(cwd or self.worktree, "rev-parse", "--absolute-git-dir")).resolve()

    def state_file(self, cwd=None):
        return self.git_dir(cwd) / "t3-workflow-state.json"

    def read(self, cwd=None):
        return json.loads(self.state_file(cwd).read_text())

    def edit(self, change, cwd=None):
        data = self.read(cwd)
        change(data)
        self.state_file(cwd).write_text(json.dumps(data))

    def rows(self, cwd=None):
        return self.read(cwd)["ownership"]["buildOutputs"]

    def upsert(self, record, *args, **options):
        return self.state("upsert-build-output", "--json", json.dumps(record), *args, **options)

    def expected(self, cwd=None):
        data = self.read(cwd)
        return "--expect-created-at", data["createdAt"], "--expect-build-root-id", data.get("buildRootId", "none")

    def context(self, cwd=None, role="host", checkout=None):
        cwd = cwd or self.worktree
        return {"role": role, "stateFile": self.state_file(cwd), "state": self.read(cwd),
                "info": {"worktreeRoot": checkout or cwd}}

    def flow(self, *args, cwd=None, code=0):
        proc = subprocess.run([sys.executable, "-B", str(FLOW), *args], cwd=cwd or self.worktree,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc


class ReaderTests(Fixture):
    def test_state_validator(self):
        full = row("/x", **{"class": "cache"}, platform="macos", role="derived-data", source="hook")
        valid = [row("/x"), full, row("/x", **{"class": "evidence"})]
        invalid = [{**full, "class": "other"}, row("/x", platform="macos"), row("/x", role="r"),
                   row("/x", platform="Mac", role="r"), row("/x", platform="m", role="r" * 49),
                   row("/x", source="user"), row("/x", extra=1), row("/x", **{"class": None})]
        for record, code in [(r, 0) for r in valid] + [(r, 2) for r in invalid]:
            with self.subTest(record=record):
                self.edit(lambda data: data["ownership"].update(buildOutputs=[record]))
                self.state("show", code=code)
        self.edit(lambda data: data["ownership"].update(buildOutputs=[]))
        for value, code in ((OLD_ID, 0), ("A" * 32, 2), ("a" * 31, 2), (1, 2)):
            self.edit(lambda data: data.update(buildRootId=value))
            self.state("show", code=code)

    def test_receipt_contract(self):
        receipt = {"version": 1, "groupId": "g", "commandId": "c", "workerThreadId": "w", "status": "verified",
                   "worktreePath": "/w", "gitStatusClean": True, "removedWorktrees": [], "deletedBranches": [],
                   "diskFreeSummary": "1 GB"}
        entry = {"path": "/x", "disposition": "retained"}
        good = [{}, {"buildOutputs": []}, {"buildOutputs": [entry] * 4096, "buildOutputsOmitted": 1},
                {"correctionAttempt": 1}, {"buildOutputs": [
                    {**entry, "reason": "locked", "reclaimedBytes": 0, "remainingBytes": 5, "measurement": "partial"}]}]
        bad = [{"buildOutputs": [entry] * 4097}, {"buildOutputs": [{"path": "/x"}]}, {"buildOutputs": ["/x"]},
               {"buildOutputs": [{**entry, "extra": 1}]}, {"buildOutputs": [{**entry, "disposition": "kept"}]},
               {"buildOutputs": [{**entry, "remainingBytes": -1}]}, {"buildOutputs": [{**entry, "reason": " "}]},
               {"buildOutputsOmitted": 0}, {"correctionAttempt": 0}, {"correctionAttempt": True}]
        for more in good:
            contracts.validate("group-cleanup-receipt", {**receipt, **more})
        for more in bad:
            with self.subTest(more=str(more)[:80]), self.assertRaises(ValueError):
                contracts.validate("group-cleanup-receipt", {**receipt, **more})


class PathTests(Fixture):
    def test_script_and_package_resolve_paths_alike(self):
        real = self.tmp / "real"
        (real / "sub").mkdir(parents=True)
        (self.tmp / "link").symlink_to(real)
        (real / "up").symlink_to("../real/sub")
        cases = {"link/build": "real/build", "real/./x//y/": "real/x/y", "link/up/../b": "real/b",
                 "none/../real/ü ber": "real/ü ber"}
        for spelling, target in cases.items():
            with self.subTest(spelling=spelling):
                self.assertEqual(paths.canonical(f"{self.tmp}/{spelling}"), f"{self.tmp}/{target}")
                self.upsert(row(f"{self.tmp}/{spelling}"))
                self.assertIn("RESULT=updated", self.upsert(row(f"{self.tmp}/{target}", kind="test-output")))
        # A relative row of an older version stays readable, but no new one is written.
        self.upsert(row("build/out"), code=2)
        self.edit(lambda data: data["ownership"]["buildOutputs"].append(row("build/out")))
        self.assertIn("RESULT=unchanged", self.upsert(row(self.worktree / "build/out")))
        self.assertEqual([r["path"] for r in self.rows()], [*(f"{self.tmp}/{s}" for s in cases), "build/out"])

    def test_platform_and_key(self):
        cases = [((["platform=macOS,arch=arm64"], []), "macos"), ((["generic/platform=iOS"], []), "ios"),
                 ((["platform=iOS Simulator,name=iPhone 17"], ["macosx"]), "ios-simulator"),
                 (([], ["iphonesimulator26.2"]), "ios-simulator"), (([], ["macosx"]), "macos"),
                 ((["id=123"], ["iphoneos"]), "ios"), ((["generic/platform=visionOS Simulator"], []), "visionos-simulator"),
                 (([], []), None), ((["id=123"], []), None), (([None], ["macosx"]), None),
                 ((["platform=macOS", "platform=iOS"], []), None), (([], ["/sdks/MacOSX.sdk"]), None),
                 ((["platform=macOS", "generic/platform=macosx"], []), "macos")]
        for (destinations, sdks), expected in cases:
            with self.subTest(destinations=destinations, sdks=sdks):
                self.assertEqual(paths.xcode_platform(destinations, sdks), expected)
        self.assertIsNone(paths.output_key(None, "derived-data"))
        self.assertEqual(paths.output_key("ios", "derived-data"), ("ios", "derived-data"))
        first, second = (paths.output_key("ios", "r" * 48, path)[1] for path in ("/a", "/b"))
        self.assertNotEqual(first, second)
        self.assertTrue(paths.SLUG.fullmatch(first) and len(first) == 48 and first.startswith("r" * 39 + "-"))

    def test_registered_folder(self):
        state = self.read()
        root = paths.managed_root(state)
        key = {"platform": "macos", "role": "r"}
        foreign = os.path.join(paths.base(), "x", OLD_ID, "macos__r")
        state["ownership"]["buildOutputs"] = [
            row("/no-key"), row("/done", "cleaned", **key), row("/proof", **key, **{"class": "evidence"}),
            row(foreign, **key), row("/first", **key), row(f"{root}/macos__r", **key, **{"class": "cache"})]
        self.assertEqual(paths.registered_folder(state, ("macos", "r")), "/first")
        self.assertIsNone(paths.registered_folder(state, ("macos", "other")))

    def test_protected_folders(self):
        state = self.read()
        root = paths.managed_root(state)
        for name in (".codex/x", "Library/Developer/Xcode/DerivedData/App", ".t3/scratch/free"):
            (self.home / name).mkdir(parents=True)
        nested = self.tmp / "other/nested"
        nested.mkdir(parents=True)
        (nested / ".git").mkdir()
        closed = ["/", self.home, self.home.parent, self.repo, self.repo / ".git/x", self.worktree, "/tmp", nested,
                  self.home / ".codex/x", self.home / ".t3/userdata/x", self.home / "Library/Developer/Xcode/DerivedData",
                  self.home / ".t3/scratch", self.home / ".t3/scratch/build", paths.base(), os.path.dirname(root),
                  os.path.join(paths.base(), "x", OLD_ID, "out")]
        free = [root, f"{root}/a", self.worktree / "build", self.home / "Library/Developer/Xcode/DerivedData/App",
                self.home / ".t3/scratch/free", self.tmp / "free"]
        for path in closed + free:
            with self.subTest(path=str(path)):
                self.assertEqual(paths.is_protected(os.path.realpath(path), state), path in closed)
        (self.worktree / "src").mkdir()
        self.commit(self.worktree, "src/file")
        self.assertTrue(paths.has_tracked_files(str(self.worktree / "src")))
        self.assertFalse(paths.has_tracked_files(str(self.worktree / "build")))
        self.assertFalse(paths.has_tracked_files(str(self.tmp / "free")))

    def test_root_status(self):
        state, git_dir = self.read(), self.git_dir()
        root = Path(paths.managed_root(state))
        status = lambda: paths.root_status(state, git_dir)[1]  # noqa: E731
        self.assertEqual(paths.root_status({**{k: v for k, v in state.items() if k != "buildRootId"}}, git_dir),
                         (None, "none"))
        self.assertEqual(status(), "absent")
        self.assertEqual(paths.create_root(state, git_dir), str(root))
        marker = root / paths.MARKER
        self.assertEqual((status(), marker.stat().st_mode & 0o777), ("proven", 0o600))
        good = marker.read_bytes()
        broken = {"mode": lambda: marker.chmod(0o644), "missing": marker.unlink, "empty": lambda: marker.write_text(""),
                  "foreign": lambda: marker.write_text(good.decode().replace(str(self.worktree), "/other")),
                  "link": lambda: (marker.rename(root / "m"), marker.symlink_to("m")),
                  "checkout": lambda: (root.parent / ".git").mkdir()}
        for name, damage in broken.items():
            with self.subTest(name=name):
                (root / "content").touch()
                damage()
                self.assertEqual(status(), "unproven")
                with self.assertRaises(ValueError):
                    paths.create_root(state, git_dir)
                (root / "m").unlink(missing_ok=True)
                marker.unlink(missing_ok=True)
                marker.write_bytes(good)
                marker.chmod(0o600)
        (root.parent / ".git").rmdir()
        self.assertEqual(status(), "proven")
        root.rename(self.tmp / "moved")
        root.symlink_to(self.tmp / "moved")
        self.assertEqual(status(), "unproven")
        root.unlink()
        root.mkdir()
        self.assertEqual(paths.create_root(state, git_dir), str(root))
        # Only the home folder itself may be behind a symlink.
        (self.tmp / "alias").symlink_to(self.home)
        with mock.patch.dict(os.environ, HOME=str(self.tmp / "alias")):
            self.assertEqual(paths.root_status(state, git_dir), (str(root), "proven"))


class RowTests(Fixture):
    def test_merge_table(self):
        key = {"platform": "macos", "role": "r"}
        cache, evidence = {"class": "cache"}, {"class": "evidence"}
        hook = {**key, **cache, "source": "hook"}
        # stored row, input, options, result or exit code, row after the write
        table = [
            (None, row("/x", **cache), [], "added", row("/x", **cache)),
            (row("/x", **cache, **key), row("/x"), [], "unchanged", None),
            (row("/x", **hook), row("/x"), [], "unchanged", None),
            (row("/x", **hook), row("/x", "retained"), [], "updated", row("/x", "retained", **hook)),
            (row("/x", **hook), row("/x", kind="test-output"), [], "updated",
             row("/x", kind="test-output", **key, **cache)),
            (row("/x", **hook), row("/x", **evidence), [], "updated", row("/x", **key, **evidence)),
            (row("/x", **hook), row("/x", platform="ios", role="r"), [], "updated",
             row("/x", **cache, platform="ios", role="r")),
            (row("/x", "cleaned", **hook), row("/x", kind="test-output"), [], "preserved", None),
            (row("/x", "retained"), row("/x"), [], "preserved", None),
            (row("/x", "cleaned"), row("/x", "retained"), [], "updated", row("/x", "retained")),
            (row("/x", "cleaned", **hook), row("/x"), ["--reopen"], "reopened", row("/x", **key, **cache)),
            (row("/x"), row("/x"), ["--reopen"], "unchanged", None),
            (row("/x", **evidence), row("/x", **cache), [], 2, None),
            (row("/x", "cleaned", **evidence), row("/x", **cache), [], 2, None),
            (row("/x"), row("/x", "cleaned"), ["--reopen"], 2, None),
            (row("/x"), row("/x", source="hook"), [], 2, None),
            (row("/x"), row("/x", platform="ios"), [], 2, None),
            (row("/x"), row("/x", extra=1), [], 2, None),
        ]
        for stored, given, options, result, after in table:
            with self.subTest(stored=stored, given=given, options=options):
                self.edit(lambda data: data["ownership"].update(buildOutputs=[stored] if stored else []))
                before = self.state_file().read_bytes()
                output = self.upsert(given, *options, code=result if result == 2 else 0)
                if after is None:
                    self.assertEqual(self.state_file().read_bytes(), before)
                else:
                    self.assertEqual(self.rows(), [after])
                if result != 2:
                    self.assertEqual(output.splitlines()[-2:],
                                     ["BUILD_OUTPUT_COUNT=1", f"BUILD_OUTPUT_RESULT={result}"])

    def test_conditional_add(self):
        expected = self.expected()
        self.assertIn("RESULT=added", self.upsert(row("/x"), "--if-absent", *expected))
        self.assertEqual(self.rows(), [row("/x", source="hook")])
        self.assertIn("RESULT=unchanged", self.upsert(row("/x", "cleaned", kind="test-output"), "--if-absent", *expected))
        self.edit(lambda data: data["ownership"]["buildOutputs"].append(row("//x")))
        self.assertIn("RESULT=unchanged", self.upsert(row("/x"), "--if-absent", *expected))
        for name, value in (("createdAt", "other"), ("buildRootId", OLD_ID), ("stage", "cleaned-up")):
            old = self.read()[name]
            self.edit(lambda data: data.update({name: value}))
            before = self.state_file().read_bytes()
            self.upsert(row("/y"), "--if-absent", *expected, code=2)
            self.state("ensure-build-root-id", *expected, code=2)
            self.assertEqual(self.state_file().read_bytes(), before)
            self.edit(lambda data: data.update({name: old}))
        self.upsert(row("/y"), "--if-absent", code=2)

    def test_several_rows_of_one_path(self):
        """Older versions compared the spelling, so one directory can have several rows."""
        (self.tmp / "real").mkdir()
        (self.tmp / "link").symlink_to("real")
        names = f"{self.tmp}/link/x", f"{self.tmp}/real/x", "../real/x"
        hook, evidence, cache = {"source": "hook"}, {"class": "evidence"}, {"class": "cache"}
        # stored rows without their path, input, options, result or exit code, rows after the write
        table = [
            ([("active", {}), ("active", hook), ("active", {})], ("cleaned", {}), [], "updated",
             [("cleaned", {}), ("cleaned", hook), ("cleaned", {})]),
            ([("active", evidence), ("retained", {})], ("retained", {}), [], "updated",
             [("retained", evidence), ("retained", {})]),
            ([("active", {}), ("cleaned", hook)], ("active", cache), [], "updated",
             [("active", cache), ("cleaned", hook)]),
            ([("active", {}), ("cleaned", {})], ("active", {}), [], "preserved", None),
            ([("active", cache), ("active", {})], ("active", {}), [], "unchanged", None),
            ([("active", {}), ("cleaned", hook)], ("active", cache), ["--reopen"], "reopened",
             [("active", cache), ("active", cache)]),
            ([("active", {}), ("cleaned", evidence)], ("active", cache), [], 2, None),
            ([("active", {}), ("retained", {})], ("cleaned", {}), ["--if-absent", *self.expected()], "unchanged", None),
        ]
        for stored, (disposition, more), options, result, after in table:
            with self.subTest(stored=stored, given=(disposition, more), options=options):
                rows = [row(name, state, **keys) for name, (state, keys) in zip(names, stored)]
                self.edit(lambda data: data["ownership"].update(buildOutputs=rows))
                before = self.state_file().read_bytes()
                output = self.upsert(row(names[1], disposition, **more), *options, code=result if result == 2 else 0)
                if after is None:
                    self.assertEqual(self.state_file().read_bytes(), before)
                else:
                    self.assertEqual(self.rows(), [row(name, state, **keys) for name, (state, keys) in zip(names, after)])
                if result != 2:
                    self.assertEqual(output.splitlines(),
                                     [f"BUILD_OUTPUT_COUNT={len(rows)}", f"BUILD_OUTPUT_RESULT={result}"])
        foreign = os.path.join(paths.base(), "x", OLD_ID)
        self.edit(lambda data: data["ownership"].update(buildOutputs=[row(foreign), row(f"{foreign}/", "cleaned")]))
        before = self.state_file().read_bytes()
        self.upsert(row(foreign, kind="test-output"), "--reopen", code=2)
        self.assertEqual(self.state_file().read_bytes(), before)

    def test_expected_state_of_a_manual_change(self):
        expected = self.expected()
        self.assertIn("RESULT=added", self.upsert(row("/x"), *expected))
        self.assertEqual(self.rows(), [row("/x")])
        self.assertIn("RESULT=updated", self.upsert(row("/x", "cleaned"), *expected))
        self.assertIn("RESULT=reopened", self.upsert(row("/x"), "--reopen", *expected))
        for name, value in (("createdAt", "other"), ("buildRootId", OLD_ID), ("stage", "cleaned-up")):
            old = self.read()[name]
            self.edit(lambda data: data.update({name: value}))
            before = self.state_file().read_bytes()
            for options in ([], ["--reopen"]):
                error = self.refused(row("/x", kind="test-output"), *options, *expected)
                self.assertRegex(error, "not the expected one|is cleaned up")
            self.assertEqual(self.state_file().read_bytes(), before)
            self.edit(lambda data: data.update({name: old}))
        for options in (expected[:2], expected[2:], ("--expect-created-at", "", "--expect-build-root-id", "")):
            self.assertIn("--expect-", self.refused(row("/x", kind="test-output"), *options))
        self.assertEqual(self.rows(), [row("/x")])

    def refused(self, record, *args):
        proc = subprocess.run(["bash", str(STATE), "upsert-build-output", "--json", json.dumps(record), *args],
                              cwd=self.worktree, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        return proc.stderr

    def test_foreign_roots(self):
        foreign = os.path.join(paths.base(), "repo-000000000000", OLD_ID)
        own = paths.managed_root(self.read())
        (self.home / "alias").symlink_to(paths.base())
        for path in (paths.base(), os.path.dirname(foreign), foreign, f"{foreign}/x", self.home / "alias/r" / OLD_ID):
            for options in ([], ["--if-absent", *self.expected()]):
                with self.subTest(path=str(path), options=options):
                    self.upsert(row(path), *options, code=2)
        self.upsert(row(f"{own}/x"))
        self.edit(lambda data: data["ownership"].update(buildOutputs=[row(foreign)]))
        self.assertIn("RESULT=updated", self.upsert(row(foreign, "retained")))
        self.upsert(row(foreign), "--reopen", code=2)

    def test_root_id_of_each_generation(self):
        fake = self.tmp / "bin"
        fake.mkdir()
        (fake / "date").write_text("#!/bin/sh\necho 2026-01-01T00:00:00Z\n")
        (fake / "date").chmod(0o755)
        clock = {"PATH": f"{fake}:{os.environ['PATH']}"}
        roots = set()
        given = self.tmp / "init.json"
        given.write_text(json.dumps({"buildRootId": OLD_ID}))
        for _ in range(3):
            self.state("init", "--force", "--file", str(given), env=clock)
            self.assertEqual(self.read()["createdAt"], "2026-01-01T00:00:00Z")
            roots.add(paths.managed_root(self.read()))
        self.assertEqual(len(roots), 3)
        self.assertNotIn(OLD_ID, "".join(roots))
        self.state("patch", "--json", json.dumps({"buildRootId": OLD_ID}), code=2)
        self.edit(lambda data: data.pop("buildRootId"))
        expected = self.expected()
        printed = self.state("ensure-build-root-id", *expected)
        self.assertEqual(printed, f"BUILD_ROOT_ID={self.read()['buildRootId']}\n")
        self.assertEqual(self.state("ensure-build-root-id", *self.expected()), printed)
        self.state("ensure-build-root-id", *expected, code=2)

    def test_lock_wait(self):
        lock = self.git_dir() / "t3-workflow-state.lock"
        with open(lock, "a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.state("show", env={"T3_WF_LOCK_WAIT_MS": "50"})
            self.upsert(row("/x"), env={"T3_WF_LOCK_WAIT_MS": "50"}, code=75)
        self.upsert(row("/x"), env={"T3_WF_LOCK_WAIT_MS": "50"})
        self.upsert(row("/x"), env={"T3_WF_LOCK_WAIT_MS": "x"}, code=2)

    def test_approval_and_stage_card(self):
        plain = self.read()
        old = {k: v for k, v in plain.items() if k != "buildRootId"}
        approved = snapshots.fingerprint(old)
        self.assertEqual(approved, contracts.digest({k: v for k, v in old.items() if k not in ("updatedAt", "testGate")}))
        hook = row("/x", source="hook", **{"class": "cache"})

        def with_rows(*rows):
            return {**plain, "ownership": {**plain["ownership"], "buildOutputs": list(rows)}}
        self.assertEqual(snapshots.fingerprint(with_rows(hook)), approved)
        for changed in (row("/x"), {**hook, "disposition": "cleaned"}, {**hook, "disposition": "retained"}):
            self.assertNotEqual(snapshots.fingerprint(with_rows(changed)), approved)
        card = snapshots.project(with_rows(row("/a"), row("/b", "cleaned"), row("/c", **{"class": "evidence"})), "stage2")
        self.assertEqual(card["buildOutputs"], ["/a"])


class RootCommandTests(Fixture):
    def build_root(self, *args, cwd=None, code=0):
        return self.flow("build-root", "--platform", "macos", "--role", "tests", *args, cwd=cwd, code=code)

    def test_repeated_calls(self):
        folder = self.build_root().stdout.strip()
        self.assertEqual(folder, f"{paths.managed_root(self.read())}/macos__tests")
        self.assertTrue(os.path.isdir(folder))
        stored = row(folder, kind="derived-data", platform="macos", role="tests", source="hook", **{"class": "cache"})
        self.assertEqual(self.rows(), [stored])
        before = self.state_file().read_bytes()
        self.assertEqual(self.build_root().stdout.strip(), folder)
        self.assertEqual(self.state_file().read_bytes(), before)
        self.build_root("--class", "evidence", "--kind", "test-output")
        self.assertEqual((self.rows()[0]["class"], self.rows()[0]["kind"]), ("evidence", "test-output"))
        self.build_root("--class", "cache", code=1)
        self.build_root("--role", "No Slug", code=1)

    def test_folder_that_cannot_be_created(self):
        with mock.patch.object(register.os, "makedirs", side_effect=PermissionError(1, "Operation not permitted")):
            with self.assertRaisesRegex(ValueError, "cannot create .*macos__x: Operation not permitted"):
                register.build_root(self.context(), "macos", "x")
        # No folder exists without its row, and the next call completes it.
        folder, warning = register.build_root(self.context(), "macos", "x")
        self.assertEqual(([item["path"] for item in self.rows()], warning), ([folder], None))
        self.assertTrue(os.path.isdir(folder))

    def test_finished_row_and_renewal(self):
        folder = self.build_root().stdout.strip()
        self.upsert(row(folder, "cleaned", kind="derived-data"))
        os.rmdir(folder)
        self.assertIn("--reopen", self.build_root().stderr)
        self.assertFalse(os.path.exists(folder))
        self.assertEqual(self.rows()[0]["disposition"], "cleaned")
        root = paths.managed_root(self.read())
        Path(root, paths.MARKER).rename(Path(root, "content"))
        self.assertIn("--renew", self.build_root(code=1).stderr)
        renewed = self.build_root("--renew").stdout.strip()
        self.assertFalse(renewed.startswith(root))
        self.assertIn(row(root), self.rows())
        # Rows of the old root can still be finished, but never reopened.
        self.upsert(row(folder, "retained", kind="derived-data"))
        self.upsert(row(folder, kind="derived-data"), "--reopen", code=2)

    def test_folder_with_evidence_is_never_given_to_a_cache(self):
        folder = self.build_root("--class", "evidence").stdout.strip()
        root = Path(folder).parent
        for disposition in ("active", "retained", "cleaned"):
            self.edit(lambda data: data["ownership"]["buildOutputs"][0].update(disposition=disposition))
            root.rename(self.tmp / "away")
            before = self.state_file().read_bytes()
            for options in ([], ["--class", "cache"], ["--kind", "test-output"]):
                with self.subTest(disposition=disposition, options=options):
                    proc = self.build_root(*options, code=1)
                    self.assertEqual(proc.stdout, "")
                    self.assertRegex(proc.stderr, "holds evidence.*--role.*--renew")
            self.assertEqual((self.state_file().read_bytes(), root.exists()), (before, False))
            (self.tmp / "away").rename(root)
            self.assertEqual(self.build_root("--class", "evidence").stdout.strip(), folder)
        self.assertNotEqual(self.build_root("--role", "other").stdout.strip(), folder)
        self.assertNotEqual(self.build_root("--renew").stdout.strip(), folder)

    def test_evidence_inside_or_around_a_folder(self):
        folder = Path(self.build_root().stdout.strip())
        seen = detect.Observation("xcodebuild", "derived-data", platform="macos", role="tests")
        for place in (folder / "Results/kept", folder.parent):
            self.edit(lambda data: data["ownership"]["buildOutputs"].append(row(place, **{"class": "evidence"})))
            for disposition, code in (("active", 1), ("retained", 1), ("cleaned", 0)):
                with self.subTest(place=place, disposition=disposition):
                    self.edit(lambda data: data["ownership"]["buildOutputs"][1].update(disposition=disposition))
                    self.assertEqual(self.build_root(code=code).stdout.strip(), "" if code else str(folder))
                    (message,) = observe._Task(self.context(), 5).messages(seen)
                    self.assertEqual(str(folder) in message, not code, message)
            self.edit(lambda data: data["ownership"]["buildOutputs"].pop())

    def test_folder_that_leaves_the_root(self):
        folder, outside = Path(self.build_root().stdout.strip()), self.tmp / "outside"
        seen = detect.Observation("xcodebuild", "derived-data", platform="macos", role="tests")
        folder.rmdir()
        os.symlink(outside, folder)
        for rows in ([], self.rows()):
            for options in ([], ["--class", "evidence"]):
                with self.subTest(rows=rows, options=options):
                    self.edit(lambda data: data["ownership"].update(buildOutputs=rows))
                    self.assertIn("leads out", self.build_root(*options, code=1).stderr)
                    self.assertEqual((self.rows(), outside.exists()), (rows, False))
            (message,) = observe._Task(self.context(), 5).messages(seen)
            self.assertNotIn(str(folder), message)
        # A registered folder elsewhere can still be used.
        self.edit(lambda data: data["ownership"].update(buildOutputs=[row(outside, platform="macos", role="tests")]))
        self.assertEqual(self.build_root().stdout.strip(), str(outside))

    def test_second_row_of_a_folder(self):
        (self.tmp / "link").symlink_to(self.tmp)
        key = {"platform": "macos", "role": "tests"}
        spelled = f"{self.tmp}/link/dd", f"{self.tmp}/dd"
        # Evidence counts in every row, and a finished row does not end the active one.
        self.edit(lambda data: data["ownership"].update(buildOutputs=[
            row(spelled[0], **key), row(spelled[1], "retained", **{"class": "evidence"})]))
        self.assertEqual(self.build_root().stdout.strip(), f"{paths.managed_root(self.read())}/macos__tests")
        self.edit(lambda data: data["ownership"].update(buildOutputs=[row(spelled[0], "retained"), row(spelled[1], **key)]))
        proc = self.build_root("--kind", "test-output")
        self.assertEqual((proc.stdout.strip(), proc.stderr), (spelled[1], ""))
        self.assertEqual(self.rows(), [row(spelled[0], "retained"), row(spelled[1], kind="test-output", **key)])

    def test_changes_need_the_observed_state(self):
        stored = row(self.tmp / "free", platform="macos", role="tests")
        self.edit(lambda data: data["ownership"].update(buildOutputs=[stored]))
        old = self.context()
        self.state("init", "--force")
        self.edit(lambda data: data["ownership"].update(buildOutputs=[stored]))
        for options in ({"kind": "test-output"}, {"klass": "cache"}, {"klass": "evidence"}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "not the expected one"):
                register.build_root(old, "macos", "tests", **options)
        self.assertEqual(self.rows(), [stored])

    def test_new_evidence_is_one_write(self):
        with mock.patch.object(register.Writer, "_run", autospec=True, side_effect=register.Writer._run) as run:
            folder, warning = register.build_root(self.context(), "macos", "tests", klass="evidence")
        self.assertEqual((run.call_count, warning), (1, None))
        self.assertEqual(self.rows(), [row(folder, kind="derived-data", platform="macos", role="tests",
                                           **{"class": "evidence"})])

    def test_renewal_of_a_linked_root(self):
        self.build_root()
        root = paths.managed_root(self.read())
        os.rename(root, self.tmp / "moved")
        os.symlink(self.tmp / "moved", root)
        self.assertIn("--renew", self.build_root(code=1).stderr)
        renewed = self.build_root("--renew").stdout.strip()
        self.assertEqual(renewed, f"{paths.managed_root(self.read())}/macos__tests")
        self.assertEqual([item for item in self.rows() if item["path"] == root], [row(root)])
        for disposition in ("retained", "cleaned"):
            self.assertIn("RESULT=updated", self.upsert(row(root, disposition)))
            self.assertIn(row(root, disposition), self.rows())
        expected = self.expected()
        for path in (self.tmp / "moved", root, f"{paths.managed_root(self.read())}/x"):
            self.state("ensure-build-root-id", *expected, "--retire", str(path), code=2)

    def test_state_of_an_older_version(self):
        self.edit(lambda data: data.pop("buildRootId"))
        self.assertTrue(self.build_root().stdout.startswith(paths.managed_root(self.read())))

    def test_completed_host(self):
        self.edit(lambda data: data.update(stage="completed"))
        folder = self.build_root().stdout.strip()
        groups = self.repo / ".git/t3-project-groups-v1/groups"
        target = "refs/heads/main"
        record = {"version": 1, "groupId": "g", "groupScopeId": "group-g", "targetRef": target, "leadThreadId": "l",
                  "project": "p", "epoch": 1, "tasks": {"t": {"cleanupIntent": None}}}
        path = groups / (group_store.group_slot_key(target) + ".json")
        here, local = {"expectedWorktree": str(self.worktree)}, {"transportMode": "local-v2"}
        for intent, code in ((None, 0), ({**local, "expectedWorktree": "/other"}, 0), ({**here, **local}, 1),
                             ({**here, **local, "status": "settled"}, 1), ({**here, "transportMode": "remote-legacy"}, 0)):
            with self.subTest(intent=intent):
                record["tasks"]["t"]["cleanupIntent"] = intent
                group_store.atomic_write_json(path, record)
                groups.parent.chmod(0o700)
                proc = self.build_root(code=code)
                self.assertEqual(proc.stdout.strip(), "" if code else folder)
        path.write_text("{")
        self.build_root(code=1)
        path.unlink()
        shared = self.repo / ".git"
        data = {**ledger.new(shared, "t", None), "confirmation": {"id": "c"}}
        ledger.save(shared, "t", data, expected=0)
        self.build_root(code=1)
        ledger.save(shared, "t", {**data, "completed": True}, expected=1)
        self.build_root()
        for change in ({"stage": "cleaned-up"}, {"stage": "completed", "taskBranch": "other"}):
            self.edit(lambda data: data.update(change))
            self.build_root(code=1)

    def test_cleanup_of_an_earlier_task_in_this_checkout(self):
        """A group record keeps its intents. They say nothing about a later state."""
        self.edit(lambda data: data.update(stage="completed", createdAt="2026-01-02T00:00:00Z"))
        own = self.read()["buildRootId"]
        groups = self.repo / ".git/t3-project-groups-v1/groups"
        target = "refs/heads/main"
        before, same, after = (f"2026-01-0{day}T00:00:00Z" for day in (1, 2, 3))
        for more, code in (
                ({"settled": True, "frozenAt": before}, 0), ({"settled": False, "frozenAt": before}, 0),
                ({"settled": True, "frozenAt": same}, 1), ({"settled": False, "frozenAt": after}, 1),
                ({"settled": True, "frozenAt": same, "buildOutputCheck": {"stateId": OLD_ID}}, 0),
                ({"settled": True, "frozenAt": before, "buildOutputCheck": {"stateId": own}}, 1),
                ({"settled": True, "frozenAt": before, "buildOutputCheck": {"status": "verified"}}, 0)):
            with self.subTest(more=more):
                intent = {"expectedWorktree": str(self.worktree), "transportMode": "local-v2", **more}
                group_store.atomic_write_json(groups / (group_store.group_slot_key(target) + ".json"), {
                    "version": 1, "groupId": "g", "groupScopeId": "group-g", "targetRef": target, "leadThreadId": "l",
                    "project": "p", "epoch": 1, "tasks": {"t": {"cleanupIntent": intent}}})
                groups.parent.chmod(0o700)
                self.build_root(code=code)
                self.assertEqual(register.output_context(None, self.worktree) is None, bool(code))

    def test_mark_of_a_started_cleanup(self):
        self.edit(lambda data: data.update(stage="completed"))
        folder = self.build_root().stdout
        mark = self.git_dir() / "t3-build-cleanup.json"
        intent = {"taskId": "t", "expectedWorktree": str(self.worktree), "transportMode": "remote-legacy"}
        for target, is_marked in ((None, False), ({"environmentId": "vps"}, False), ({"environmentId": "local"}, True)):
            with self.subTest(target=target), \
                    mock.patch("crossrepo.guard.Declared", return_value=SimpleNamespace(target=target)):
                cleanup_correction.mark_started(self.repo, {}, intent)
                self.assertEqual(mark.exists(), is_marked)
                self.build_root(code=int(is_marked))
        mark.write_text("{")
        self.build_root(code=1)
        # A worktree that cannot be marked never stops the cleanup.
        with mock.patch("crossrepo.guard.Declared", return_value=SimpleNamespace(target={"environmentId": "local"})):
            cleanup_correction.mark_started(self.repo, {}, {**intent, "expectedWorktree": "/gone"})
            cleanup_correction.mark_started(self.repo, {}, intent)
        self.build_root(code=1)
        # The mark says nothing about the next task in this checkout.
        self.state("init", "--force")
        self.edit(lambda data: data.update(stage="completed"))
        self.assertNotEqual(self.build_root().stdout, folder)
        # A freeze that is repeated after the settlement does not reach it either.
        cleanup_correction.mark_started(self.repo, {}, {**intent, "transportMode": "local-v2", "settled": True})
        self.build_root()

    def start_cleanup(self):
        cleanup_correction.mark_started(self.repo, {}, {
            "taskId": "t", "expectedWorktree": str(self.worktree), "transportMode": "local-v2"})

    def test_registration_that_has_read_the_state_before_the_cleanup(self):
        self.build_root()
        self.edit(lambda data: data.update(stage="completed"))
        context = register.output_context(None, self.worktree)
        with mock.patch("crossrepo.guard.Declared"):
            with open(self.git_dir() / "t3-workflow-state.lock", "a+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaisesRegex(ValueError, "busy"):
                    self.start_cleanup()
            self.start_cleanup()
        rows, build_root_id = self.rows(), self.read()["buildRootId"]
        writer = register.Writer(context, 30, 1)
        for write in (lambda: writer.add("/x", "other"), lambda: writer.change(rows[0], kind="other"), writer.renew,
                      lambda: register.build_root(context, "macos", "late")):
            with self.assertRaisesRegex(ValueError, "cleanup of this worktree has started"):
                write()
        self.assertEqual((self.rows(), self.read()["buildRootId"]), (rows, build_root_id))
        self.assertFalse(os.path.exists(f"{paths.managed_root(self.read())}/macos__late"))
        # The Worker still says what happened to the outputs.
        self.assertIn("RESULT=updated", self.upsert({**row(rows[0]["path"], "cleaned", kind=rows[0]["kind"])}))

    def test_cleanup_that_starts_before_the_stage_is_completed(self):
        self.build_root()
        for stage in ("stage1-planning", "stage2-implementing", "stage2-calibrated", "stage3-cr-pr"):
            with self.subTest(stage=stage):
                self.edit(lambda data: data.update(stage=stage))
                writer = register.Writer(self.context(), 30, 1)
                writer.add(f"/before/{stage}", "other")
                with mock.patch("crossrepo.guard.Declared"):
                    self.start_cleanup()
                rows = self.rows()
                with self.assertRaisesRegex(ValueError, "cleanup of this worktree has started"):
                    writer.add(f"/after/{stage}", "other")
                self.assertEqual(self.rows(), rows)
                (self.git_dir() / "t3-build-cleanup.json").unlink()

    def test_registered_folder_after_the_start_of_a_cleanup(self):
        """No new row is needed for it, so only the mark can refuse it."""
        self.edit(lambda data: data.update(stage="stage3-cr-pr"))
        folder = Path(self.build_root().stdout.strip())
        self.assertEqual(self.build_root().stdout.strip(), str(folder))
        reserve = register._reserve

        def late(*args):
            reserve(*args)
            self.start_cleanup()
        folder.rmdir()
        with mock.patch("crossrepo.guard.Declared"), mock.patch.object(register, "_reserve", late), \
                self.assertRaisesRegex(ValueError, "cleanup of this worktree has started"):
            register.build_root(self.context(), "macos", "tests")
        self.assertFalse(folder.exists())
        shutil.rmtree(folder.parent)
        rows = self.rows()
        refused = self.build_root(code=1)
        self.assertEqual((refused.stdout, folder.parent.exists(), self.rows()), ("", False, rows))
        self.assertIn("cleanup of this worktree has started", refused.stderr)

    def test_folder_that_is_finished_at_the_same_time(self):
        add = register.Writer.add

        def late(writer, path, *args, **options):
            self.upsert(row(path, "cleaned"))
            return add(writer, path, *args, **options)
        with mock.patch.object(register.Writer, "add", late):
            folder, warning = register.build_root(self.context(), "macos", "race")
            self.assertIn("registered as cleaned", warning)
            self.assertFalse(os.path.exists(folder))
            words = ["swift", "build", "--build-path", str(self.worktree / "out")]
            segment = {"words": [(word, True) for word in words], "directory": str(self.worktree), "isCertain": True,
                       "contexts": [self.context()], "cwds": [str(self.worktree)]}
            self.assertIn("registered as cleaned", observe.record([segment]))

    def test_evidence_that_is_registered_at_the_same_time(self):
        for index, name in enumerate(("", "/inner")):
            with self.subTest(name=name):
                role = f"race{index}"
                evidence = row(f"{paths.managed_root(self.read())}/macos__{role}{name}", **{"class": "evidence"})
                add = register.Writer.add

                def late(writer, *args, **options):
                    self.upsert(evidence)
                    return add(writer, *args, **options)
                with mock.patch.object(register.Writer, "add", late), self.assertRaisesRegex(ValueError, "holds evidence"):
                    register.build_root(self.context(), "macos", role)

    def test_writes_are_bounded(self):
        slow = self.tmp / "slow.sh"
        slow.write_text("sleep 30 & echo $! > \"$HOME/pid\"; wait\n")
        with mock.patch.object(register, "STATE_SCRIPT", slow):
            started = time.monotonic()
            with self.assertRaisesRegex(ValueError, "in time"):
                register.Writer(self.context(), 1, 0.1).add("/x", "other")
            self.assertLess(time.monotonic() - started, 10)
        with self.assertRaises(ProcessLookupError):
            for _ in range(100):
                os.kill(int((self.home / "pid").read_text()), 0)
                time.sleep(0.05)
        with mock.patch.dict(os.environ, T3_WF_LOCK_HELD="1"), open(self.git_dir() / "t3-workflow-state.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "busy"):
                register.Writer(self.context(), 30, 0.1).add("/x", "other")
        other = self.add_worktree("feat/two", "wt2")
        with self.assertRaisesRegex(ValueError, "another workflow state"):
            register.Writer({**self.context(), "stateFile": self.state_file(other)}, 30, 1).add("/x", "other")
        self.assertEqual(self.rows(), [])


class DiskFixture(Fixture):
    """A proven managed root at `self.root`, and one scan per check."""

    def setUp(self):
        super().setUp()
        self.root = Path(paths.create_root(self.read(), self.git_dir()))

    def fill(self, path, size=20_000):
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True)
        (path / "data").write_bytes(b"x" * size)
        return path

    def register(self, *rows):
        self.edit(lambda data: data["ownership"].update(buildOutputs=list(rows)))

    def compare(self, *entries, **receipt):
        with scan.Scanner() as scanner:
            disk = reconcile.read_disk(scanner, self.read(), self.git_dir())
            return reconcile.compare(scanner, disk, {"buildOutputs": list(entries), **receipt})

    def report(self, receipt=None):
        with scan.Scanner() as scanner:
            return reconcile.report(scanner, self.read(), self.git_dir(), receipt)

    def block(self, body):
        """Change functions of the scan child."""
        (self.tmp / "site").mkdir(exist_ok=True)
        (self.tmp / "site/sitecustomize.py").write_text("import os, time\n" + body)
        patch = mock.patch.dict(os.environ, PYTHONPATH=str(self.tmp / "site"))
        patch.start()
        self.addCleanup(patch.stop)


def entry(path, disposition="retained", **more):
    if disposition == "retained":
        more.setdefault("reason", "in use")
    return {"path": str(path), "disposition": disposition, **more}


class ScanTests(DiskFixture):
    def measure(self, *items, seconds=None):
        with scan.Scanner(seconds) as scanner:
            return scanner.ask({"op": "measure", **item} for item in items)

    def test_sizes(self):
        folder = self.fill(self.tmp / "out", 40_000)
        whole = self.measure({"path": str(folder)})[0]
        blocks = sum(os.lstat(item).st_blocks * 512 for item in (folder, folder / "data"))
        self.assertEqual(whole, {"allocatedBytes": blocks, "complete": True})
        os.link(folder / "data", folder / "again")
        (folder / "link").symlink_to(self.fill(self.tmp / "large", 200_000))
        self.assertLess(self.measure({"path": str(folder)})[0]["allocatedBytes"], blocks + 20_000)
        self.fill(folder / "inner", 100_000)
        first, second, rest = self.measure(
            {"path": str(folder), "shared": True}, {"path": str(folder), "shared": True},
            {"path": str(folder), "exclude": [str(folder / "inner")]})
        self.assertGreater(first["allocatedBytes"], 100_000)
        self.assertEqual(second["allocatedBytes"], 0)
        self.assertLess(rest["allocatedBytes"], blocks + 20_000)

    def test_entry_limit_and_shared_budget(self):
        folder = self.fill(self.tmp / "many")
        for index in range(20):
            (folder / str(index)).touch()
        source = Path(scan.__file__).read_text().replace("MAX_ENTRIES = 250_000", "MAX_ENTRIES = 30")
        small = self.tmp / "scan_small.py"
        small.write_text(source)
        with mock.patch.object(scan, "__file__", str(small)):
            item = {"path": str(folder), "budget": "b"}
            self.assertEqual([size["complete"] for size in self.measure(item, item)], [True, False])
            self.assertTrue(self.measure({"path": str(folder)})[0]["complete"])

    def test_blocked_call_only_hides_its_item(self):
        first, blocked, last = (self.fill(self.tmp / name) for name in ("a", "b", "c"))
        self.block(f"real = os.scandir\ndef scandir(path='.'):\n"
                   f"    if os.fspath(path) == {str(blocked)!r}: time.sleep(60)\n    return real(path)\n"
                   "os.scandir = scandir\n")
        started = time.monotonic()
        sizes = self.measure(*({"path": str(path)} for path in (first, blocked, last)), seconds=30)
        self.assertEqual([size and size["complete"] for size in sizes], [True, None, True])
        self.assertEqual(self.measure({"path": str(blocked)}, seconds=1), [None])
        self.assertLess(time.monotonic() - started, 30)

    def test_dead_child(self):
        self.block("os._exit(3)\n")
        started = time.monotonic()
        self.assertEqual(self.measure({"path": "/"}, {"path": "/"}), [None, None])
        self.assertLess(time.monotonic() - started, scan.TOTAL_SECONDS)


class FindingTests(DiskFixture):
    def codes(self, *entries, **receipt):
        return [(item["code"], item["path"]) for item in self.compare(*entries, **receipt).findings]

    def test_rows(self):
        there, gone = self.fill(self.tmp / "there"), self.tmp / "gone"
        evidence, cache = {"class": "evidence"}, {"class": "cache"}
        table = [
            (row(there), [], ["row_mismatch", "missing_disposition"]),
            (row(there, "cleaned"), [], ["row_mismatch", "missing_disposition"]),
            (row(there, "retained", **cache), [], ["missing_disposition"]),
            (row(there, "retained"), [entry(there)], []),
            (row(there, "cleaned"), [entry(there, "deleted")], ["row_mismatch", "still_present"]),
            (row(there, "cleaned"), [entry(there, "already_absent")], ["row_mismatch", "still_present"]),
            (row(there, "retained"), [entry(there, reason=None)], ["missing_reason"]),
            (row(there, "retained"), [entry(there), entry(f"{there}/")], ["contradictory_entry"]),
            (row(there, "retained", **evidence), [], []),
            (row(there, **evidence), [], ["row_mismatch"]),
            (row(there, "cleaned", **evidence), [], ["row_mismatch"]),
            (row(gone), [], ["row_mismatch", "missing_disposition"]),
            (row(gone, "cleaned"), [], []),
            (row(gone, "cleaned"), [entry(gone, "deleted")], []),
            (row(gone, "cleaned"), [entry(gone, "deleted", remainingBytes=1)], ["contradictory_entry"]),
            (row(gone, "retained"), [entry(gone)], ["contradictory_entry"]),
        ]
        for stored, entries, expected in table:
            with self.subTest(stored=stored, entries=entries):
                self.register(stored)
                entries = [{k: v for k, v in item.items() if v is not None} for item in entries]
                self.assertEqual([code for code, _path in self.codes(*entries)], expected)
        # A deleted path that holds something that was kept.
        inner = str(gone / "inner")
        self.register(row(gone, "cleaned"), row(inner, "retained", **evidence))
        self.assertEqual(self.codes(entry(gone, "deleted")), [("contradictory_entry", str(gone))])
        self.register(row(gone, "cleaned"), row(inner, "cleaned"))
        self.assertIn(("contradictory_entry", str(gone)), self.codes(entry(gone, "deleted"), entry(inner)))

    def test_reasons_without_a_finding(self):
        there, gone = self.fill(self.tmp / "there"), self.tmp / "gone"
        table = [
            ([row(there, "retained")], [entry(there)], None),
            ([row(gone, "cleaned", **{"class": "evidence"})], [], "evidence_removed"),
            ([row(gone, "retained")], [], "unverified_entries"),
            ([], [entry("/not/registered")], "unverified_entries"),
            ([], [entry("/not/registered", "deleted")], "unverified_entries")]
        for rows, entries, reason in table:
            with self.subTest(rows=rows, entries=entries):
                self.register(*rows)
                result = self.compare(*entries)
                self.assertEqual((result.findings, result.reason), ([], reason))
        self.assertEqual(self.compare(buildOutputsOmitted=1).reason, "unverified_entries")

    def test_managed_root(self):
        first, second = self.fill(self.root / "a", 60_000), self.fill(self.root / "b", 60_000)
        with mock.patch.object(reconcile, "THRESHOLD_BYTES", 100_000):
            self.assertEqual(self.codes(), [("unexplained_directory", str(self.root))])
            self.assertEqual(self.codes(entry(first)), [])
            self.assertEqual(self.codes(entry(self.root)), [])
            self.fill(second, 120_000)
            self.assertEqual(self.codes(), [("unexplained_directory", str(second))])
            # A registered child explains neither its parent nor its siblings.
            inner = self.fill(second / "inner", 10_000)
            self.register(row(inner, "retained"))
            self.assertEqual(self.codes(entry(inner)), [("unexplained_directory", str(second))])
            (second / "data").rename(inner / "data")
            self.assertEqual(self.codes(entry(inner)), [])
            self.assertEqual(self.codes(entry(second, "deleted"), entry(inner)),
                             [("still_present", str(second)), ("contradictory_entry", str(second))])
            # An entry for the root covers its rows, which must be true all the same.
            self.assertEqual(self.codes(entry(self.root)), [])
            self.register(row(inner))
            self.assertEqual(self.codes(entry(self.root)), [("row_mismatch", str(inner))])

    def test_unproven_root_is_not_scanned(self):
        self.fill(self.root / "a", 60_000)
        (self.root / paths.MARKER).unlink()
        with mock.patch.object(reconcile, "THRESHOLD_BYTES", 1):
            self.assertEqual(self.codes(), [("root_unproven", str(self.root))])
        result = self.compare(entry(self.root))
        self.assertEqual((result.findings, result.reason), ([], "root_unproven"))
        self.root.rename(self.tmp / "away")
        result = self.compare()
        self.assertEqual((result.findings, result.reason), ([], None))
        self.assertEqual(self.codes(entry(self.root)), [("contradictory_entry", str(self.root))])

    def test_root_behind_a_symlink(self):
        shutil.move(self.home / ".t3/scratch", self.tmp / "far")
        (self.home / ".t3/scratch").symlink_to(self.tmp / "far")
        self.assertEqual(self.codes(), [("root_unproven", str(self.root))])
        result = self.compare(entry(self.root))
        self.assertEqual((result.findings, result.reason, result.unverified), ([], "root_unproven", []))
        shutil.rmtree(self.root)
        result = self.compare()
        self.assertEqual((result.findings, result.reason), ([], None))

    def test_parent_of_a_symlink(self):
        out = self.fill(self.tmp / "far/out")
        (self.tmp / "far/deep").mkdir()
        (self.tmp / "link").symlink_to(self.tmp / "far/deep")
        spelled = f"{self.tmp}/link/../out"
        self.register(row(spelled, "retained"))
        self.assertEqual(self.codes(), [("missing_disposition", str(out))])
        for path in (spelled, out):
            self.assertEqual(self.codes(entry(path)), [])
        self.upsert(row(out, "cleaned"))
        self.assertEqual([item["disposition"] for item in self.rows()], ["cleaned"])
        for path in (spelled, f"{self.tmp}/link/..", f"{self.tmp}//far/./out/", "/"):
            self.assertEqual(scan.Reader.resolve(path), os.path.realpath(path))
        self.assertEqual(scan.Reader.resolve(f"{self.tmp}/link"), f"{self.tmp}/link")

    def deny(self, path):
        """Nobody can examine this path, but its parent still lists it."""
        self.block(f"scan, stat = os.scandir, os.lstat\n"
                   f"def deny(call):\n    def ask(path='.', **more):\n"
                   f"        if os.fspath(path) == {str(path)!r}: raise PermissionError(13, 'no')\n"
                   f"        return call(path, **more)\n    return ask\n"
                   "os.scandir, os.lstat = deny(scan), deny(stat)\n")

    def test_examined_and_accounted(self):
        """What accounts for a path removes its finding, but never the examination."""
        child, above, kept = self.root / "child", self.root.parent, "retained"
        explanations = {     # name: (rows, entries, whether they account for the content of the root)
            "none": ([], [], False), "entry above": ([], [entry(above)], False), "entry at /": ([], [entry("/")], False),
            "deleted above": ([], [entry(above, "deleted")], False),
            "row above": ([row(above, kept)], [entry(above)], False),
            "child entry": ([], [entry(child)], True), "root entry": ([], [entry(self.root)], True),
            "child row": ([row(child, kept)], [entry(child)], True),
            "root row": ([row(self.root, kept)], [entry(self.root)], True)}
        self.fill(child, 60_000)
        for state, code, path in (("complete", "unexplained_directory", child), ("incomplete", "scan_incomplete", child),
                                  ("unproven", "root_unproven", self.root)):
            if state == "incomplete":
                self.deny(child)
            if state == "unproven":
                (self.root / paths.MARKER).unlink()
            for name, (rows, entries, is_accounted) in explanations.items():
                with self.subTest(state=state, explanation=name), mock.patch.object(reconcile, "THRESHOLD_BYTES", 50_000):
                    self.register(*rows)
                    result = self.compare(*entries)
                    if state == "unproven":
                        is_accounted = name.startswith("root")
                    found = [(item["code"], item["path"]) for item in result.findings]
                    self.assertEqual((code, str(path)) in found, not is_accounted, found)
                    self.assertEqual(not found and result.reason is None, is_accounted and state == "complete")
                    draft = [{**item, "reason": "kept"} for item in self.report()["draft"]["buildOutputs"]]
                    result = self.compare(*draft)
                    self.assertEqual((result.findings, result.reason is None), ([], state == "complete"))
                    if state != "unproven":
                        self.assertEqual(result.unfinished, state == "incomplete")

    def test_part_of_a_child(self):
        """A retained part is left out of the size of its child, but it is examined all the same."""
        child = self.fill(self.root / "child", 20_000)
        part, inner = self.fill(child / "a/part", 60_000), self.fill(child / "a/part/inner", 60_000)
        with mock.patch.object(reconcile, "THRESHOLD_BYTES", 50_000):
            self.assertEqual(self.codes(), [("unexplained_directory", str(child))])
            self.assertEqual(self.codes(entry(inner)), [("unexplained_directory", str(child))])
            for entries in ([entry(part)], [entry(part), entry(inner)]):
                result = self.compare(*entries)
                self.assertEqual((result.findings, result.reason, result.needed), ([], None, 1))
            self.deny(inner)
            for entries in ([entry(part)], [entry(part), entry(inner)]):
                result = self.compare(*entries)
                self.assertEqual((result.findings, result.reason, result.unfinished), ([], "unfinished", 1))

    def test_unfinished_scan(self):
        out = self.fill(self.tmp / "out")
        child = self.fill(self.root / "child")
        self.register(row(out, "retained"))
        self.block(f"scan, stat = os.scandir, os.lstat\n"
                   f"def scandir(path='.'):\n    if os.fspath(path) == {str(child)!r}: raise PermissionError(13, 'no')\n"
                   f"    return scan(path)\n"
                   f"def lstat(path, **more):\n    if os.fspath(path) == {str(out)!r}: raise PermissionError(13, 'no')\n"
                   f"    return stat(path, **more)\nos.scandir, os.lstat = scandir, lstat\n")
        self.assertEqual(self.codes(), [("missing_disposition", str(out)), ("scan_incomplete", str(out)),
                                        ("scan_incomplete", str(child))])
        result = self.compare(entry(out), entry(child))
        self.assertEqual((result.findings, result.reason), ([], "unfinished"))
        self.block("os.scandir = None\n")
        self.assertIn(("scan_incomplete", str(self.root)), self.codes(entry(out)))

    def test_too_many_outputs(self):
        rows = [row(f"/none/{index}", "retained") for index in range(reconcile.MAX_ENTRIES + 1)]
        self.register(*rows)
        self.block("stat = os.lstat\ndef lstat(path, **more):\n"
                   "    if os.fspath(path).startswith('/none/'): raise PermissionError(13, 'no')\n"
                   "    return stat(path, **more)\nos.lstat = lstat\n")
        for entries in ([], [entry(item["path"]) for item in rows[:reconcile.MAX_ENTRIES]]):
            result = self.compare(*entries)
            self.assertEqual((result.findings, result.reason), ([], "too_many_outputs"))
            self.assertEqual((result.needed, result.unfinished), (len(rows), len(rows)))
        self.register(row("/none/0"), *rows[1:])
        self.assertTrue(self.compare().findings)
        self.register(*rows[:-1])
        self.assertTrue(self.compare().findings)
        self.register(*rows)
        self.fill(self.root / "a")
        with mock.patch.object(reconcile, "THRESHOLD_BYTES", 1):
            self.assertIn("unexplained_directory", [code for code, _path in self.codes()])

    def test_retained_root_is_scanned(self):
        """Its entry accounts for all content, but not for a scan that did not finish."""
        child = self.fill(self.root / "child")
        self.fill(self.root / "other")
        with mock.patch.object(reconcile, "THRESHOLD_BYTES", 1):
            result = self.compare(entry(self.root))
        self.assertEqual((result.findings, result.reason, result.unfinished), ([], None, 0))
        self.block(f"scan = os.scandir\ndef scandir(path='.'):\n"
                   f"    if os.fspath(path) == {str(child)!r}: raise PermissionError(13, 'no')\n    return scan(path)\n"
                   "os.scandir = scandir\n")
        result = self.compare(entry(self.root))
        self.assertEqual((result.findings, result.reason, result.unfinished), ([], "unfinished", 1))
        (self.root / paths.MARKER).unlink()
        result = self.compare(entry(self.root))
        self.assertEqual((result.findings, result.reason, result.unfinished), ([], "root_unproven", 0))

    def test_retained_root_needs_an_entry(self):
        rows = [row(self.fill(self.tmp / f"out/{index}"), "retained") for index in range(3)]
        self.register(*rows)
        entries = [entry(self.root), *(entry(item["path"]) for item in rows[1:])]
        with mock.patch.object(reconcile, "MAX_ENTRIES", 3), mock.patch.object(reconcile, "THRESHOLD_BYTES", 10_000):
            result = self.compare(*entries)
            self.assertEqual([item["code"] for item in result.findings], ["missing_disposition"])
            self.assertEqual(result.needed, 3)
            self.fill(self.root / "cache")
            result = self.compare(*entries)
            self.assertEqual((result.findings, result.reason, result.needed), ([], "too_many_outputs", 4))
            # Evidence at the root explains the content without an entry.
            self.register(*rows, row(self.root, "retained", **{"class": "evidence"}))
            self.assertEqual(self.compare(*entries).needed, 3)

    def link_root(self, is_parent=False, is_dangling=False):
        """Replace the root, or a folder above it, by a symlink. Returns where the root leads."""
        place = self.home / ".t3/scratch" if is_parent else self.root
        shutil.move(place, self.tmp / "far")
        place.symlink_to(self.tmp / "far")
        far = os.path.realpath(self.root)
        if is_dangling:
            shutil.rmtree(self.tmp / "far")
        return far

    def test_registered_root_behind_a_symlink(self):
        for options in ({"is_parent": True}, {}, {"is_dangling": True}):
            with self.subTest(options=options):
                far = self.link_root(**options)
                self.register(row(self.root, "retained"))
                self.assertIn(("root_unproven", str(self.root)), self.codes())
                for name in (self.root, far):
                    result = self.compare(entry(name))
                    self.assertEqual((result.findings, result.reason, result.needed), ([], "root_unproven", 1))
                self.assertIn(("still_present", far), self.codes(entry(self.root, "deleted")))
                shutil.rmtree(self.tmp / "far", ignore_errors=True)
                (self.home / ".t3/scratch" if "is_parent" in options else self.root).unlink()
                paths.create_root(self.read(), self.git_dir())


class VerdictTests(DiskFixture):
    def test_verdicts(self):
        names = ("free", "proof", "kept", "locked", "shared", "outer")
        out = {name: self.fill(self.tmp / "outputs" / name) for name in names}
        (out["locked"] / ".kenotex-runner.lock").touch()
        (self.tmp / "alias").symlink_to(out["free"])
        self.fill(self.worktree / "tracked")
        self.commit(self.worktree, "tracked/file")
        evidence = {"class": "evidence"}
        expected = {
            str(out["free"]): None, str(self.tmp / "absent"): None, str(self.tmp / "alias"): "symlink",
            str(out["proof"]): "evidence", str(out["proof"] / "inner"): "evidence", str(out["kept"]): "retained",
            str(out["kept"] / "inner"): "retained", str(self.repo): "protected",
            str(self.worktree / "tracked"): "git", str(out["locked"]): "locked", str(out["shared"]): "other_task",
            str(out["outer"]): "other_task", str(self.root / "cache"): "other_task"}
        self.register(*(row(path, **(evidence if path == str(out["proof"]) else {}),
                            **({"disposition": "retained"} if path == str(out["kept"]) else {})) for path in expected))
        other = self.add_worktree("feat/two", "wt2")
        self.state("init", cwd=other)
        # The code of step 1 could write a row into the root of another task.
        self.edit(lambda data: data["ownership"].update(buildOutputs=[
            row(out["shared"]), row(out["outer"] / "inner"), row(self.root / "cache")]), cwd=other)
        damaged = self.add_worktree("feat/three", "wt3")
        self.state_file(damaged).write_text("{")
        with open(out["locked"] / ".kenotex-runner.lock") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            found = self.report()
        self.assertEqual({item["path"]: item["reason"] for item in found["rows"]}, expected)
        for item in found["rows"]:
            self.assertEqual(item["verdict"], "keep" if item["reason"] else "candidate")
            self.assertEqual(item["locked"], item["path"] == str(out["locked"]))
        self.assertEqual(len(found["notes"]), 1)
        self.assertFalse((out["free"] / ".kenotex-runner.lock").exists())
        self.block(f"scan = os.scandir\ndef scandir(path='.'):\n"
                   f"    if os.fspath(path) == {str(self.home / '.t3/worktrees')!r}: raise TypeError\n    return scan(path)\n"
                   "os.scandir = scandir\n")
        self.assertEqual(self.report()["rows"][0]["reason"], "overlap_unknown")

    def test_unreadable_folder_of_other_tasks(self):
        """Such a folder can hold a row for every path, so nothing is a candidate."""
        out = self.fill(self.tmp / "out")
        self.register(row(out))
        self.assertEqual(self.report()["rows"][0]["verdict"], "candidate")
        other = self.add_worktree("feat/two", "wt2")
        self.state("init", cwd=other)
        for name in (".t3/worktrees/x", ".t3/scratch/build/v1/x"):
            (self.home / name).mkdir(parents=True)
        for folder in (self.home / ".t3/worktrees/x", self.home / ".t3/scratch/build/v1/x", self.git_dir(other)):
            with self.subTest(folder=folder):
                folder.chmod(0)
                try:
                    found = self.report()
                finally:
                    folder.chmod(0o700)
                self.assertEqual((found["rows"][0]["verdict"], found["rows"][0]["reason"]), ("keep", "overlap_unknown"))
                self.assertEqual([note for note in found["notes"] if note.startswith(f"{folder}: ")], found["notes"])
                self.assertEqual(len(found["notes"]), 1)

    def test_draft(self):
        there, proof = self.fill(self.tmp / "there"), self.fill(self.tmp / "proof")
        child = self.fill(self.root / "child")
        self.register(row(there), row(self.tmp / "gone"), row(self.tmp / "done", "cleaned"),
                      row(proof, "retained", **{"class": "evidence"}))
        found = self.report()
        self.assertEqual(found["draft"], {"buildOutputs": [
            {"path": str(there), "disposition": "retained"}, {"path": str(self.tmp / "gone"), "disposition": "already_absent"},
            {"path": str(child), "disposition": "retained"}]})
        self.assertEqual([(c["path"], c["explained"], c["complete"]) for c in found["root"]["children"]],
                         [(str(child), False, True)])
        with mock.patch.object(reconcile, "MAX_ENTRIES", 2):
            self.assertEqual([item["path"] for item in self.report()["draft"]["buildOutputs"]],
                             [str(self.root), str(there)])
            self.assertEqual(self.report()["draft"]["buildOutputsOmitted"], 1)

    def follow_draft(self):
        """The paths of the draft, and the result with its reasons and with rows that agree with the disk."""
        found = self.report()
        draft = found["draft"]
        self.edit(lambda data: [stored.update(disposition="retained" if seen["exists"] else "cleaned")
                                for stored, seen in zip(data["ownership"]["buildOutputs"], found["rows"])])
        items = [{**item, "reason": "kept"} for item in draft["buildOutputs"]]
        return [item["path"] for item in items], self.compare(*items, **{**draft, "buildOutputs": items})

    def assert_draft_settles(self, *names):
        """The draft names each path once, and has no finding with reasons and with true rows."""
        draft, result = self.follow_draft()
        self.assertEqual(sorted(draft), sorted(map(str, names)))
        self.assertEqual(result.findings, [])

    class DirectScanner(scan.Reader):
        """Answers without a child process, for tables that need no blocked call."""

        def __init__(self):
            super().__init__()
            self.deadline = time.monotonic() + 60

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def ask(self, requests):
            return [self.one(**request) for request in requests]

        def one(self, op, **values):
            return getattr(self, op)(**values)

    def test_draft_at_the_limit(self):
        self.git_dir = lambda cwd=None, found=self.git_dir(): found
        patch = mock.patch.object(scan, "Scanner", self.DirectScanner)
        patch.start()
        self.addCleanup(patch.stop)
        there, child = [self.fill(self.tmp / f"there/{index}", 10) for index in range(5)], self.root / "child"
        with mock.patch.object(reconcile, "MAX_ENTRIES", 4), mock.patch.object(reconcile, "THRESHOLD_BYTES", 50_000):
            for size in (None, 10, 60_000):
                if size:
                    self.fill(child, size)
                for more in ([], [row(self.tmp / "gone")], [row(child)], [row(self.root)], [row(self.root.parent)]):
                    for count in (0, 2, 3, 4, 5):
                        with self.subTest(size=size, more=more, count=count):
                            self.register(*more, *map(row, there[:count]))
                            draft, result = self.follow_draft()
                            self.assertEqual(result.findings, [])
                            self.assertLessEqual(len(draft), 4)
                            self.assertEqual("too_many_outputs" in result.reasons, result.needed > 4)

    def test_draft_of_a_linked_root(self):
        far = self.tmp / "far"
        self.fill(self.root / "child")
        shutil.move(self.root, far)
        self.root.symlink_to(far)
        there = self.fill(self.tmp / "there")
        for rows in ([row(self.root)], [row(self.root), row(far)], [row(far), row(self.root)]):
            with self.subTest(rows=rows):
                self.register(*rows, row(there), row(self.root / "child"))
                self.assert_draft_settles(self.root, there, self.root / "child")
        shutil.rmtree(far)
        self.register(row(self.root), row(there))
        self.assert_draft_settles(self.root, there)

    def test_draft_of_a_linked_child(self):
        far, link, plain = self.fill(self.tmp / "far"), self.root / "link", self.fill(self.root / "plain")
        link.symlink_to(far)
        self.register(row(link), row(plain))
        self.assert_draft_settles(link, plain)
        found = {item["path"]: item["explained"] for item in self.report()["root"]["children"]}
        self.assertEqual(found, {str(link): True, str(plain): True})
        shutil.rmtree(far)
        self.register(row(link), row(plain))
        self.assert_draft_settles(link, plain)
        # The root is gone, so an entry that retains it would not be true.
        shutil.rmtree(self.root)
        there = self.fill(self.tmp / "there")
        self.register(row(plain), row(there))
        with mock.patch.object(reconcile, "MAX_ENTRIES", 1):
            self.assertNotIn(str(self.root), [item["path"] for item in self.report()["draft"]["buildOutputs"]])

    def test_link_that_leads_nowhere(self):
        """It exists for the verdict and for the settlement alike."""
        self.root.rename(self.tmp / "far")
        self.root.symlink_to(self.tmp / "far")
        shutil.rmtree(self.tmp / "far")
        self.flow("build-root", "--platform", "macos", "--role", "x", "--renew")
        self.assertIn((str(self.root), "keep", "symlink", True),
                      [(item["path"], item["verdict"], item["reason"], item["exists"]) for item in self.report()["rows"]])
        result = self.follow_draft()[1]
        self.assertEqual((result.findings, result.reason), ([], None))
        self.register(row(self.root, "cleaned"))
        self.assertEqual([item["code"] for item in self.compare().findings], ["row_mismatch", "missing_disposition"])
        # The Worker has deleted what the link leads to.
        link, out = self.tmp / "link", self.tmp / "out"
        link.symlink_to(out / "inner")
        for rows in ([row(link), row(out)], [row(out), row(link)], [row(link), row(out / "inner")]):
            with self.subTest(rows=rows):
                self.register(*rows)
                self.assertEqual(self.follow_draft()[1].findings, [])
        self.register(row(link, "retained"), row(out, "cleaned"))
        self.assertEqual(self.compare(entry(link), entry(out, "deleted")).findings, [])
        # Evidence behind such a link is gone.
        self.register(row(link, "retained", **{"class": "evidence"}), row(out, "cleaned"))
        result = self.compare(entry(out, "deleted"))
        self.assertEqual((result.findings, result.reason), ([], "evidence_removed"))

    def test_command(self):
        self.fill(self.root / "child")
        self.register(row(self.tmp / "gone"))
        receipt = {"version": 1, "groupId": "g", "commandId": "c", "workerThreadId": "w", "status": "verified",
                   "worktreePath": str(self.worktree), "gitStatusClean": True, "removedWorktrees": [],
                   "deletedBranches": [], "diskFreeSummary": "1 GB"}
        path = self.tmp / "receipt.json"
        path.write_text(json.dumps(receipt))
        before = self.state_file().read_bytes()
        plain = json.loads(self.flow("build-outputs").stdout)
        self.assertEqual((plain["findings"], plain["root"]["status"]), ([], "proven"))
        checked = json.loads(self.flow("build-outputs", "--receipt", str(path)).stdout)
        self.assertEqual([item["code"] for item in checked["findings"]], ["row_mismatch", "missing_disposition"])
        self.assertEqual(self.state_file().read_bytes(), before)
        path.write_text("{}")
        self.flow("build-outputs", "--receipt", str(path), code=1)


class CorrectionTests(DiskFixture):
    """The task `t` of one group with a frozen and claimed cleanup command `c`."""

    def setUp(self):
        super().setUp()
        self.gid = groups.bootstrap(self.repo, target_ref="main", lead_thread="L", project="p")["groupId"]
        groups.bind_dispatcher(self.repo, group_id=self.gid, dispatcher_thread="D")
        self.owner = {"group_id": self.gid, "command_id": "c", "task_id": "t", "dispatcher_thread": "D", "epoch": 1}
        self.freeze()

    def freeze(self, payload=None):
        group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main", "commandId": "c", "op": "task.settle",
            "authSource": "user-confirmed", "evidenceRef": "u", "taskId": "t", "workerThreadId": "w"},
            payload={"worktreePath": str(self.worktree), **(payload or {})})
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D", epoch=1, command_id="c")
        group_commands.freeze_cleanup_intent(self.repo, worker_thread="w", expected_worktree=str(self.worktree),
                                             **self.owner)

    def intent(self):
        return groups.find_group(self.repo, group_id=self.gid)["tasks"]["t"]["cleanupIntent"]

    def bind(self, run):
        return group_commands.bind_cleanup_run(self.repo, cleanup_run_id=run, **self.owner)

    def receipt(self, *entries, attempt=None, **fields):
        data = {"worktreePath": str(self.worktree), "gitStatusClean": True, "removedWorktrees": [],
                "deletedBranches": [], "diskFreeSummary": "1 GB", "buildOutputs": list(entries), **fields}
        if attempt:
            data["correctionAttempt"] = attempt
        return group_commands.write_cleanup_receipt(self.repo, group_id=self.gid, command_id="c", worker_thread="w",
                                                    receipt_data=data)

    def settle(self, run, status="completed", **options):
        return group_commands.settle_cleanup(self.repo, run_id=run, run_status=status, run_idle=True, **self.owner,
                                             **options)

    def files(self):
        return sorted(path.name for path in group_store.receipts_dir(self.repo).glob("*cleanup-*.json"))

    def active(self):
        return cleanup_correction.active_path(self.repo, self.gid, "c")

    def refused(self, attempt):
        return cleanup_correction.refused_path(self.repo, self.gid, "c", attempt)

    def refuse(self, runs):
        """Open one correction after the other, each by a run with an untrue row."""
        self.register(row(self.tmp / "gone"))
        for attempt, run in enumerate(runs):
            self.bind(run)
            self.receipt(attempt=attempt)
            answer = self.settle(run)
        return answer

    def test_phase_table(self):
        """Attempt n, active receipt, refused file of attempt n."""
        for attempt in (0, 1):
            intent = {"commandId": "c", "correctionAttempt": attempt}
            for active, refused, expected in ((True, False, "reported"), (False, False, "waiting"),
                                              (False, True, "refusing"), (True, True, None)):
                with self.subTest(attempt=attempt, active=active, refused=refused):
                    # The refused file of an earlier attempt says nothing about this one.
                    for exists, path in ((attempt > 0, self.refused(0)), (active, self.active()),
                                         (refused, self.refused(attempt))):
                        path.parent.mkdir(exist_ok=True)
                        path.touch() if exists else path.unlink(missing_ok=True)
                    if expected:
                        self.assertEqual(cleanup_correction.phase(self.repo, self.gid, intent), expected)
                    else:
                        with self.assertRaises(ValueError):
                            cleanup_correction.phase(self.repo, self.gid, intent)

    def test_call_table(self):
        """Each call while correction 1 is open, first unbound and then bound."""
        self.register(row(self.tmp / "gone"))
        self.bind("r0")
        stored = self.receipt()
        self.assertEqual([item["code"] for item in stored["findings"]], ["row_mismatch", "missing_disposition"])
        first = self.settle("r0")
        self.assertEqual((first["action"], first["correctionAttempt"]), ("correct_receipt", 1))
        self.assertEqual(first["correlationMarker"], f"[t3-cleanup:{self.gid}:c:fix-1]")
        for text in (first["correlationMarker"], str(self.tmp / "gone"), "row_mismatch", "missing_disposition",
                     str(FLOW), "correction 1", "t3-bind:cleanup"):
            self.assertIn(text, first["authorizedMessage"])
        self.assertNotIn("report-only", first["authorizedMessage"])
        intent = self.intent()
        self.assertEqual(intent["cleanupRunHistory"], [
            {"runId": "r0", "attempt": 0, "receiptDigest": contracts.digest(stored["receipt"])}])
        self.assertEqual((intent["cleanupRunId"], intent["organizePending"]), (None, False))
        self.assertEqual(self.files(), [self.refused(0).name])

        self.assertEqual(self.settle("r0"), first)
        self.upsert(row(self.tmp / "gone", "cleaned"))
        for call in (lambda: self.bind("r0"), lambda: self.settle("other"), self.receipt,
                     lambda: self.receipt(attempt=2), lambda: self.receipt(attempt=1, cleanupRunId="r0")):
            with self.assertRaises(ValueError):
                call()
        found = group_commands.bind_cleanup_run(self.repo, **self.owner, observed_messages=[
            {"runId": "r0", "text": f"[t3-cleanup:{self.gid}:c]"}, {"runId": "r1", "text": first["authorizedMessage"]}])
        self.assertEqual((found["bound"], found["cleanupRunId"]), (True, "r1"))
        self.assertEqual(self.receipt(attempt=1)["findings"], [])
        self.assertEqual(self.active().exists(), True)
        with self.assertRaises(ValueError):
            self.settle("r0")
        self.assertEqual(self.settle("r1", "running")["action"], "await_run_completion")
        accepted = self.settle("r1")
        self.assertEqual((accepted["action"], accepted["buildOutputCheck"]["status"]), ("organize_once", "verified"))
        self.assertEqual(accepted["buildOutputCheck"]["stateId"], self.read()["buildRootId"])
        # A pending organize step and a finished settlement are never checked again.
        self.register(row(self.tmp / "later"))
        self.assertEqual(self.settle("r1")["organizeClientRequestId"], accepted["organizeClientRequestId"])
        done = self.settle("r1", confirm_organized=True)
        self.assertEqual((done["action"], done["buildOutputCheck"]), ("settled", accepted["buildOutputCheck"]))
        self.assertEqual(done["refusedReceipts"], [str(self.refused(0))])
        self.assertEqual(self.settle("r1")["action"], "already_settled")

    def test_attempts_without_a_receipt(self):
        self.bind("r0")
        with self.assertRaisesRegex(ValueError, "missing cleanup sidecar receipt"):
            self.settle("r0")
        self.receipt()
        self.assertEqual(self.settle("r0", "failed")["action"], "await_run_completion")
        self.assertEqual(self.intent().get("correctionAttempt", 0), 0)
        self.active().unlink()
        self.refuse(["r0"])
        self.bind("r1")
        self.assertEqual(self.settle("r1")["correctionAttempt"], 2)
        self.assertEqual(self.intent()["cleanupRunHistory"][1], {"runId": "r1", "attempt": 1, "receiptDigest": None})
        self.bind("r2")
        self.receipt(attempt=2)
        self.assertEqual(self.settle("r2", "cancelled")["correctionAttempt"], 3)
        self.assertEqual(self.files(), [self.refused(0).name, self.refused(2).name])

    def test_limit(self):
        answer = self.refuse(["r0", "r1", "r2", "r3"])
        self.assertEqual(answer["action"], "correction_exhausted")
        self.assertTrue(answer["findings"] and self.intent()["correction"]["exhausted"])
        self.assertEqual((self.intent()["cleanupRunId"], self.active().exists()), ("r3", True))
        opened = self.settle("r3", extension_evidence="user said so")
        self.assertEqual((opened["action"], opened["correctionAttempt"]), ("correct_receipt", 4))
        self.assertNotIn("exhausted", self.intent()["correction"])
        self.assertEqual(self.settle("r3", extension_evidence="user said so"), opened)
        self.bind("r4")
        self.receipt(attempt=4)
        self.assertEqual(self.settle("r4")["action"], "correction_exhausted")
        self.upsert(row(self.tmp / "gone", "cleaned"))
        self.assertEqual(self.settle("r4")["action"], "organize_once")
        self.assertNotIn("exhausted", self.intent()["correction"])

    def test_extension_needs_an_exhausted_correction(self):
        self.register(row(self.tmp / "gone"))
        self.bind("r0")
        self.receipt()
        with self.assertRaises(ValueError):
            self.settle("r0", extension_evidence="early")
        self.assertEqual(self.files(), [self.active().name])

    def test_interrupted_refusal(self):
        self.register(row(self.tmp / "gone"))
        self.bind("r0")
        self.receipt()
        content = self.active().read_bytes()
        with mock.patch.object(group_store, "atomic_write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.settle("r0")
        self.assertEqual((self.files(), self.active().read_bytes()), ([self.active().name], content))
        # The process ended between the rename and the commit.
        self.active().rename(self.refused(0))
        with self.assertRaisesRegex(ValueError, "repeat settle-cleanup"):
            self.receipt()
        self.assertEqual(self.settle("r0")["correctionAttempt"], 1)
        self.assertEqual(self.refused(0).read_bytes(), content)
        self.bind("r1")
        self.receipt(attempt=1)
        self.active().rename(self.refused(1))
        self.upsert(row(self.tmp / "gone", "cleaned"))
        self.assertEqual(self.settle("r1")["action"], "organize_once")

    def test_changes_during_the_check(self):
        self.bind("r0")
        self.receipt()
        real = cleanup_correction.reconcile.check

        def changed(change):
            pending = [change]      # Once, because writing a receipt runs the check too.

            def check(*args):
                found = real(*args)
                if pending:
                    pending.pop()()
                return found
            return mock.patch.object(cleanup_correction.reconcile, "check", check)
        changes = {"registry": lambda: self.upsert(row(self.tmp / "new")),
                   "generation": lambda: self.state("init", "--force"),
                   "reset": lambda: self.state_file().unlink(),
                   "marker": lambda: Path(paths.managed_root(self.read()), paths.MARKER).unlink(),
                   "receipt": lambda: self.receipt(summary="again")}
        for name, change in changes.items():
            with self.subTest(name=name):
                self.state("init", "--force")
                paths.create_root(self.read(), self.git_dir())
                with changed(change):
                    self.assertEqual(self.settle("r0")["action"], "retry_settle")
                self.assertFalse(self.intent()["organizePending"])
        self.state("init", "--force")
        with changed(lambda: self.state("increment-test-blocked")):
            self.assertEqual(self.settle("r0")["action"], "organize_once")

    def test_no_state_write_passes_the_commit(self):
        self.bind("r0")
        self.receipt()
        real, seen = group_store.atomic_write_json, []

        def write(path, data):
            short = {"T3_WF_LOCK_WAIT_MS": "50"}
            self.upsert(row(self.tmp / "new"), env=short, code=75)
            self.state("init", "--force", env=short, code=75)
            self.state("reset", "--confirm", "--force", env=short, code=75)
            seen.append(path)
            real(path, data)
        with mock.patch.object(group_store, "atomic_write_json", write):
            self.assertEqual(self.settle("r0")["action"], "organize_once")
        self.assertTrue(seen)

    def test_busy_locks(self):
        self.bind("r0")
        self.receipt()
        group_lock = next(group_store.groups_dir(self.repo).glob("*.lock"))
        before = self.intent()
        for path in (self.git_dir() / "t3-workflow-state.lock", group_lock):
            with self.subTest(path=path.name), open(path, "a+") as handle, \
                    mock.patch.object(group_store, "STATE_LOCK_SECONDS", 0.1):
                fcntl.flock(handle, fcntl.LOCK_EX)
                self.assertEqual(self.settle("r0")["action"], "retry_settle")
        self.assertEqual(self.intent(), before)

    def test_named_exceptions(self):
        self.bind("r0")
        self.receipt()
        # The state is damaged, missing, or not on this machine.
        def check():
            with group_store.group_transaction(self.repo, "main") as group:
                group["tasks"]["t"]["cleanupIntent"].update(organizePending=False)
            found = self.settle("r0")["buildOutputCheck"]
            return found["status"], found["reason"], "stateId" in found
        good = self.state_file().read_bytes()
        self.state_file().write_text("{")
        self.assertEqual(check(), ("unverified", "state_damaged", False))
        self.state_file().unlink()
        self.assertEqual(check(), ("skipped", "state_missing", False))
        self.state_file().write_bytes(good)
        self.worktree.rename(self.tmp / "moved")
        self.assertEqual(check(), ("skipped", "worktree_missing", False))
        (self.tmp / "moved").rename(self.worktree)
        with mock.patch.object(cleanup_correction, "_is_local", return_value=False):
            self.assertEqual(check(), ("skipped", "remote", False))
        self.edit(lambda data: data.pop("buildRootId"))
        self.assertEqual(check(), ("verified", None, False))

    def test_state_that_is_no_readable_file(self):
        good, path = self.state_file().read_bytes(), self.state_file()
        elsewhere = self.tmp / "state.json"
        elsewhere.write_bytes(good)
        damages = {"symlink": lambda: path.symlink_to(elsewhere), "folder": path.mkdir,
                   "unreadable": lambda: (path.touch(), path.chmod(0))}
        self.bind("r0")
        self.receipt()
        for name, damage in damages.items():
            with self.subTest(damage=name), scan.Scanner() as scanner:
                path.unlink()
                damage()
                found = reconcile.check(scanner, str(self.worktree), {})
                self.assertEqual((found.status, found.reason, found.is_current(scanner)),
                                 ("unverified", "state_damaged", True))
                answer = self.settle("r0")
                self.assertEqual((answer["action"], answer["buildOutputCheck"]["reason"]),
                                 ("organize_once", "state_damaged"))
                path.rmdir() if name == "folder" else path.unlink()
                path.write_bytes(good)
                self.assertFalse(found.is_current(scanner))
                with group_store.group_transaction(self.repo, "main") as group:
                    group["tasks"]["t"]["cleanupIntent"].update(organizePending=False)

    def test_only_declared_local_targets_are_checked(self):
        def declared(target):
            return SimpleNamespace(target=target)
        cases = [("local-v2", None, True), ("local-direct-legacy", None, True), ("remote-legacy", None, False),
                 ("remote-legacy", {"environmentId": "local"}, True), ("remote-legacy", {"environmentId": "x"}, False),
                 ("non-shared-legacy", None, False)]
        for mode, target, expected in cases:
            self.assertEqual(cleanup_correction._is_local({"transportMode": mode}, declared(target)), expected)

    def deliver(self, sender=None):
        return transport.deliver_worker_wake(
            self.repo, group_id=self.gid, task_id="t", receipt_id=f"cleanup-{self.gid}-c", receipt_digest="0" * 64,
            wake_kind="cleanup", command_id="c", sender=sender)["status"]

    def test_wake_needs_the_active_receipt(self):
        self.bind("r0")
        self.receipt()
        sent = []
        self.register(row(self.tmp / "gone"))
        self.assertEqual(self.settle("r0")["action"], "correct_receipt")
        self.assertEqual((self.deliver(lambda args: (sent.append(args), (False, "no"))[1]), sent), ("superseded", []))
        self.assertIsNone(groups.wake(self.repo, group_id=self.gid, kind="cleanup", command_id="c"))
        self.assertEqual(json.loads(self.flow("group", "wake", "--group", self.gid, "--kind", "cleanup", "--command", "c",
                                              cwd=self.repo).stdout), None)

    def test_receipt_refused_while_its_wake_is_prepared(self):
        self.register(row(self.tmp / "gone"))
        for attempt, available in enumerate((True, False)):
            self.bind(f"r{attempt}")
            self.receipt(attempt=attempt)

            def slow_probe():
                self.assertEqual(self.settle(f"r{attempt}")["action"], "correct_receipt")
                return {"available": available, "kind": "cli", "reason": "none"}
            with self.subTest(available=available), mock.patch.object(transport, "probe_transport", slow_probe), \
                    mock.patch.object(transport, "send_via_transport") as send:
                self.assertEqual((self.deliver(), send.call_count), ("superseded", 0))

    def test_receipt_refused_while_its_wake_is_sent(self):
        self.register(row(self.tmp / "gone"))
        self.bind("r0")
        self.receipt()

        def slow(_args):
            self.assertEqual(self.settle("r0")["action"], "correct_receipt")
            return False, "timeout"
        self.assertEqual(self.deliver(slow), "superseded")

    def test_report_only_message(self):
        payload = {"command": {}, "payload": {"inputDigest": "x"}}
        with mock.patch.object(cleanup_correction, "load_frozen_command", return_value=payload):
            self.assertIn("report-only", self.refuse(["r0"])["authorizedMessage"])

    def test_retirement_halts_only_without_any_receipt(self):
        """The last reading before the halt, also when `settle-cleanup` moves the receipt at that moment."""
        unit = SimpleNamespace(local=SimpleNamespace(cwd=self.repo))
        unit.receipt_of = lambda *args: facts.Unit.receipt_of(unit, *args)

        def ended(run="r0"):
            item = SimpleNamespace(group=groups.find_group(self.repo, group_id=self.gid), task_id="t", key=("local", "w"))
            return phases._ended_without_receipt(unit, item, "c", run)
        self.bind("r0")
        self.assertEqual((ended(), ended("other")), (True, False))
        self.receipt()
        self.assertFalse(ended())
        content = self.active().read_bytes()
        self.active().write_text("{")
        self.assertTrue(ended())
        self.active().write_bytes(content)
        self.active().rename(self.refused(0))
        self.assertFalse(ended())
        self.refused(0).rename(self.active())
        self.assertFalse(ended())
        self.register(row(self.tmp / "gone"))
        self.assertEqual(self.settle("r0")["action"], "correct_receipt")
        self.bind("r1")
        self.assertEqual((ended(), ended("r1")), (False, False))

    def test_retirement_counts_and_joins_every_run(self):
        self.refuse(["r0"])
        self.bind("r1")
        self.upsert(row(self.tmp / "gone", "cleaned"))
        self.receipt(attempt=1)
        first = json.loads(self.refused(0).read_text())
        first.update(removedWorktrees=["/child"], deletedBranches=["tmp/x"])
        group = groups.find_group(self.repo, group_id=self.gid)
        item = SimpleNamespace(name="t", task_id="t", scope_name=self.gid, group=group,
                               use=SimpleNamespace(intent=self.intent()))
        view = SimpleNamespace(items=[item], runs={"t": "r1"}, subject="w", archived=False)
        last = {**first, "removedWorktrees": ["/child", "/two"], "deletedBranches": []}
        unit = SimpleNamespace(workers={"w": view}, proofs={}, sessions=[], cleanup_receipt=lambda _item: last,
                               refused_receipts=lambda _item: [first],
                               scope=SimpleNamespace(dispatchers=[], groups=[]))
        data = {"plan": {"links": {}, "retained": [], "stays": []}, "deletedSchedules": [], "confirmation": {"id": "x"}}
        summary = phases.summary_facts(unit, data)
        self.assertEqual((summary["removedWorktrees"], summary["deletedBranches"]), (["/child", "/two"], ["tmp/x"]))
        run = SimpleNamespace(unit=unit, data=data)
        cleaned = next(value for value in vars(execute).values() if hasattr(value, "_cleaned"))._cleaned
        self.assertEqual(cleaned(run, {self.gid: {"c": "t"}}), {"w": ["r0", "r1"]})


class HookTests(Fixture):
    UNCERTAIN = "cannot be read with certainty"

    def setUp(self):
        super().setUp()
        self.seen = self.tmp / "seen"
        tools = self.tmp / "tools"
        tools.mkdir()
        for name in ("swift", "xcodebuild", "build.sh"):
            (tools / name).write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                                      f"open({str(self.seen)!r}, 'w').write(json.dumps([os.getcwd(), *sys.argv[1:]]))\n")
            (tools / name).chmod(0o755)
        os.environ["PATH"] = f"{tools}:{os.environ['PATH']}"
        (self.worktree / "sub").mkdir()

    def observe(self, command, cwd=None):
        """(new rows, warning) without a process for the hook."""
        before = len(self.rows())
        result = test_gate.evaluate_command(command, str(cwd or self.worktree))
        self.assertTrue(result["allowed"], result)
        notice = observe.record(result.get("buildSegments", []))
        return self.rows()[before:], notice or ""

    def certain(self, command):
        """(paths that the observer would register, whether it calls the command uncertain) without a task."""
        found, is_uncertain = [], False
        peel = partial(invocation_error.peel_command_wrappers, peel_xcrun_exec_flags=True)
        for words, directory, is_certain in shell.read(command, str(self.worktree), peel):
            builds = detect.observe(words, directory)
            is_uncertain = is_uncertain or not is_certain and bool(builds or not words)
            found += [build.path for build in builds if is_certain and build.path]
        return found, is_uncertain

    def gate(self, *args, code=0, stdin="", cwd=None):
        proc = subprocess.run([sys.executable, "-B", str(GATE), *args], cwd=cwd or self.worktree, input=stdin,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc

    def hook(self, command, harness="claude", **options):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.worktree)}
        if harness == "antigravity":
            payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}, "cwd": str(self.worktree)}
        return self.gate("hook", "--harness", harness, stdin=json.dumps(payload), **options)

    def received(self):
        cwd, *args = json.loads(self.seen.read_text())
        for index, word in enumerate(args):
            flag, _, value = word.partition("=")
            if flag in detect.PATH_FLAGS:
                return paths.canonical(value or args[index + 1], cwd)

    def test_registered_path_is_the_received_path(self):
        top = self.tmp / "out"
        literal = [
            f"swift build --build-path {top}/1", f'swift build --build-path "{top}/2 b"',
            f"swift test --filter A --build-path '{top}/3$HOME'", f"swift build --scratch-path {top}/4\\ c",
            f"swift build --scratch-path={top}/5", f'swift build --build-path="{top}/~6"',
            "swift build --build-path rel/7", "cd sub && swift build --build-path 8",
            "cd sub && true && swift build --build-path ../9 2>&1 | cat",
            f"""sh -c "swift build --build-path '{top}/10 x'\"""", "bash -c 'cd sub && swift build --build-path 11'",
            f"""sh -c 'sh -c "swift build --build-path {top}/12"'""", f"A=1 swift build \\\n --build-path {top}/13 # x",
            f"xcodebuild -scheme A -derivedDataPath {top}/14 build", f"build.sh --output-dir {top}/15",
            f"(swift build --build-path {top}/16)", f"echo $(swift build --build-path {top}/17)",
            f"cd sub; cd {self.worktree} && swift build --build-path 18", f"swift build --build-path {top}/a/../19",
            f"sh -c 'sh -c \"swift build --build-path \\\"{top}/20\\\"\"'",
        ]
        expanded = [
            "swift build --build-path $HOME/x", 'swift build --build-path "$HOME/x"', "swift build --build-path ~/x",
            "swift build --build-path=~/x", f"swift build --build-path {top}/*", f"swift build --build-path {top}/{{a,b}}",
            f"swift build --build-path {top}/x\\", f"swift build --build-path {top}/x\u00a0y",
            f"swift build --build-path {top}/x\ry",
            f"swift build --build-path $(echo {top}/x)", f"swift build --build-path `echo {top}/x`",
            'sh -c "swift build --build-path $HOME/x"', "sh -c 'swift build --build-path $HOME/x'",
            """sh -c "swift build --build-path '\\$HOME/x'\"""", f"eval 'swift build --build-path {top}/x'",
            f"bash <<EOF\nswift build --build-path {top}/x\nEOF", f"V='swift build --build-path {top}/x'; sh -c \"$V\"",
        ]
        for command in literal:
            with self.subTest(command=command):
                rows, _ = self.observe(command)
                subprocess.run(["bash", "-c", command], cwd=self.worktree, check=True, capture_output=True)
                self.assertEqual([item["path"] for item in rows], [self.received()])
        for command in expanded:
            with self.subTest(command=command):
                rows, notice = self.observe(command)
                self.assertEqual(rows, [])
                if "$V" not in command:
                    self.assertEqual(notice.count("is not one literal path") + notice.count(self.UNCERTAIN), 1, notice)

    def test_directories(self):
        (self.tmp / "far/away").mkdir(parents=True)
        os.symlink(self.tmp / "far/away", self.worktree / "link")
        for command in ("cd $PWD/sub && swift build --build-path x", "cd link && cd .. && swift build --build-path x"):
            self.assertEqual(self.observe(command)[0], [], command)
        for command in ("cd sub; swift build --build-path x", "true || cd sub && swift build --build-path x",
                        "cd sub && true; swift build --build-path x", "cd sub || true && swift build --build-path x",
                        "cd sub && cd - && swift build --build-path x",
                        "! cd sub && swift build --build-path x",
                        "swift build --package-path sub --build-path x", "env -C sub swift build --build-path x",
                        "echo | cd sub && swift build --build-path x",
                        f"cd {self.worktree}; swift build --build-path x", "cd sub & swift build --build-path x",
                        "true && { cd sub; }; swift build --build-path x", "if cd sub; then swift build --build-path x; fi",
                        "for i in 1 2; do swift build --build-path x; cd sub; done",
                        "command cd sub && swift build --build-path x", "pushd sub && swift build --build-path x",
                        "scripts/test-ui.sh --cwd=sub --output-dir x"):
            with self.subTest(command=command):
                rows, notice = self.observe(command)
                self.assertEqual((rows, "directory that is not certain" in notice), ([], True), notice)
        for command in ("make -C sub pack --output-dir x", "make -C $D pack --output-dir x"):
            found = test_gate.evaluate_command(command, str(self.worktree))["buildSegments"][0]
            seen, = detect.observe(found["words"], found["directory"], ({"commandPattern": "make"},))
            self.assertEqual((seen.path, seen.problem), (None, "directory"), command)
        with mock.patch.dict(os.environ, CDPATH="/"):
            self.assertEqual(self.observe("cd sub && swift build --build-path x")[0], [])
            self.assertEqual(len(self.observe("cd ./sub && swift build --build-path x")[0]), 1)

    def test_comments(self):
        top = self.tmp / "out"
        build = f"swift build --build-path {top}"
        for command in (f"echo done # see example; {build}/no", f"# {build}/no", f"echo a;# it's\necho b # {build}/no",
                        f"bash -c 'echo a # b; {build}/no'", f"echo $(echo a # b; {build}/no\n)",
                        f"echo `echo a # b; {build}/no`", f"(echo a # ) '\n) # b; {build}/no",
                        f"cat <<EOF # it's; {build}/no\n# don't\nEOF\necho a # b; {build}/no",
                        f"cat <<EOF\n$(echo a # b; {build}/no\n)\nEOF", f"[[ a =~ (#|a) ]] && {build}/no"):
            with self.subTest(command=command):
                self.assertEqual(self.certain(command)[0], [])
        starts = ("# a build\n", "# don't \"\n", "echo '# no'; ", 'echo "# a"; ', "echo a#b; ", "echo \\# a; ",
                  "a=1; echo ${#a} ${a# b}; ", "echo $((16#ff)); ", "cat <<EOF\n# don't\nEOF\n",
                  "echo \"$(echo a # don't\n)\"; ", "cd sub && cd .. && # it's\n", "echo a \\\n # it's\n",
                  "(echo a) # it's\n")
        for index, start in enumerate(starts):
            command = f"{start}{build}/{index}"
            with self.subTest(command=command):
                subprocess.run(["bash", "-c", command], cwd=self.worktree, check=True, capture_output=True)
                self.assertEqual(self.certain(command), ([f"{top}/{index}"], False))
                self.assertEqual(self.received(), f"{top}/{index}")
        self.assertEqual([item["path"] for item in self.observe("# it's\ncd sub && swift build --build-path x")[0]],
                         [str(self.worktree / "sub/x")])

    def test_unreadable_text(self):
        """One construct outside the known part of the language closes the whole text, also in front of it."""
        path = f"{self.tmp}/x"
        build = f"swift build --build-path {path}"
        for text in (f"f() {{ {build}; }}; echo hi", f"swift() {{ :; }}; {build}", f"f () {{ cd /tmp; }}; f; {build}",
                     f"f()\n{{ cd sub; }}\nf; {build}", f"f() (cd /tmp); f; {build}", f"function f {{ cd /tmp; }}; {build}",
                     f"() {{ cd sub; }}; {build}", f"if true; then f() {{ cd /tmp; }}; fi; f; {build}",
                     f"{build}; case a in a) echo;; esac", f"case a in a) cd /tmp;; esac; {build}",
                     f"echo $(case x in x) echo ok;; esac) # ; {build}", f"coproc cd sub && {build}",
                     f"echo $(time case x in x) # ); {build}", f"{build} `echo a`", f"echo $'it\\'s'; echo '; {build}; '",
                     f"cat <(echo a); {build}", f"echo a |& cat; {build}", f"sh -c 'cd sub &> x && {build}'",
                     f"echo a | ! {build}", f"A=1 & {build}", f"! ! {build}", f"functions[swift]=:; {build}",
                     f"echo $((a b)); {build}", f"[[ a =~ (#|a) ]] && {build}", f"((1)); {build}", f"echo $((1+(2))); {build}",
                     f"echo ${{ cd sub; }}; {build}", f"echo ${{X:-$(cd sub)}}; {build}", f"{build}; echo 'a", f"{build}; echo \"a",
                     f"cat <<$X\n{build}\n$X", f"cat <<EOF\n$(cd sub)\nEOF\n{build}", f"cat <<EOF\na\\\nEOF\n{build}",
                     f"cat <<EOF; {build}\na", f"echo a (b); {build}", f"{build})", f"({build}", f"{build} &&",
                     f"if true; {build}", f"{build}; fi", f"if true {{ cd sub }}; {build}", f"sh -c 'f() {{ {build}; }}'"):
            with self.subTest(text=text):
                self.assertEqual(self.certain(text), ([], True))
        rows, notice = self.observe(f"f() {{ {build}; }}; echo hi")
        self.assertEqual((rows, notice.count(self.UNCERTAIN)), ([], 1), notice)
        with mock.patch.object(register.Writer, "root") as root:
            for text in ("echo $(case x in x) echo ok;; esac) # ; xcodebuild build", "f() { xcodebuild build; }; f",
                         "echo `xcodebuild build`"):
                self.assertEqual(self.observe(text), ([], ""), text)
            self.assertEqual(root.call_count, 0)

    def test_shell_that_can_have_been_changed(self):
        """Nothing after such a command is certain, neither a tool nor a directory."""
        changes = ("trap 'cd /tmp' DEBUG", "alias swift='cd /tmp; swift'", "shopt -s autocd", "setopt autocd", "autoload f",
                   "enable -n cd", "eval 'cd /tmp'", "source env.sh", ". ./env.sh", "CDPATH=/tmp", "cdpath=(/tmp)",
                   "export CDPATH=/", "for cdpath in /tmp; do :; done", "builtin eval 'cd /tmp'", "command -p eval 'cd /tmp'",
                   "noglob cd /tmp", "$X /tmp", "nohup $X", "env $X true", "'A=1' true", "set -k", "set -o noexec",
                   "export $X", "typeset 'functions[swift]=:'", "hash -p /bin/echo swift", "emulate sh", "unsetopt a")
        builds = (f"swift build --build-path {self.tmp}/x", f"cd {self.worktree}/sub && swift build --build-path x",
                  "bash -c 'cd ./sub && swift build --build-path x'", "(swift build --build-path x)",
                  "echo $(swift build --build-path x)", "xcodebuild build")
        for index, change in enumerate(changes):
            for build in builds:
                with self.subTest(change=change, build=build):
                    self.assertEqual(self.certain(f"{change}; {build}"), ([], True))
        path = f"{self.tmp}/before"
        rows, notice = self.observe(f"swift build --build-path {path}; . ./env.sh; {builds[0]}; {builds[0]}y")
        self.assertEqual(([item["path"] for item in rows], notice.count(self.UNCERTAIN)), ([path], 1), notice)
        for index, start in enumerate(("python3 -c 'print()'", 'python3 -c "print()"', "a=()", "echo trap", "git add .",
                                       "(trap : EXIT)", "command -v swift", "set -e", "set -euo pipefail", "a=1 b=$X",
                                       "export A=$X B", "[ -f x ]", "[[ -n $A && a < b || -f c ]]", "echo $(source x)",
                                       "echo a >$X 2>&1", "bash scripts/x.sh", "sh -c \"echo $X\"", "(cd sub)",
                                       "cat <<-'EOF' >x\n\t`a` $(b)\n\tEOF", "echo a & true", "echo a | cat")):
            with self.subTest(start=start):
                self.assertEqual(self.certain(f"{start}\nswift build --build-path rel/{index}"),
                                 ([str(self.worktree / f"rel/{index}")], False))

    def test_shell_that_reads_a_startup_file(self):
        """Such a file can lead a relative path elsewhere, or change what a tool name means."""
        startup = self.tmp / "startup"
        startup.write_text(f"cd {self.tmp}\n")
        build = "swift build --build-path x"
        proven = [str(self.worktree / "x")], False
        for shell_words in ("bash -c", "sh -c", "bash --norc --noprofile -c"):
            self.assertEqual(self.certain(f"{shell_words} '{build}'"), proven)
        for shell_words in ("bash -lc", "bash -l -c", "sh -elc", "bash --login -c", "zsh -c", "ksh -c"):
            with self.subTest(shell_words=shell_words):
                self.assertEqual(self.certain(f"{shell_words} '{build}'"), ([], True))
        with mock.patch.dict(os.environ, BASH_ENV=str(startup)):
            subprocess.run(["bash", "-c", build], cwd=self.worktree, check=True, capture_output=True)
            self.assertEqual(self.received(), f"{self.tmp}/x")
            self.assertEqual(self.certain(f"bash -c '{build}'"), ([], True))
            self.assertEqual(self.certain(build), proven)

    def test_blocks(self):
        for index, text in enumerate(("if true; then {}; fi", "for i in 1 2; do {}; done", "while {}; do break; done",
                                      "{{ {}; }}", "! {}", "if a; then b; elif c; then d; else {}; fi | cat")):
            path = f"{self.tmp}/out/{index}"
            self.assertEqual(self.certain(text.format(f"swift build --build-path {path}")), ([path], False), text)

    # Parts of the texts of the next test. `@` is a build with an own folder, and `%` is another text.
    PARTS = {
        2: ("@", "@", "@", "cd sub", "true"),
        1: ("cd ./sub", "cd {top}/sub", "cd ..", "cd link", "cd 'sub' >/dev/null", "cd -", "pushd sub", "command cd sub",
            "true | cd sub", "cd missing", "cd $PWD/sub", "chdir sub", "echo a", "false", "A=1", "a=(1 2)", "set -e", "export A=$X",
            "f() {{ @; }}", "f", "swift() {{ :; }}", "function xcodebuild {{ echo \"$@\"; }}", "swift () {{ cd sub; }}",
            "alias swift=:", "shopt -s expand_aliases", "trap 'cd /' DEBUG", "eval 'cd sub'", ". ./env.sh", "$X cd sub",
            "CDPATH={top}/far", "export CDPATH={top}/far", "coproc cd sub", "coproc @", "noglob cd sub", "builtin cd sub",
            "functions[swift]=:", "typeset 'functions[swift]=:'", "hash -p /usr/bin/true swift",
            "case x in x) cd sub;; esac", "echo $(case x in x) echo ok;; esac) # ; @", "echo $((1+2))", "echo `@`",
            "cat <<EOF\n@\nEOF\n", "cat <<'EOF'\n$(@)\nEOF\n", "cat <<EOF\n$(@)\nEOF\n", "echo '; @; '", "bash <<EOF\n@\nEOF\n",
            "echo $'it\\'s; @; '", "[[ a && b ]]", "[[ a =~ (#|a) ]]", "if true {{ cd sub }}", "repeat 2 cd sub",
            "echo 'cd sub' | sh", "swift build # it's @\n", "echo a;# it's; @\n"),
        3: ("% && %", "%; %", "% || %", "% | %", "% & %", "%\n%", "% |& %", "( % )", "( %; % ) && %", "echo $(%)",
            "echo \"a $(%) b\"", "{{ %; }}", "if %; then %; else %; fi", "for i in 1 2; do %; done", "! %",
            "while %; do %; break; done", "cd sub && %", "cd {top}/sub && %", "% && cd sub && %", "%; cd link && %"),
    }
    WRAPPERS = ("", "", "", "A=1 ", "env A=1 ", "nohup ", "time ", "command ", "env -C {top}/sub ", "'A=1' ", "env -u X time -p ",
                "nohup A=1 ", "$X ", "env $X ", "env -S 'A=1 nohup' ")
    TOOLS = ("swift build --build-path ", "swift test --scratch-path=", "xcodebuild build -derivedDataPath ")
    FOLDERS = ("out{0}", "out{0}", "{top}/out{0}", "../out{0}", "'a b/out{0}'", "link/../out{0}", "$X/out{0}", "sub\\ x/out{0}",
               "\"$PWD\"/out{0}", "\"a\"/out{0}")
    SAMPLES = 700

    def sample(self, choice, top, count, depth=0, start=None):
        """A random text, or one that begins with `start`. `count` has one item for each build in it."""
        kind = choice((1, 2, 2, 2, 2) if depth > 2 else (1, 2, 2, 2, 3, 3, 3) if depth else (3,))
        text = start or "".join(self.sample(choice, top, count, depth + 1) if part == "%" else part
                                for part in re.split("(%)", choice(self.PARTS[kind]).format(top=top)))
        if depth and choice(range(8)) == 0:
            text = f"{choice(('sh', 'bash', 'zsh'))} -c {shlex.quote(text)}"
        while "@" in text and "$@" not in text:
            count.append(1)
            build = choice(self.WRAPPERS).format(top=top) + choice(self.TOOLS) + choice(self.FOLDERS).format(len(count), top=top)
            is_nested = text[:text.index("@")].count("'") % 2
            text = text.replace("@", build.replace("'", "") if is_nested else build, 1)
        return text

    def test_only_received_paths_are_registered(self):
        """Random texts run in real shells. A build may be missing only behind something that is conditional."""
        for name in ("sub/sub x", "a b", "sub x", "far/sub", "far/away"):
            (self.worktree / name).mkdir(parents=True)
        (self.worktree / "link").symlink_to("far/away")
        (self.worktree / "env.sh").write_text("cd sub\nswift() { :; }\n")
        for name in ("swift", "xcodebuild"):
            tool = self.tmp / "tools" / name
            tool.write_text('#!/bin/sh\n{ pwd -P; printf "%s\\n" "$@"; echo; } >"$(mktemp "$SEEN/XXXXXXXX")"\n')

        def run(job):
            text, program, folder = job
            folder.mkdir()
            proc = subprocess.Popen([program, "-c", text], cwd=self.worktree, env={**os.environ, "SEEN": str(folder)},
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    start_new_session=True)
            try:
                proc.communicate(timeout=20)    # The end of its output is also the end of what runs in the background.
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
                raise
            calls = [file.read_text().splitlines() for file in folder.iterdir()]
            return text, program, {paths.canonical(word.rpartition("=")[2], cwd) for cwd, *words in calls for word in words}

        # Each part in front of a build, and random texts.
        texts = [self.sample(random.Random(seed).choice, self.worktree, [], start=f"{part}{joint}@".format(top=self.worktree))
                 for part in (*self.PARTS[1], *self.PARTS[2], *(text.replace("%", "cd sub") for text in self.PARTS[3]))
                 for joint in ("\n", " && ", "; cd sub && ") for seed in range(2)]
        texts += [self.sample(random.Random(seed).choice, self.worktree, []) for seed in range(self.SAMPLES)]
        shells = [name for name in ("bash", "zsh") if shutil.which(name)]
        jobs = [(text, name, self.tmp / f"calls-{index}-{name}") for index, text in enumerate(texts)
                if self.certain(text)[0] for name in shells]
        self.assertGreater(len(jobs), self.SAMPLES / 8)
        wrong = []      # all of them, because one cause often has several examples
        with ThreadPoolExecutor(4) as pool:
            for text, name, received in pool.map(run, jobs):
                for path in self.certain(text)[0]:
                    number = path.rpartition("/")[2]
                    others = [other for other in received if other.endswith("/" + number)]
                    place = re.search(number + r"\b", text)
                    # A command that writes into a pipe can also end because nobody reads it.
                    is_conditional = (re.search(r"&&|\|\||\b(if|while|for)\b|set -e", text[:place.start()])
                                      or " | " in text[place.end():])
                    if path not in received and (others or not is_conditional):
                        wrong.append(f"{name}: {path} is registered, but the tools got {others} from: {text}")
        self.assertEqual(wrong, [])

    def test_names_that_cdpath_applies_to(self):
        for name in (".agents", "..x"):
            (self.worktree / name).mkdir()
        with mock.patch.dict(os.environ, CDPATH="/"):
            for name in (".agents", "..x", "sub"):
                self.assertEqual(self.observe(f"cd {name} && swift build --build-path x")[0], [], name)
            for index, name in enumerate(("./.agents", f"{self.worktree}/..x", "../wt")):
                self.assertEqual(len(self.observe(f"cd {name} && swift build --build-path {index}")[0]), 1, name)

    def test_gate_reads_what_it_read_before(self):
        """The table holds the words of the gate before there was an observer."""
        test, there = ["swift", "test", "--build-path", "x"], str(self.worktree)
        table = [
            ("swift build # it's\ncd /tmp; swift test --build-path x", True,
             [("swift build # it's\ncd /tmp; swift test --build-path x",
               ["swift", "build", "#", "it's", "cd", "/tmp;", *test])]),
            ("echo a # b; swift test --build-path x", False,
             [("echo a # b", ["echo", "a", "#", "b"]), ("swift test --build-path x", test)]),
            ("f() { cd /tmp; }; f; swift test --build-path x", False,
             [("f() { cd /tmp", ["f()", "{", "cd", "/tmp"]), ("f", ["f"]), ("swift test --build-path x", test)]),
            ("trap 'cd /tmp' DEBUG; swift test --build-path x", False,
             [("trap 'cd /tmp' DEBUG", ["trap", "cd /tmp", "DEBUG"]), ("swift test --build-path x", test)]),
            ("xcrun --sdk macosx swift test --build-path x", True,
             [("xcrun --sdk macosx swift test --build-path x", ["--sdk", "macosx", *test])]),
            ("bash -c 'swift build # a; swift test --build-path x'", False,
             [("swift build # a", ["swift", "build", "#", "a"]), ("swift test --build-path x", test)])]
        for command, is_allowed, expected in table:
            with self.subTest(command=command):
                self.assertEqual(test_gate.expand_commands(command, there),
                                 [((self.worktree,), text, tokens, {}, "") for text, tokens in expected])
                self.assertEqual(test_gate.evaluate_command(command, there)["allowed"], is_allowed)
        # A problem of the observer never reaches the decision.
        command = "swift build --build-path x"
        found = test_gate.evaluate_command(command, there)
        self.assertTrue(found.pop("buildSegments"))
        with mock.patch.object(shell, "read", side_effect=RecursionError):
            self.assertEqual(test_gate.evaluate_command(command, there), found)
        self.assertTrue(test_gate.evaluate_command("xcrun --sdk macosx env -C ~nobody-here " + command, there)["allowed"])

    def test_builds_with_options_of_a_query(self):
        for index, command in enumerate((
                "xcodebuild build -showBuildTimingSummary -derivedDataPath",
                "swift test --filter A --list-tests --build-path",
                "xcrun --sdk iphonesimulator xcodebuild build -derivedDataPath",
                "xcrun -sdk macosx -v swift build --build-path", "xcrun --run env xcodebuild build -derivedDataPath")):
            with self.subTest(command=command):
                path = str(self.tmp / f"out/{index}")
                self.assertEqual([item["path"] for item in self.observe(f"{command} {path}")[0]], [path])
        self.assertIn("without -derivedDataPath", self.observe("xcrun --sdk macosx xcodebuild build")[1])
        for command in ("xcrun --find xcodebuild", "xcrun --sdk macosx --find xcodebuild", "command -v xcodebuild",
                        "xcrun --sdk macosx --show-sdk-path", "xcrun --sdk macosx xcodebuild -version"):
            self.assertEqual(self.observe(command), ([], ""), command)
        rows, notice = self.observe("xcrun --sdk macosx env -C sub swift build --build-path x")
        self.assertEqual((rows, "directory that is not certain" in notice), ([], True), notice)

    def test_kinds_and_keys(self):
        self.build_root = Path(self.flow("build-root", "--platform", "ios", "--role", "other").stdout.strip()).parent
        table = [
            ("xcodebuild -sdk iphonesimulator -derivedDataPath {}", "derived-data", "ios-simulator", "derived-data"),
            ("xcodebuild -destination 'platform=macOS,arch=arm64' -derivedDataPath {}", "derived-data", "macos",
             "derived-data"),
            ("xcodebuild -scheme A -derivedDataPath {}", "derived-data", None, None),
            ("swift test --filter A --build-path {}", "other", paths.swift_platform(), "swift-build"),
            ("bash scripts/build.sh --output-dir {}", "test-output", None, None),
            ("scripts/test-ui.sh -derivedDataPath {}", "test-output", None, None),
        ]
        for index, (command, kind, platform, role) in enumerate(table):
            for folder, cache in ((self.build_root, True), (self.tmp / "free", False)):
                with self.subTest(command=command, cache=cache):
                    path = str(folder / str(index))
                    (found,), _ = self.observe(command.format(path))
                    self.assertEqual((found["path"], found["kind"], found.get("platform"), found.get("role"),
                                      found.get("class"), found["source"]),
                                     (path, kind, platform, role, "cache" if cache and kind != "test-output" else None,
                                      "hook"))
        for command in ("xcodebuild -version", "xcodebuild -list -derivedDataPath /x/y", "swift build --show-bin-path",
                        "xcodebuild -showBuildSettings", "grep -r xcodebuild .", "echo --build-path /x/y",
                        f"python3 {GATE} run -- xcodebuild -derivedDataPath /x/y", "cat build.log --output-dir"):
            with self.subTest(command=command):
                self.assertEqual(self.observe(command), ([], ""))

    def test_protected_targets(self):
        (self.worktree / "tracked").mkdir()
        self.commit(self.worktree, "tracked/file")
        shared = self.home / "Library/Developer/Xcode/DerivedData"
        for path in ("/", self.home, self.repo, self.worktree, self.tmp, shared, "/tmp", self.home / ".codex/x",
                     self.git_dir() / "x", self.worktree / "tracked", self.home / ".t3/scratch/build/v1/r" / OLD_ID / "x"):
            with self.subTest(path=path):
                rows, notice = self.observe(f"swift build --build-path {path}")
                self.assertEqual((rows, "is not registered" in notice), ([], True), notice)

    def test_warnings(self):
        build = "xcodebuild -scheme A -sdk iphonesimulator"
        rows, notice = self.observe(build)
        folder = str(Path(paths.managed_root(self.read())) / "ios-simulator__derived-data")
        self.assertEqual((rows, notice.startswith("[T3_BUILD_OUTPUT] "), f"-derivedDataPath {folder}" in notice),
                         ([], True, True))
        self.assertIn("build-root --platform PLATFORM --role derived-data", self.observe("xcodebuild -scheme A")[1])
        first, second = self.tmp / "first", self.tmp / "second"
        self.assertEqual(self.observe(f"{build} -derivedDataPath {first}")[1], "")
        rows, notice = self.observe(f"{build} -derivedDataPath {second}")
        self.assertEqual(([item["path"] for item in rows], f"{first} is already registered" in notice),
                         ([str(second)], True))
        self.assertIn(f"-derivedDataPath {first}", self.observe(build)[1])
        self.upsert(row(first, "cleaned", "derived-data"))
        with mock.patch.object(register.Writer, "_run") as run:
            self.assertIn("--reopen", self.observe(f"{build} -derivedDataPath {first}")[1])
            self.assertEqual(run.call_count, 0)
        notice = self.observe("; ".join(f"swift build --build-path $X/{index}" for index in range(9)))[1]
        self.assertEqual((notice.count("[T3_BUILD_OUTPUT]"), notice.count("--build-path")), (1, 1))

    def test_missing_flag_without_a_root(self):
        (self.home / ".t3").write_text("not a folder")
        notice = self.observe("xcodebuild -sdk macosx build")[1]
        self.assertIn("build-root --platform macos --role derived-data", notice)

    def test_advice_never_names_evidence(self):
        build, evidence = "xcodebuild -scheme A -sdk iphonesimulator", {"class": "evidence"}
        folder = self.flow("build-root", "--platform", "ios-simulator", "--role", "derived-data", "--class",
                           "evidence").stdout.strip()
        (self.tmp / "link").symlink_to(self.tmp)
        first = row(self.tmp / "link/dd", platform="ios-simulator", role="derived-data")
        for rows in ([row(folder, **evidence)], [row(folder, "retained", **evidence)],
                     [first, row(self.tmp / "dd", **evidence), row(folder, **evidence)]):
            with self.subTest(rows=rows):
                self.edit(lambda data: data["ownership"].update(buildOutputs=rows))
                notice = self.observe(build)[1]
                self.assertIn("build-root --platform ios-simulator --role derived-data", notice)
                self.assertNotIn("-derivedDataPath /", notice)
                self.assertNotIn("already registered", self.observe(f"{build} -derivedDataPath {self.tmp}/new")[1])

    def test_delegate_builds(self):
        other = self.add_worktree("feat/child", "child")
        segments = [{"cwds": (other,), "contexts": [self.context(role="child-delegate", checkout=other)],
                     "directory": str(other), "isCertain": True,
                     "words": [(word, True) for word in ("swift", "build", "--build-path", f"{self.tmp}/c")]}]
        self.assertIsNone(observe.record(segments))
        self.assertRegex(self.rows()[0]["role"], r"^swift-build-[0-9a-f]{8}$")

    def test_answer_of_each_harness(self):
        plain, warned = "swift build", "swift build --build-path $X/a"
        for harness, silent in (("claude", "{}\n"), ("codex", ""), ("antigravity", "{}\n")):
            with self.subTest(harness=harness):
                self.assertEqual(self.hook(plain, harness).stdout, silent)
                answer = self.hook(warned, harness)
                self.assertEqual(answer.stderr, "")
                if harness == "antigravity":
                    self.assertEqual(answer.stdout, silent)
                    continue
                (name, content), = json.loads(answer.stdout).items()
                self.assertEqual((name, sorted(content), content["hookEventName"]),
                                 ("hookSpecificOutput", ["additionalContext", "hookEventName"], "PreToolUse"))
        self.assertNotIn("buildSegments", self.gate("check", "--json", "--command", warned).stdout)

    def test_a_failure_never_reaches_the_command(self):
        with open(self.git_dir() / "t3-workflow-state.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            start = time.monotonic()
            answer = self.hook(f"swift build --build-path {self.tmp}/a")
        self.assertLess(time.monotonic() - start, 8)
        self.assertIn("could not be registered", answer.stdout)
        self.assertEqual(self.rows(), [])

    def test_wrapper(self):
        command = f"swift build --build-path {self.tmp}/w"
        self.hook(f"python3 {GATE} run -- {command}")
        self.assertEqual(self.rows(), [])
        self.gate("run", "--", "swift", "build", "--build-path", "$X/~a")
        self.assertEqual(self.rows()[0]["path"], str(self.worktree / "$X/~a"))
        self.assertEqual(self.received(), str(self.worktree / "$X/~a"))
        self.assertIn("[T3_BUILD_OUTPUT]", self.gate("run", "--command", "swift build --build-path $HOME/b").stderr)
        blocked = self.gate("run", "--", "swift", "test", "--build-path", f"{self.tmp}/no", code=42)
        self.assertNotIn("[T3_BUILD_OUTPUT]", blocked.stderr)
        self.assertEqual(len(self.rows()), 1)
        other = self.add_worktree("feat/two", "two")
        self.state("init", cwd=other)
        self.gate("run", "--cwd", str(other), "--", "swift", "build", "--build-path", "rel")
        self.assertEqual((len(self.rows()), self.rows(other)[0]["path"]), (1, str(other / "rel")))

    def test_all_builds_of_a_command_share_the_time_limit(self):
        probes, clock = [], [100.0]

        def slow_git(args, **options):
            probes.append(options["timeout"])
            clock[0] += options["timeout"]
            raise subprocess.TimeoutExpired(args, options["timeout"])
        command = "; ".join(f"swift build --build-path {self.worktree}/out{number}" for number in range(9))
        segments = test_gate.evaluate_command(command, self.worktree)["buildSegments"]
        self.assertEqual(len(segments), 9)
        with mock.patch.object(observe.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(register, "HOOK_SECONDS", 2.5), mock.patch.object(paths.subprocess, "run", slow_git):
            notice = observe.record(segments)
        self.assertEqual(probes, [1, 1, 0.5])
        self.assertEqual((self.rows(), notice.count("no time was left")), ([], 1), notice)

    def test_package_is_loaded_only_for_a_build(self):
        self.assertEqual(test_gate.BUILD_KEYWORDS, detect.KEYWORDS)
        code = ("import sys; from policy import test_gate; test_gate.evaluate_command(sys.argv[1], sys.argv[2]); "
                "print('buildoutputs' in sys.modules)")
        for command, is_loaded in (("git push", "False"), ("swift build --build-path x", "True")):
            proc = subprocess.run([sys.executable, "-B", "-c", code, command, str(self.worktree)], cwd=ROOT,
                                  capture_output=True, text=True, check=True)
            self.assertEqual(proc.stdout.strip(), is_loaded)

    def test_completed_host(self):
        self.edit(lambda data: data.update(stage="completed"))
        self.assertEqual(len(self.observe(f"swift build --build-path {self.tmp}/a")[0]), 1)
        self.edit(lambda data: data.update(stage="cleaned-up"))
        self.assertEqual(self.observe(f"swift build --build-path {self.tmp}/b"), ([], ""))


class AuditTests(DiskFixture):
    def setUp(self):
        super().setUp()
        self.system = self.tmp / "system"
        self.system.mkdir()

    def audit(self, cwd=None):
        return audit.run(str(cwd or self.worktree), str(self.system))

    def found(self, report=None, **keys):
        """{path: category} of all rows of tasks, or the rows with the given values."""
        rows = (report or self.audit())["rows"]
        if keys:
            return [item for item in rows if all(item.get(name) == value for name, value in keys.items())]
        return {item["path"]: item["category"] for item in rows if item["category"] != "external"}

    def group(self, *intents, name="g", common=None):
        folder = (common or self.repo / ".git") / group_store.GROUPS_DIR_NAME / "groups"
        folder.mkdir(parents=True, exist_ok=True)
        tasks = {str(index): {"cleanupIntent": {"environmentId": "local", "expectedWorktree": str(self.worktree),
                                                "commandId": f"c{index}", "taskId": f"t{index}", **intent}}
                 for index, intent in enumerate(intents)}
        (folder / f"{name}.json").write_text(json.dumps({"groupId": name, "tasks": tasks}))

    def settled(self, state_id=None):
        return {"settled": True, "buildOutputCheck": {"status": "verified", **({"stateId": state_id} if state_id else {})}}

    def test_category_table(self):
        own = self.read()["buildRootId"]
        opened, settled, other = {"settled": False}, self.settled(own), self.settled(OLD_ID)
        plain = {"cleanup": None, "settlement": None}
        table = [
            ("stage2-implementing", [opened], "awaiting_qa", {"cleanup": "unfinished"}),
            ("cleaned-up", [settled, opened], "awaiting_qa", {"cleanup": "unfinished"}),
            ("completed", [], "awaiting_qa", plain),
            ("completed", [settled], "awaiting_qa", plain),
            ("stage2-implementing", [], None, None),
            ("stage2-implementing", [settled], None, None),
            ("cleaned-up", [settled], "settled_worktree", plain),
            ("cleaned-up", [other, settled], "settled_worktree", plain),
            ("cleaned-up", [other], "unproven_settlement", {"settlement": "unknown"}),
            ("cleaned-up", [self.settled()], "unproven_settlement", {"settlement": "unknown"}),
            ("cleaned-up", [], "unproven_settlement", {"settlement": "unknown"}),
            ("cleaned-up", [{**opened, "environmentId": "vps"}], "unproven_settlement", {"settlement": "unknown"}),
            ("cleaned-up", [{**opened, "expectedWorktree": "/x"}], "unproven_settlement", {"settlement": "unknown"}),
            ("damaged", [opened], "awaiting_qa", {"cleanup": "unfinished"}),
            ("damaged", [settled], "unproven_settlement", {"settlement": "unknown"}),
            ("damaged", [], None, None),
            ("missing", [opened], "awaiting_qa", {"cleanup": "unfinished"}),
            ("missing", [settled], "unproven_settlement", {"settlement": "unknown"}),
            ("missing", [], None, None),
        ]
        state = self.read()
        for stage, intents, category, more in table:
            with self.subTest(stage=stage, intents=intents):
                self.state_file().unlink(missing_ok=True)
                if stage != "missing":
                    self.state_file().write_text("{" if stage == "damaged" else json.dumps({**state, "stage": stage}))
                self.group(*intents)
                report = self.audit()
                rows = self.found(report, path=str(self.worktree))
                self.assertEqual([item["category"] for item in rows], [category] if category else [])
                if category:
                    self.assertEqual({name: rows[0].get(name) for name in more}, more)
                    self.assertGreater(rows[0]["allocatedBytes"], 0)
                if stage in ("damaged", "missing") and not intents:
                    self.assertEqual(len(report["notes"]), 1)
                unused = [item for item in intents if item.get("settled") and category != "settled_worktree"]
                text = json.dumps([rows, report["notes"]])
                self.assertEqual(text.count("nothing proves"), len(unused) + (len(intents) == 2 and intents[0] is other))

    def test_replaced_state(self):
        """A settled intent never proves a later state, also with the same time of creation."""
        before = self.read()
        self.group(self.settled(before["buildRootId"]))
        for change in ({"buildRootId": NEW_ID}, {"buildRootId": None}):
            state = {name: value for name, value in {**before, "stage": "cleaned-up", **change}.items() if value}
            self.state_file().write_text(json.dumps(state))
            self.assertEqual(self.found(), {str(self.worktree): "unproven_settlement"})
        self.git(self.repo, "worktree", "remove", "--force", str(self.worktree))
        self.git(self.repo, "worktree", "add", "-q", str(self.worktree), "feat/one")
        self.assertEqual(self.found(), {str(self.worktree): "unproven_settlement"})
        self.state("init")
        self.edit(lambda data: data.update(createdAt=before["createdAt"], stage="cleaned-up"))
        self.assertEqual(self.found(), {str(self.worktree): "unproven_settlement"})

    def test_output_that_cannot_be_examined(self):
        hidden, below_file = self.tmp / "closed/cache", self.tmp / "folder/data/below"
        self.fill(hidden)
        self.fill(self.tmp / "folder")
        for path in (hidden, self.tmp / "gone", below_file):
            self.upsert(row(path))
        report = self.audit()
        self.assertEqual((self.found(report), report["complete"]), ({str(hidden): "active_output"}, True))
        self.addCleanup(hidden.parent.chmod, 0o700)
        hidden.parent.chmod(0)
        report = self.audit()
        self.assertEqual((report["complete"], report["totals"]["partial"]), (False, True))
        self.assertEqual(report["notes"], [f"{hidden}: this build output cannot be examined"])

    def test_managed_output_with_a_read_error(self):
        """It is registered, so the audit does not call it unexplained."""
        folder = self.flow("build-root", "--platform", "ios", "--role", "derived-data").stdout.strip()
        self.fill(folder)
        self.block(f"lstat = os.lstat\ndef fail(path, **options):\n    if os.fspath(path) == {folder!r}: "
                   "raise OSError(5, 'read error')\n    return lstat(path, **options)\nos.lstat = fail\n")
        report = self.audit()
        self.assertEqual((self.found(report), report["complete"]), ({}, False))
        self.assertEqual(report["notes"], [f"{folder}: this build output cannot be examined"])

    def test_primary_checkout_with_an_external_git_directory(self):
        checkout, metadata = self.tmp / "primary", self.tmp / "metadata"
        self.git(self.tmp, "init", "-q", "-b", "feat/primary", f"--separate-git-dir={metadata}", str(checkout))
        self.commit(checkout)
        self.assertEqual((self.found(self.audit(checkout)), self.audit(checkout)["complete"]), ({}, True))
        self.state("init", cwd=checkout)
        path = metadata / paths.STATE_NAME
        state = {**json.loads(path.read_text()), "stage": "completed"}
        path.write_text(json.dumps(state))
        report = self.audit(checkout)
        self.assertEqual((self.found(report), report["complete"]), ({str(checkout): "awaiting_qa"}, True))
        # A state that names a folder of another repository proves no checkout.
        path.write_text(json.dumps({**state, "worktreeRoot": str(self.repo)}))
        report = self.audit(checkout)
        self.assertEqual((self.found(report), report["complete"]), ({}, False))
        self.assertIn(f"{metadata}: the checkout of this Git directory is not known", report["notes"])
        # A checkout that is gone has nothing to report, as with a linked worktree.
        path.write_text(json.dumps({**state, "worktreeRoot": "/gone"}))
        report = self.audit(checkout)
        self.assertEqual((self.found(report), report["complete"]), ({}, True))

    def test_delivered_flow(self):
        folder = self.repo / ".git/t3-flow-v1"
        folder.mkdir()
        for branch, category in (("feat/one", {str(self.worktree): "awaiting_qa"}), ("feat/old", {})):
            (folder / "f.json").write_text(json.dumps({"event": "task.completed", "worker": str(self.worktree),
                                                       "branch": branch}))
            self.assertEqual(self.found(), category)

    def test_outputs(self):
        root = Path(self.flow("build-root", "--platform", "ios", "--role", "derived-data").stdout.strip()).parent
        kept, done, gone = self.tmp / "kept", self.tmp / "done", self.tmp / "gone"
        for folder in (root / "ios__derived-data", root / "loose", kept, done, self.worktree / "build"):
            self.fill(folder / "file", 50_000)
        self.upsert(row(kept, "retained"))
        self.upsert(row(done, "cleaned"))
        self.upsert(row(gone))
        self.edit(lambda data: data["ownership"]["buildOutputs"].append(row("build")))
        self.upsert(row(self.home))
        os.symlink(kept, self.tmp / "link")
        self.edit(lambda data: data["ownership"]["buildOutputs"].append(row(self.tmp / "link")))
        self.edit(lambda data: data.update(stage="completed"))
        lost = root.parent / OLD_ID
        self.fill(lost / "file")
        (lost / paths.MARKER).write_text(json.dumps({"buildRootId": OLD_ID, "taskBranch": "old", "gitDir": "/x"}))
        foreign = root.parent / NEW_ID
        self.fill(foreign / "file")
        report = self.audit(self.tmp)
        self.assertEqual(self.found(report), {
            str(root / "ios__derived-data"): "active_output", str(self.worktree / "build"): "active_output",
            str(self.home): "active_output", str(self.tmp / "link"): "active_output", str(kept): "retained_output",
            str(done): "orphan_output", str(root / "loose"): "orphan_output", str(lost): "orphan_output",
            str(self.worktree): "awaiting_qa"})
        for path in (self.home, self.tmp / "link"):
            self.assertEqual([(item["allocatedBytes"], item["complete"]) for item in self.found(report, path=str(path))],
                             [(0, False)])
        self.assertEqual([note for note in report["notes"] if str(foreign) in note], [report["notes"][-1]])
        inside = next(item for item in report["rows"] if item["path"] == str(self.worktree / "build"))
        outside = next(item for item in report["rows"] if item["path"] == str(self.worktree))
        self.assertGreaterEqual(inside["allocatedBytes"], 50_000)
        self.assertLess(outside["allocatedBytes"], 50_000)
        self.assertIn({"path": inside["path"], "inside": outside["path"]}, report["overlaps"])
        self.assertEqual(report["totals"]["allocatedBytes"],
                         sum(item["allocatedBytes"] for item in report["rows"] if item["category"] != "external"))
        text = audit_text.render(report)
        for item in report["rows"]:
            self.assertIn(item["path"], text)

    def test_output_behind_a_symlinked_parent(self):
        """`link/../out` lies beside the target of the link, not beside the link."""
        far = self.tmp / "far"
        self.fill(far / "out/file", 50_000)
        self.fill(self.tmp / "out/file")
        (far / "inner").mkdir()
        os.symlink(far / "inner", self.tmp / "link")
        self.edit(lambda data: data["ownership"]["buildOutputs"].append(row(f"{self.tmp}/link/../out")))
        self.assertEqual(self.found(), {str((far / "out").resolve()): "active_output"})

    def test_retired_root(self):
        old = Path(self.flow("build-root", "--platform", "ios", "--role", "tests").stdout.strip())
        self.fill(old, 50_000)
        self.fill(old.parent / "loose", 50_000)
        self.flow("build-root", "--platform", "ios", "--role", "tests", "--renew")
        report = self.audit()
        self.assertEqual((report["complete"], report["notes"]), (True, []))
        for path in (old, old.parent):
            (found,) = self.found(report, path=str(path))
            self.assertEqual((found["category"], found["complete"], found["notes"]), ("active_output", True, []))
            self.assertGreaterEqual(found["allocatedBytes"], 50_000)
        # The folders above the roots belong to nobody.
        shared = os.path.dirname(paths.base()), paths.base(), str(old.parent.parent)
        self.edit(lambda data: data["ownership"]["buildOutputs"].extend(row(path) for path in shared))
        report = self.audit()
        for path in shared:
            (found,) = self.found(report, path=path)
            self.assertEqual((found["allocatedBytes"], found["complete"]), (0, False))
            self.assertIn("not measured", found["notes"][0])

    def test_closed_child_of_a_root(self):
        child = self.fill(self.root / "a")
        (child / ".git").mkdir()
        self.register(row(child))
        (found,) = self.found(path=str(child))
        self.assertEqual((found["allocatedBytes"], found["complete"]), (0, False))

    def test_damaged_root_id(self):
        free, inner = self.fill(self.tmp / "free"), self.fill(self.root / "a")
        self.register(row(free), row(inner))
        other = self.add_worktree("feat/two", "wt2")
        self.state("init", cwd=other)
        self.edit(lambda data: data.update(stage="completed"), cwd=other)
        for value in ("bad", 5, None, []):
            with self.subTest(value=value):
                self.edit(lambda data: data.update(buildRootId=value))
                report = self.audit()
                self.assertEqual(self.found(report), {str(free): "active_output", str(inner): "active_output",
                                                      str(other): "awaiting_qa"})
                self.assertTrue(report["complete"])     # The content of its root has rows all the same.
                self.assertEqual(report["notes"], [f"{self.git_dir()}: the ID of the build root is damaged"])

    def test_protection_of_one_task(self):
        shared = self.fill(self.repo / ".git/out")
        self.register(row(shared))
        (found,) = self.found(path=str(shared))
        self.assertEqual((found["complete"], len(found["notes"])), (False, 1))
        self.git(self.tmp, "clone", "-q", str(self.repo), str(self.tmp / "other"))
        place = self.home / ".t3/worktrees/other/one"
        place.parent.mkdir(parents=True)
        self.git(self.tmp / "other", "worktree", "add", "-q", "-b", "feat/x", str(place))
        self.state("init", cwd=place)
        self.edit(lambda data: data["ownership"].update(buildOutputs=[row(shared)]), cwd=place)
        for cwd in (self.worktree, place):
            with self.subTest(cwd=cwd):
                (found,) = self.found(self.audit(cwd), path=str(shared))
                self.assertEqual((found["complete"], len(found["notes"])), (True, 1))
                self.assertGreater(found["allocatedBytes"], 0)
                self.assertIn("Also used by", found["notes"][0])

    def test_damaged_records(self):
        """A damaged item gives one note and hides nothing else."""
        self.group({"settled": False})
        kept, lost = self.fill(self.tmp / "kept"), self.fill(self.tmp / "lost")
        self.register(row("/a\0b"), row(kept))
        groups, flows = self.repo / ".git" / group_store.GROUPS_DIR_NAME / "groups", self.repo / ".git/t3-flow-v1"
        flows.mkdir()
        intent = {"environmentId": "local", "expectedWorktree": str(lost)}
        done = {"event": "task.completed", "worker": str(self.worktree)}
        records = {groups / "a.json": {"groupId": "a", "tasks": ["x"]}, groups / "b.json": {"groupId": "b", "tasks": "x"},
                   groups / "c.json": {"groupId": "c", "tasks": []},
                   groups / "d.json": {"groupId": "d", "tasks": {"t": {"cleanupIntent": intent}}},
                   flows / "a.json": {**done, "branch": ["x"]}, flows / "b.json": {**done, "worker": "/a\0b"},
                   flows / "c.json": {**done, "worker": {}}}
        for path, record in records.items():
            path.write_text(json.dumps(record))
        report = self.audit()
        self.assertEqual(self.found(report), {str(self.worktree): "awaiting_qa", str(kept): "active_output"})
        for path in records:
            self.assertEqual(len([note for note in report["notes"] if note.startswith(f"{path}: ")]), 1, path)
        self.assertEqual(len(report["notes"]), len(records) + 1)
        for path in records:
            path.unlink()
        self.register(row(kept))
        self.assertEqual((self.audit()["complete"], self.audit()["notes"]), (True, []))
        for path, record in [*records.items(), (self.state_file(), {}), (self.root / paths.MARKER, {})]:
            before = path.read_bytes() if path.exists() else None
            path.write_text(json.dumps(record))
            with self.subTest(path=path):
                report = self.audit()
                self.assertEqual((report["complete"], report["totals"]["partial"]), (False, True))
                self.assertIn(str(path if path.suffix == ".json" and path.name != paths.MARKER else self.root),
                              " ".join(report["notes"]))
            path.unlink() if before is None else path.write_bytes(before)

    def test_unreadable_folders(self):
        self.edit(lambda data: data.update(stage="completed"))
        common = self.repo / ".git"
        folders = [self.home / ".t3/worktrees/x", self.home / ".t3/scratch/build/v1/x", common / "t3-flow-v1",
                   common / group_store.GROUPS_DIR_NAME / "groups"]
        for folder in folders:
            folder.mkdir(parents=True)
            self.addCleanup(folder.chmod, 0o700)
            folder.chmod(0)
        report = self.audit()
        self.assertEqual(self.found(report), {str(self.worktree): "awaiting_qa"})
        self.assertEqual(sorted(note.split(": ")[0] for note in report["notes"]), sorted(map(str, folders)))
        self.assertFalse(report["complete"])

    def test_folder_that_disappears(self):
        self.edit(lambda data: data.update(stage="completed"))
        gone = self.home / ".t3/worktrees/x"
        gone.mkdir(parents=True)
        self.block(f"scan = os.scandir\ndef scandir(path='.'):\n"
                   f"    if os.fspath(path) == {str(gone)!r}: raise FileNotFoundError(2, 'gone')\n    return scan(path)\n"
                   "os.scandir = scandir\n")
        self.assertEqual(self.found(), {str(self.worktree): "awaiting_qa"})

    def test_other_repositories(self):
        other = self.tmp / "other"
        self.git(self.tmp, "clone", "-q", str(self.repo), str(other))
        place = self.home / ".t3/worktrees/other/one"
        place.parent.mkdir(parents=True)
        self.git(other, "worktree", "add", "-q", "-b", "feat/x", str(place))
        self.state("init", cwd=place)
        self.edit(lambda data: data.update(stage="completed"), cwd=place)
        # The group of a task can belong to another repository.
        self.group({"settled": False}, common=other / ".git")
        self.assertEqual(self.found(), {str(place): "awaiting_qa", str(self.worktree): "awaiting_qa"})
        self.assertEqual(self.found(self.audit(self.tmp)), self.found())
        (other / ".git" / group_store.GROUPS_DIR_NAME / "groups/g.json").write_text("{")
        report = self.audit(self.tmp)
        self.assertEqual((self.found(report), len(report["notes"])), ({str(place): "awaiting_qa"}, 1))
        self.group({"settled": False}, common=other / ".git")
        self.git(self.repo, "worktree", "remove", "--force", str(self.worktree))
        self.worktree.mkdir()
        self.assertIn(str(self.worktree), self.found(self.audit(self.tmp)))

    def test_external_folders(self):
        folder = self.home / "Library/Developer/Xcode/DerivedData"
        for name, changed in (("a", 86_400), ("b", 2 * 86_400), ("c", 3 * 86_400)):
            self.fill(folder / name / "file")
            os.utime(folder / name, (changed, changed))
        self.fill(self.system / "Library/Developer/CoreSimulator/Profiles/Runtimes/r")
        os.symlink(folder, self.home / ".claude")
        report = self.audit()
        rows = self.found(report, category="external")
        self.assertEqual({item["path"]: (item["entryCount"], item["oldestModifiedAt"], item["complete"]) for item in rows}
                         [str(folder)], (3, "1970-01-02T00:00:00Z", True))
        self.assertEqual((len(rows), rows[0]["newestModifiedAt"]), (2, "1970-01-04T00:00:00Z"))
        self.assertEqual((report["totals"]["allocatedBytes"], report["complete"]), (0, True))
        self.assertEqual(report["totals"]["externalBytes"], sum(item["allocatedBytes"] for item in rows))
        self.assertTrue(any("symlink" in note for note in report["notes"]))

    def test_time_is_shared(self):
        self.edit(lambda data: data.update(stage="completed"))
        big = self.home / "Library/Developer/Xcode/DerivedData"
        big.mkdir(parents=True)
        self.block(f"""
real = os.scandir
def scandir(path):
    if str(path).startswith({str(big)!r}):
        time.sleep(60)
    return real(path)
os.scandir = scandir
""")
        started = time.monotonic()
        report = self.audit()
        self.assertLess(time.monotonic() - started, scan.TOTAL_SECONDS + 2)
        self.assertTrue(self.found(report, category="awaiting_qa")[0]["complete"])
        self.assertEqual((report["complete"], report["totals"]["partial"]), (False, True))
        self.assertFalse(self.found(report, category="external")[0]["complete"])

    def test_command_changes_nothing(self):
        self.flow("build-root", "--platform", "ios", "--role", "derived-data")
        self.edit(lambda data: data.update(stage="completed"))
        self.group({"settled": False})

        def tree():
            return {str(path): (info.st_mode, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
                    for path in self.tmp.rglob("*") for info in [path.lstat()]}

        before = tree()
        options = "disk-audit", "--system-root", str(self.system)
        report = json.loads(self.flow(*options, "--json").stdout)
        text = self.flow(*options, cwd=self.home).stdout
        self.assertEqual(tree(), before)
        self.assertEqual(sorted(report), ["complete", "limits", "notes", "overlaps", "rows", "totals", "version"])
        self.assertIn("Finished tasks without a finished cleanup", self.flow(*options).stdout)
        self.assertIn("Active build outputs", text)


if __name__ == "__main__":
    unittest.main()
