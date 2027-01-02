"""Lease rules, time limits, platform parsers, pause slots and the size and schema of the cancellation modules."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from communication import continuation, group_store
from policy import pause_fence, process_identity, stale_run, test_gate
from policy.process_identity import OWNED_LIVE, PROVEN_GONE, Observation, Process
import stale_run_support as support

HEAD, OTHER = "a" * 40, "b" * 40
PAUSE = dict(state="actionable", request="r", slot=dict(kind="ungrouped", receipt="c"), holderPid=7, holderStart="own",
             revision=5)
LIVE = Observation(OWNED_LIVE, False, ((20, "leader"),), "")
GONE = Observation(PROVEN_GONE, False, (), "", group_ended=True)


def run_record(**extra):
    return dict(dict(runId="run", pid=10, pgid=20, headSha=HEAD, treeHash=HEAD, commandSummary="x",
                     startedAt="2026-01-01T00:00:00Z"), **extra)


class Clock(process_identity.System):
    """A clock that moves only when somebody waits, and processes from a table."""

    def __init__(self, processes=None, identities=None):
        self.now, self.processes, self.identities = 100.0, processes, identities or {}
        self.signals, self.absent = [], ()

    def own_pid(self):
        return 1000

    def own_pgid(self):
        return 1000

    def own_uid(self):
        return 501

    def boot_time(self):
        return 0.0

    def is_absent(self, number, *, is_group=False):
        return number <= 0 or number in self.absent

    def session(self, pid):
        return self.processes[pid].pgid if pid in self.processes else None

    def start_and_group(self, pid):
        return (self.start_identity(pid), self.processes[pid].pgid) if pid in self.processes else None

    def killpg(self, pgid, signum):
        """The whole group ends at once."""
        self.signals.append((pgid, signum))
        self.processes = {pid: process for pid, process in self.processes.items() if process.pgid != pgid}

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def snapshot(self, timeout=None):
        return self.processes

    def start_identity(self, pid):
        return self.identities.get(pid)


class LeaseRules(unittest.TestCase):
    def test_covered(self):
        for issued, is_covered in ((None, True), (4, True), (5, True), (6, False)):
            with self.subTest(issued=issued):
                self.assertEqual(stale_run.covered(issued, 5), is_covered)

    def test_only_the_own_lease_is_changed(self):
        for run, lease, is_own in (
            (dict(issuedRevision=3), dict(issuedRevision=3), True),
            (dict(issuedRevision=3), dict(issuedRevision=4), False),
            (dict(issuedRevision=3), {}, False),
            ({}, dict(issuedRevision=3), False),
            ({}, {}, True),
            ({}, dict(headSha=OTHER), False),
        ):
            with self.subTest(run=run, lease=lease):
                self.assertEqual(stale_run.owns_lease(run_record(**run), dict(dict(headSha=HEAD), **lease)), is_own)
        self.assertFalse(stale_run.owns_lease(run_record(), None))

    def test_lease_that_an_intent_drops(self):
        for reason, named, lease, is_dropped in (
            (stale_run.NEWER_STATE, 3, dict(issuedRevision=3), True),
            (stale_run.NEWER_STATE, 3, dict(issuedRevision=4), False),
            (stale_run.OPERATOR_ABORT, 3, {}, False),
            (stale_run.NEWER_STATE, None, {}, True),
            (stale_run.NEWER_STATE, None, dict(headSha=OTHER), False),
            (stale_run.NEWER_STATE, None, dict(issuedRevision=4), False),
            (stale_run.OPERATOR_ABORT, None, dict(headSha=OTHER), True),
            (stale_run.DECISION_REQUIRED, None, {}, False),
        ):
            with self.subTest(reason=reason, named=named, lease=lease):
                run = run_record(cancel=dict(reason=reason, leaseRevision=named))
                self.assertEqual(stale_run._intent_drops(run, dict(dict(headSha=HEAD), **lease)), is_dropped)

    def test_older_run(self):
        """What the next unlock or claim for HEAD does with the recorded run."""
        reused = GONE._replace(reused=True)
        for run, seen, options, answer in (
            (run_record(headSha=OTHER), LIVE, {}, "ends"),
            (run_record(headSha=OTHER), reused, {}, "ends"),
            (run_record(headSha=OTHER), GONE, {}, None),
            (run_record(headSha=OTHER), GONE, dict(keeps_dead=False), "ends"),
            (run_record(), GONE, dict(keeps_dead=False), None),
            (run_record(), LIVE, {}, "refuses"),
            (run_record(), reused, {}, "refuses"),
            (run_record(), LIVE, dict(refuses_same_state=False), None),
            (run_record(cancel={}), LIVE, {}, "refuses"),
            (run_record(cancel=dict(reason="newer-state")), LIVE, {}, "ends"),
            (None, LIVE, {}, None),
            # A timeout that is not settled is never dead or replaced.
            (run_record(headSha=OTHER, watch=dict(termination=dict(phase="incomplete"))), GONE, {}, "ends"),
            (run_record(watch=dict(termination=dict(phase="incomplete"))), GONE, {}, "refuses"),
            (run_record(watch=dict(termination=dict(phase="incomplete"))), LIVE, dict(refuses_same_state=False), "refuses"),
            (run_record(watch=dict(activity="running")), GONE, {}, None),
        ):
            with self.subTest(run=run, seen=seen, options=options), \
                    mock.patch.object(process_identity, "observe", return_value=seen):
                if answer == "refuses":
                    with self.assertRaisesRegex(ValueError, "RUN_ALREADY_IN_PROGRESS.*abort-run"):
                        stale_run.older_run(run, HEAD, **options)
                else:
                    found = stale_run.older_run(run, HEAD, **options)
                    self.assertEqual(found, stale_run.OlderRun(run) if answer else None)


def processes(**others):
    """This process and `others`, which are named p<PID>=(pgid, uid)."""
    return {1000: Process(1, 1000, 501, "S"),
            **{int(name[1:]): Process(1, pgid, uid, "S") for name, (pgid, uid) in others.items()}}


class GateFixture(unittest.TestCase):
    """A stored testGate in memory, with a clock that the test moves."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name).resolve()
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True,
                       env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        self.clock = Clock({1000: Process(1, 1000, 501, "S")})
        self.stored = dict(revision=5, lease=None, activeRun=None)
        self.saves = []
        for target, name, replacement in ((stale_run.Gate, "read", lambda gate: json.loads(json.dumps(self.stored))),
                                          (test_gate, "_save_test_gate_cas", self.save)):
            patched = mock.patch.object(target, name, replacement)
            patched.start()
            self.addCleanup(patched.stop)

    def save(self, worktree, gate, revision, seconds=None):
        self.saves.append(seconds)
        if revision != self.stored["revision"]:
            raise test_gate.ConflictError("STATE_CONFLICT")
        self.stored = dict(gate, revision=revision + 1)


