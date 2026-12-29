"""Business checks for decision reports and superseded managed runs."""
import contextlib
import fcntl
import hashlib
import io
import json
import shutil
import sys
import time
import unittest

import test_flow
import observation_support
from policy import stale_run
import stale_run_support as support


class PauseFixture(test_flow.FlowFixture):
    def setup_report(self):
        self.first(direct=True)
        self.host_wt = self.worker
        self.env = {}
        self.tmp = self.home
        event = dict(event="decision.required", summary="Select an option",
                     options=["continue", "pause"], recommendation="pause")
        self.incident = self.file("decision", event)
        self.cli_module = support.load_script("t3-flow.py")
        self.claim_path = support.git_dir(self.worker) / "t3-pause-claims" / hashlib.sha256(
            self.request.encode()
        ).hexdigest()

    start = support.GateFixture.start
    reap = staticmethod(support.GateFixture.reap)
    wait_for = support.GateFixture.wait_for
    live_run = support.GateFixture.live_run

    def gate(self, *args):
        return test_flow.subprocess.run(
            [test_flow.sys.executable, "-B", support.existing.TG_CLI, *args],
            cwd=self.worker, text=True, capture_output=True, timeout=15,
        )

    def lease(self):
        result = self.gate("grant-override", "--reason", "report fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        return support.read_gate(self.worker)["lease"]

    def report(self, checkpoint=None, *, incident=None, system=None):
        args = self.cli_module.parser().parse_args(
            ["result", "--request", self.request, "--thread", "worker", "--incident", incident or self.incident]
        )
        out, err = io.StringIO(), io.StringIO()
        with support.host_environment(self), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            event = self.cli_module.run_result(args, root=self.worker, checkpoint=checkpoint, system=system)
        return event, out.getvalue(), err.getvalue()


class PauseRights(PauseFixture):
    def test_suspended_ungrouped_reports_keep_one_fence(self):
        for point in ("fence-read", "claimed", "pause-try"):
            with self.subTest(point=point):
                fixture = PauseRights("test_suspended_ungrouped_reports_keep_one_fence")
                fixture.setUp()
                try:
                    fixture.check_fence_race(point)
                finally:
                    fixture.doCleanups()

        with self.subTest(point="earlier request"):
            self.check_delayed_request()

    def check_delayed_request(self):
        self.setup_report()
        self.lease()
        earlier = self.request
        subsequent = []

        def resume_task(name):
            if name != "claimed" or subsequent:
                return
            current = self.child("result", "--incident", self.incident)
            self.assertEqual(self.consume(current)["action"], "hold")
            self.prepare(1, "--resolution", self.file("resolution", "Resume the implementation"), batch="resume")
            self.bind("run-next")
            self.assertNotEqual(self.request, earlier)
            self.lease()
            self.report()
            lease = self.lease()
            runner, run, _ = self.live_run()
            subsequent.append((lease, runner, run))

        clock = support.CheckpointClock()
        self.report(resume_task, system=clock)
        self.assertTrue(subsequent, "The earlier report must suspend after claiming its request")
        lease, runner, run = subsequent[0]
        new_claim = self.claim_path.parent / hashlib.sha256(self.request.encode()).hexdigest()
        self.assertTrue(self.claim_path.is_file())
        self.assertTrue(new_claim.is_file())
        gate = support.read_gate(self.worker)
        self.assertEqual(gate["lease"], lease)
        self.assertEqual(gate["activeRun"]["runId"], run["runId"])
        self.assertIsNone(runner.poll())

    def check_fence_race(self, point):
        if not hasattr(self, "incident"):
            self.setup_report()
        self.lease()
        first_revision = support.read_gate(self.worker)["revision"]
        replacement = None
        fences = []
        attempts = 0
        managed = None

        def interleave(name):
            nonlocal replacement, attempts, managed
            if name == "pause-try" and point == name:
                attempts += 1
                if attempts == 1:
                    self.lease()
                    return
            if name == point and replacement is None:
                self.child("result", "--incident", self.incident)
                replacement = self.lease()
                managed = self.live_run()
            if name == "actionable":
                fences.append(support.read_gate(self.worker)["pause"]["revision"])

        clock = support.CheckpointClock()
        self.report(interleave, system=clock)
        self.assertTrue(self.claim_path.is_file(), "A validated pause must claim its request exactly once")
        self.assertIsNotNone(replacement, f"Report never reached {point}")
        gate = support.read_gate(self.worker)
        self.assertEqual(gate["lease"], replacement)
        self.assertEqual(gate["activeRun"]["runId"], managed[1]["runId"])
        self.assertIsNone(managed[0].poll())
        self.assertEqual(fences, [] if point == "fence-read" else [first_revision])

    def test_report_without_a_pause_gives_up_its_right(self):
        with self.subTest(predecessor="held state lock"):
            self.check_held_state_lock()
        with self.subTest(predecessor="unproven group"):
            fixture = PauseRights("test_report_without_a_pause_gives_up_its_right")
            fixture.setUp()
            try:
                fixture.check_unfinishable_predecessor()
            finally:
                fixture.doCleanups()

    def check_held_state_lock(self):
        self.setup_report()
        self.lease()
        lock_path = support.git_dir(self.worker) / "t3-workflow-state.lock"
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            began = time.monotonic()
            _, out, err = self.report()
            elapsed = time.monotonic() - began
        self.assertTrue(self.claim_path.is_file(), "A timed-out fence must consume the report's right")
        self.assertIn("abort-run --kill", err)
        self.assertLessEqual(elapsed, 6.5)
        self.assertIsNone(support.read_gate(self.worker).get("pause"))
        replacement = self.lease()
        runner, active, _ = self.live_run()
        _, replay_out, _ = self.report()
        self.assertEqual(replay_out, out)
        self.assertEqual(support.read_gate(self.worker)["lease"], replacement)
        self.assertEqual(support.read_gate(self.worker)["activeRun"], active)
        self.assertIsNone(runner.poll())

    def check_unfinishable_predecessor(self):
        self.setup_report()
        self.lease()
        runner, active, _ = self.live_run()
        active.pop("groupStart", None)
        fence = support.read_gate(self.worker)["revision"]
        support.seed_gate(self.worker, activeRun=active, pause=dict(
            state="actionable", request="earlier-report",
            slot={"kind": "ungrouped", "receipt": "0" * 64}, holderPid=99999999,
            holderStart="", revision=fence,
        ))
        _, _, err = self.report()
        self.assertIn("abort-run --kill", err)
        self.assertTrue(self.claim_path.is_file())
        self.assertIsNone(runner.poll())
        self.close_fixture_group()
        runner.communicate(timeout=10)
        support.seed_gate(self.worker, pendingFailureDiagnosis=None)
        replacement = self.lease()
        replacement_runner, new_run, _ = self.live_run()
        self.report()
        self.assertEqual(support.read_gate(self.worker)["activeRun"], new_run)
        self.assertEqual(support.read_gate(self.worker)["lease"], replacement)
        self.assertIsNone(replacement_runner.poll())

    def test_claim_file_that_cannot_be_created(self):
        self.setup_report()
        lease = self.lease()
        self.claim_path.parent.write_text("A regular file obstructs the claim directory")
        prior = support.baseline(self.home / "baseline") / "scripts/t3-flow.py"
        state = support.workflow_file(self.worker)
        stored = state.read_bytes()
        support.drop_new_keys(self.worker)
        before = test_flow.subprocess.run(
            [sys.executable, "-B", prior, "result", "--request", self.request, "--thread", "worker",
             "--incident", self.incident], cwd=self.worker, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(before.returncode, 0, before.stderr)
        state.write_bytes(stored)
        event, out, err = self.report()
        self.assertEqual(out, before.stdout)
        self.assertEqual(support.read_gate(self.worker)["lease"], lease)
        self.assertIn("[T3_PAUSE]", err, "An unusable claim directory needs an actionable diagnostic")
        self.assertIn("abort-run --kill", err)
        self.assertEqual(json.loads(out), event)
        self.assertIsNone(support.read_gate(self.worker).get("pause"))

    def test_replays_never_open_a_pause(self):
        self.setup_report()
        self.lease()
        invalid = self.file("invalid-decision", dict(event="decision.required", summary="Missing choices"))
        self.child("result", "--incident", invalid, ok=False)
        self.assertFalse(self.claim_path.exists())
        original, out, _ = self.report()
        self.assertTrue(self.claim_path.is_file(), "The first report must reserve the ungrouped request")
        replacement = self.lease()
        checkpoints = []
        replay, replay_out, _ = self.report(checkpoints.append)
        self.assertEqual((replay, replay_out), (original, out))
        self.assertNotIn("actionable", checkpoints)
        self.assertEqual(support.read_gate(self.worker)["lease"], replacement)

    def test_concurrent_reports_keep_the_living_holder(self):
        self.setup_report()
        self.lease()
        holders = []

        def checkpoint(name):
            if name == "actionable" and not holders:
                first = support.read_gate(self.worker)["pause"]
                holders.append(first)
                self.child("result", "--incident", self.incident)
                self.assertEqual(support.read_gate(self.worker)["pause"], first)

        self.report(checkpoint)
        self.assertEqual(len(holders), 1, "The checkpoint must expose the living holder")
        self.assertIsNone(support.read_gate(self.worker).get("pause"))


class GroupedReport(observation_support.ObservationFixture):
    def prepare_report(self, kind):
        if kind != "ungrouped":
            self.boot()
        self.launch()
        self.prepare()
        self.bind()
        self.host_wt = self.worker
        self.request = self.payload["clientRequestId"]
        self.incident = self.file("incident", dict(event="decision.required", summary="Choose a path",
                                                 options=["continue", "pause"], recommendation="pause"))
        self.args = ["result", "--request", self.request, "--thread", "worker-A",
                     "--incident", self.incident, "--no-send"]
        if kind == "human-direct":
            self.args += ["--human-direct", "--op-key", "pause-fixture"]

    ok = support.GateFixture.ok
    start = support.GateFixture.start
    reap = staticmethod(support.GateFixture.reap)
    wait_for = support.GateFixture.wait_for
    live_run = support.GateFixture.live_run

    def gate(self, *args):
        return self.run_command([sys.executable, "-B", support.existing.TG_CLI, *args], cwd=self.worker)

    def report(self, script=None):
        return self.run_command([sys.executable, "-B", script or support.ROOT / "scripts/t3-flow.py", *self.args],
                                cwd=self.worker)

    def report_at(self, checkpoint, action, *extra):
        code = """
import importlib.util, os, sys
path, point, action = sys.argv[1:4]
spec = importlib.util.spec_from_file_location("flow", path)
flow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flow)

def checkpoint(name):
    if name == point:
        if action == "die":
            os._exit(83)
        print("at:" + name, flush=True)
        sys.stdin.readline()

flow.run_result(flow.parser().parse_args(sys.argv[4:]), checkpoint=checkpoint)
"""
        command = [sys.executable, "-B", "-c", code, str(support.ROOT / "scripts/t3-flow.py"),
                   checkpoint, action, *self.args, *extra]
        if action != "hold":
            return self.run_command(command, cwd=self.worker)
        process = test_flow.subprocess.Popen(command, cwd=self.worker, env=self.env, text=True,
                                            stdin=test_flow.subprocess.PIPE, stdout=test_flow.subprocess.PIPE,
                                            stderr=test_flow.subprocess.PIPE)
        self.addCleanup(self.reap, process, False)
        return process

    def issue(self):
        return json.loads(self.ok(self.gate("grant-override", "--reason", "flow fixture")))["lease"]


class Pause(GroupedReport):
    def test_each_report_kind_ends_the_run_and_the_lease(self):
        for kind in ("normal", "human-direct", "ungrouped"):
            with self.subTest(kind=kind):
                fixture = Pause("test_each_report_kind_ends_the_run_and_the_lease")
                fixture.setUp()
                try:
                    fixture.check_report_kind(kind)
                finally:
                    fixture.doCleanups()

        with self.subTest(kind="new human-direct operation"):
            fixture = Pause("test_each_report_kind_ends_the_run_and_the_lease")
            fixture.setUp()
            try:
                fixture.check_new_human_direct()
            finally:
                fixture.doCleanups()

    def check_new_human_direct(self):
        self.prepare_report("normal")
        normal = self.report()
        self.consume(json.loads(self.ok(normal)))
        self.issue()
        _, run, _ = self.live_run()
        self.args += ["--human-direct", "--op-key", "new-decision"]
        self.ok(self.report())
        gate = support.read_gate(self.worker)
        self.assertIsNone(gate["activeRun"], "A fresh human-direct op-key must cancel after normal consumption")
        self.assertEqual([row["runId"] for row in gate["cancelledRuns"]], [run["runId"]])

    def fake_transport(self):
        log = self.tmp / "wake.jsonl"
        executable = self.tmp / "fake-acp"
        executable.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            "assert sys.argv[2] == '-'\n"
            f"with open({str(log)!r}, 'a') as f:\n"
            "    f.write(json.dumps([sys.argv[1], json.load(sys.stdin)]) + '\\n')\n"
            "print('{\"ok\":true}')\n"
        )
        executable.chmod(0o755)
        self.env.pop("T3_FLOW_AUTO_DELIVER", None)
        self.env.update(T3_ACP_MCP_NODE="node-test", T3_ACP_MCP_CALL=str(executable))
        self.args = ["--deliver" if item == "--no-send" else item for item in self.args]
        return log

    def check_report_kind(self, kind):
        self.prepare_report(kind)
        wake_log = self.fake_transport() if kind == "normal" else None
        self.issue()
        runner, run, _ = self.live_run()
        snapshot = self.tmp / "git-before-report"
        shutil.copytree(self.repo / ".git", snapshot)
        baseline = support.baseline(self.tmp / "baseline")
        support.drop_new_keys(self.worker)
        before = self.report(baseline / "scripts/t3-flow.py")
        self.ok(before)
        if wake_log is not None:
            baseline_wakes = wake_log.read_text().splitlines()
            self.assertEqual(len(baseline_wakes), 1)
            wake_log.unlink()
        (self.repo / ".git").rename(self.tmp / "git-after-baseline")
        snapshot.rename(self.repo / ".git")
        current = self.report()
        self.assertEqual(self.ok(current), before.stdout)
        if wake_log is not None:
            current_wakes = wake_log.read_text().splitlines()
            self.assertEqual(len(current_wakes), 1)
            self.assertEqual(json.loads(current_wakes[0].replace(str(support.ROOT), "@PLUGIN@")),
                             json.loads(baseline_wakes[0].replace(str(baseline), "@PLUGIN@")))
        self.assertEqual(current.stderr.replace(str(support.ROOT), "@PLUGIN@"),
                         before.stderr.replace(str(baseline), "@PLUGIN@"))
        gate = support.read_gate(self.worker)
        self.assertIsNone(gate.get("activeRun"), "A decision report must cancel the managed run")
        self.assertIsNone(gate.get("lease"))
        self.assertEqual([(item["runId"], item["reason"]) for item in gate["cancelledRuns"]],
                         [(run["runId"], "decision-required")])
        _, err = runner.communicate(timeout=10)
        self.assertIn("[T3_TEST_GATE_CANCELLED]", err)
        self.consume(json.loads(current.stdout))
        replacement = self.issue()
        new_runner, new_run, _ = self.live_run()
        replay = self.report()
        if kind == "ungrouped":
            # An ungrouped request is closed by its consumption, as in the baseline.
            self.assertEqual(replay.returncode, 1, replay.stdout)
            self.assertIn("unbound or closed request", replay.stderr)
        else:
            self.assertEqual(self.ok(replay), current.stdout)
            delivery = next(line for line in current.stderr.splitlines() if line.startswith("T3_FLOW_DELIVERY_JSON="))
            receipt = json.loads(delivery.split("=", 1)[1])["receiptId"]
            explicit = self.run_command(
                [sys.executable, "-B", support.ROOT / "scripts/t3-flow.py", *self.args, "--receipt-id", receipt],
                cwd=self.worker,
            )
            self.assertEqual(self.ok(explicit), current.stdout)
        current_gate = support.read_gate(self.worker)
        self.assertEqual(current_gate["activeRun"]["runId"], new_run["runId"])
        self.assertEqual(current_gate["lease"], replacement)
        self.assertIsNone(new_runner.poll())

    def test_unused_lease_is_revoked_and_other_events_change_nothing(self):
        with self.subTest(case="live run"):
            self.check_other_events_leave_run()
        with self.subTest(case="unused lease"):
            fixture = Pause("test_unused_lease_is_revoked_and_other_events_change_nothing")
            fixture.setUp()
            try:
                fixture.check_unused_lease()
            finally:
                fixture.doCleanups()

    def check_unused_lease(self):
        self.prepare_report("ungrouped")
        lease = self.issue()
        decision = self.args
        blocked = self.file("blocked", dict(event="blocked", summary="Unrelated report"))
        self.args = [blocked if arg == self.incident else arg for arg in decision]
        self.ok(self.report())
        self.assertEqual(support.read_gate(self.worker)["lease"], lease)
        self.args = decision
        self.ok(self.report())
        self.assertIsNone(support.read_gate(self.worker)["lease"], "An unused covered lease must be revoked")

    def check_other_events_leave_run(self):
        self.prepare_report("ungrouped")
        lease = self.issue()
        runner, active, _ = self.live_run()
        blocked = self.file("blocked", dict(event="blocked", summary="Unrelated report"))
        self.args = [blocked if item == self.incident else item for item in self.args]
        self.ok(self.report())
        gate = support.read_gate(self.worker)
        self.assertEqual(gate["lease"], lease)
        self.assertEqual(gate["activeRun"], active)
        self.assertIsNone(runner.poll())

    def test_admission_waits_for_a_living_report(self):
        self.prepare_report("normal")
        lease = self.issue()
        holder = self.report_at("prepared", "hold")
        import select
        readable, _, _ = select.select([holder.stdout], [], [], 12)
        self.assertTrue(readable, "Grouped report did not reach the prepared fence")
        self.assertEqual(holder.stdout.readline().strip(), "at:prepared",
                         "A grouped report must prepare before publishing")
        for args in (
            ("grant-override", "--reason", "blocked"),
            ("unlock-final", "--purpose", "direct-final", "--reason", "blocked"),
            ("run", "--", "true"),
        ):
            with self.subTest(args=args):
                blocked = self.gate(*args)
                self.assertIn("PAUSE_IN_PROGRESS", blocked.stderr)
                self.assertIn("retry", blocked.stderr)
        self.assertEqual(support.read_gate(self.worker)["lease"], lease)
        holder.communicate(input="continue\n", timeout=10)
        self.issue()

    def test_legacy_lease_is_revoked_after_the_counter_moved(self):
        self.prepare_report("ungrouped")
        lease = self.issue()
        lease.pop("issuedRevision", None)
        support.seed_gate(self.worker, lease=lease)
        before = support.read_gate(self.worker)["revision"]
        self.ok(self.gate("check", "--command", "echo ok"))
        denied = self.gate("check", "--command", "pytest")
        self.assertNotEqual(denied.returncode, 0)
        self.assertGreater(support.read_gate(self.worker)["revision"], before)
        self.ok(self.report())
        self.assertIsNone(support.read_gate(self.worker)["lease"])

    def test_crash_points_of_grouped_reports(self):
        with self.subTest(case="crash"):
            self.check_grouped_crashes()
        with self.subTest(case="publication failure"):
            fixture = Pause("test_crash_points_of_grouped_reports")
            fixture.setUp()
            try:
                fixture.check_grouped_publication_failure()
            finally:
                fixture.doCleanups()

    def check_grouped_crashes(self):
        self.prepare_report("normal")
        lease = self.issue()
        before = self.report_at("prepared", "die")
        self.assertEqual(before.returncode, 83, "The reporter must stop after preparing and before publishing")
        self.assertEqual(support.read_gate(self.worker)["lease"], lease)
        self.issue()
        after = self.report_at("published", "die")
        self.assertEqual(after.returncode, 83)
        self.assertEqual(support.read_gate(self.worker)["pause"]["state"], "prepared")
        self.ok(self.report())
        self.assertIsNone(support.read_gate(self.worker)["lease"])

    def check_grouped_publication_failure(self):
        self.prepare_report("normal")
        lease = self.issue()
        runner, active, _ = self.live_run()
        wrapper = """
import importlib.util, sys
from pathlib import Path
from unittest.mock import patch
spec = importlib.util.spec_from_file_location("flow", sys.argv[1])
flow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flow)
args = flow.parser().parse_args(sys.argv[3:])
reached = Path(sys.argv[2])

def checkpoint(name):
    if name == "prepared":
        reached.touch()

def reject(*args, **kwargs):
    raise ValueError("fixture rejected grouped publication")

with patch.object(flow.continuation, "publish_normal_result", reject):
    flow.run_result(args, checkpoint=checkpoint)
"""
        reached = self.tmp / "prepared"
        result = self.run_command(
            [sys.executable, "-B", "-c", wrapper, support.ROOT / "scripts/t3-flow.py", reached, *self.args],
            cwd=self.worker,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fixture rejected grouped publication", result.stderr)
        self.assertTrue(reached.exists(), "The rejected report must reach the prepared fence before failing")
        gate = support.read_gate(self.worker)
        self.assertIsNone(gate.get("pause"))
        self.assertEqual(gate["lease"], lease)
        self.assertEqual(gate["activeRun"], active)
        self.assertIsNone(runner.poll())

    def test_crash_points_of_ungrouped_reports(self):
        self.prepare_report("ungrouped")
        lease = self.issue()
        claimed = self.report_at("claimed", "die")
        self.assertEqual(claimed.returncode, 83, "The reporter must stop after claiming and before writing its fence")
        self.assertEqual(support.read_gate(self.worker)["lease"], lease)
        self.assertIsNone(support.read_gate(self.worker).get("pause"))
        self.ok(self.report())
        self.assertEqual(support.read_gate(self.worker)["lease"], lease)

    def test_every_recovery_caller_finishes_once(self):
        for caller in ("unlock", "consume", "reconcile", "resume-convergence"):
            with self.subTest(caller=caller):
                fixture = Pause("test_every_recovery_caller_finishes_once")
                fixture.setUp()
                try:
                    fixture.check_recovery(caller)
                finally:
                    fixture.doCleanups()

    def crash_before_finish(self, args, cwd=None):
        wrapper = """
import os, runpy, sys
from unittest.mock import patch
from policy import pause_fence

def crash(*args, **kwargs):
    os._exit(84)

sys.argv = sys.argv[1:]
with patch.object(pause_fence, "finish_pause", crash):
    runpy.run_path(sys.argv[0], run_name="__main__")
"""
        return self.run_command(
            [sys.executable, "-B", "-c", wrapper, support.ROOT / "scripts/t3-flow.py", *args],
            cwd=cwd or self.repo, env={**self.env, "PYTHONPATH": str(support.ROOT)},
        )

    def seed_pending_convergence(self, receipt):
        wrapper = """
import sys
from communication.reconcile import reconcile_receipt
try:
    reconcile_receipt(
        sys.argv[1], group_id=sys.argv[2], task_id=sys.argv[3], dispatcher_thread=sys.argv[4], epoch=1,
        receipt_id=sys.argv[5], _simulate_crash_after_flow=True,
        run_observation=dict(runId="run-human", status="completed", idle=True, runOrdinal=2,
                             currentRecordRunOrdinal=1, triggerSource="user", assistantMessages=[sys.argv[6]]),
    )
except RuntimeError:
    pass
"""
        self.ok(self.run_command(
            [sys.executable, "-B", "-c", wrapper, self.repo, self.group_id, self.task, self.dispatcher,
             receipt["receiptId"], receipt["reportAttestation"]],
            env={**self.env, "PYTHONPATH": str(support.ROOT)},
        ))
        self.assertTrue(json.loads(self.flow_path().read_text()).get("pendingGroupConvergence"))

    def check_recovery(self, caller):
        kinds = dict(unlock="ungrouped", consume="normal", reconcile="human-direct",
                     **{"resume-convergence": "human-direct"})
        kind = kinds[caller]
        self.prepare_report(kind)
        self.issue()
        _, managed, _ = self.live_run()
        self.assertEqual(self.report_at("actionable", "die").returncode, 83)
        previous = support.read_gate(self.worker)["lease"]
        if caller == "unlock":
            replacement = self.issue()
            self.assertGreater(replacement["issuedRevision"], previous["issuedRevision"])
        else:
            # The repeated report gives the receipt and dies before it can finish the pause itself.
            emitted = self.crash_before_finish(self.args, cwd=self.worker)
            self.assertEqual(emitted.returncode, 84, emitted.stderr)
            event = json.loads(emitted.stdout)
            attest = next(line for line in emitted.stderr.splitlines() if line.startswith("T3_FLOW_DELIVERY_JSON="))
            receipt = json.loads(attest.split("=", 1)[1])
            if caller == "consume":
                consume = ["consume", *self.flow_flags(), "--thread", "worker-A", "--run", "run-A",
                           "--channel", "message", "--result", self.file("result", event),
                           "--status", "completed", "--idle"]
                crashed = self.crash_before_finish(consume)
                self.assertEqual(crashed.returncode, 84, crashed.stderr)
                self.assertEqual(support.read_gate(self.worker)["lease"], previous)
                self.assertIsNotNone(support.read_gate(self.worker).get("pause"))
            if caller == "consume":
                self.assertEqual(self.consume(event)["action"], "duplicate")
            else:
                args = ["group", "reconcile", *self.group_flags(), "--task", self.task, "--no-send"]
                if caller == "resume-convergence":
                    self.seed_pending_convergence(receipt)
                    args += ["--resume-convergence"]
                    crashed = self.crash_before_finish(args)
                    self.assertEqual(crashed.returncode, 84, crashed.stderr)
                    flow = json.loads(self.flow_path().read_text())
                    self.assertIsNone(flow.get("pendingGroupConvergence"))
                    self.assertEqual(support.read_gate(self.worker)["lease"], previous)
                    self.assertIsNotNone(support.read_gate(self.worker).get("pause"))
                else:
                    observation = self.file("observed", dict(runId="run-human", status="completed", idle=True,
                        runOrdinal=2, currentRecordRunOrdinal=1, triggerSource="user",
                        assistantMessages=[receipt["reportAttestation"]]))
                    args += ["--receipt-id", receipt["receiptId"], "--run-observation", observation]
                recovered = self.flow(*args)
                if caller == "resume-convergence":
                    self.assertFalse(recovered["resumed"])
            self.assertIsNone(support.read_gate(self.worker)["lease"])
            replacement = self.issue()
        gate = support.read_gate(self.worker)
        self.assertIsNone(gate.get("pause"))
        self.assertIsNone(gate["activeRun"])
        self.assertEqual([row["runId"] for row in gate["cancelledRuns"]], [managed["runId"]])
        self.ok(self.report())
        after = support.read_gate(self.worker)
        self.assertEqual(after["cancelledRuns"], gate["cancelledRuns"])
        self.assertEqual(after["lease"], replacement)


class NewerState(support.GateFixture, unittest.TestCase):
    def start_and_advance(self):
        self.ok(self.override())
        runner, run, _ = self.live_run()
        self.git("commit", "--allow-empty", "-m", "New HEAD with the same tree")
        self.assertEqual(self.git("rev-parse", "HEAD^{tree}"), run["treeHash"])
        return runner, run

    def test_commit_unlock_and_run_without_manual_steps(self):
        with self.subTest(admission="unlock", tree="identical"):
            self.check_new_commit()
        with self.subTest(admission="standard-final", tree="identical"):
            fixture = NewerState("test_commit_unlock_and_run_without_manual_steps")
            fixture.setUp()
            try:
                path = support.workflow_file(fixture.host_wt)
                state = json.loads(path.read_text())
                state["taskMeta"].update(workflowTier="single-track", tddExemptReason="integration fixture")
                path.write_text(json.dumps(state))
                fixture.check_new_commit(purpose="standard-final")
            finally:
                fixture.doCleanups()
        with self.subTest(admission="override", tree="changed"):
            fixture = NewerState("test_commit_unlock_and_run_without_manual_steps")
            fixture.setUp()
            try:
                fixture.check_new_commit(change_tree=True)
            finally:
                fixture.doCleanups()

    def check_new_commit(self, *, change_tree=False, purpose="stage2-final"):
        if change_tree:
            self.ok(self.override())
            runner, run, _ = self.live_run()
            (self.host_wt / "app.py").write_text("VALUE = 2\n")
            self.git("commit", "-am", "Change the candidate tree")
            self.assertNotEqual(self.git("rev-parse", "HEAD^{tree}"), run["treeHash"])
            self.ok(self.override())
            self.assertIsNone(self.status()["activeRun"], "A superseding override must end the old run before issuance")
        else:
            runner, run = self.start_and_advance()
            result = self.tg("unlock-final", "--purpose", purpose, "--reason", "new candidate")
            self.assertEqual(result.returncode, 0, "A newer HEAD must unlock without manual abort: " + result.stderr)
        _, err = runner.communicate(timeout=10)
        self.assertIn("[T3_TEST_GATE_CANCELLED]", err)
        self.ok(self.tg("run", "--command", "echo suite-affected"))
        records = self.status()["cancelledRuns"]
        self.assertEqual([(rec["runId"], rec["reason"]) for rec in records], [(run["runId"], "newer-state")])

    def test_replacement_lease_survives(self):
        with self.subTest(event="natural settlement"):
            self.check_settlement_lease()
        with self.subTest(event="newer-state cancellation"):
            fixture = NewerState("test_replacement_lease_survives")
            fixture.setUp()
            try:
                fixture.check_newer_state_lease()
            finally:
                fixture.doCleanups()

    def check_newer_state_lease(self):
        runner, active = self.start_and_advance()
        new_head = self.git("rev-parse", "HEAD")
        replacement = []

        def checkpoint(name):
            if name == "intent-written" and not replacement:
                self.git("reset", "--keep", active["headSha"])
                try:
                    self.ok(self.override("--runs", "4"))
                    replacement.append(self.status()["lease"])
                finally:
                    self.git("reset", "--keep", new_head)

        with support.host_environment(self):
            result = stale_run.cancel_run(self.host_wt, active["runId"], "newer-state", checkpoint=checkpoint,
                                          system=support.CheckpointClock())
        self.assertEqual(result["status"], "cancelled")
        self.assertTrue(replacement)
        self.assertEqual(support.read_gate(self.host_wt)["lease"], replacement[0])
        _, stderr = runner.communicate(timeout=10)
        self.assertIn("[T3_TEST_GATE_CANCELLED]", stderr)

    def check_settlement_lease(self):
        self.xcode()
        release = self.tmp / "release-build"
        binary = self.tmp / "xcodebuild"
        binary.write_text('#!/bin/sh\nfor i in $(seq 1 120); do [ -f "$RELEASE" ] && exit 0; sleep 0.1; done\nexit 1\n')
        self.env["RELEASE"] = str(release)
        self.ok(self.override())
        run = self.start([sys.executable, "-B", support.existing.TG_CLI, "run", "--", "xcodebuild", "test",
                          "-only-testing:AppTests"])
        def finish_runner():
            release.touch()
            run.communicate(timeout=12)

        self.addCleanup(finish_runner)
        self.wait_for(lambda: (support.read_gate(self.host_wt).get("activeRun") or {}).get("pgid"))
        self.ok(self.override("--runs", "4"))
        replacement = self.status()["lease"]
        release.touch()
        _, err = run.communicate(timeout=10)
        self.assertEqual(run.returncode, 0, err)
        self.assertEqual(self.status()["lease"], replacement,
                         "Natural settlement must leave the replacement lease alone")

    def test_stage3_unlock_cancels_only_after_every_other_check(self):
        runner, run = self.start_and_advance()
        path = support.workflow_file(self.host_wt)
        state = json.loads(path.read_text())
        state["stage"] = "stage3-cr-pr"
        path.write_text(json.dumps(state))
        args = ("unlock-final", "--purpose", "stage3-final", "--reason", "reviewed retry")
        before = support.read_gate(self.host_wt)["lease"]
        no_convergence = self.tg(*args, "--base", "main")
        self.assertNotEqual(no_convergence.returncode, 0)
        self.assertIsNone(runner.poll())
        self.assertEqual(support.read_gate(self.host_wt)["lease"], before)
        self.converge()
        self.assertNotEqual(self.tg(*args, "--base", "HEAD").returncode, 0)
        self.assertIsNone(runner.poll())
        retry_command = "echo suite-red"
        saved = support.read_gate(self.host_wt)
        support.seed_gate(self.host_wt, activeRun=None)
        self.ok(self.tg("record-full-failure", "--command", retry_command, "--tier", "task-full",
                        "--exit-code", "1", "--duration-ms", "20"))
        self.ok(self.tg("record-failure-cause", "--category", "flaky-or-env",
                        "--summary", "Retry was interrupted", "--prevention", "Retry when ready"))
        support.seed_gate(self.host_wt, activeRun=run, lease=saved["lease"], scope=saved["scope"])
        self.ok(self.tg(*args, "--base", "main"))
        self.assertEqual(self.status()["cancelledRuns"][-1]["runId"], run["runId"])
        strict = self.cr("verify-final-gate", "--base", "main", "--require-verified")
        self.assertNotEqual(strict.returncode, 0)
        self.ok(self.tg("run", "--command", retry_command))
        self.ok(self.cr("verify-final-gate", "--base", "main", "--require-verified"))

    def test_strict_final_gate_and_option_rules(self):
        _, run = self.start_and_advance()
        self.converge()
        strict = self.cr("verify-final-gate", "--base", "main")
        self.assertNotEqual(strict.returncode, 0)
        self.assertIn("activeRun", strict.stdout)
        allowed = self.cr("verify-final-gate", "--base", "main", "--allow-superseded-run")
        self.assertIn("SUPERSEDED_RUN=" + run["runId"], self.ok(allowed))
        invalid = self.cr("verify-final-gate", "--base", "main", "--allow-superseded-run", "--require-verified")
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn("cannot be combined", invalid.stderr)

    def test_same_state_refuses(self):
        self.ok(self.override())
        _, run, _ = self.live_run()
        self.assertIn("RUN_ALREADY_IN_PROGRESS", self.unlock().stderr)
        self.assertEqual(self.status()["activeRun"]["runId"], run["runId"])
