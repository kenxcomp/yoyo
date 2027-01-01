"""Exercise run timeouts through the gate, workflow state, and pause entrypoints."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
sys.path[:0] = [str(TESTS), str(ROOT)]

from communication.state import project_key
from home_isolation import isolate_home


GATE = ROOT / "scripts/t3-test-gate.py"
STATE = ROOT / "scripts/t3-workflow-state.sh"
TIMEOUT_PREFIX = "[T3_TEST_GATE_TIMEOUT] "
HEARTBEAT = "[xcodebuild-guard] waiting for build slot (max=1, waited=0s; held by: pid=123)"
BURST_BYTES = 2 * 1024 * 1024


class GateFixture(unittest.TestCase):
    def setUp(self):
        home = isolate_home(self)
        self.tmp = home
        self.repo = home / "repo"
        self.repo.mkdir()
        self.policy = home / "test-policy.json"
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith("GIT_") and key not in (
                        "T3_TEST_GATE_QUIET_TIMEOUT", "T3_TEST_GATE_WALL_TIMEOUT")}
        self.env.update(T3_TEST_POLICY_CONFIG=str(self.policy), T3_WORKFLOW_METRICS="0",
                        PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "timeouts@example.invalid")
        self.git("config", "user.name", "Timeout Tests")
        (self.repo / "README").touch()
        self.state = self.repo / ".git/t3-workflow-state.json"

    def run_cli(self, args, *, cwd=None, input_text=None, text=True):
        return subprocess.run(args, cwd=cwd or self.repo, env=self.env, input=input_text,
                              capture_output=True, text=text, timeout=25)

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def git(self, *args):
        return self.ok(self.run_cli(["git", *args])).strip()

    def wf(self, *args, input_text=None):
        return self.run_cli(["bash", STATE, *args], input_text=input_text)

    def tg(self, *args, cwd=None, text=True):
        return self.run_cli([sys.executable, "-B", GATE, *args], cwd=cwd, text=text)

    def govern(self, *, base_policy=None, stage="stage2-implementing"):
        if base_policy is not None:
            self.repo_policy(**base_policy)
        self.git("add", ".")
        self.git("commit", "-qm", "Fixture base")
        base_sha = self.git("rev-parse", "HEAD")
        self.git("checkout", "-qb", "feat/timeouts")
        self.project = project_key(self.repo)
        metadata = {
            "taskTitle": "Run timeout fixture", "targetBranch": "main", "baseRef": "main",
            "expectedBaseSha": base_sha, "planDocRef": "docs/plan.md", "hasTrellis": False,
            "workflowTier": "tdd", "implementationAuthorized": True, "publishAuthorized": False,
            "coordinatorThreadId": "coord-timeouts", "taskThreadId": "task-timeouts",
            "modelConfig": {
                "HOST": {"providerInstanceId": "antigravity", "model": "gemini-4-neon"},
                "_routing": {"version": 1, "project": self.project,
                             "thread": "coord-timeouts", "task": "task-timeouts"},
            },
        }
        self.ok(self.wf("init", input_text=json.dumps({"stage": stage, "taskMeta": metadata})))

    def repo_policy(self, **policy):
        (self.repo / ".t3-test-policy.json").write_text(json.dumps({"v": 1, **policy}))

    def user_policy(self, **layers):
        self.policy.write_text(json.dumps({"v": 1, **layers}))

    def unlock(self):
        self.ok(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "Test fixture"))

    def status(self):
        return json.loads(self.ok(self.tg("status")))

    def stored_gate(self):
        return json.loads(self.state.read_text())["testGate"]

    def python_run(self, code, *payload_args, flags=(), **kwargs):
        return self.tg("run", *flags, "--", sys.executable, "-B", "-c", code, *payload_args, **kwargs)

    def start(self, args, **kwargs):
        process = subprocess.Popen(args, cwd=self.repo, env=self.env, start_new_session=True,
                                   stdin=subprocess.DEVNULL, **kwargs)
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()

    def runner(self, command, *, flags=(), **kwargs):
        return self.start([sys.executable, "-B", GATE, "run", *flags, "--", *command], **kwargs)

    def wait_for(self, condition, description, *, runner=None, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            if runner is not None and runner.poll() is not None:
                self.fail(f"Runner exited {runner.returncode} before {description}")
            time.sleep(0.025)
        self.fail(f"Timed out waiting for {description}")

    def assert_gone(self, *pids):
        def gone():
            output = self.run_cli(["ps", "-o", "stat=", "-p", ",".join(map(str, pids))]).stdout
            return all(row.strip().startswith("Z") for row in output.splitlines() if row.strip())

        self.wait_for(gone, f"processes {pids} to exit", seconds=4)

    @staticmethod
    def stop_ready_group(ready):
        if ready.exists():
            pgid, *members = map(int, ready.read_text().split())
            if pgid <= 1 or pgid == os.getpgrp():
                return
            for pid in members:
                try:
                    if os.getpgid(pid) == pgid:
                        os.killpg(pgid, signal.SIGKILL)
                        return
                except ProcessLookupError:
                    continue

    def timeout_report(self, result, status):
        self.assertEqual(result.returncode, 124, result.stderr[-5000:])
        lines = [line[len(TIMEOUT_PREFIX):] for line in result.stderr.splitlines()
                 if line.startswith(TIMEOUT_PREFIX)]
        self.assertEqual(len(lines), 1, result.stderr[-5000:])
        report = json.loads(lines[0])
        self.assertEqual(report["status"], status)
        return report

    def assert_settled(self, status, *, planning=False, external=False):
        snapshot = self.status()
        self.assertIsNone(snapshot["activeRun"])
        self.assertIsNone(snapshot["lease"])
        self.assertFalse(snapshot["leaseActive"])
        self.assertFalse(snapshot["verifiedFullRuns"])
        self.assertFalse(snapshot["buildRuns"])
        self.assertEqual(len(snapshot["timedOutRuns"]), 1)
        run = snapshot["timedOutRuns"][0]
        self.assertEqual(run["timeoutStatus"], status)
        self.assertIs(run["planningBaseline"], planning)
        pending = snapshot["pendingFailureDiagnosis"]
        if planning:
            self.assertIsNone(pending)
        else:
            self.assertIsNotNone(pending)
            self.assertEqual(pending["runId"], run["runId"])
            self.assertEqual(pending["timeoutStatus"], status)
            self.assertIs(pending["preExecUsageRejected"], False)
            self.assertIsNone(pending["spawnFailureKind"])
            self.assertEqual(pending["timeout"]["groupOutcome"], run["groupOutcome"])
            if external:
                self.assertNotIn("outputEvidenceDigest", pending)
            else:
                self.assertTrue(pending["outputEvidenceDigest"])
        return run, pending

    def diagnose(self, category, *args):
        return self.tg("record-failure-cause", "--category", category, "--summary", "Fixture diagnosis",
                       "--prevention", "Repeat under controlled conditions", *args)


class RunTimeouts(GateFixture):
    def check_quiet_timeout(self, *, managed):
        if managed:
            self.govern()
            self.unlock()
        result = self.python_run(
            "import os,time; print(os.getpid(), flush=True); "
            "os.write(1, b'old output\\n' * 400 + b'password=fakeStdoutSecret123\\n'); "
            "os.write(2, b'old output\\n' * 400 + b'token=fakeStderrSecret123\\n'); time.sleep(4)",
            flags=("--quiet-timeout", "1", "--wall-timeout", "30"),
        )
        report = self.timeout_report(result, "stalled")
        pid = int(result.stdout.splitlines()[0])
        self.assert_gone(pid)
        for stream, secret, label in (("stdout", "fakeStdoutSecret123", "password="),
                                      ("stderr", "fakeStderrSecret123", "token=")):
            tail = report[f"{stream}Tail"]
            self.assertLessEqual(len(tail.encode()), 2048)
            self.assertIn(label, tail)
            self.assertNotIn(secret, tail)
        processes = report["processes"]
        self.assertLessEqual(len(processes), 64)
        self.assertIn(pid, [row["pid"] for row in processes])
        for row in processes:
            self.assertEqual(row["pgid"], pid)
            self.assertNotIn("argv", row)
            self.assertTrue(row["comm"])
        if not managed:
            self.assertFalse(self.state.exists())
            return
        run, pending = self.assert_settled("stalled")
        rejected = self.diagnose("invocation-error", "--corrected-command", "echo corrected")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("INVOCATION_ERROR_EVIDENCE_REQUIRED", rejected.stderr)
        self.assertEqual(self.status()["pendingFailureDiagnosis"], pending)
        self.ok(self.diagnose("flaky-or-env"))
        history = self.stored_gate()["failureHistory"][-1]
        self.assertEqual(history["timeoutStatus"], "stalled")
        self.assertEqual(history["timeout"], pending["timeout"])
        self.assertEqual(self.status()["timedOutRuns"], [run])

    def test_managed_quiet_timeout_and_diagnosis(self):
        self.check_quiet_timeout(managed=True)

    def test_unmanaged_quiet_timeout(self):
        self.check_quiet_timeout(managed=False)

    def test_wall_timeout_despite_continuous_output(self):
        self.govern()
        self.unlock()
        result = self.python_run(
            "import os,time; print(os.getpid(), flush=True); "
            "exec('for _ in range(30):\\n print(\"progress\", flush=True)\\n time.sleep(.1)')",
            flags=("--quiet-timeout", "30", "--wall-timeout", "1"),
        )
        report = self.timeout_report(result, "timed_out")
        self.assertIn("progress", result.stdout)
        self.assertEqual(report["activityAtTrigger"], "running")
        self.assert_gone(int(result.stdout.splitlines()[0]))
        self.assert_settled("timed_out")

    def test_stage1_timeout_is_diagnostic_only(self):
        self.govern(stage="stage1-planning")
        self.ok(self.tg("grant-override", "--allow-planning-baseline", "--reason", "Planning fixture"))
        result = self.python_run("import time; time.sleep(4)", flags=("--quiet-timeout", "1"))
        self.timeout_report(result, "stalled")
        self.assert_settled("stalled", planning=True)

    def test_sigterm_handler_exiting_zero_does_not_verify(self):
        self.govern()
        self.unlock()
        result = self.python_run(
            "import signal,sys,time; signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); time.sleep(5)",
            flags=("--quiet-timeout", "1"),
        )
        self.timeout_report(result, "stalled")
        self.assert_settled("stalled")

    def test_sigkill_escalates_to_grandchild_without_harming_sibling(self):
        self.govern()
        self.unlock()
        sentinel = self.start([sys.executable, "-B", "-c", "import time; time.sleep(20)"])
        code = """