class TimeLimits(GateFixture):
    def test_each_write_gets_the_remaining_time(self):
        gate = stale_run.Gate(self.repo, 6, self.clock)

        def lose_twice(name):
            self.clock.now += 1
            if len(self.saves) < 2:
                self.stored["revision"] += 1

        gate.checkpoint = lose_twice
        self.assertTrue(gate.write(lambda stored: stored.update(scope="x") or True, "try"))
        self.assertEqual(self.saves, [5, 4, 3])
        self.assertEqual(self.stored["scope"], "x")

    def test_expired_limit_writes_nothing(self):
        gate = stale_run.Gate(self.repo, 6, self.clock)
        self.clock.now += 6
        with self.assertRaises(stale_run.Expired):
            gate.write(lambda stored: True, "try")
        self.assertEqual(self.saves, [])

    def test_busy_lock_and_slow_helper_end_the_operation(self):
        gate = stale_run.Gate(self.repo, 6, self.clock)
        for error in (ValueError(f"t3-workflow-state: {test_gate.LOCK_IS_BUSY}"), subprocess.TimeoutExpired("bash", 1)):
            with self.subTest(error=error), mock.patch.object(test_gate, "_save_test_gate_cas", side_effect=error):
                with self.assertRaises(stale_run.Expired):
                    gate.write(lambda stored: True, "try")

    def test_signal_times_of_a_group_that_never_ends(self):
        for limit, times in ((6, [0, 2]), (1.5, [0, 0.75])):
            with self.subTest(limit=limit):
                self.stored = dict(revision=5, lease=None, activeRun=run_record(pid=0, issuedRevision=5))
                began, sent = self.clock.now, []

                def record(run, signum, **options):
                    sent.append((signum, round(self.clock.now - began, 1 if limit == 6 else 2)))
                    return LIVE

                with mock.patch.object(process_identity, "observe", return_value=LIVE), \
                        mock.patch.object(process_identity, "signal_group", side_effect=record):
                    result = stale_run.cancel_run(self.repo, "run", stale_run.NEWER_STATE, seconds=limit,
                                                  system=self.clock)
                self.assertEqual(result["status"], stale_run.INCOMPLETE)
                from platform_compat import FORCE_SIGNAL, GRACEFUL_SIGNAL
                self.assertEqual([signum for signum, _ in sent], [GRACEFUL_SIGNAL, FORCE_SIGNAL])
                for (_, moment), expected in zip(sent, times):
                    self.assertAlmostEqual(moment, expected, delta=stale_run.POLL_SECONDS + 0.01)
                self.assertLessEqual(self.clock.now - began, limit + stale_run.POLL_SECONDS)
                self.assertEqual(self.stored["activeRun"]["cancel"]["reason"], stale_run.NEWER_STATE)

    def test_close_is_idempotent_for_runner_and_canceller(self):
        intent = dict(operationId="o", reason=stale_run.NEWER_STATE, requestedAt="t", leaseRevision=5, members=[])
        for outcomes in ((stale_run.KILLED, stale_run.TERMINATED), (stale_run.TERMINATED, stale_run.KILLED)):
            with self.subTest(outcomes=outcomes), mock.patch.object(process_identity, "observe", return_value=GONE):
                self.stored = dict(revision=5, lease=dict(headSha=HEAD, issuedRevision=5),
                                   activeRun=run_record(cancel=intent))
                for outcome in outcomes:
                    self.assertTrue(stale_run.close_run(self.repo, "run", system=self.clock, outcome=outcome))
                self.assertEqual([row["outcome"] for row in self.stored["cancelledRuns"]], [outcomes[0]])
                self.assertIsNone(self.stored["activeRun"])
                self.assertIsNone(self.stored["lease"])


    def test_grace_ends_before_the_limit(self):
        """C8: a group that ends late in the limit is still closed."""
        intent = dict(operationId="o", reason=stale_run.NEWER_STATE, requestedAt="t", leaseRevision=5, members=[])
        for ended_at, closed_at in ((0, 2), (3.5, 5), (5.5, 5.5)):
            with self.subTest(ended_at=ended_at):
                self.stored = dict(revision=5, lease=None, activeRun=run_record(cancel=intent))
                began = self.clock.now
                observe = lambda run, **options: GONE if self.clock.now >= began + ended_at else LIVE
                with mock.patch.object(process_identity, "observe", observe):
                    self.assertTrue(stale_run.close_run(self.repo, "run", system=self.clock, grace=2.0))
                self.assertIsNone(self.stored["activeRun"])
                self.assertAlmostEqual(self.clock.now - began, closed_at, delta=2 * stale_run.POLL_SECONDS)


