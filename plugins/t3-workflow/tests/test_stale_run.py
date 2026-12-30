"""Exercise real managed runs, cancellation records, and upgrade boundaries."""
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import unittest

import stale_run_support as support
from policy import invocation_error, process_identity, stale_run, test_gate


class Startup(support.GateFixture, unittest.TestCase):
    def test_nothing_runs_before_the_attachment(self):
        for outcome in ("refused", "runner-death"):
            with self.subTest(outcome=outcome):
                flag = self.tmp / outcome
                command = [sys.executable, "-B", "-c", f"open({str(flag)!r}, 'w').close()"]
                callback = (
                    "import os, time; from policy.invocation_error import run_managed_with_tee; "
                    "import json, sys; "
                    "mode = sys.argv[1]; "
                    "callback = lambda _pgid: (time.sleep(0.2), False)[-1] if mode == 'refused' "
                    "else (time.sleep(0.2), os._exit(83)); "
                    "print(json.dumps(run_managed_with_tee(sys.argv[2:], cwd=os.getcwd(), "
                    "env=os.environ.copy(), on_started=callback)))"
                )
                self.env["PYTHONPATH"] = str(support.ROOT)
                runner = self.start([sys.executable, "-B", "-c", callback, outcome, *command], session=True)
                stdout, stderr = runner.communicate(timeout=10)
                self.assertFalse(flag.exists(), "The payload ran before attachment was accepted")
                if outcome == "refused":
                    self.assertEqual(runner.returncode, 0, stderr)
                    self.assertTrue(json.loads(stdout)["notStarted"])
                else:
                    self.assertEqual(runner.returncode, 83, stderr)

        for point in ("launcher-started", "attach-try"):
            with self.subTest(outcome=point):
                self.check_runner_death(point)
        with self.subTest(outcome="attach-retry-exhaustion"):
            self.check_attachment_retries()

    def check_runner_death(self, point):
        support.seed_gate(self.host_wt, activeRun=None)
        self.ok(self.override())
        lease = self.status()["lease"]
        flag = self.tmp / point
        code = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("gate_cli", sys.argv[1])
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)

def checkpoint(name):
    if name == sys.argv[2]:
        os._exit(83)

args = cli.build_parser().parse_args([
    "run", "--", sys.executable, "-B", "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).touch()", sys.argv[3],
])
raise SystemExit(cli.cmd_run(args, checkpoint=checkpoint))
"""
        runner = self.start([sys.executable, "-B", "-c", code, str(support.existing.TG_CLI), point, str(flag)])
        _, stderr = runner.communicate(timeout=10)
        self.assertEqual(runner.returncode, 83, stderr)
        self.assertFalse(flag.exists())
        self.assertEqual(self.status()["lease"], lease)
        self.ok(self.tg("run", "--command", "echo suite-red"))

    def check_attachment_retries(self):
        self.ok(self.override())
        before = self.status()
        flag = self.tmp / "attachment-rejected"
        code = """
import importlib.util, sys
from pathlib import Path
from policy.test_gate import discover_context, record_blocked_best_effort

spec = importlib.util.spec_from_file_location("gate_cli", sys.argv[1])
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)
root = Path.cwd()

def checkpoint(name):
    if name == "attach-try":
        assert record_blocked_best_effort(discover_context(root))

argv = ["run", "--", sys.executable, "-B", "-c", "import sys; open(sys.argv[1], 'w').close()", sys.argv[2]]
args = cli.build_parser().parse_args(argv)
raise SystemExit(cli.cmd_run(args, checkpoint=checkpoint))
"""
        runner = self.start([sys.executable, "-B", "-c", code, str(support.existing.TG_CLI), str(flag)])
        _, stderr = runner.communicate(timeout=15)
        self.assertEqual(runner.returncode, 42, stderr)
        self.assertIn("[T3_TEST_GATE_NOT_STARTED]", stderr)
        self.assertIn("retry", stderr)
        self.assertFalse(flag.exists())
        state = self.status()
        self.assertIsNone(state["activeRun"])
        self.assertIsNone(state["pendingFailureDiagnosis"])
        self.assertEqual(state["lease"], before["lease"])
        self.assertEqual(state["verifiedFullRuns"], before["verifiedFullRuns"])

    def test_run_without_identity_starts_and_is_never_signalled(self):
        self.ok(self.override())
        ready = self.tmp / "identity-fallback"
        code = """