import os, signal, subprocess, sys, time
grandchild = subprocess.Popen([sys.executable, "-B", "-c",
    "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print('ready',flush=True); time.sleep(12)"],
    stdout=subprocess.PIPE)
grandchild.stdout.readline()
signal.signal(signal.SIGTERM, lambda *_: (print("parent received SIGTERM", flush=True), sys.exit(0)))
print(os.getpid(), grandchild.pid, flush=True)
time.sleep(12)
"""
        result = self.python_run(code, flags=("--quiet-timeout", "1"))
        report = self.timeout_report(result, "stalled")
        self.assertEqual(report["groupOutcome"], "killed")
        self.assertIn("parent received SIGTERM", result.stdout)
        self.assert_gone(*map(int, result.stdout.splitlines()[0].split()))
        self.assertIsNone(sentinel.poll())
        self.assert_settled("stalled")

    def test_sighup_forwarded_to_monitored_group(self):
        self.check_hangup(ignored=False)

    def test_inherited_ignored_sighup_is_preserved(self):
        self.check_hangup(ignored=True)

    def check_hangup(self, *, ignored):
        ready, released, finished = (self.tmp / name for name in ("ready", "release", "finished"))
        code = """
import os, pathlib, signal, sys, time
ready, released, finished = map(pathlib.Path, sys.argv[1:])
if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(73))
pending = ready.with_suffix(".tmp")
pending.write_text(f"{os.getpgrp()} {os.getpid()}")
pending.rename(ready)
deadline = time.monotonic() + 10
while not released.exists() and time.monotonic() < deadline:
    time.sleep(.025)
