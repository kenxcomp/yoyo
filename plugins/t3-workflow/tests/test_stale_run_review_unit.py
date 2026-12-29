"""Ownership proofs that expire, IDs of other users, and the lease and members of an abort."""
import argparse
import contextlib
import errno
import io
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import stale_run_support as support
import test_stale_run_unit as unit
from communication import group_cli
from policy import invocation_error, pause_fence, process_identity, stale_run, test_gate
from policy.process_identity import OWNED_LIVE, PROVEN_GONE, UNKNOWN
from test_stale_run_unit import HEAD, PAUSE, Clock, processes, run_record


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

    def test_member_of_another_group_is_never_recorded(self):
        """C3: a process that has left the group, or that has the ID of a former member, proves nothing later."""
        led = run_record(groupStart="leader")
        listed = processes(p20=(20, 501), p21=(20, 501), p22=(20, 501), p23=(20, 0))
        for signum in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(signum=signum):
                system = Clock(dict(listed), {20: "leader", 21: "member", 22: "stranger", 23: "foreign"})
                system.snapshot = lambda timeout=None: listed
                system.processes[22] = system.processes[22]._replace(pgid=99)
                seen = process_identity.observe(led, system=system)
                self.assertEqual((seen.status, seen.members), (OWNED_LIVE, ((20, "leader"), (21, "member"))))
                # The group has ended, and its number belongs to a new group with the stranger and without a leader.
                later = Clock(processes(p22=(20, 501)), {22: "stranger"})
                after = process_identity.signal_group(led, signum, members=seen.members, system=later)
                self.assertEqual((after.status, later.signals), (UNKNOWN, []))

    def test_leaderless_witness_is_in_the_group(self):
        """C3: a known member that has left the group is no witness, and the next one that is still there is."""
        listed = processes(p21=(20, 501), p22=(20, 501))
        system = Clock(dict(listed), {21: "left", 22: "stays"})
        system.snapshot = lambda timeout=None: listed
        system.processes[21] = system.processes[21]._replace(pgid=99)
        seen = process_identity.signal_group(run_record(groupStart="gone"), signal.SIGTERM,
                                             members=((21, "left"), (22, "stays")), system=system)
        self.assertEqual((seen.status, seen.members), (OWNED_LIVE, ((22, "stays"),)))
        self.assertEqual(system.signals, [(20, signal.SIGTERM)])

    def test_absence_needs_the_answer_of_the_system(self):
        """C11: only ESRCH proves it, and killpg(0) and killpg(1) are never asked."""
        system = process_identity.SYSTEM
        with mock.patch.object(os, "kill") as kill, mock.patch.object(os, "killpg") as killpg:
            for number, is_group, answer in ((0, False, True), (-5, False, True), (0, True, True), (-5, True, True),
                                             (1, True, False)):
                self.assertEqual(system.is_absent(number, is_group=is_group), answer)
            self.assertEqual((kill.mock_calls, killpg.mock_calls), ([], []))
            for error, answer in ((None, False), (errno.ESRCH, True), (errno.EPERM, False), (errno.EINVAL, False)):
                kill.side_effect = killpg.side_effect = error and OSError(error, "answer")
                for is_group, asked in ((False, kill), (True, killpg)):
                    self.assertEqual(system.is_absent(20, is_group=is_group), answer)
                    asked.assert_called_with(20, 0)

    def test_observation_without_a_process_list(self):
        """C11: absence and a later boot are proofs without a list. Nothing else is one, and nothing gets a signal."""
        for absent, booted, status, is_reused in (((10, 20), 0.0, PROVEN_GONE, False), ((10,), 0.0, UNKNOWN, False),
                                                  ((20,), 0.0, UNKNOWN, False), ((), 0.0, UNKNOWN, False),
                                                  ((), 4e9, PROVEN_GONE, True)):
            with self.subTest(absent=absent, booted=booted):
                system = Clock(None, {10: "runner", 20: "leader"})
                system.absent, system.boot_time = absent, lambda: booted
                seen = process_identity.signal_group(run_record(runnerStart="runner", groupStart="leader"),
                                                     signal.SIGTERM, system=system)
                self.assertEqual((seen.status, seen.reused, seen.group_ended),
                                 (status, is_reused, status == PROVEN_GONE))
                self.assertEqual((seen.is_pending, seen.members, system.signals), (False, (), []))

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