import importlib.util, sys
from policy.process_identity import System

class UnreadableIdentity(System):
    def start_identity(self, pid):
        return None

spec = importlib.util.spec_from_file_location("gate_cli", sys.argv[1])
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)
payload = ("import pathlib, sys, time; pathlib.Path(sys.argv[1]).touch(); time.sleep(12)")
args = cli.build_parser().parse_args(["run", "--", sys.executable, "-B", "-c", payload, sys.argv[2]])
raise SystemExit(cli.cmd_run(args, system=UnreadableIdentity()))
"""
        self.env["PYTHONPATH"] = str(support.ROOT)
        runner = self.start([sys.executable, "-B", "-c", code, str(support.existing.TG_CLI), str(ready)])
        pgid = self.wait_for(lambda: (support.read_gate(self.host_wt).get("activeRun") or {}).get("pgid"))
        self.addCleanup(Cancellation.safe_end_group, pgid, runner)
        self.wait_for(ready.exists)
        active = support.read_gate(self.host_wt)["activeRun"]
        self.assertFalse(active.get("groupStart"))
        with support.host_environment(self):
            result = stale_run.cancel_run(self.host_wt, active["runId"], "operator-abort")
        self.assertEqual(result["status"], "retained")
        self.assertIsNone(runner.poll())
        refused = self.tg("abort-run")
        self.assertIn("ACTIVE_RUN_UNVERIFIED", refused.stderr)
        self.assertEqual(support.read_gate(self.host_wt)["activeRun"], active)

    def test_spawn_errors_keep_kind_and_exit_code(self):
        denied = self.tmp / "non-executable"
        denied.write_text("echo no\n")
        invalid = self.tmp / "invalid-executable"
        invalid.write_text("invalid executable format\n")
        invalid.chmod(0o755)
        for executable, code, kind in ((self.tmp / "missing", 127, "exec-not-found"),
                                       (denied, 126, "exec-permission"),
                                       (invalid, 127, "exec-os-error")):
            with self.subTest(kind=kind):
                result = invocation_error.run_managed_with_tee(
                    [str(executable)], cwd=self.host_wt, env=os.environ.copy(),
                )
                self.assertEqual(result["exitCode"], code)
                self.assertEqual(result["spawnFailureKind"], kind)

    def test_background_child_does_not_delay_the_pass(self):
        self.ok(self.override())
        child_pid = self.tmp / "background.pid"
        command = (
            "import pathlib, subprocess, sys; "
            "child=subprocess.Popen(['sleep', '13']); pathlib.Path(sys.argv[1]).write_text(str(child.pid))"
        )
        runner = self.start([sys.executable, "-B", support.existing.TG_CLI, "run", "--",
                             sys.executable, "-B", "-c", command, str(child_pid)])
        self.wait_for(child_pid.exists)
        pid = int(child_pid.read_text())

        def stop():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        self.addCleanup(stop)
        out, err = runner.communicate(timeout=10)
        self.assertEqual(runner.returncode, 0, out + err)
        self.assertTrue(self.status()["verifiedFullRuns"])


class CancellationFixture(support.GateFixture, unittest.TestCase):
    def cancel(self, run, **kwargs):
        with support.host_environment(self):
            return stale_run.cancel_run(self.host_wt, run["runId"], "operator-abort", **kwargs)

    def managed(self, **kwargs):
        if hasattr(self, "close_fixture_group"):
            self.close_fixture_group()
            self.fixture_runner.communicate(timeout=10)
            support.seed_gate(self.host_wt, activeRun=None, pendingFailureDiagnosis=None)
        self.ok(self.override())
        self.fixture_runner, active, pids = self.live_run(**kwargs)
        return self.fixture_runner, active, pids

    def assert_record(self, active, *, outcome=None):
        state = self.status()
        records = [record for record in state.get("cancelledRuns", []) if record["runId"] == active["runId"]]
        self.assertEqual(len(records), 1, "Cancellation must leave exactly one terminal record")
        self.assertIsNone(state["activeRun"])
        self.assertIsNone(state["pendingFailureDiagnosis"])
        self.assertFalse(state["verifiedFullRuns"])
        if outcome is not None:
            self.assertEqual(records[0]["outcome"], outcome)
        return records[0]


class Cancellation(CancellationFixture):
    def test_resisting_group_is_killed_within_the_limit(self):
        runner, active, pids = self.managed(resistant=True)
        start = time.monotonic()
        result = self.cancel(active)
        self.assertEqual(result["status"], "cancelled")
        self.assertLessEqual(time.monotonic() - start, 6.5)
        self.assert_record(active, outcome="killed")
        _, err = runner.communicate(timeout=10)
        self.assertEqual(runner.returncode, 42, err)
        self.assertIn("[T3_TEST_GATE_CANCELLED]", err)
        self.assertNotIn("T3_TEST_GATE_FINAL_FAILURE", err)
        self.assert_processes_gone(pids)

    def test_timeout_wrapper_ends_with_its_descendants(self):
        timeout = shutil.which("timeout") or shutil.which("gtimeout")
        if timeout is None:
            self.skipTest("No timeout utility installed")
        runner, active, pids = self.managed(wrapper=(timeout, "14"))
        self.assertEqual({os.getpgid(pid) for pid in pids}, {active["pgid"]})
        result = self.cancel(active)
        self.assertEqual(result["status"], "cancelled")
        self.assert_record(active)
        runner.communicate(timeout=10)
        self.assert_processes_gone(pids)

    def assert_processes_gone(self, pids):
        for pid in pids:
            stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
            self.assertTrue(not stat.stdout.strip() or stat.stdout.strip().startswith("Z"), stat.stdout)

    def test_lock_contention_honors_deadline(self):
        _, active, _ = self.managed(resistant=True)
        with self.subTest(trigger="cancellation"):
            with (support.git_dir(self.host_wt) / "t3-workflow-state.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                start = time.monotonic()
                result = self.cancel(active, seconds=1.5)
                elapsed = time.monotonic() - start
            self.assertEqual(result["status"], "incomplete")
            self.assertLessEqual(elapsed, 2.0)
            self.assertEqual(self.status()["activeRun"]["runId"], active["runId"])
        with self.subTest(trigger="abort"):
            with (support.git_dir(self.host_wt) / "t3-workflow-state.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                start = time.monotonic()
                with support.host_environment(self), self.assertRaisesRegex(ValueError, "CANCELLATION_INCOMPLETE"):
                    test_gate.abort_active_run(self.host_wt, kill_alive=True, seconds=1.5)
            self.assertLessEqual(time.monotonic() - start, 2.0)
            self.assertEqual(self.status()["activeRun"]["runId"], active["runId"])


        with self.subTest(trigger="resume persisted intent"):
            fixture = Cancellation("test_lock_contention_honors_deadline")
            fixture.setUp()
            try:
                _, run, _ = fixture.managed(resistant=True)
                fixture.check_timeout_resume(run)
            finally:
                fixture.doCleanups()

    def check_timeout_resume(self, active):
        class ExpiringSystem(process_identity.System):
            offset = 0

            def monotonic(self):
                return super().monotonic() + self.offset

        system = ExpiringSystem()

        def checkpoint(name):
            if name == "intent-written":
                system.offset += 10

        result = self.cancel(active, system=system, checkpoint=checkpoint)
        self.assertEqual(result["status"], "incomplete")
        intent = self.status()["activeRun"]["cancel"]
        self.assertEqual(intent["reason"], "operator-abort")
        self.ok(self.tg("abort-run", "--kill"))
        self.assert_record(active)

    def test_executor_death_before_and_after_term_gives_one_record(self):
        outcomes = []
        for after in (False, True):
            with self.subTest(after_term=after):
                _, active, _ = self.managed()

                class ExecutorDied(BaseException):
                    pass

                class Interrupted(process_identity.System):
                    def killpg(self, pgid, signum):
                        if after:
                            super().killpg(pgid, signum)
                        raise ExecutorDied

                with self.assertRaises(ExecutorDied):
                    self.cancel(active, system=Interrupted())
                self.cancel(active)
                outcomes.append(self.assert_record(active)["outcome"])
        self.assertEqual(outcomes, ["terminated", "terminated"])

    def test_settlement_before_the_intent_keeps_the_result(self):
        runner, active, pids = self.managed()

        def checkpoint(name):
            if name == "intent-try":
                os.kill(pids[0], signal.SIGTERM)
                runner.communicate(timeout=10)

        self.assertEqual(self.cancel(active, checkpoint=checkpoint, system=support.CheckpointClock())["status"],
                         "settled")
        state = self.status()
        self.assertFalse(state.get("cancelledRuns"))
        self.assertIsNotNone(state["pendingFailureDiagnosis"])

    def test_intent_first_beats_every_exit_code(self):
        for code in (0, 1, 127):
            with self.subTest(code=code):
                support.seed_gate(self.host_wt, activeRun=None, pendingFailureDiagnosis=None)
                ready = self.tmp / ("ready-" + str(code))
                self.ok(self.override())
                command = (
                    "import pathlib, signal, sys; "
                    "signal.signal(signal.SIGTERM, lambda *_: sys.exit(int(sys.argv[2]))); "
                    "pathlib.Path(sys.argv[1]).touch(); signal.pause()"
                )
                runner = self.start([sys.executable, "-B", support.existing.TG_CLI, "run", "--",
                                     sys.executable, "-B", "-c", command, str(ready), str(code)])
                self.wait_for(ready.exists)
                self.wait_for(lambda: (support.read_gate(self.host_wt).get("activeRun") or {}).get("pgid"))
                active = support.read_gate(self.host_wt)["activeRun"]
                self.addCleanup(self.safe_end_group, active["pgid"], runner)
                result = self.cancel(active)
                if result["status"] != "cancelled":
                    self.safe_end_group(active["pgid"], runner)
                    runner.communicate(timeout=10)
                self.assertEqual(result["status"], "cancelled")
                _, err = runner.communicate(timeout=10)
                self.assertEqual(runner.returncode, 42, err)
                self.assertIn("[T3_TEST_GATE_CANCELLED]", err)
                self.assert_record(active)

    @staticmethod
    def safe_end_group(pgid, runner):
        if pgid > 1 and pgid != os.getpgrp() and runner.poll() is None:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def test_parallel_cancellers_and_late_settlement_write_one_record(self):
        runner, active, _ = self.managed()
        second = []

        def checkpoint(name):
            if name == "intent-written" and not second:
                second.append(self.cancel(active))

        self.assertEqual(self.cancel(active, checkpoint=checkpoint, system=support.CheckpointClock())["status"],
                         "cancelled")
        self.assertTrue(second)
        runner.communicate(timeout=10)
        self.assert_record(active)

    def test_unproven_group_keeps_its_record_and_names_the_exit(self):
        _, active, _ = self.managed()
        active.pop("groupStart", None)
        support.seed_gate(self.host_wt, activeRun=active)
        result = self.cancel(active)
        self.assertEqual(result["status"], "retained")
        self.assertEqual(self.status()["activeRun"], active)
        plain = self.tg("abort-run")
        for word in ("ACTIVE_RUN_UNVERIFIED", str(active["pid"]), str(active["pgid"]), "ps"):
            self.assertIn(word, plain.stderr)

    def test_history_keeps_the_last_twenty(self):
        _, active, _ = self.managed()
        fields = dict(headSha=active["headSha"], treeHash=active["treeHash"], commandSummary="previous",
                      reason="operator-abort", outcome="terminated", requestedAt="2026-01-01T00:00:00Z",
                      endedAt="2026-01-01T00:00:01Z")
        old = [dict(fields, runId=f"old-{i:02}") for i in range(20)]
        support.seed_gate(self.host_wt, cancelledRuns=old)
        self.assertEqual(self.cancel(active)["status"], "cancelled")
        self.assertEqual([item["runId"] for item in self.status()["cancelledRuns"]],
                         [item["runId"] for item in old[1:]] + [active["runId"]])
        self.assertIsNone(self.status()["lease"])


class Abort(CancellationFixture):
    def test_lease_issued_during_an_abort_survives(self):
        for closer, replace in (("runner", True), ("canceller", True), ("canceller", False)):
            with self.subTest(first_closer=closer, replacement=replace):
                fixture = Abort("test_lease_issued_during_an_abort_survives")
                fixture.setUp()
                try:
                    fixture.check_close_order(closer, replace)
                finally:
                    fixture.doCleanups()

    def check_close_order(self, closer, replace):
        self.ok(self.override())
        execute = self.tmp / "execute"
        ended = self.tmp / "ended"
        release = self.tmp / "settle"
        code = """