if released.exists():
    finished.touch()
"""
        self.env.update(T3_TEST_GATE_QUIET_TIMEOUT="0", T3_TEST_GATE_WALL_TIMEOUT="15")
        command = [sys.executable, "-B", GATE, "run", "--", sys.executable, "-B", "-c", code,
                   ready, released, finished]
        if ignored:
            command = ["nohup", *command]
        else:
            command = [
                sys.executable, "-B", "-c",
                "import os, signal, sys; signal.signal(signal.SIGHUP, signal.SIG_DFL); os.execv(sys.argv[1], sys.argv[1:])",
                *command,
            ]
        runner = self.start(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop_ready_group, ready)
        self.wait_for(ready.exists, "child readiness", runner=runner)
        group, pid = map(int, ready.read_text().split())
        self.assertEqual(group, pid)
        self.assertNotEqual(group, os.getpgid(runner.pid))
        runner.send_signal(signal.SIGHUP)
        if ignored:
            released.touch()
            _, error = runner.communicate(timeout=8)
            self.assertEqual(runner.returncode, 0, error)
            self.assertTrue(finished.exists())
        else:
            _, error = runner.communicate(timeout=8)
            self.assertEqual(runner.returncode, 73, error)
            self.assert_gone(pid)
            self.assertFalse(finished.exists())
            self.assertNotIn(TIMEOUT_PREFIX, error)
        self.assertFalse(self.state.exists())


class GuardActivity(GateFixture):
    def test_heartbeat_protection_survives_interleaved_stdout(self):
        self.govern()
        self.unlock()
        result = self.python_run(
            "import sys,time; "
            "exec('for _ in range(4):\\n print(sys.argv[1], file=sys.stderr, flush=True)\\n time.sleep(.35)'); "
            "print('helper output', flush=True); time.sleep(1.3)",
            HEARTBEAT, flags=("--quiet-timeout", "1", "--wall-timeout", "15"),
        )
        self.assertEqual(self.ok(result), "helper output\n")
        self.assertEqual(result.stderr.count(HEARTBEAT), 4)
        self.assertIsNone(self.status()["activeRun"])
        self.assertEqual(len(self.status()["verifiedFullRuns"]), 1)
        self.assertEqual(self.status()["timedOutRuns"], [])

    def test_live_watch_and_conditional_wall_timeout_guidance(self):
        self.govern()
        self.unlock()
        sentinel = self.start([sys.executable, "-B", "-c", "import time; time.sleep(20)"])
        warning = f"[xcodebuild-guard] WARNING: lock holder pid={sentinel.pid} appears STALLED"
        code = """