class Launcher(unittest.TestCase):
    """C3: the right to forward a signal ends before the ID of the child is free, on every supported platform."""

    @contextlib.contextmanager
    def wait_without_waitid(self):
        """What Python on macOS has before 3.13."""
        if not hasattr(os, "waitid"):
            yield
            return
        with mock.patch.object(os, "waitid"):
            del os.waitid
            yield

    def ways(self):
        if hasattr(os, "waitid"):
            yield "waitid", contextlib.nullcontext
        if hasattr(select, "kqueue"):
            yield "kqueue", self.wait_without_waitid

    def launch(self, script):
        launch = invocation_error._Launch(None, True)
        self.addCleanup(launch.discard)
        self.assertIsNone(launch.start(invocation_error._orders(["/bin/sh", "-c", script], dict(os.environ))))
        return launch

    def test_no_signal_is_forwarded_around_the_reap(self):
        for name, way in self.ways():
            for has_ended in (False, True):
                with self.subTest(way=name, has_ended=has_ended), way():
                    launch = self.launch("exit 7" if has_ended else "sleep 0.3; exit 7")
                    if has_ended:
                        launch.proc.stdout.read()  # The end of the output, then the end of the process.
                        until = time.monotonic() + 15
                        system, pid = process_identity.SYSTEM, launch.proc.pid
                        while process_identity.is_living((system.snapshot() or {}).get(pid)):
                            self.assertLess(time.monotonic(), until, "the child is still alive")
                            time.sleep(0.02)
                    reap, moments = launch.proc.wait, []

                    def wait(*args, **options):
                        launch.forward(signal.SIGTERM)
                        code = reap(*args, **options)
                        moments.append("reaped")
                        launch.forward(signal.SIGTERM)
                        return code

                    with mock.patch.object(launch.proc, "wait", wait), mock.patch.object(os, "killpg") as killpg:
                        self.assertEqual(launch.wait(), 7)
                    self.assertEqual(moments, ["reaped"])
                    killpg.assert_not_called()

    def test_signal_during_the_wait_reaches_the_child(self):
        """Control: the wait for the end does not hold back a signal."""
        for name, way in self.ways():
            with self.subTest(way=name), way():
                launch = self.launch("echo ready; sleep 60")
                self.assertEqual(launch.proc.stdout.readline(), b"ready\n")
                previous = signal.signal(signal.SIGALRM, lambda *_: launch.forward(signal.SIGTERM))
                try:
                    signal.setitimer(signal.ITIMER_REAL, 0.3)
                    self.assertEqual(launch.wait(), -signal.SIGTERM)
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    signal.signal(signal.SIGALRM, previous)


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
            ("record", "g", lambda flow: (flow, "peek")),
            ("Git directory", None, lambda flow: (flow.discovery, "git_dir_of")),
            ("receipt", "g", lambda flow: (flow.continuation, "normal_result_path")),
        ):
            with self.subTest(lookup=name):
                self.stored = dict(revision=8, lease=lease, activeRun=None)
                points, note = self.report(group=group, broken=broken)
                self.assertEqual(points[:2], ["published", "emitted"])
                self.assertRegex(note, r"^\[T3_PAUSE\] .*timed out.*abort-run --kill\n$")
                self.assertEqual((self.stored["lease"], self.stored.get("pause")), (lease, None))

    def test_failing_record_lookup_keeps_the_only_right(self):
        """C9: an ungrouped report needs no record for its claim, so its repetition has no right to a newer lease."""
        self.stored = dict(revision=8, lease=dict(headSha=HEAD, issuedRevision=5), activeRun=None)
        points, note = self.report(broken=lambda flow: (flow, "peek"))
        self.assertTrue(pause_fence.claim_file(self.repo / ".git", "r").is_file())
        self.assertEqual((points.count("claimed"), points.count("actionable"), note), (1, 1, ""))
        self.assertEqual((self.stored["lease"], self.stored.get("pause")), (None, None))
        newer = dict(headSha=HEAD, issuedRevision=self.stored["revision"] + 1)
        self.stored.update(lease=newer, revision=self.stored["revision"] + 1)
        points, _ = self.report()
        self.assertNotIn("claimed", points)
        self.assertEqual((self.stored["lease"], self.stored.get("pause")), (newer, None))

    def test_refused_ungrouped_report_takes_no_right(self):
        """C9: the real publisher refuses before the claim, because the slot no longer looks at the record."""
        flow, lease = support.load_script("t3-flow.py"), dict(headSha=HEAD, issuedRevision=5)
        incident = self.repo / "incident.json"
        incident.write_text(json.dumps(dict(event="decision.required")))
        meta = dict(coordinatorThreadId="c", taskThreadId="w", modelConfig=dict(_routing=dict(task="t", thread="c")))
        record = dict(command=dict(request="r"), thread="w", worker=str(self.repo))
        for name, changes, options in (
            ("earlier request", dict(command=dict(request="next")), {}), ("other thread", dict(thread="x"), {}),
            ("other worktree", dict(worker="/elsewhere"), {}), ("closed", dict(event="decision.required"), {}),
            ("caller", {}, dict(thread="x")), ("human-direct", dict(event="blocked"), dict(human_direct=True)),
        ):
            with self.subTest(case=name):
                self.stored = dict(revision=8, lease=lease, activeRun=None)
                args = argparse.Namespace(**dict(dict(op="result", request="r", incident=str(incident), receipt_id=None,
                                                      pr_published=False, human_direct=False, op_key=None, thread="w"),
                                                 **options))
                opened = contextlib.nullcontext(dict(record, **changes))
                with mock.patch.object(flow.state, "snapshot", return_value=(HEAD, dict(taskMeta=meta))), \
                        mock.patch.object(flow, "transaction", return_value=opened), \
                        self.assertRaisesRegex(ValueError, "unbound or closed request"):
                    flow.run_result(args, root=self.repo, system=self.clock)
                self.assertFalse((self.repo / ".git" / pause_fence.CLAIM_DIRECTORY).exists())
                self.assertEqual(self.stored, dict(revision=8, lease=lease, activeRun=None))

    def test_failure_after_a_committed_reconciliation(self):
        """C9: recovery looks up the Worker after the commit, and its failure changes neither result nor delivery."""
        from communication import store, transport
        args = argparse.Namespace(group_op="reconcile", group="g", task="t", dispatcher="d", epoch=1, receipt_id="x",
                                  run_observation="-", publication=None, confirm_command_id=None,
                                  resume_convergence=False, deliver=True, no_send=False)
        limit = subprocess.TimeoutExpired(["git"], 30)
        group = dict(groupScopeId="s")
        for name, found, record, is_finished in (("group", limit, None, False), ("record", [group], limit, False),
                                                 ("none", [group], [dict(worker=str(self.repo))], True)):
            with self.subTest(broken=name), contextlib.ExitStack() as patches:
                replace = lambda *target, **options: patches.enter_context(mock.patch.object(*target, **options))
                replace(group_cli, "_read_json", return_value={})
                replace(group_cli.reconcile, "reconcile_receipt", side_effect=lambda *_, **__: dict(action="done"))
                replace(group_cli, "_wip_ended").return_value.attach = lambda result: result
                replace(group_cli.groups, "find_group", side_effect=found)
                replace(store, "peek", side_effect=record)
                deliver = replace(transport, "deliver_group_outbox", return_value="sent")
                finish = replace(pause_fence, "finish_pause", return_value=dict(status="none", reason=""))
                err = patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
                self.assertEqual(group_cli.dispatch_group(self.repo, args), dict(action="done", delivery="sent"))
                deliver.assert_called_once()
                self.assertEqual(finish.call_count, int(is_finished))
                if is_finished:
                    self.assertEqual(err.getvalue(), "")
                else:
                    self.assertRegex(err.getvalue(), r"\A\[T3_PAUSE\] .*timed out.*abort-run --kill\n\Z")
                    self.assertNotIn("is recorded", err.getvalue())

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