import importlib.util, sys, time
from pathlib import Path
spec = importlib.util.spec_from_file_location("gate_cli", sys.argv[1])
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)
execute, ended, release = map(Path, sys.argv[2:5])

def checkpoint(name):
    if name == "command-ended":
        ended.touch()
        deadline = time.monotonic() + 12
        while not release.exists() and time.monotonic() < deadline:
            time.sleep(0.01)

payload = "import pathlib,signal,sys; pathlib.Path(sys.argv[1]).touch(); signal.pause()"
args = cli.build_parser().parse_args(["run", "--", sys.executable, "-B", "-c", payload, str(execute)])
raise SystemExit(cli.cmd_run(args, checkpoint=checkpoint))
"""
        self.env["PYTHONPATH"] = str(support.ROOT)
        runner = self.start([sys.executable, "-B", "-c", code, str(support.existing.TG_CLI), execute, ended, release])
        group = self.wait_for(lambda: (support.read_gate(self.host_wt).get("activeRun") or {}).get("pgid"))
        self.addCleanup(Cancellation.safe_end_group, group, runner)
        self.addCleanup(release.touch)
        self.wait_for(execute.exists)
        active = self.status()["activeRun"]
        replacement = []
        reached_close = []

        def checkpoint(name):
            if name == "intent-written" and replace and not replacement:
                self.ok(self.override())
                replacement.append(self.status()["lease"])
            if name == "close-try" and not reached_close:
                self.wait_for(ended.exists)
                reached_close.append(name)
                if closer == "runner":
                    release.touch()
                    self.wait_for(lambda: support.read_gate(self.host_wt).get("cancelledRuns"))
                else:
                    self.assertFalse(support.read_gate(self.host_wt).get("cancelledRuns"))

        with support.host_environment(self):
            clock = support.CheckpointClock()
            test_gate.abort_active_run(self.host_wt, kill_alive=True, checkpoint=checkpoint, system=clock)
        self.assertTrue(reached_close, "Abort must reach the cancellation close checkpoint")
        self.assert_record(active)
        self.assertEqual(self.status()["lease"], replacement[0] if replace else None)
        release.touch()
        _, stderr = runner.communicate(timeout=10)
        self.assertEqual(runner.returncode, 42, stderr)
        self.assertIn("[T3_TEST_GATE_CANCELLED]", stderr)
        self.assert_record(active)
        self.assertEqual(self.status()["lease"], replacement[0] if replace else None)

    def test_unproven_legacy_leader_survives_plain_abort(self):
        _, active, _ = self.managed()
        active.pop("runnerStart", None)
        active.pop("groupStart", None)
        # The leader starts seconds after `startedAt` and in the same boot. A run from before the boot is proven gone.
        active.update(pid=99999999, startedAt=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 5)))
        support.seed_gate(self.host_wt, activeRun=active)
        result = self.tg("abort-run")
        self.assertIn("ACTIVE_RUN_UNVERIFIED", result.stderr)
        self.assertEqual(self.status()["activeRun"], active)
        os.kill(active["pgid"], 0)


class Compatibility(support.GateFixture, unittest.TestCase):
    def test_old_states_load_unchanged(self):
        self.ok(self.override())
        lease = self.status()["lease"]
        lease.pop("issuedRevision", None)
        support.seed_gate(self.host_wt, lease=lease)
        before = support.workflow_file(self.host_wt).read_bytes()
        prior = support.baseline(self.tmp / "baseline") / "scripts/t3-workflow-state.sh"
        old = support.existing.run_cmd(["bash", prior, "show", "--section", "testGate"], self.host_wt, env=self.env)
        self.assertEqual(json.loads(self.ok(old)), support.read_gate(self.host_wt))
        self.assertEqual(support.workflow_file(self.host_wt).read_bytes(), before)

    def test_baseline_validator_names_the_new_keys(self):
        prior = support.baseline(self.tmp / "baseline") / "scripts/t3-workflow-state.sh"
        gate = support.read_gate(self.host_wt)
        before = support.workflow_file(self.host_wt).read_bytes()
        stamp = "2026-01-01T00:00:00Z"
        start = "darwin-bsdinfo:1767225600.000001"
        head = self.git("rev-parse", "HEAD")
        lease = dict(headSha=head, purpose="override", allowRepoWide=False, remainingRuns=1,
                     reason="fixture", issuedAt=stamp, expiresAt="", issuedRevision=1)
        active = dict(runId="fixture", pid=100, pgid=200, headSha=head, treeHash=self.git("rev-parse", "HEAD^{tree}"),
                      tier="task-full", suiteKey="fixture", commandHash="fixture", commandSummary="fixture",
                      startedAt=stamp)
        pause = dict(state="actionable", request="fixture", slot=dict(kind="ungrouped", receipt="a" * 64),
                     holderPid=100, holderStart=start, revision=1)
        cancel = dict(operationId="fixture", reason="operator-abort", requestedAt=stamp,
                      leaseRevision=1, members=[dict(pid=200, start=start)])
        failure = dict(headSha=head, tier="task-full", commandHash="fixture", exitCode=1, durationMs=0,
                       failedAt=stamp, evidenceKind="verification")
        cases = (
            ("buildRuns", dict(buildRuns=[])),
            ("cancelledRuns", dict(cancelledRuns=[])),
            ("pause", dict(pause=pause)),
            ("lease.issuedRevision", dict(lease=lease, scope="final-gate")),
            ("activeRun.issuedRevision", dict(activeRun=dict(active, issuedRevision=1))),
            ("activeRun.runnerStart", dict(activeRun=dict(active, runnerStart=start))),
            ("activeRun.groupStart", dict(activeRun=dict(active, groupStart=start))),
            ("activeRun.cancel", dict(activeRun=dict(active, cancel=cancel))),
            ("pendingFailureDiagnosis.evidenceKind", dict(pendingFailureDiagnosis=dict(
                failure, commandSummary="fixture", diagnosisRequired=True))),
            ("failureHistory[0].evidenceKind", dict(failureHistory=[dict(
                failure, causeCategory="flaky-or-env", summary="fixture", preventionHint="retry", diagnosedAt=stamp)])),
        )
        for field, update in cases:
            with self.subTest(field=field):
                args = ["update-test-gate", "--expected-revision", str(gate["revision"]),
                        "--json", json.dumps(dict(gate, **update))]
                result = support.existing.run_cmd(["bash", prior, *args], self.host_wt, env=self.env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(field, result.stderr)
                self.assertEqual(support.workflow_file(self.host_wt).read_bytes(), before)
                modern = support.existing.run_cmd(
                    ["bash", support.existing.WF_STATE, *args], self.host_wt, env=self.env)
                self.ok(modern)
                support.workflow_file(self.host_wt).write_bytes(before)

    def test_baseline_abort_signals_before_its_refusal(self):
        prior = support.baseline(self.tmp / "baseline")
        self.ok(self.override())
        runner = self.start(["sleep", "12"], session=True)
        group = runner.pid
        with support.host_environment(self):
            test_gate.claim_active_run(self.host_wt, command="echo suite-red", tier="task-full",
                                       suite_key="legacy", pid=group, pgid=group)
        active = support.read_gate(self.host_wt)["activeRun"]
        active.pop("runnerStart", None)
        active.pop("groupStart", None)
        active.pop("issuedRevision", None)
        lease = self.status()["lease"]
        lease.pop("issuedRevision", None)
        support.seed_gate(self.host_wt, activeRun=active, lease=lease, buildRuns=[])
        before = support.workflow_file(self.host_wt).read_bytes()
        code = """