import sys, time
for _ in range(21):
    print(sys.argv[1], file=sys.stderr, flush=True)
    print(sys.argv[2], file=sys.stderr, flush=True)
    time.sleep(.35)
"""
        self.env.update(T3_TEST_GATE_QUIET_TIMEOUT="1", T3_TEST_GATE_WALL_TIMEOUT="5")
        runner = self.runner([sys.executable, "-B", "-c", code, HEARTBEAT, warning],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def live_watch():
            watch = (self.status()["activeRun"] or {}).get("watch", {})
            return watch if watch.get("lastHolderStalledPid") == sentinel.pid else None

        watch = self.wait_for(live_watch, "live holder warning metadata", runner=runner)
        self.assertEqual((watch["quietTimeoutSeconds"], watch["wallTimeoutSeconds"]), (1, 5))
        self.assertEqual(watch["activity"], "lock-wait")
        self.assertEqual(watch["lockWaitedSeconds"], 0)
        self.assertTrue(watch["lastLockWaitAt"])
        self.assertTrue(watch["lockWaitExpiresAt"])
        self.assertTrue(watch["lastHolderStalledAt"])
        self.assertGreater(watch["holderStalledCount"], 0)
        out, err = runner.communicate(timeout=12)
        result = subprocess.CompletedProcess(runner.args, runner.returncode, out, err)
        report = self.timeout_report(result, "timed_out")
        self.assertIn(warning, err)
        self.assertEqual(report["lastHolderStalledPid"], sentinel.pid)
        self.assertGreater(report["holderStalledCount"], 0)
        self.assertEqual(report["activityAtTrigger"], "lock-wait")
        self.assertIs(report["progressAfterLastLockWait"], False)
        self.assertGreater(report["lockWaitProtectedMs"], 0)
        self.assertNotIn(sentinel.pid, [row["pid"] for row in report["processes"]])
        guidance = "\n".join(line for line in err.splitlines() if not line.startswith(
            ("[xcodebuild-guard]", TIMEOUT_PREFIX)))
        self.assertRegex(guidance.lower(), r"\bif\b[^\n]*(wait|queu)")
        self.assertRegex(guidance.lower(), r"acquir")
        self.assertNotRegex(guidance.lower(), r"\bnever acquired\b|\bslot was not acquired\b")
        self.assertIsNone(sentinel.poll())
        run, pending = self.assert_settled("timed_out")
        self.assertEqual(run["activityAtTrigger"], "lock-wait")
        self.assertGreater(run["lockWaitProtectedMs"], 0)
        self.assertEqual(pending["timeout"]["lastHolderStalledPid"], sentinel.pid)


class TimeoutConfiguration(GateFixture):
    def test_effective_sources_and_base_pinned_policy(self):
        self.govern(base_policy={"quietTimeoutSeconds": 17})
        self.repo_policy(quietTimeoutSeconds=3, wallTimeoutSeconds=4)
        self.git("add", ".t3-test-policy.json")
        self.git("commit", "-qm", "Change task-branch policy")
        self.unlock()
        self.user_policy(default={"quietTimeoutSeconds": 13, "wallTimeoutSeconds": 25},
                         projects={self.project: {"quietTimeoutSeconds": 21, "wallTimeoutSeconds": 23}})
        self.env["T3_TEST_GATE_WALL_TIMEOUT"] = "19"
        self.check_watch("cli-env", (0, "cli", 19, "env"), ("--quiet-timeout", "0"))
        del self.env["T3_TEST_GATE_WALL_TIMEOUT"]
        self.check_watch("user-project", (21, "user-project", 23, "user-project"))
        self.user_policy(default={"quietTimeoutSeconds": 13, "wallTimeoutSeconds": 25})
        self.check_watch("repo-user-default", (17, "repository", 25, "user-default"))
        self.policy.unlink()
        self.check_watch("repo-default", (17, "repository", 1800, "default"))

    def test_builtin_defaults_on_a_managed_run(self):
        self.govern()
        self.unlock()
        self.check_watch("defaults", (600, "default", 1800, "default"))

    def check_watch(self, tag, expected, flags=()):
        active = self.observe_claim(tag, flags, require_watch=True)
        fields = ("quietTimeoutSeconds", "quietSource", "wallTimeoutSeconds", "wallSource")
        self.assertEqual(tuple(active["watch"][key] for key in fields), expected)

    def observe_claim(self, tag, flags=(), *, require_watch=False):
        released = self.tmp / tag
        code = """
