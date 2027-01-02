"""Exercise lock contention and atomic or immutable publication through real files."""
from itertools import count
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from communication import group_store, store
from communication.contracts import digest
from home_isolation import isolate_home
from platform_compat import (
    LockBusyError,
    acquire_file_lock,
    atomic_replace,
    atomic_write_bytes,
    ensure_private_dir,
    publish_immutable_bytes,
    release_file_lock,
)
from platform_compat import locks


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, delay):
        self.now += delay


class PlatformLocks(unittest.TestCase):
    def setUp(self):
        self.home = isolate_home(self)

    def repo(self):
        repo = self.home / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True, timeout=10)
        return repo

    def child(self, script, *args):
        proc = subprocess.Popen(
            [sys.executable, "-B", "-c", script, *map(str, args)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

        def clean():
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=10)

        self.addCleanup(clean)
        return proc

    def wait_for_file(self, file, proc):
        until = time.monotonic() + 10
        while not file.exists() and proc.poll() is None and time.monotonic() < until:
            time.sleep(0.01)
        if proc.poll() is not None:
            _, stderr = proc.communicate(timeout=10)
            self.fail(f"Child exited before holding the file: {stderr.decode('utf-8', errors='replace')}")
        self.assertTrue(file.exists(), "Child did not start holding the file")

    def test_windows_checked_reader_and_atomic_replace_retry_exhaustion(self):
        private_dir = self.home / "locked"
        ensure_private_dir(private_dir, create=True)
        destination = private_dir / "record"
        source = private_dir / "pending"
        def seed(path, payload):
            if sys.platform == "win32":
                atomic_write_bytes(path, payload)
            else:
                path.write_bytes(payload)
                path.chmod(0o600)

        seed(destination, b"original")
        for winerror in (5, 32):
            with self.subTest(winerror=winerror):
                clock = Clock()
                calls = []

                def replace(src, dst):
                    calls.append(clock.now)
                    if clock.now < 0.05:
                        error = PermissionError("transient Windows sharing failure")
                        error.winerror = winerror
                        raise error
                    os.replace(src, dst)

                seed(source, b"next")
                # Force the retry policy only. Real kernel sharing behavior is covered below.
                with patch.object(locks, "is_windows", return_value=True, create=True):
                    atomic_replace(source, destination, timeout=0.3, monotonic=clock.monotonic,
                                   sleep=clock.sleep, replace_fn=replace)
                self.assertGreater(len(calls), 1)
                self.assertLessEqual(clock.now, 0.3)
                self.assertEqual(destination.read_bytes(), b"next")

        for timeout in (0.15, 7.0):
            with self.subTest(timeout=timeout):
                clock = Clock()
                attempts = []

                def blocked(src, dst):
                    attempts.append(clock.now)
                    self.assertEqual(Path(src).read_bytes(), b"unpublished")
                    error = PermissionError("persistent Windows sharing failure")
                    error.winerror = 32
                    raise error

                with patch.object(locks, "is_windows", return_value=True, create=True):
                    with self.assertRaisesRegex(PermissionError, "persistent"):
                        atomic_write_bytes(destination, b"unpublished", private=False, timeout=timeout,
                                           monotonic=clock.monotonic, sleep=clock.sleep, replace_fn=blocked)
                cap = min(1.0, timeout)
                self.assertGreater(len(attempts), 1)
                self.assertAlmostEqual(clock.now, cap)
                self.assertEqual(destination.read_bytes(), b"next")
                self.assertEqual(list(private_dir.iterdir()), [destination])

    def test_windows_case_distinct_command_id_fails_closed(self):
        repo = self.repo()
        group_store.ensure_private_dir(group_store.groups_root(repo), create=True)
        path = group_store.command_file_path(repo, "g1", "CmdA")
        other = group_store.command_file_path(repo, "g1", "cmda")
        self.assertEqual(path.name, "g1-CmdA.json")
        self.assertEqual(other.name, "g1-cmda.json")
        target = "refs/heads/main"
        record = dict(version=1, groupId="g1", groupScopeId="group-g1", leadThreadId="lead",
                      targetRef=target, project="p1", epoch=1, status="active")
        with group_store.group_transaction(repo, target) as group:
            group.update(record)

        envelope = {"command": {"commandId": "CmdA"}, "payload": {"task": "original"}}
        original = group_store.publish_immutable_json(path, envelope)
        raw = path.read_bytes()
        self.assertEqual(original, digest(envelope))
        self.assertEqual(group_store.publish_immutable_json(path, envelope), original)
        with self.assertRaisesRegex(ValueError, "immutable command payload conflict"):
            group_store.publish_immutable_json(path, dict(envelope, payload={"task": "changed"}))

        # On a case-sensitive volume, make the two spellings share a destination
        # to exercise the same existing-file conflict path.
        if not other.exists():
            os.link(path, other)
        before = group_store.scan_groups(repo)
        with self.assertRaisesRegex(ValueError, "immutable command payload conflict"):
            with group_store.group_transaction(repo, target) as group:
                group_store.publish_immutable_json(other, dict(envelope, command={"commandId": "cmda"}))
                group["status"] = "changed"
        self.assertEqual(group_store.scan_groups(repo), before)
        self.assertEqual(path.read_bytes(), raw)
        # Exercise the frozen create-only contract even on volumes where the
        # existing POSIX group writer already rejects the conflicting digest.
        self.assertFalse(publish_immutable_bytes(other, b"cannot replace", anchor=path.parent))
        self.assertEqual(path.read_bytes(), raw)

    def test_live_shared_exclusive_contention_and_holder_exit(self):
        repo = self.repo()
        with store.transaction(repo, "lead", "task") as record:
            record.update(version=1, coordinator="lead", task="task")
        lock, = (repo / ".git" / "t3-flow-v1").glob("*.lock")
        ready = self.home / "ready"
        proc = self.child(
            "import sys\n"
            "from pathlib import Path\n"
            "from platform_compat import acquire_file_lock\n"
            "with open(sys.argv[1], 'r+b') as handle:\n"
            "    acquire_file_lock(handle, exclusive=False)\n"
            "    Path(sys.argv[2]).touch()\n"
            "    sys.stdin.buffer.read(1)\n",
            lock, ready,
        )
        self.wait_for_file(ready, proc)
        with lock.open("r+b") as handle:
            group_store.wait_flock(handle, "task", write=False, timeout=0.2)
            release_file_lock(handle)
            with self.assertRaises(LockBusyError):
                acquire_file_lock(handle, blocking=False)
            with self.assertRaises(ValueError) as busy:
                group_store.wait_flock(handle, "task", timeout=0)
            self.assertTrue(getattr(busy.exception, "is_lock_busy", False))

        with patch.object(store, "time") as mocked_time:
            mocked_time.monotonic.side_effect = count(0, 6)
            with self.assertRaises(store.Busy):
                with store.transaction(repo, "lead", "task"):
                    self.fail("The shared holder must block this writer")
        proc.communicate(input=b"x", timeout=10)
        self.assertEqual(proc.returncode, 0)
        with lock.open("r+b") as handle:
            acquire_file_lock(handle, blocking=False)
            release_file_lock(handle)
        self.assertEqual(group_store.LOCK_RANKS, {
            "workflow_state": -1, "project_enable": 0, "autonomous_session": 1,
            "repo_groups": 2, "group": 3, "task": 4, "standing_rules": 5,
            "cleanup_receipt": 6, "continuation_receipt": 6, "wake_ack": 6, "hook_state": 6,
            "kenotex_binding": 6, "confirm_receipts": 6, "wip_registry": 6, "standard_evidence": 7,
        })

    @unittest.skipUnless(sys.platform == "win32", "Windows kernel delete sharing")
    def test_native_checked_readers_concurrent_with_writers_and_blocking_reader(self):
        repo = self.repo()
        target = "refs/heads/main"
        group_store.ensure_private_dir(group_store.groups_root(repo), create=True)
        with store.transaction(repo, "lead", "task") as flow:
            flow.update(version=1, coordinator="lead", task="task", sequence=0)
        with group_store.group_transaction(repo, target) as group:
            group.update(version=1, groupId="g1", groupScopeId="group-g1", targetRef=target,
                         leadThreadId="lead", project="p1", epoch=1, sequence=0)
        ready = self.home / "reader-ready"
        stop = self.home / "reader-stop"
        proc = self.child(
            "import sys\n"
            "from pathlib import Path\n"
            "from communication import store, group_store\n"
            "repo, ready, stop = map(Path, sys.argv[1:])\n"
            "while not stop.exists():\n"
            "    assert isinstance(store.peek(repo, 'lead', 'task')['sequence'], int)\n"
            "    assert isinstance(group_store.scan_groups(repo)[0]['sequence'], int)\n"
            "    if not ready.exists(): ready.touch()\n",
            repo, ready, stop,
        )
        self.wait_for_file(ready, proc)
        for sequence in range(1, 16):
            with store.transaction(repo, "lead", "task") as flow:
                flow["sequence"] = sequence
            with group_store.group_transaction(repo, target) as group:
                group["sequence"] = sequence
        stop.touch()
        _, stderr = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, stderr)

        destination, = (repo / ".git" / "t3-flow-v1").glob("*.json")
        before = destination.read_bytes()
        files = set(destination.parent.iterdir())
        ready = self.home / "blocking-reader-ready"
        holder = self.child(
            "import sys\n"
            "from pathlib import Path\n"
            "with open(sys.argv[1], 'rb'):\n"
            "    Path(sys.argv[2]).touch()\n"
            "    sys.stdin.buffer.read(1)\n",
            destination, ready,
        )
        self.wait_for_file(ready, holder)
        with self.assertRaises(PermissionError):
            atomic_write_bytes(destination, b"failed write", timeout=0.2)
        self.assertEqual(destination.read_bytes(), before)
        self.assertEqual(set(destination.parent.iterdir()), files)
        holder.communicate(input=b"x", timeout=10)
        with store.transaction(repo, "lead", "task") as flow:
            flow["sequence"] = 16
        self.assertEqual(store.peek(repo, "lead", "task")["sequence"], 16)