import os, signal, sys
from unittest.mock import patch
from policy import test_gate

real_killpg = os.killpg
def record(pgid, signum):
    assert pgid == int(sys.argv[2])
    if signum != 0:
        assert signum == signal.SIGTERM
        print(f"signal:{pgid}", flush=True)
    real_killpg(pgid, signum)

with patch("os.killpg", side_effect=record):
    test_gate.abort_active_run(sys.argv[1], kill_alive=True)
"""
        waiter = threading.Thread(target=runner.wait)
        waiter.start()
        result = support.existing.run_cmd(
            [sys.executable, "-B", "-c", code, self.host_wt, str(group)], self.tmp,
            env={**self.env, "PYTHONPATH": str(prior)},
        )
        waiter.join(5)
        self.assertIn(f"signal:{group}", result.stdout)
        self.assertIn("buildRuns", result.stderr)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(support.workflow_file(self.host_wt).read_bytes(), before)

    def test_install_check_finds_an_old_path(self):
        prior = support.baseline(self.tmp / "baseline") / "scripts/install-skills.sh"
        target = self.tmp / "target"
        target.mkdir()
        self.ok(support.existing.run_cmd(["bash", prior, "--target", target], self.host_wt, env=self.env))
        result = support.existing.run_cmd(
            ["bash", support.existing.INSTALL_SH, "--target", target, "--check"], self.host_wt, env=self.env,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("WRONG SOURCE", result.stdout + result.stderr)