import pathlib, sys, time
deadline = time.monotonic() + 8
while not pathlib.Path(sys.argv[1]).exists() and time.monotonic() < deadline:
    time.sleep(.025)
"""
        runner = self.runner([sys.executable, "-B", "-c", code, released], flags=flags,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def read_claim():
            active = self.status()["activeRun"]
            return active if active and (not require_watch or active.get("watch")) else None

        try:
            active = self.wait_for(read_claim, "a live claim with the requested fields", runner=runner, seconds=5)
        finally:
            released.touch()
            _, error = runner.communicate(timeout=10)
        self.assertEqual(runner.returncode, 0, error)
        return active

    def test_governed_run_ignores_dirty_worktree_policy(self):
        self.govern(base_policy={"quietTimeoutSeconds": 1})
        self.repo_policy(quietTimeoutSeconds=0, wallTimeoutSeconds=0)
        report = self.timeout_report(self.python_run("import time; time.sleep(3)"), "stalled")
        self.assertEqual((report["quietTimeoutSeconds"], report["quietSource"]), (1, "repository"))
        self.assertIsNone(self.status()["activeRun"])

    def test_ungoverned_run_reads_dirty_worktree_policy_and_zero_disables(self):
        self.repo_policy(quietTimeoutSeconds=0, wallTimeoutSeconds=0)
        self.git("add", ".")
        self.git("commit", "-qm", "Disable watchdog in committed fixture")
        self.repo_policy(quietTimeoutSeconds=1, wallTimeoutSeconds=0)
        code = "import time; time.sleep(1.8)"
        report = self.timeout_report(self.python_run(code), "stalled")
        self.assertEqual((report["quietTimeoutSeconds"], report["quietSource"]), (1, "repository"))
        self.assertEqual(report["wallTimeoutSeconds"], 0)
        self.env["T3_TEST_GATE_QUIET_TIMEOUT"] = "0"
        self.ok(self.python_run(code))
        self.env["T3_TEST_GATE_QUIET_TIMEOUT"] = "1"
        self.ok(self.python_run(code, flags=("--quiet-timeout", "0")))
        self.assertFalse(self.state.exists())

    def test_invalid_values_are_rejected_before_claim_or_child_launch(self):
        self.govern()
        self.unlock()
        before = self.stored_gate()
        launched = self.tmp / "validation-launched"
        code = "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()"
        for flag in ("--quiet-timeout", "--wall-timeout"):
            for value in ("", "-1", "+1", "1.5", "86401", "１"):
                with self.subTest(source=flag, value=value):
                    result = self.python_run(code, launched, flags=(f"{flag}={value}",))
                    self.assert_invalid(result, launched, before, flag)
        for key in ("T3_TEST_GATE_QUIET_TIMEOUT", "T3_TEST_GATE_WALL_TIMEOUT"):
            for value in ("", "-1", "1.5", "86401"):
                with self.subTest(source=key, value=value):
                    self.env[key] = value
                    try:
                        result = self.python_run(code, launched)
                        self.assert_invalid(result, launched, before, key)
                    finally:
                        del self.env[key]
                        # Keep each case independent if a baseline invocation incorrectly launched.
                        launched.unlink(missing_ok=True)
                        self.restore_gate(before)
        for value in (True, 1.0, "1", -1, 86401):
            with self.subTest(source="user default", value=value):
                self.user_policy(default={"quietTimeoutSeconds": value})
                result = self.python_run(code, launched, flags=("--quiet-timeout", "0"))
                self.assert_invalid(result, launched, before, "quietTimeoutSeconds", "test-policy.json")

    def restore_gate(self, gate):
        state = json.loads(self.state.read_text())
        if state["testGate"] != gate:
            state["testGate"] = gate
            self.state.write_text(json.dumps(state))

    def assert_invalid(self, result, launched, before, *source_keys):
        self.assertFalse(launched.exists(), f"Invalid input launched the command: {result.args}")
        self.assertEqual(self.stored_gate(), before)
        self.assertNotEqual(result.returncode, 0)
        for key in source_keys:
            self.assertIn(key, result.stderr)
        self.assertRegex(result.stderr.lower(), r"invalid|range|integer|decimal|between|86400")

    def test_timeout_flags_preserve_suite_key_and_command_hash(self):
        self.govern()
        self.unlock()
        before = self.observe_claim("same-suite")
        (self.tmp / "same-suite").unlink()
        self.ok(self.tg("grant-override", "--reason", "Repeat the same verification"))
        after = self.observe_claim("same-suite", ("--quiet-timeout", "0", "--wall-timeout", "86400"))
        self.assertEqual(after["suiteKey"], before["suiteKey"])
        self.assertEqual(after["commandHash"], before["commandHash"])


class OutputForwarding(GateFixture):
    BURST = ("import sys; count=int(sys.argv[1]); "
             "sys.stdout.buffer.write(b'abcdefgh'*(count//8)); "
             "sys.stderr.buffer.write(b'ABCDEFGH'*(count//8))")

    def test_managed_burst_to_pipe_is_byte_identical(self):
        self.govern()
        self.unlock()
        result = self.python_run(self.BURST, str(BURST_BYTES), text=False,
                                 flags=("--quiet-timeout", "5", "--wall-timeout", "15"))
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertEqual(result.stdout, b"abcdefgh" * (BURST_BYTES // 8))
        self.assertEqual(result.stderr, b"ABCDEFGH" * (BURST_BYTES // 8))
        self.assertEqual(len(self.status()["verifiedFullRuns"]), 1)

    def test_monitored_unmanaged_burst_to_file_is_byte_identical(self):
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            runner = self.runner([sys.executable, "-B", "-c", self.BURST, str(BURST_BYTES)],
                                 flags=("--quiet-timeout", "5", "--wall-timeout", "15"),
                                 stdout=stdout, stderr=stderr)
            self.assertEqual(runner.wait(timeout=20), 0)
            stdout.seek(0)
            stderr.seek(0)
            self.assertEqual(stdout.read(), b"abcdefgh" * (BURST_BYTES // 8))
            self.assertEqual(stderr.read(), b"ABCDEFGH" * (BURST_BYTES // 8))
        self.assertFalse(self.state.exists())

    def test_undrained_stdout_reports_drops_and_preserves_exit_code(self):
        self.govern()
        self.unlock()
        code = """