class Pauses(GateFixture):
    def finish(self, **options):
        return pause_fence.finish_pause(self.repo, system=self.clock, **options)["status"]

    def test_holder(self):
        alive, zombie = Process(1, 7, 501, "S"), Process(1, 7, 501, "Z+")
        for process, identity, start, is_held in (
            (alive, "own", "own", True), (alive, "other", "own", False), (alive, None, "own", True),
            (alive, "own", "", True), (zombie, "own", "own", False), (None, None, "own", False),
            (None, None, "", False),
        ):
            with self.subTest(process=process, identity=identity, start=start):
                self.clock.processes = {1000: Process(1, 1000, 501, "S"), **({7: process} if process else {})}
                self.clock.identities = {7: identity}
                self.assertEqual(pause_fence._is_held_by_another(dict(PAUSE, holderStart=start), self.clock, 1),
                                 is_held)
        self.clock.processes = None
        self.assertTrue(pause_fence._is_held_by_another(PAUSE, self.clock, 1), "an unreadable list proves nothing")
        self.clock.absent = (7,)
        self.assertFalse(pause_fence._is_held_by_another(PAUSE, self.clock, 1), "the system answers without a list")

    def test_finish_revokes_only_what_the_fence_covers(self):
        for issued, is_dropped in ((None, True), (5, True), (6, False)):
            with self.subTest(issued=issued):
                lease = dict(headSha=HEAD, **({} if issued is None else dict(issuedRevision=issued)))
                self.stored = dict(revision=9, lease=lease, activeRun=run_record(issuedRevision=6), pause=PAUSE)
                self.assertEqual(self.finish(), "finished")
                self.assertEqual(self.stored["lease"], None if is_dropped else lease)
                self.assertNotIn("pause", self.stored)
                self.assertEqual(self.stored["activeRun"]["runId"], "run")
                self.assertEqual(self.finish(), "none")

    def test_prepared_pause_follows_its_slot(self):
        for holds, status in ((True, "finished"), (False, "dropped")):
            with self.subTest(holds=holds), mock.patch.object(pause_fence, "_holds_decision", return_value=holds):
                lease = dict(headSha=HEAD, issuedRevision=5)
                self.stored = dict(revision=9, lease=lease, activeRun=None, pause=dict(PAUSE, state="prepared"))
                self.assertEqual(self.finish(), status)
                self.assertEqual(self.stored["lease"], None if holds else lease)
                self.assertNotIn("pause", self.stored)

    def test_claim_file_is_taken_once(self):
        path = pause_fence.claim_file(self.repo / ".git", "request")
        pause_fence._claim(path)
        self.assertEqual((path.read_bytes(), path.stat().st_mode & 0o777), (b"", 0o600))
        with self.assertRaisesRegex(pause_fence.NoPause, "reported already"):
            pause_fence._claim(path)
        pause_fence._claim(pause_fence.claim_file(self.repo / ".git", "another request"))

    def test_failure_of_the_pause_keeps_the_report(self):
        (self.repo / ".git" / pause_fence.CLAIM_DIRECTORY).write_text("")
        claim = pause_fence.claim_file(self.repo / ".git", "r")
        slot, shown = pause_fence.Slot("ungrouped", claim.name, None, None, claim), []
        with mock.patch.object(sys, "stderr") as stderr:
            value = pause_fence.run_report(self.repo, request="r", find_slot=lambda: slot, publish=lambda: "report",
                                           emit=shown.append, system=self.clock)
        self.assertEqual((value, shown), ("report", ["report"]))
        lines = "".join(call.args[0] for call in stderr.write.call_args_list).splitlines()
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"^\[T3_PAUSE\] .*cannot be created.*abort-run --kill")
        self.assertNotIn("pause", self.stored)


    def test_holder_id_of_another_user(self):
        """C7: the pause of a dead reporter ends, although its ID belongs to a process of another user now."""
        self.clock.processes = processes(p7=(7, 0))
        self.stored = dict(revision=9, lease=dict(headSha=HEAD, issuedRevision=5), activeRun=None, pause=PAUSE)
        self.assertEqual(self.finish(), "finished")
        self.assertIsNone(self.stored["lease"])
        self.assertNotIn("pause", self.stored)

    def test_replay_finishes_the_pause_of_a_dead_worker(self):
        """C5: a repeated decision opens nothing, but recovers the pause that its first process has left."""
        flow = support.load_script("t3-flow.py")
        decision, other = dict(event="decision.required", summary="x"), dict(event="stage.completed")
        for event, issued, holder, pause_ends, lease_ends in (
            (decision, 5, None, True, True), (decision, 6, None, True, False), (decision, 5, "own", False, False),
            (other, 5, None, False, False), ("published", 5, None, False, False),
        ):
            with self.subTest(event=event, issued=issued, holder=holder):
                lease = dict(headSha=HEAD, issuedRevision=issued)
                self.stored = dict(revision=9, lease=lease, activeRun=None, pause=PAUSE)
                self.clock.processes = processes(**({"p7": (7, 501)} if holder else {}))
                self.clock.identities = {7: holder}
                order, out = [], io.StringIO()
                args = argparse.Namespace(request="r", incident="-", receipt_id="result-r", pr_published=False)
                with mock.patch.object(flow.state, "snapshot", return_value=(HEAD, {})), \
                        mock.patch.object(flow, "worker", return_value=(event, lambda: order.append("wake"))), \
                        contextlib.redirect_stdout(out):
                    value = flow.run_result(args, root=self.repo, system=self.clock, checkpoint=order.append)
                self.assertEqual((value, out.getvalue()), (event, flow.encode(event) + "\n"))
                self.assertEqual(order[:3], ["published", "wake", "emitted"])
                self.assertEqual(self.stored.get("pause"), None if pause_ends else PAUSE)
                self.assertEqual(self.stored["lease"], None if lease_ends else lease)
                self.assertNotIn("pause-try", order)

    def test_git_at_its_limit_still_uses_up_the_right(self):
        """C9: no Git call of the fence answers in time, and the repetition cannot cover a run from after the report."""
        flow, run, calls = support.load_script("t3-flow.py"), subprocess.run, []

        def slow_fence(args, **options):
            if args[:3] == ["git", "rev-parse", "--show-toplevel"]:
                calls.append(args)
                raise subprocess.TimeoutExpired(args, 1)
            return run(args, **options)

        incident = self.repo / "incident.json"
        incident.write_text(json.dumps(dict(event="decision.required")))
        args = argparse.Namespace(request="r", incident=str(incident), receipt_id=None, pr_published=False)
        current = dict(taskMeta=dict(coordinatorThreadId="c", modelConfig=dict(_routing=dict(task="t"))))

        def report(points):
            with mock.patch.object(flow.state, "snapshot", return_value=(HEAD, current)), \
                    mock.patch.object(flow, "peek", return_value=dict(command=dict(request="r"))), \
                    mock.patch.object(flow, "worker", return_value=("report", lambda: None)), \
                    contextlib.redirect_stdout(io.StringIO()) as out, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                flow.run_result(args, root=self.repo, system=self.clock, checkpoint=points.append)
            self.assertEqual(out.getvalue(), flow.encode("report") + "\n")
            return err.getvalue()

        first, repeated = [], []
        with mock.patch.object(subprocess, "run", slow_fence):
            notes = [report(first)]
        self.assertTrue(calls)
        self.clock.processes, self.clock.identities = processes(p20=(20, 501)), {20: "leader"}
        self.stored = started = dict(revision=6, lease=dict(headSha=HEAD, issuedRevision=6),
                                     activeRun=run_record(pid=0, groupStart="leader", issuedRevision=6))
        notes.append(report(repeated))
        self.assertEqual((self.clock.signals, self.stored), ([], started))
        self.assertTrue(pause_fence.claim_file(self.repo / ".git", "r").is_file())
        self.assertIn("claimed", first)
        for points, note in zip((first, repeated), notes):
            self.assertNotIn("actionable", points)
            self.assertRegex(note, r"^\[T3_PAUSE\] .*abort-run --kill\n$")


