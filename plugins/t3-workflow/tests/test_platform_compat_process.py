"""Exercise Windows observation, timeout escalation and contained launch contracts."""
from copy import deepcopy
import errno
import io
from itertools import product
import os
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from home_isolation import isolate_home
from platform_compat import (
    FORCE_SIGNAL,
    GRACEFUL_SIGNAL,
    WindowsObserveFacts,
    build_windows_command_line,
    evaluate_windows_observation,
    is_apple_tooling_supported,
    is_broken_pipe_error,
    resolve_windows_executable,
)
from policy import invocation_error, process_identity as identity, stale_run, test_gate


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class ProcessContracts(unittest.TestCase):
    def test_pre_attachment_claim_and_vanished_job_recovery(self):
        gone, live, unknown = identity.PROVEN_GONE, identity.OWNED_LIVE, identity.UNKNOWN
        absent = {"gone", "reused"}
        states = ("gone", "reused", "living", "unknown")
        jobs = ("open", "not_found", "access_denied", "invalid")
        cases = (
            (1, lambda f: f.is_pre_attachment and f.runner_state in absent, gone, True, False),
            (2, lambda f: f.is_pre_attachment, unknown, True, True),
            (3, lambda f: f.job_lookup == "open" and f.job_owner_ok and not f.caller_overlap
             and f.job_non_empty, live, False, False),
            (4, lambda f: f.job_lookup == "open" and f.job_owner_ok and not f.caller_overlap
             and f.runner_state in absent, gone, True, False),
            (5, lambda f: f.job_lookup == "open" and f.job_owner_ok and not f.caller_overlap,
             unknown, True, True),
            (6, lambda f: f.job_lookup == "not_found" and f.same_session and not f.caller_overlap
             and f.runner_state in absent and f.leader_state in absent, gone, True, False),
            (7, lambda f: f.job_lookup == "not_found" and f.same_session and not f.caller_overlap,
             unknown, None, True),
            (8, lambda f: True, unknown, False, False),
        )
        # Include all runner/leader pairings and all flags, even when a higher-priority
        # rule makes the lower-priority flags irrelevant.
        failures = {}
        exercised = set()
        bits = (False, True)
        for args in product(bits, jobs, bits, bits, bits, bits, states, states):
            facts = WindowsObserveFacts(*args)
            rule, _, status, ended, pending = next(case for case in cases if case[1](facts))
            exercised.add(rule)
            actual_status, reused, actual_ended, actual_pending, reason = evaluate_windows_observation(facts)
            if ended is None:
                ended = facts.leader_state in absent
            actual = (actual_status, actual_ended, actual_pending)
            expected = (status, ended, pending)
            should_reuse = facts.runner_state == "reused" or (rule == 6 and facts.leader_state == "reused")
            if actual != expected or (rule in (1, 6) and reused != should_reuse):
                failures.setdefault(rule, (facts, actual, expected, reused, should_reuse, reason))
        self.assertEqual(exercised, set(range(1, 9)))
        self.assertFalse(failures, f"First mismatch per priority rule: {failures}")

    def test_unmanaged_windows_timeout_unavailable_ctrl_break_skips_graceful_wait(self):
        live = identity.Observation(identity.OWNED_LIVE, False, (), "verified job")
        unknown = identity.Observation(identity.UNKNOWN, False, (), "no verified ownership")
        ended = identity.Observation(identity.PROVEN_GONE, False, (), "empty job", group_ended=True)
        run = {"pid": 500, "pgid": 501}
        cases = (
            ("unavailable", None, 0, ["SIGKILL"]),
            ("not_attempted", None, stale_run.TERM_SECONDS, ["SIGKILL"]),
            ("delivered", None, stale_run.TERM_SECONDS, ["SIGTERM", "SIGKILL"]),
            ("unmanaged", False, 0, ["SIGKILL"]),
            ("unmanaged", True, stale_run.TERM_SECONDS, ["SIGTERM", "SIGKILL"]),
            ("unmanaged", None, stale_run.TERM_SECONDS, ["SIGTERM", "SIGKILL"]),
        )
        for delivery, forward_result, wait, expected in cases:
            with self.subTest(delivery=delivery, forward_result=forward_result):
                clock = Clock()
                gate = stale_run.Limit(10.0, clock)
                calls, sent, grace_polls = [], [], []
                force_attempted = False

                def observe(observed_run, members):
                    if force_attempted:
                        return ended
                    grace_polls.append(clock.now)
                    return unknown if delivery in ("unmanaged", "not_attempted") else live

                gate.observe = Mock(side_effect=observe)
                forward = Mock(return_value=forward_result)

                def signal_group(received_run, signum, *, on_delivery=None, **kwargs):
                    nonlocal force_attempted
                    self.assertIs(received_run, run)
                    self.assertTrue(callable(on_delivery), "signal_group must receive the delivery callback")
                    calls.append((signum, clock.now))
                    if signum == FORCE_SIGNAL:
                        force_attempted = True
                        on_delivery("delivered")
                        return live
                    if delivery == "unmanaged":
                        on_delivery("not_attempted")
                        return unknown
                    on_delivery(delivery)
                    return unknown if delivery == "not_attempted" else live

                with patch.object(identity, "signal_group", side_effect=signal_group):
                    observation, _ = stale_run.end_group(
                        gate, run, (), sent, own_child=forward if delivery == "unmanaged" else None,
                    )
                self.assertTrue(observation.group_ended)
                self.assertEqual([signum for signum, _ in calls], [GRACEFUL_SIGNAL, FORCE_SIGNAL])
                self.assertAlmostEqual(calls[1][1], wait, delta=stale_run.POLL_SECONDS)
                self.assertEqual(bool(grace_polls), bool(wait))
                self.assertEqual(sent, expected)
                self.assertEqual(stale_run.outcome_of(sent), stale_run.KILLED)
                if delivery == "unmanaged":
                    forward.assert_called_once_with(GRACEFUL_SIGNAL)
                else:
                    forward.assert_not_called()

    def test_timeout_incomplete_marker_and_post_close_recovery(self):
        frozen = dict(status="wall-timeout", activityAtTrigger="silent", progressAfterLastLockWait=False,
                      elapsedMs=100, quietMs=100, lockWaitProtectedMs=0, triggeredAt="2027-01-02T00:00:00Z")
        snapshot = dict(quietTimeoutSeconds=10, wallTimeoutSeconds=20, quietSource="policy", wallSource="policy")
        watch = Mock()
        watch.freeze.return_value = frozen
        watch.snapshot.return_value = snapshot
        watch.remaining.return_value = 0.0
        live = identity.Observation(identity.OWNED_LIVE, False, (), "job has a live descendant")
        gone = identity.Observation(identity.PROVEN_GONE, False, (), "job has ended", group_ended=True)
        system = Mock()
        system.monotonic.return_value = 0
        system.start_identity.return_value = "runner"
        system.is_absent.return_value = False
        system.is_run_absent.return_value = False
        system.group_rows.return_value = []
        system.run_group_rows.return_value = []

        launch = Mock()
        launch.proc.pid = 502
        launch.wait.return_value = 259
        for leader_exited, job_empty in ((False, False), (True, False), (True, True)):
            with self.subTest(leader_exited=leader_exited, job_empty=job_empty):
                launch.reset_mock()
                launch.has_ended.return_value = leader_exited
                launch.is_job_empty.return_value = job_empty
                # Test the held launch independently of the identity fallback.
                with patch.object(identity, "child_group_identity", return_value="group"), patch.object(
                    identity, "observe", return_value=live
                ), patch.object(stale_run, "end_group", return_value=(live, ())):
                    result = test_gate.end_timed_out_run(launch, watch, system=system)
                self.assertEqual(launch.wait.called, leader_exited)
                self.assertEqual(result.group_ended, leader_exited and job_empty)

        termination = dict(frozen, phase="terminating", evidenceKind=test_gate.VERIFICATION, planningBaseline=False)
        incomplete = test_gate.TimeoutEnd(termination, snapshot, False, "incomplete", [], [], True, False)
        for on_deadline in (False, True):
            with self.subTest(tee_timeout=on_deadline):
                calls = []
                launch.has_ended.return_value = not on_deadline

                def end(held):
                    self.assertIs(held, launch)
                    calls.append("on_timeout")
                    return incomplete

                def wait():
                    calls.append("wait")
                    return 259

                launch.wait.side_effect = wait
                launch.cleanup_after_exit.side_effect = lambda: calls.append("cleanup")
                thread = Mock()
                thread.join.side_effect = lambda *args, **kwargs: calls.append("join")
                with patch.object(invocation_error.threading, "Thread", return_value=thread):
                    tee = invocation_error._tee(
                        launch, time.monotonic(), "wrapper", None, lambda: calls.append("restore"),
                        (io.BytesIO(), io.BytesIO()), watch if on_deadline else None, end if on_deadline else None,
                    )
                self.assertEqual(calls, ["on_timeout" if on_deadline else "wait", "restore", "cleanup", "join", "join"])
                self.assertEqual(tee["exitCode"], 124 if on_deadline else 259)
                if on_deadline:
                    self.assertIs(tee["timeout"], incomplete)

        stored = test_gate.default_test_gate()
        stored["activeRun"] = dict(runId="run-1", headSha="head", treeHash="tree", commandSummary="test",
                                   suiteKey="suite", tier="task-full")
        gate = Mock()
        gate.system = system
        gate.deadline = 10.0

        def write(change, checkpoint):
            nonlocal stored
            candidate = deepcopy(stored)
            result = change(candidate)
            if result is not None:
                stored = candidate
            return result

        gate.read.side_effect = lambda: deepcopy(stored)
        gate.write.side_effect = write
        gate.observe.return_value = live
        with patch.object(stale_run, "Gate", return_value=gate):
            test_gate.settle_timed_out_run(None, "run-1", incomplete, "digest", system=system)
        self.assertEqual(stored["activeRun"]["watch"]["termination"]["phase"], "incomplete")
        self.assertFalse(stored.get("timedOutRuns"))
        self.assertEqual(stale_run.recover_marked_timeout(gate, "run-1", allow_signal=False)[0], stale_run.ALIVE)
        self.assertEqual(stored["activeRun"]["runId"], "run-1")
        gate.observe.return_value = gone
        self.assertEqual(stale_run.recover_marked_timeout(gate, "run-1", allow_signal=False)[0], stale_run.SETTLED)
        self.assertIsNone(stored["activeRun"])
        self.assertEqual(stored["pendingFailureDiagnosis"]["exitCode"], 124)