import os, sys, time
print(sys.argv[1], file=sys.stderr, flush=True)
os.write(1, b"x" * (256 * 1024))
time.sleep(1.3)
raise SystemExit(7)
"""
        with tempfile.TemporaryFile(mode="w+") as error:
            self.env.update(T3_TEST_GATE_QUIET_TIMEOUT="1", T3_TEST_GATE_WALL_TIMEOUT="12")
            runner = self.runner([sys.executable, "-B", "-c", code, HEARTBEAT],
                                 stdout=subprocess.PIPE, stderr=error)
            try:
                rc = runner.wait(timeout=12)
            except subprocess.TimeoutExpired:
                self.fail("Undrained stdout prevented the runner from exiting")
            error.seek(0)
            stderr = error.read()
            self.assertEqual(rc, 7, stderr)
            # Drain only after exit to keep the forwarding pipe blocked during the run.
            stdout = runner.stdout.read()
        self.assertLess(len(stdout), 256 * 1024)
        self.assertIn("droppedBytes", stderr)
        self.assertRegex(stderr, r"""(?i)stdout["']?\s*[:=]?\s*[1-9]\d*""")
        self.assertNotIn(TIMEOUT_PREFIX, stderr)
        status = self.status()
        self.assertIsNone(status["activeRun"])
        self.assertIsNone(status["lease"])
        self.assertEqual(status["pendingFailureDiagnosis"]["exitCode"], 7)
        self.assertNotIn("timeoutStatus", status["pendingFailureDiagnosis"])

    def test_prefilled_stderr_cannot_block_prelaunch_build_warning(self):
        self.govern()
        self.unlock()
        ready = self.tmp / "build-completed"
        xcodebuild = self.tmp / "xcodebuild"
        xcodebuild.write_text(f"""#!{sys.executable}
import os, pathlib, sys, time
print({HEARTBEAT!r}, file=sys.stderr, flush=True)
os.write(2, b"x" * (1088 * 1024) + b"\\n")
print({HEARTBEAT!r}, file=sys.stderr, flush=True)
time.sleep(1.3)
pathlib.Path({str(ready)!r}).touch()
time.sleep(.5)
""")
        xcodebuild.chmod(0o755)
        self.env["PATH"] = f"{self.tmp}{os.pathsep}{self.env['PATH']}"
        self.env.update(T3_TEST_GATE_QUIET_TIMEOUT="1", T3_TEST_GATE_WALL_TIMEOUT="25")
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb", buffering=0) as read_end, os.fdopen(write_fd, "wb", buffering=0) as write_end:
            os.set_blocking(write_fd, False)
            for block in (4096, 1):
                try:
                    while True:
                        os.write(write_fd, b"p" * block)
                except BlockingIOError:
                    pass
            os.set_blocking(write_fd, True)
            runner = self.runner(["xcodebuild", "build", "-scheme", "Demo"],
                                 stdout=subprocess.DEVNULL, stderr=write_end)
            write_end.close()
            self.wait_for(ready.exists, "build to run while stderr is full", runner=runner, seconds=16)
            # Drain from another process with a bounded wait once the payload has proved forward progress.
            output = self.ok(subprocess.run(["cat"], stdin=read_end, capture_output=True,
                                            env=self.env, timeout=12))
            self.assertEqual(runner.wait(timeout=5), 0, output[-2000:])
        self.assertIn(b"[T3_BUILD_OUTPUT]", output)
        self.assertIn(HEARTBEAT.encode(), output)
        self.assertIn(b"droppedBytes", output)
        self.assertRegex(output, rb"""(?i)stderr["']?\s*[:=]?\s*[1-9]\d*""")
        status = self.status()
        self.assertIsNone(status["activeRun"])
        self.assertIsNone(status["pendingFailureDiagnosis"])
        self.assertEqual(status["timedOutRuns"], [])