class PauseSlots(unittest.TestCase):
    PLACE = dict(group_id="g", task_id="t", request_id="r")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name).resolve()
        subprocess.run(["git", "init", "-q", self.repo], check=True,
                       env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        group_store.ensure_private_dir(group_store.receipts_dir(self.repo), create=True)
        self.record = dict(command=dict(request="r"))

    def store(self, path, event="decision.required"):
        group_store.atomic_write_json(path, dict(receiptId=path.stem, event=dict(event=event)))
        return path.stem

    def is_free(self, record=None, **options):
        return continuation.is_pause_slot_free(self.repo, record or self.record, **self.PLACE, **options)

    def holds(self, record=None, **options):
        return continuation.pause_slot_holds_decision(self.repo, record or self.record, **self.PLACE, **options)

    def test_normal_slot(self):
        self.assertTrue(self.is_free())
        self.assertFalse(self.holds())
        self.assertFalse(self.is_free(dict(command=dict(request="next"))))
        self.assertFalse(self.is_free(dict(self.record, event=dict(event="blocked"))))
        receipt = self.store(continuation.normal_result_path(self.repo, "g", "t", "r"))
        self.assertFalse(self.is_free())
        self.assertTrue(self.holds())
        rejected = dict(self.record, rejectedReceipts=[dict(receiptId=receipt)])
        self.assertTrue(self.is_free(rejected))
        self.assertFalse(self.holds(rejected))

    def test_other_events_hold_no_decision(self):
        self.store(continuation.normal_result_path(self.repo, "g", "t", "r"), event="task.completed")
        self.assertFalse(self.is_free())
        self.assertFalse(self.holds())

    def test_human_direct_slot(self):
        self.store(continuation.normal_result_path(self.repo, "g", "t", "r"))
        consumed = dict(self.record, event=dict(event="decision.required"))
        self.assertTrue(self.is_free(consumed, op_key="one"))
        path = continuation.cont_receipt_path(self.repo, "g", "t", "r", "one")
        self.assertFalse(self.holds(human_direct_receipt=path.stem))
        self.store(path)
        self.assertFalse(self.is_free(consumed, op_key="one"))
        self.assertTrue(self.is_free(consumed, op_key="two"))
        self.assertTrue(self.holds(human_direct_receipt=path.stem))
        with self.assertRaises(ValueError):
            self.holds(human_direct_receipt="../outside")


class EndedLeader(unittest.TestCase):
    def observe(self, run=(), rows=(), identities=()):
        """Runner 10 has not read the exit status of leader 20, and helper 21 is alive."""
        system = Clock({1000: Process(1, 1000, 501, "S"), 10: Process(1, 10, 501, "S"), 20: Process(10, 20, 501, "Z"),
                        21: Process(1, 20, 501, "S"), **dict(rows)},
                       {10: "runner", 21: "helper", **dict(identities)})
        return process_identity.observe(run_record(**{"runnerStart": "runner", **dict(run)}), system=system)

    def test_unread_leader_proves_its_group(self):
        for run in ({}, dict(groupStart="leader")):
            seen = self.observe(run)
            self.assertEqual((seen.status, seen.members), (OWNED_LIVE, ((21, "helper"),)))

    def test_every_part_of_the_proof_counts(self):
        for case, options in (
            ("another parent", dict(rows={20: Process(1, 20, 501, "Z")})),
            ("another group", dict(rows={20: Process(10, 19, 501, "Z")})),
            ("no recorded runner", dict(run=dict(runnerStart=None))),
            ("another runner", dict(identities={10: "other"})),
            ("an ended runner", dict(rows={10: Process(1, 10, 501, "Z")})),
            ("an unreadable helper", dict(identities={21: None})),
        ):
            with self.subTest(case=case):
                self.assertEqual(self.observe(**options).status, process_identity.UNKNOWN)


class PlatformParsers(unittest.TestCase):
    def test_process_list(self):
        # Recorded from `ps -A -o pid=,ppid=,pgid=,uid=,stat=` on macOS and from procps on Linux.
        darwin = ("    1     0     1     0 Ss  \n  612     1   612   501 S   \n"
                  "61204 61190 61204   501 S+  \n61300 61204 61204   501 Z   \n")
        linux = ("      1       0       1       0 Ss\n     42       1      42    1000 Sl+\n"
                 "     43      42      42    1000 Z+\n")
        self.assertEqual(process_identity.parse_snapshot(darwin)[61204], Process(61190, 61204, 501, "S+"))
        self.assertEqual(process_identity.parse_snapshot(linux)[42], Process(1, 42, 1000, "Sl+"))
        for text, pid in ((darwin, 61300), (linux, 43)):
            self.assertFalse(process_identity.is_living(process_identity.parse_snapshot(text)[pid]))
        for text in ("", "\n", "1 0 1 0\n", "1 0 1 0 Ss\nps: broken\n"):
            with self.subTest(text=text):
                self.assertIsNone(process_identity.parse_snapshot(text))

    def test_darwin_start_time(self):
        head = struct.pack("=12I16s32s5Ii", *range(12), b"python3", b"python3", *range(5), 0)
        self.assertEqual(process_identity.parse_bsdinfo(head + struct.pack("=2Q", 1767225600, 42)),
                         ("darwin-bsdinfo:1767225600.000042", 1))
        self.assertIsNone(process_identity.parse_bsdinfo(head + struct.pack("=2Q", 0, 0)))
        self.assertIsNone(process_identity.parse_bsdinfo(head))
        self.assertAlmostEqual(process_identity.System().start_time("darwin-bsdinfo:1767225600.000042"), 1767225600.000042,
                               places=5)

    def test_linux_start_ticks(self):
        fields = "S 1 42 42 34816 42 4194560 1 0 0 0 5 3 0 0 20 0 1 0 987654 1000 200 18446744073709551615"
        for name in ("python3", "a b", "x) S 1 (y"):
            with self.subTest(name=name):
                self.assertEqual(process_identity.parse_proc_stat(f"42 ({name}) {fields}\n", "boot-1\n"),
                                 ("linux-proc:boot-1:987654", 42))
        for text, boot in (("42 (python3) S 1 42", "boot-1"), (f"42 (python3) {fields}", ""), ("", "boot-1")):
            self.assertIsNone(process_identity.parse_proc_stat(text, boot))


class Structure(unittest.TestCase):
    def test_module_sizes(self):
        for name in ("heavy_build", "build_evidence", "process_identity", "stale_run", "pause_fence", "run_watch"):
            with self.subTest(module=name):
                self.assertLessEqual(len((ROOT / f"policy/{name}.py").read_text().splitlines()), 500)

    def test_validator_and_schema_have_the_same_keys(self):
        whole = (ROOT / "scripts/t3-workflow-state.sh").read_text()
        script = whole[whole.index("my $validate_test_gate_ast"):]
        gate = json.loads((ROOT / "references/workflow-state.schema.json").read_text())["properties"]["testGate"]
        keys = gate["properties"]
        run, build = keys["activeRun"]["properties"], keys["buildRuns"]["items"]["properties"]
        for call, node in (
            ("{lease}, ", keys["lease"]["properties"]),
            ("{activeRun}, ", run),
            ("{cancel}, ", run["cancel"]["properties"]),
            ("{members}[1][$i], ", run["cancel"]["properties"]["members"]["items"]["properties"]),
            ("{pause}, ", keys["pause"]["properties"]),
            ("{slot}, ", keys["pause"]["properties"]["slot"]["properties"]),
            ("{cancelledRuns}[1][$i], ", keys["cancelledRuns"]["items"]["properties"]),
            ("{$list}[1][$i], ", build),
            ("{pendingFailureDiagnosis}, ", keys["pendingFailureDiagnosis"]["properties"]),
            ("{failureHistory}[1][$i], ", keys["failureHistory"]["items"]["properties"]),
            ("{timedOutRuns}[1][$i], ", keys["timedOutRuns"]["items"]["properties"]),
            ("{watch}, ", run["watch"]["properties"]),
            ("{termination}, ", run["watch"]["properties"]["termination"]["properties"]),
            ("{timeout}, ", keys["pendingFailureDiagnosis"]["properties"]["timeout"]["properties"]),
        ):
            with self.subTest(call=call):
                found = re.search(r"\$req_obj_keys->\(\S*" + re.escape(call) + r"(.*?)\);", whole, re.S)
                named = set(" ".join(re.findall(r"qw\((.*?)\)", found.group(1), re.S)).split())
                self.assertEqual(named | ({"reason"} if node is build else set()), set(node))
        self.assertEqual(set(keys["verifiedFullRuns"]["items"]["properties"]) | {"reason"}, set(build))
        named = " ".join(re.findall(r"qw\((.*?)\)", script[:script.index("for my $k (@req_k)")], re.S)).split()
        self.assertEqual(set(named), set(keys))
        for field in ("timeout", "timeoutStatus"):
            self.assertEqual(keys["pendingFailureDiagnosis"]["properties"][field],
                             keys["failureHistory"]["items"]["properties"][field])


if __name__ == "__main__":
    unittest.main()