class NativeLaunch(unittest.TestCase):
    def setUp(self):
        self.home = isolate_home(self)

    def test_windows_startupinfoex_hstdinput_duplication_and_nul_fallback(self):
        tools = self.home / "bin"
        tools.mkdir()
        env = dict(os.environ, PATH="bin", PATHEXT=".EXE;.CMD;.BAT")
        for filename in ("wrapper.CMD", "legacy.BAT"):
            path = tools / filename
            path.write_bytes(b"")
            for command in (f"./bin/{filename}", path.stem):
                with self.subTest(command=command):
                    with self.assertRaisesRegex(OSError, r"(?i)native executable|python\.exe") as exc:
                        resolve_windows_executable([command], cwd=self.home, env=env)
                    self.assertNotIsInstance(exc.exception, (FileNotFoundError, PermissionError))
                    result = invocation_error._spawn_failure(exc.exception, time.monotonic(), "wrapper", io.StringIO())
                    self.assertEqual(result["spawnFailureKind"], "exec-os-error")
        with self.subTest(case="native executable via relative PATH"):
            executable = tools / "tool.EXE"
            executable.write_bytes(b"")
            resolved = resolve_windows_executable(["tool"], cwd=self.home, env=env)
            self.assertEqual(os.path.normcase(os.fspath(resolved)), os.path.normcase(str(executable)))
        with self.subTest(case="missing program"):
            with self.assertRaises(FileNotFoundError) as exc:
                resolve_windows_executable(["does-not-exist"], cwd=self.home, env=env)
            result = invocation_error._spawn_failure(exc.exception, time.monotonic(), "wrapper", io.StringIO())
            self.assertEqual(result["spawnFailureKind"], "exec-not-found")

        argv = [r"C:\Program Files\Python\python.exe", "测试", "embedded \"quote\"", "folder with spaces\\", ""]
        with self.subTest(case="CRT quoting"):
            self.assertEqual(build_windows_command_line(argv), subprocess.list2cmdline(argv))
        with self.subTest(case="Apple tools"):
            self.assertEqual(is_apple_tooling_supported(), sys.platform == "darwin")
        for error_number, windows_error, expected in (
            (errno.EPIPE, None, True), (None, 109, True), (None, 232, True),
            (errno.EINVAL, None, False), (errno.EACCES, None, False),
        ):
            with self.subTest(errno=error_number, winerror=windows_error):
                problem = OSError(error_number, "pipe test")
                if windows_error is not None:
                    problem.winerror = windows_error
                self.assertEqual(is_broken_pipe_error(problem), expected)
        self.assertTrue(is_broken_pipe_error(BrokenPipeError()))
        self.assertTrue(is_broken_pipe_error(OSError(errno.EINVAL, "closed"), closed_pipe_context=True))

    @unittest.skipUnless(sys.platform == "win32", "Windows STARTUPINFOEX handle inheritance")
    def test_native_stdin_duplication_and_nul_preserve_exit_code_259(self):
        import ctypes
        from ctypes import wintypes
        import msvcrt

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        get_handle = kernel.GetStdHandle
        get_handle.argtypes = [wintypes.DWORD]
        get_handle.restype = wintypes.HANDLE
        set_handle = kernel.SetStdHandle
        set_handle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
        set_handle.restype = wintypes.BOOL
        stdin = 0xFFFFFFF6  # DWORD representation of STD_INPUT_HANDLE.
        saved = get_handle(stdin)
        source = self.home / "input"
        source.write_bytes(b"parent input")
        with source.open("rb") as file:
            handle = msvcrt.get_osfhandle(file.fileno())
            self.assertFalse(os.get_handle_inheritable(handle))
            try:
                for std_handle, expected in ((handle, b"parent input"), (None, b"")):
                    with self.subTest(stdin=std_handle is not None):
                        self.assertTrue(set_handle(stdin, std_handle))
                        out, err = io.BytesIO(), io.StringIO()
                        err.buffer = io.BytesIO()
                        result = invocation_error.run_managed_with_tee(
                            [sys.executable, "-B", "-c",
                             "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); sys.exit(259)"],
                            cwd=self.home, env=dict(os.environ), streams=(out, err),
                        )
                        diagnostic = err.getvalue() + err.buffer.getvalue().decode("utf-8", "replace")
                        self.assertEqual(result["exitCode"], 259, diagnostic)
                        self.assertEqual(out.getvalue(), expected)
                        self.assertFalse(os.get_handle_inheritable(handle))
            finally:
                self.assertTrue(set_handle(stdin, saved))

    @unittest.skipUnless(sys.platform == "win32", "Windows Job Object accounting")
    def test_native_job_is_nonempty_after_leader_exit_until_cleanup(self):
        from platform_compat._win32_launch import WindowsLaunch

        launch = WindowsLaunch(
            [sys.executable, "-B", "-c",
             "import subprocess, sys; subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(30)'])"],
            cwd=self.home, env=dict(os.environ),
        )
        try:
            launch.start()
            self.assertTrue(launch.has_ended(8))
            self.assertEqual(launch.wait(), 0)
            self.assertFalse(launch.is_job_empty())
            launch.cleanup_after_exit()
        finally:
            launch.close()