class StateRecovery(GateFixture):
    def start_claim(self):
        self.govern()
        self.unlock()
        ready = self.tmp / "claim-ready"
        code = """
import os, pathlib, sys, time
ready = pathlib.Path(sys.argv[1])
pending = ready.with_suffix(".tmp")
pending.write_text(f"{os.getpgrp()} {os.getpid()}")
pending.rename(ready)
time.sleep(18)
"""
        runner = self.runner([sys.executable, "-B", "-c", code, ready], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop_ready_group, ready)
        self.wait_for(ready.exists, "managed child to start", runner=runner)
        group, pid = map(int, ready.read_text().split())
        active = self.status()["activeRun"]
        self.assertEqual(active["pgid"], group)
        self.assertEqual(group, pid)
        return runner, active, pid

    def test_reset_requires_force_and_archives_active_claim(self):
        _, active, _ = self.start_claim()
        before = self.state.read_bytes()
        refused = self.wf("reset", "--confirm")
        self.assertNotEqual(refused.returncode, 0, "Reset discarded an active claim without --force")
        self.assertIn("abort-run --kill", refused.stderr)
        self.assertEqual(self.state.read_bytes(), before)
        self.ok(self.wf("reset", "--confirm", "--force"))
        self.assertFalse(self.state.exists())
        archives = list(self.state.parent.glob(f"{self.state.name}.archived-*"))
        self.assertEqual(len(archives), 1)
        self.assertEqual(json.loads(archives[0].read_text())["testGate"]["activeRun"], active)

    def seed_interrupted_timeout(self, *, live, pause, keep_runner=False):
        runner, active, pid = self.start_claim()
        if keep_runner:
            # A stopped runner is still observable but cannot settle after the child exits.
            runner.send_signal(signal.SIGSTOP)
        else:
            self.stop(runner)
        if not live:
            os.kill(pid, signal.SIGKILL)
            self.assert_gone(pid)
        state = json.loads(self.state.read_text())
        gate = state["testGate"]
        now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        gate["activeRun"]["watch"] = {
            "quietTimeoutSeconds": 1, "wallTimeoutSeconds": 30, "quietSource": "cli", "wallSource": "cli",
            "activity": "running", "lockWaitProtectedMs": 0, "progressAfterLastLockWait": False,
            "termination": {
                "status": "stalled", "triggeredAt": now, "elapsedMs": 1000, "quietMs": 1000,
                "lockWaitProtectedMs": 0, "activityAtTrigger": "running", "progressAfterLastLockWait": False,
                "phase": "incomplete", "evidenceKind": "verification", "planningBaseline": False,
                "members": [{"pid": pid, "start": active["groupStart"]}],
            },
        }
        if pause:
            # The persisted pause owner is gone. The covered run may still be alive.
            gate["pause"] = {"state": "actionable", "request": "timeout-fixture",
                             "slot": {"kind": "ungrouped", "receipt": "0" * 64},
                             "holderPid": runner.pid, "holderStart": active["runnerStart"],
                             "revision": gate["revision"]}
        self.state.write_text(json.dumps(state))
        return active["runId"], runner, pid

    def test_plain_abort_settles_marked_ended_group_with_live_runner(self):
        run_id, runner, _ = self.seed_interrupted_timeout(live=False, pause=False, keep_runner=True)
        self.ok(self.tg("abort-run", "--run-id", run_id))
        self.assertIsNone(runner.poll(), "Plain abort signaled the stopped runner")
        run, _ = self.assert_settled("stalled", external=True)
        self.assertEqual(run["runId"], run_id)
        self.assertEqual(run["groupOutcome"], "terminated")

    def check_pause_recovery(self, *, live):
        run_id, _, pid = self.seed_interrupted_timeout(live=live, pause=True)
        result = self.run_cli([sys.executable, "-B", "-c",
                               "import json,os; from policy.pause_fence import finish_pause; "
                               "print(json.dumps(finish_pause(os.getcwd())))"])
        self.assertEqual(json.loads(self.ok(result))["status"], "finished", result.stderr)
        self.assert_gone(pid)
        run, _ = self.assert_settled("stalled", external=True)
        self.assertEqual(run["runId"], run_id)
        self.assertIsNone(self.status()["pause"])
        self.ok(self.diagnose("flaky-or-env"))
        self.unlock()

    def test_pause_fence_settles_marked_ended_group(self):
        self.check_pause_recovery(live=False)

    def test_pause_fence_terminates_and_settles_marked_live_group(self):
        self.check_pause_recovery(live=True)


