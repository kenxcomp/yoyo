"""Test native Git paths, command classification, and core state boundaries."""
from concurrent.futures import ThreadPoolExecutor
from itertools import count
import os
from pathlib import Path
import subprocess
from threading import Event
import unittest
from unittest.mock import Mock, patch

from communication import group_store, state, store
from home_isolation import isolate_home
from platform_compat import GRACEFUL_SIGNAL, windows_unverified_run_guidance
from policy import heavy_build, invocation_error, pause_fence, process_identity as identity, stale_run, test_gate


class PlatformCore(unittest.TestCase):
    def setUp(self):
        self.home = isolate_home(self)

    def git(self, cwd, *args):
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, encoding="utf-8", timeout=15,
        ).stdout.strip()

    def repo(self, name="repo"):
        path = self.home / name
        self.git(self.home, "init", "-q", str(path))
        return path

    def test_windows_non_ascii_worktree_utf8_git_decoding(self):
        repo = self.repo("源-repo")
        self.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--allow-empty", "-qm", "seed")
        child = self.home / "测试-worktree"
        self.git(repo, "worktree", "add", "-q", "-b", "child", str(child))
        real_popen = subprocess.Popen

        def legacy_locale(command, *args, **kwargs):
            if isinstance(command, (list, tuple)) and kwargs.get("text") and not kwargs.get("encoding"):
                kwargs["encoding"] = "cp1252"
            return real_popen(command, *args, **kwargs)

        # Git still runs against real paths. Model a non-UTF-8 host where a
        # caller that leaves decoding to the locale would corrupt the path.
        with patch.object(subprocess, "Popen", side_effect=legacy_locale):
            with self.subTest(entry="state.common"):
                self.assertEqual(state.common(child), repo / ".git")
            with self.subTest(entry="state.git"):
                self.assertEqual(Path(state.git(child, "rev-parse", "--show-toplevel")), child)
            with self.subTest(entry="stale_run.Gate"):
                gate = stale_run.Gate(child, 8)
                self.assertEqual(gate.worktree, child)
                self.assertEqual(gate.git_dir, repo / ".git" / "worktrees" / child.name)
            with self.subTest(entry="test_gate._run_limited"):
                result = test_gate._run_limited(
                    ["git", "rev-parse", "--show-toplevel"], cwd=child, env=dict(os.environ), seconds=8,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(Path(result.stdout.strip()), child)

    def test_windows_classifier_and_runner_normalization(self):
        policy = test_gate.DEFAULT_POLICY
        cases = (
            (r"C:\Python312\python.exe", "python", ["-m", "pytest", "tests/test_a.py"], "pytest"),
            (r"C:\Tools\pytest.exe", "pytest", ["tests/test_a.py"], "pytest"),
            (r"C:\Tools\pytest.cmd", "pytest", ["tests/test_a.py"], "pytest"),
            (r"C:\Tools\pytest.bat", "pytest", ["tests/test_a.py"], "pytest"),
            (r"C:\Program Files\Python312\python.exe", "python", ["-m", "pytest"], "pytest"),
            (r"C:\Xcode\xcodebuild.exe", "xcodebuild", ["archive", "-scheme", "Demo"], None),
        )
        for executable, bare, args, runner in cases:
            tokens, posix_tokens = [executable, *args], [bare, *args]
            windows = " ".join([f'"{executable}"' if " " in executable else executable, *args])
            posix = " ".join(posix_tokens)
            for check in (test_gate.classify_segment, test_gate.decide_segment, heavy_build.recognize):
                with self.subTest(executable=executable, check=check.__name__):
                    self.assertEqual(check(windows, tokens, policy), check(posix, posix_tokens, policy))
            if runner:
                with self.subTest(executable=executable, check="runner argv"):
                    self.assertEqual(invocation_error.detect_runner(exec_argv=tokens), runner)
                with self.subTest(executable=executable, check="runner string"):
                    self.assertEqual(invocation_error.detect_runner(command=windows), runner)

        for exe in ("python", r"C:\Python312\python.exe"):
            payload = "open('t3-workflow-state.json', 'w')"
            with self.subTest(executable=exe, check="state mutation"):
                self.assertTrue(test_gate._segment_mutates_state_file(
                    f'{exe} -c "{payload}"', [exe, "-c", payload],
                ))

    def test_posix_signal_and_lock_seams_preserved(self):
        repo = self.repo()
        directory = state.common(repo)
        with self.subTest(seam="read-only scans"):
            self.assertEqual(store.read(repo, "lead", "task"), {})
            self.assertEqual(group_store.scan_groups(repo), [])
            self.assertFalse((directory / "t3-flow-v1").exists())
            self.assertFalse(group_store.groups_root(repo).exists())

        with store.transaction(repo, "lead", "task") as run:
            run.update(version=1, coordinator="lead", task="task")
        self.assertEqual(store.read(repo, "lead", "task")["task"], "task")
        target = "refs/heads/main"
        group_store.ensure_private_dir(group_store.groups_root(repo), create=True)
        with group_store.group_transaction(repo, target) as group:
            group.update(version=1, groupId="g1", groupScopeId="group-g1", targetRef=target,
                         leadThreadId="lead", project="p1", epoch=1)
        group_dir = group_store.groups_dir(repo)
        json_path, = group_dir.glob("*.json")
        lock_path = json_path.with_suffix(".lock")
        lock_path.unlink()
        self.assertEqual(group_store.scan_groups(repo)[0]["groupId"], "g1")
        self.assertFalse(lock_path.exists())

        ready, release = Event(), Event()

        def hold_transaction():
            with store.transaction(repo, "lead", "task"):
                ready.set()
                if not release.wait(8):
                    raise TimeoutError("The other transaction did not finish")

        with self.subTest(seam="module-level store.time"), ThreadPoolExecutor(max_workers=1) as executor:
            holding = executor.submit(hold_transaction)
            try:
                self.assertTrue(ready.wait(8), "The first transaction never acquired the lock")
                with patch.object(store, "time") as clock:
                    clock.monotonic.side_effect = count(0, 6)
                    with self.assertRaises(store.Busy):
                        with store.transaction(repo, "lead", "task"):
                            self.fail("A second writer entered a locked transaction")
                    clock.monotonic.assert_called()
            finally:
                release.set()
                holding.result(timeout=8)

        with self.subTest(seam="marked abort reaches signal_group"):
            marking = dict(runId="run-1", pid=501, pgid=502, watch={"termination": {"phase": "incomplete"}})
            live = identity.Observation(identity.OWNED_LIVE, False, (), "verified live group")
            ended = identity.Observation(identity.PROVEN_GONE, False, (), "verified group ended", group_ended=True)
            gate = Mock()
            gate.read.return_value = {"activeRun": marking}
            gate.observe.side_effect = [live, ended]
            gate.remaining.return_value = 5.0
            gate.deadline = 5.0
            gate.write.return_value = True
            gate.system.monotonic.return_value = 0.0
            with patch.object(stale_run, "Gate", return_value=gate), patch.object(
                identity, "signal_group", return_value=ended
            ) as signal_group:
                result = stale_run.cancel_run(repo, "run-1", stale_run.OPERATOR_ABORT)
            self.assertEqual(result["status"], stale_run.SETTLED)
            signal_group.assert_called_once()
            self.assertEqual(signal_group.call_args.args[:2], (marking, GRACEFUL_SIGNAL))

        with self.subTest(seam="unknown pause holder"):
            system = Mock()
            system.own_pid.return_value = 100
            system.own_uid.return_value = 1000
            system.snapshot.return_value = {
                100: identity.Process(1, 100, 1000, "S"),
                200: identity.Process(1, 200, None, "S"),
            }
            system.start_identity.return_value = None
            system.is_absent.return_value = False
            self.assertTrue(pause_fence._is_held_by_another(dict(holderPid=200, holderStart="start"), system, 1.0))

        with self.subTest(seam="native Windows diagnostic"):
            guidance = windows_unverified_run_guidance(501, 502).lower()
            for token in ("get-process", "tasklist", "session", "501"):
                self.assertIn(token, guidance)
