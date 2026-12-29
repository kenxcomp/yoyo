"""Ownership proofs that expire, IDs of other users, and the lease and members of an abort."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import stale_run_support as support
import test_stale_run_unit as unit
from policy import pause_fence, process_identity, stale_run, test_gate
from policy.process_identity import OWNED_LIVE, PROVEN_GONE, UNKNOWN
from test_stale_run_unit import HEAD, Clock, processes, run_record


class Ownership(unittest.TestCase):
    def test_witness_that_changes_during_the_proof(self):
        """C3: the proof ends with a second look at the process that it stands on."""
        led = dict(run=run_record(groupStart="leader"), members=())
        leaderless = dict(run=run_record(groupStart="gone"), members=((21, "member"),))
        for name, case, witness, start in (("leader", led, 20, "leader"), ("member", leaderless, 21, "member")):
            for later, is_owned in ((start, True), ("another process", False), (None, False)):
                with self.subTest(witness=name, later=later):
                    system = Clock(processes(**{f"p{witness}": (20, 501), "p22": (20, 501)}), {22: "other"})
                    answers = iter([start])
                    read = system.start_identity
                    system.start_identity = lambda pid: next(answers, later) if pid == witness else read(pid)
                    seen = process_identity.signal_group(case["run"], signal.SIGTERM, members=case["members"],
                                                         system=system)
                    self.assertEqual(seen.status, OWNED_LIVE if is_owned else UNKNOWN)
                    self.assertEqual(system.signals, [(20, signal.SIGTERM)] if is_owned else [])
                    self.assertEqual(seen.members, ((witness, start), (22, "other")) if is_owned else ())

    def test_witness_that_leaves_the_group_during_the_proof(self):
        """C3: setsid() and setpgid() change neither the PID nor the start identity."""
        led = dict(run=run_record(groupStart="leader"), members=())
        leaderless = dict(run=run_record(groupStart="gone"), members=((21, "member"),))
        for name, case, witness, start in (("leader", led, 20, "leader"), ("member", leaderless, 21, "member")):
            for signum in (signal.SIGTERM, signal.SIGKILL):
                for later, is_owned in ((20, True), (witness + 100, False), (0, False)):
                    with self.subTest(witness=name, signum=signum, later=later):
                        system = Clock(processes(**{f"p{witness}": (20, 501), "p22": (20, 501)}),
                                       {witness: start, 22: "other"})
                        read = system.start_identity

                        def start_identity(pid):
                            if pid == 22:  # The last look at another member, after every look at the snapshot.
                                system.processes[witness] = system.processes[witness]._replace(pgid=later)
                            return read(pid)

                        system.start_identity = start_identity
                        seen = process_identity.signal_group(case["run"], signum, members=case["members"],
                                                             system=system)
                        self.assertEqual(seen.status, OWNED_LIVE if is_owned else UNKNOWN)
                        self.assertEqual(system.signals, [(20, signum)] if is_owned else [])

    def test_witness_that_leaves_the_group_during_the_last_look(self):
        """C3: the last question before a signal is one record with the start identity and the group."""
        led = dict(run=run_record(groupStart="leader"), members=())
        leaderless = dict(run=run_record(groupStart="gone"), members=((21, "member"),))
        for name, case, witness, start in (("leader", led, 20, "leader"), ("member", leaderless, 21, "member")):
            for signum in (signal.SIGTERM, signal.SIGKILL):
                for moves in (False, True):
                    with self.subTest(witness=name, signum=signum, moves=moves):
                        system = Clock(processes(**{f"p{witness}": (20, 501), "p22": (20, 501)}),
                                       {witness: start, 22: "other"})
                        asked, read = [], system.start_identity

                        def start_identity(pid):
                            asked.append(pid)
                            if moves and asked.count(witness) == 2:
                                system.processes[witness] = system.processes[witness]._replace(pgid=witness + 100)
                            return read(pid)

                        system.start_identity = start_identity
                        record = system.start_and_group
                        system.start_and_group = lambda pid: (record(pid), asked.append("record"))[0]
                        process_identity.signal_group(case["run"], signum, members=case["members"], system=system)
                        self.assertEqual(asked[-2:], [witness, "record"])
                        self.assertEqual(system.signals, [] if moves else [(20, signum)])

    def test_record_of_a_real_process(self):
        system = process_identity.SYSTEM
        self.assertEqual(system.start_and_group(os.getpid()), (system.start_identity(os.getpid()), os.getpgrp()))
        child = subprocess.Popen(["cat"], stdin=subprocess.PIPE, start_new_session=True)
        try:
            self.assertEqual(system.start_and_group(child.pid), (system.start_identity(child.pid), child.pid))
            self.assertNotEqual(child.pid, os.getpgrp())
        finally:
            child.communicate()
        self.assertIsNone(system.start_and_group(child.pid))

    def test_interrupted_helper_that_is_reaped_gets_no_signal(self):
        """C3: after the child is reaped, its ID can belong to another group."""
        def interrupted(process, **options):
            process.wait()
            raise KeyboardInterrupt

        with mock.patch.object(subprocess.Popen, "communicate", interrupted), \
                mock.patch.object(os, "killpg") as killpg, self.assertRaises(KeyboardInterrupt):
            test_gate._run_limited(["true"], cwd=None, env=None, seconds=5)
        killpg.assert_not_called()

    def test_helper_at_its_limit_ends_with_its_group(self):
        with tempfile.TemporaryDirectory() as folder:
            ready = Path(folder, "ready")

            def expired(process, **options):
                until = time.monotonic() + 15
                while not ready.exists() and time.monotonic() < until:
                    time.sleep(0.02)
                raise subprocess.TimeoutExpired(process.args, 1)

            script = f"sleep 60 & echo $! > '{ready}.new'; mv '{ready}.new' '{ready}'; wait"
            with mock.patch.object(subprocess.Popen, "communicate", expired), \
                    self.assertRaises(subprocess.TimeoutExpired):
                test_gate._run_limited(["sh", "-c", script], cwd=None, env=None, seconds=5)
            descendant, until = int(ready.read_text()), time.monotonic() + 15
            while process_identity.is_living((process_identity.SYSTEM.snapshot() or {}).get(descendant)):
                self.assertLess(time.monotonic(), until, "the descendant of the helper is still alive")
                time.sleep(0.05)

    def test_id_of_another_user_is_a_reused_id(self):
        """C7: macOS does not tell the start identity of such a process, but its user is enough."""
        for start in (dict(runnerStart="runner"), {}):
            with self.subTest(start=start):
                seen = process_identity.observe(run_record(groupStart="leader", **start),
                                                system=Clock(processes(p10=(10, 0))))
                self.assertEqual((seen.status, seen.reused), (PROVEN_GONE, True))
        same_user = process_identity.observe(run_record(groupStart="leader", runnerStart="runner"),
                                             system=Clock(processes(p10=(10, 501))))
        self.assertEqual(same_user.status, UNKNOWN)
        # A managed command can execute a setuid program, so this says nothing about the leader of a group.
        leader = process_identity.observe(run_record(groupStart="leader"), system=Clock(processes(p20=(20, 0))))
        self.assertEqual(leader.status, UNKNOWN)


class Reports(unit.GateFixture):
    def report(self, *, group=None, broken=None):
        """One decision.required report. `broken` is a function of t3-flow.py that only the pause needs to work."""
        flow, points = support.load_script("t3-flow.py"), []
        incident = self.repo / "incident.json"
        incident.write_text(json.dumps(dict(event="decision.required")))
        args = argparse.Namespace(request="r", incident=str(incident), receipt_id=None, pr_published=False,
                                  human_direct=False, op_key=None, thread="w")
        meta = dict(coordinatorThreadId="c", taskThreadId="w",
                    modelConfig=dict(_routing=dict(task="t", thread="c", **(dict(groupId=group) if group else {}))))
        event = dict(event="decision.required", request="r")
        limit = subprocess.TimeoutExpired(["git"], 30)
        with contextlib.ExitStack() as patches:
            patches.enter_context(mock.patch.object(flow.state, "snapshot", return_value=(HEAD, dict(taskMeta=meta))))
            patches.enter_context(mock.patch.object(flow, "peek", return_value=dict(command=dict(request="r"))))
            patches.enter_context(mock.patch.object(flow, "worker", return_value=(event, lambda: None)))
            if broken:
                owner, name = broken(flow)
                patches.enter_context(mock.patch.object(owner, name, side_effect=limit))
            out = patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
            err = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
            value = flow.run_result(args, root=self.repo, system=self.clock, checkpoint=points.append)
        self.assertEqual((value, out.getvalue()), (event, flow.encode(event) + "\n"))
        return points, err.getvalue()

    def test_failure_to_find_the_slot_keeps_the_report(self):
        """C9: the lookups that only the pause needs cannot prevent the report."""
        lease = dict(headSha=HEAD, issuedRevision=5)
        for name, group, broken in (
            ("record", None, lambda flow: (flow, "peek")),
            ("Git directory", None, lambda flow: (flow.discovery, "git_dir_of")),
            ("receipt", "g", lambda flow: (flow.continuation, "normal_result_path")),
        ):
            with self.subTest(lookup=name):
                self.stored = dict(revision=8, lease=lease, activeRun=None)
                points, note = self.report(group=group, broken=broken)
                self.assertEqual(points[:2], ["published", "emitted"])
                self.assertRegex(note, r"^\[T3_PAUSE\] .*timed out.*abort-run --kill\n$")
                self.assertEqual((self.stored["lease"], self.stored.get("pause")), (lease, None))

    def test_claim_path_needs_no_git_process(self):
        self.stored = dict(revision=8, lease=dict(headSha=HEAD, issuedRevision=5), activeRun=None)
        points, note = self.report(broken=lambda flow: (flow.state, "git"))
        self.assertIn("actionable", points)
        self.assertEqual((note, self.stored["lease"]), ("", None))
        self.assertTrue(pause_fence.claim_file(self.repo / ".git", "r").is_file())


class Aborts(unit.GateFixture):
    MEMBERS = [dict(pid=21, start="member")]

    def abort(self, kill=True, checkpoint=None):
        return test_gate._abort(stale_run.Gate(self.repo, 6, self.clock, checkpoint), None, kill)

    def test_override_that_is_issued_after_the_start_survives(self):
        """C4: the intent names the lease from the start of the abort, whoever closes the run."""
        newer = dict(headSha=HEAD, issuedRevision=9)
        for lease in (None, dict(headSha=HEAD), dict(headSha=HEAD, issuedRevision=5)):
            for point in ("observed", "intent-try", None):
                for closer in ("canceller", "runner"):
                    with self.subTest(lease=lease, point=point, closer=closer):
                        self.clock.processes = processes(p20=(20, 501))
                        self.clock.identities = {20: "leader"}
                        self.stored = dict(revision=8, lease=lease,
                                           activeRun=run_record(pid=0, groupStart="leader", issuedRevision=5))
                        reached = []

                        def checkpoint(name):
                            if name == point and name not in reached:
                                self.stored.update(lease=newer, revision=self.stored["revision"] + 1)
                            if name == "terminated" and closer == "runner":
                                self.assertTrue(stale_run.close_run(self.repo, "run", system=self.clock))
                            reached.append(name)

                        self.assertEqual(self.abort(checkpoint=checkpoint), dict(aborted=True, runId="run"))
                        self.assertIsNone(self.stored["activeRun"])
                        self.assertEqual(self.stored["lease"], newer if point else None)
                        self.assertEqual([row["reason"] for row in self.stored["cancelledRuns"]], ["operator-abort"])
                        self.assertEqual(reached.count("intent-try"), 2 if point == "intent-try" else 1)

    def test_existing_intent_keeps_its_lease_and_its_members(self):
        """C6: the recorded members prove a group whose leader has ended. C4: the first intent stays as it is."""
        intent = dict(operationId="o", reason=stale_run.NEWER_STATE, requestedAt="t", leaseRevision=5,
                      members=self.MEMBERS)
        newer = dict(headSha=HEAD, issuedRevision=9)
        self.clock.processes, self.clock.identities = processes(p21=(20, 501)), {21: "member"}
        self.stored = dict(revision=8, lease=None, activeRun=run_record(groupStart="leader", cancel=intent))
        with self.assertRaisesRegex(ValueError, "ACTIVE_RUN_PROCESS_ALIVE"):
            self.abort(kill=False)
        self.assertEqual((self.clock.signals, self.stored["revision"]), ([], 8))

        def checkpoint(name):
            if name == "terminated":
                self.stored.update(lease=newer, revision=self.stored["revision"] + 1)

        self.assertEqual(self.abort(checkpoint=checkpoint), dict(aborted=True, runId="run"))
        self.assertEqual(self.clock.signals, [(20, signal.SIGTERM)])
        self.assertEqual([row["reason"] for row in self.stored["cancelledRuns"]], [stale_run.NEWER_STATE])
        self.assertEqual((self.stored["activeRun"], self.stored["lease"]), (None, newer))

    def test_run_with_the_runner_id_of_another_user(self):
        """C7: triggers keep the record of a reused ID, and plain abort-run clears it."""
        self.clock.processes = processes(p10=(10, 0))
        self.stored = dict(revision=8, lease=None, activeRun=run_record(runnerStart="runner", groupStart="leader"))
        kept = stale_run.cancel_run(self.repo, "run", stale_run.NEWER_STATE, system=self.clock)
        self.assertEqual((kept["status"], self.stored["revision"]), (stale_run.RETAINED, 8))
        self.assertEqual(self.abort(kill=False), dict(aborted=True, runId="run"))
        self.assertIsNone(self.stored["activeRun"])
        self.assertEqual(self.clock.signals, [])


if __name__ == "__main__":
    unittest.main()