class LegacyRunBehavior(GateFixture):
    def test_managed_pass_records_verified_run(self):
        self.govern()
        self.unlock()
        self.assertEqual(self.ok(self.tg("run", "--", "echo", "pass")), "pass\n")
        status = self.status()
        self.assertIsNone(status["activeRun"])
        self.assertIsNone(status["pendingFailureDiagnosis"])
        self.assertEqual(len(status["verifiedFullRuns"]), 1)

    def check_failed_managed_run(self, exit_code):
        self.govern()
        self.unlock()
        result = self.python_run(f"raise SystemExit({exit_code})")
        self.assertEqual(result.returncode, exit_code, result.stderr)
        self.assertNotIn(TIMEOUT_PREFIX, result.stderr)
        status = self.status()
        self.assertIsNone(status["activeRun"])
        self.assertIsNone(status["lease"])
        self.assertFalse(status["verifiedFullRuns"])
        failure = status["pendingFailureDiagnosis"]
        self.assertEqual(failure["exitCode"], exit_code)
        self.assertNotIn("timeoutStatus", failure)
        self.assertNotIn("timeout", failure)

    def test_managed_failure_preserves_child_exit_code_and_revokes_lease(self):
        self.check_failed_managed_run(13)

    def test_managed_natural_exit_124_is_ordinary_failure(self):
        self.check_failed_managed_run(124)

    def test_unmanaged_output_and_exit_codes_are_preserved(self):
        for code in (0, 13, 124):
            with self.subTest(code=code):
                result = self.python_run(
                    f"import sys; print('stdout'); print('stderr', file=sys.stderr); raise SystemExit({code})")
                self.assertEqual(result.returncode, code)
                self.assertEqual(result.stdout, "stdout\n")
                self.assertEqual(result.stderr, "stderr\n")
        self.assertFalse(self.state.exists())

    def test_status_keeps_legacy_fields(self):
        self.govern()
        legacy = {"governed", "role", "stage", "head", "revision", "effectiveScope", "storedScope",
                  "leaseActive", "lease", "activeRun", "verifiedFullRuns", "buildRuns", "cancelledRuns",
                  "pause", "pendingFailureDiagnosis", "failureHistoryCount", "blockedCount",
                  "overrideCount", "policy", "policySources"}
        self.assertTrue(legacy <= self.status().keys())