class NoProcessList(process_identity.System):
    """The real system without a usable `ps`."""

    def __init__(self):
        self.signals = []

    def snapshot(self, timeout=None):
        return None

    def killpg(self, pgid, signum):
        self.signals.append((pgid, signum))


class WithoutProcessList(support.GateFixture, unittest.TestCase):
    """C11: a dead run and a dead reporter are cleared without `ps`, and a living one stays."""

    def setUp(self):
        super().setUp()
        self.system = NoProcessList()
        self.ok(self.override())
        dead = subprocess.Popen(["true"], start_new_session=True)
        dead.wait()
        living = subprocess.Popen(["cat"], stdin=subprocess.PIPE, start_new_session=True)
        self.addCleanup(living.communicate)
        self.dead, self.living = dead.pid, living.pid
        with support.host_environment(self):
            self.claim(self.dead)
        self.recorded = support.read_gate(self.host_wt)["activeRun"]

    def claim(self, pid):
        return test_gate.claim_active_run(self.host_wt, command="make bundle", tier="task-full", suite_key="suite",
                                          pid=pid, pgid=pid, system=self.system)

    def seed(self, pid, **fields):
        support.seed_gate(self.host_wt, activeRun=dict(self.recorded, pid=pid, pgid=pid), **fields)

    def test_claim(self):
        with support.host_environment(self):
            self.seed(self.living)
            with self.assertRaisesRegex(ValueError, "RUN_ALREADY_IN_PROGRESS"):
                self.claim(self.dead)
            self.seed(self.dead)
            claimed = self.claim(self.dead)
        self.assertEqual(support.read_gate(self.host_wt)["activeRun"]["runId"], claimed["runId"])
        self.assertNotEqual(claimed["runId"], self.recorded["runId"])
        self.assertEqual(self.system.signals, [])

    def test_abort_run(self):
        for kill in (False, True):
            with self.subTest(kill=kill), support.host_environment(self):
                self.seed(self.living)
                with self.assertRaisesRegex(ValueError, "ACTIVE_RUN_UNVERIFIED"):
                    test_gate.abort_active_run(self.host_wt, kill_alive=kill, system=self.system)
                self.assertEqual(support.read_gate(self.host_wt)["activeRun"]["pid"], self.living)
                self.seed(self.dead)
                ended = test_gate.abort_active_run(self.host_wt, kill_alive=kill, system=self.system)
                self.assertTrue(ended["aborted"])
                self.assertIsNone(support.read_gate(self.host_wt)["activeRun"])
        self.assertEqual(self.system.signals, [])

    def test_finish_pause(self):
        lease = support.read_gate(self.host_wt)["lease"]
        for holder, run, status in ((self.living, self.dead, "held"), (self.dead, self.living, "incomplete"),
                                    (self.dead, self.dead, "finished")):
            with self.subTest(status=status), support.host_environment(self):
                pause = dict(PAUSE, slot=dict(kind="ungrouped", receipt="c" * 64), holderPid=holder,
                             holderStart=self.system.start_identity(holder) or "", revision=lease["issuedRevision"])
                self.seed(run, pause=pause, lease=lease, scope="final-gate")
                ended = pause_fence.finish_pause(self.host_wt, system=self.system)
                self.assertEqual(ended["status"], status, ended)
                gate = support.read_gate(self.host_wt)
                self.assertEqual([bool(gate.get(key)) for key in ("pause", "activeRun", "lease")],
                                 [status != "finished", status != "finished", status == "held"])
        self.assertEqual(self.system.signals, [])


if __name__ == "__main__":
    unittest.main()
