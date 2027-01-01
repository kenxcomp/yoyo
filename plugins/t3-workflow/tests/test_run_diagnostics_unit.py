"""The read-only diagnosis of a recorded test-gate run: proofs, deadlines, recovery and notifications."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from communication import run_diagnostics as diagnostics
from communication.contracts import validate
from communication.worker_observations import GONE, IDLE, Observation, utc_seconds
from policy.process_identity import Process, System
from policy.run_watch import Limits, RunWatch

NOW = utc_seconds("2026-01-02T12:00:00Z")
SUBJECT = diagnostics.Subject("g1", "task-1", "req-1", "R1", "/work/task 1")
GROUP = {"groupId": "g1", "epoch": 1}
QUIET, WALL = 300, 3600
RUNNER, LEADER = 100, 200
ABORT = "python3 -B \"$TEST_GATE\" abort-run --cwd '/work/task 1' --run-id gate-1"


def stamp(seconds):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(NOW + seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Host(System):
    """A process table. A signal is a failure of the test."""

    def __init__(self, *, runner=True, leader=True, is_readable=True, cost=0.0):
        rows = {10: (1, 10, 501, "S")}
        if runner:
            rows[RUNNER] = (1, 10, 501, "S")
        if leader:
            rows[LEADER] = (RUNNER, LEADER, 501, "S")
        self.table = {pid: Process(*row) for pid, row in rows.items()}
        self.starts = {pid: f"start-{pid}" for pid in rows}
        self.is_readable, self.cost, self.now, self.limits = is_readable, cost, 0.0, []

    def own_pid(self):
        return 10

    def own_pgid(self):
        return 10

    def own_uid(self):
        return 501

    def start_and_group(self, pid):
        return (self.starts[pid], self.table[pid].pgid) if pid in self.table else None

    def start_time(self, identity):
        return None

    def boot_time(self):
        return None

    def snapshot(self, timeout=None):
        self.limits.append(timeout)
        self.now += self.cost
        return dict(self.table) if self.is_readable else None

    def is_absent(self, number, *, is_group=False):
        return False

    def session(self, pid):
        return self.table[pid].pgid if pid in self.table else None

    def killpg(self, pgid, signum):
        raise AssertionError("the diagnosis must not send a signal")

    def monotonic(self):
        return self.now


class Recorder:
    """A real RunWatch on a clock that the test moves. The times are seconds relative to NOW."""

    def __init__(self, start, *, quiet=QUIET, wall=WALL):
        self.now = start
        self.watch = RunWatch(Limits(quiet, wall, "default", "default"), clock=lambda: self.now,
                              epoch=lambda: NOW + self.now)
        self.watch.start()

    def feed(self, moment, text, *, is_stderr=False):
        self.now = moment
        self.watch.feed(text, is_stderr=is_stderr)
        return self

    def wait(self, moment):
        return self.feed(moment, b"[xcodebuild-guard] waiting for build slot waited=60s\n", is_stderr=True)

    def at(self, moment):
        self.now = moment
        return self.watch.snapshot()


def record(watch=None, *, started=-60, **changes):
    found = {"runId": "gate-1", "pid": RUNNER, "pgid": LEADER, "startedAt": stamp(started),
             "runnerStart": f"start-{RUNNER}", "groupStart": f"start-{LEADER}", "commandSummary": "pytest -q"}
    return {**found, **({} if watch is None else {"watch": watch}), **changes}


def fresh():
    return Recorder(-60).at(-5)


def worker(state=IDLE, seconds=-1):
    return Observation(state, GONE if state == GONE else "equal", observed_at=stamp(seconds), time=NOW + seconds)


class Case(unittest.TestCase):
    def examine(self, run, *, seen=Observation("unknown"), host=None, again=None, scan=None, owner=lambda: None):
        scan = scan or diagnostics.Scan(now=NOW, system=host or Host())
        reread = again or (lambda: {"activeRun": run})
        return diagnostics.examine(scan, SUBJECT, {"activeRun": run}, seen, check_owner=owner, reread=reread)

    def codes(self, run, **options):
        return [item["code"] for item in self.examine(run, **options).items]

    def one(self, run, **options):
        found = self.examine(run, **options).items
        self.assertEqual(len(found), 1, found)
        return found[0]


class Deadlines(Case):
    def test_quiet_stall_requires_paired_heartbeat_and_survives_activity_flip(self):
        """I-33: only a whole heartbeat protects a silent run, and ordinary output does not end its protection."""
        waiting = Recorder(-700).wait(-100)
        self.assertEqual(self.codes(record(waiting.at(-90), started=-700)), [])
        flipped = {**waiting.at(-90), "activity": "running"}
        self.assertEqual(self.codes(record(flipped, started=-700)), [])
        # After the protection the quiet time begins at the end of the heartbeat.
        late = Recorder(-700).wait(-481).at(-400)
        self.assertEqual(self.codes(record(late, started=-700)), ["test_gate_run_stalled"])
        self.assertEqual(self.codes(record(Recorder(-700).wait(-479).at(-400), started=-700)), [])
        # An expiry alone proves nothing and hides nothing.
        silent = Recorder(-700).at(-600)
        for changes in ({"lockWaitExpiresAt": stamp(99999)},
                        {"lastLockWaitAt": stamp(-10), "lockWaitExpiresAt": stamp(99999)},
                        {"lastLockWaitAt": stamp(99999)}, {"lastLockWaitAt": None}):
            with self.subTest(changes=changes):
                stalled, error = self.examine(record({**silent, **changes}, started=-700)).items
                self.assertEqual(stalled["code"], "test_gate_run_stalled")
                self.assertEqual((error["code"], error["reason"]), ("test_gate_probe_error", "invalid_watch_heartbeat"))

    def test_the_earlier_limit_wins_and_wall_wins_a_tie(self):
        for quiet, wall, silent_since, code, other in (
                (100, 400, -500, "test_gate_run_stalled", ["test_gate_run_timed_out"]),
                (400, 100, -500, "test_gate_run_timed_out", ["test_gate_run_stalled"]),
                (300, 300, -500, "test_gate_run_timed_out", ["test_gate_run_stalled"]),
                (0, 300, -500, "test_gate_run_timed_out", []), (300, 0, -500, "test_gate_run_stalled", [])):
            with self.subTest(quiet=quiet, wall=wall):
                item = self.one(record(Recorder(silent_since, quiet=quiet, wall=wall).at(-450), started=-500))
                self.assertEqual((item["code"], item["alsoOverdue"], item["basis"]), (code, other, "watch_utc"))
        self.assertEqual(self.codes(record(Recorder(-999, quiet=0, wall=0).at(-5), started=-999)), [])

    def test_the_run_has_a_grace_period_to_settle_itself(self):
        for age, expected in ((QUIET + 30, []), (QUIET + 31, ["test_gate_run_stalled"])):
            with self.subTest(age=age):
                self.assertEqual(self.codes(record(Recorder(-age).at(-age), started=-age)), expected)

    def test_only_a_record_without_a_watch_gets_an_estimate(self):
        item = self.one(record(started=-1831))
        self.assertEqual((item["code"], item["basis"], item["watch"]), ("test_gate_run_timed_out", "legacy_estimate", None))
        self.assertEqual(self.codes(record(started=-1830)), [])
        item = self.one(record([], started=-9999))
        self.assertEqual((item["code"], item["reason"], item["fields"]), ("test_gate_probe_error", "invalid_watch", ["watch"]))

    def test_a_claim_without_a_start_is_an_error_after_two_minutes(self):
        whole = Recorder(-60).at(-5)
        claim = {name: whole[name] for name in ("quietTimeoutSeconds", "wallTimeoutSeconds", "quietSource", "wallSource",
                                                "activity", "lockWaitProtectedMs", "progressAfterLastLockWait")}
        for age, expected in ((120, []), (121, ["unconfirmed_claim_overdue"])):
            run = record(claim, started=-age, pgid=0)
            del run["groupStart"]
            with self.subTest(age=age):
                found = self.examine(run, host=Host(leader=False)).items
                self.assertEqual([item["reason"] for item in found], expected)

    def test_a_broken_field_disables_only_its_own_limit(self):
        watch = Recorder(-5000).at(-4000)
        for name, value, code in (("quietTimeoutSeconds", True, "test_gate_run_timed_out"),
                                  ("wallTimeoutSeconds", "3600", "test_gate_run_stalled"),
                                  ("activity", "sleeping", "test_gate_run_timed_out"),
                                  ("lastProgressAt", "soon", "test_gate_run_timed_out")):
            with self.subTest(field=name):
                found = self.examine(record({**watch, name: value}, started=-5000)).items
                self.assertEqual([item["code"] for item in found], [code, "test_gate_probe_error"])
                self.assertEqual(found[1]["fields"], [name])
        self.assertEqual(self.codes(record({**watch, "executionStartedAt": 5}, started=-5000)), ["test_gate_probe_error"])


class Recovery(Case):
    def marked(self, phase="terminating", age=60, **members):
        watch = Recorder(-700).at(-400)
        return record({**watch, "termination": {"phase": phase, "status": "stalled", "triggeredAt": stamp(-age),
                                                "members": [{"pid": LEADER, "start": f"start-{LEADER}"}]}}, started=-700)

    def test_termination_class_and_command_follow_the_proof(self):
        for name, host, expected, command in (
                ("group ended", Host(leader=False), "group_ended_settle", ABORT),
                ("owned", Host(), "owned_live_killable", ABORT + " --kill"),
                ("unreadable", Host(is_readable=False), "unknown_inspect", None)):
            with self.subTest(case=name):
                item = self.examine(self.marked(), host=host).items[0]
                self.assertEqual(item["code"], "test_gate_termination_unsettled")
                self.assertEqual((item["terminationRecoveryClass"], item.get("recoveryCommand")), (expected, command))
        # The marker is the reason for a fresh intent, so no second finding calls the run stalled.
        self.assertEqual(self.codes(self.marked(age=10)), [])
        self.assertEqual(self.codes(self.marked("incomplete", age=10)), ["test_gate_termination_unsettled"])

    def test_a_recorded_member_proves_a_group_without_its_leader(self):
        host = Host(leader=False)
        host.table[201], host.starts[201] = Process(1, LEADER, 501, "S"), "start-201"
        run = self.marked()
        self.assertEqual(self.one(run, host=host)["terminationRecoveryClass"], "unknown_inspect")
        run["watch"]["termination"]["members"] = [{"pid": 201, "start": "start-201"}]
        self.assertEqual(self.one(run, host=host)["terminationRecoveryClass"], "owned_live_killable")
        # The members of a cancellation come first, also without a match.
        run["cancel"] = {"members": [{"pid": 7, "start": "x"}]}
        self.assertEqual(self.one(run, host=host)["terminationRecoveryClass"], "unknown_inspect")

    def test_dead_and_orphaned_runs(self):
        dead = Host(runner=False, leader=False)
        item = self.one(record(fresh()), host=dead, seen=worker())
        self.assertEqual((item["code"], item["recoveryCommand"]), ("test_gate_run_stale", ABORT))
        for state in (IDLE, GONE):
            item = self.one(record(fresh()), seen=worker(state))
            self.assertEqual((item["code"], item["workerState"], item["abortEligibility"]),
                             ("test_gate_run_orphaned", state, "owned-live-killable"))
            self.assertEqual(item["recoveryCommand"], ABORT + " --kill")
        # An answer from before the run says nothing about it.
        item = self.one(record(fresh()), seen=worker(seconds=-61))
        self.assertEqual((item["code"], item["reason"]), ("worker_observation_error", "observation_predates_gate_run"))
        self.assertEqual(self.codes(record(fresh())), [])
        self.assertEqual(self.codes(record(fresh()), seen=Observation("busy")), [])

    def test_an_answer_from_before_the_run_hides_no_deadline(self):
        """C1: the early answer is an error beside the finding, and the drift scan learns about it."""
        for quiet, wall, code in ((60, 3600, "test_gate_run_stalled"), (0, 60, "test_gate_run_timed_out")):
            for state in (IDLE, GONE):
                with self.subTest(code=code, state=state):
                    run = record(Recorder(-100, quiet=quiet, wall=wall).at(-100), started=-100)
                    gate = self.examine(run, seen=worker(state, seconds=-110))
                    finding, error = gate.items
                    self.assertEqual((finding["code"], finding["recoveryCommand"]), (code, ABORT + " --kill"))
                    self.assertEqual(diagnostics.notification(GROUP, finding)["state"], code)
                    self.assertEqual((error["code"], error["reason"], error["gateRunId"]),
                                     ("worker_observation_error", "observation_predates_gate_run", "gate-1"))
                    self.assertTrue(gate.observation_predates_gate)
        self.assertTrue(self.examine(record(fresh()), seen=worker(seconds=-61)).observation_predates_gate)
        for seen in (worker(), worker(seconds=-60), Observation("busy"), Observation("unknown")):
            self.assertFalse(self.examine(record(fresh()), seen=seen).observation_predates_gate)

    def test_the_last_record_decides_whether_the_answer_was_early(self):
        run = record(Recorder(-100, quiet=60).at(-100), started=-100)
        def unreadable():
            raise ValueError("gone")
        for name, seconds, again, expected in (
                ("finished", -110, lambda: {"activeRun": None}, (True, ["gate-1"])),
                ("a later run", -50, lambda: {"activeRun": {**run, "runId": "gate-2", "startedAt": stamp(-10)}},
                 (True, ["gate-2"])),
                ("a later broken run", -50,
                 lambda: {"activeRun": {**run, "runId": "gate-2", "pid": "x", "startedAt": stamp(-10)}},
                 (True, ["gate-2"])),
                ("broken", -110, lambda: {"activeRun": {**run, "pid": "x"}}, (True, ["gate-1"])),
                ("unreadable", -110, unreadable, (True, ["gate-1"]))):
            with self.subTest(case=name):
                gate = self.examine(run, seen=worker(seconds=seconds), again=again)
                self.assertEqual((gate.observation_predates_gate, [item["gateRunId"] for item in gate.items]), expected)
        malformed = self.examine({**run, "pid": "x"}, seen=worker(seconds=-110))
        self.assertTrue(malformed.observation_predates_gate)
        self.assertEqual([(item["code"], item["reason"]) for item in malformed.items],
                         [("test_gate_probe_error", "malformed_active_run"),
                          ("worker_observation_error", "observation_predates_gate_run")])

    def test_a_broken_time_of_the_lock_holder_is_no_warning(self):
        """C7: only a usable field of the build guard can name a holder that stands still."""
        for moment in ("soon", stamp(99999), None, 5):
            with self.subTest(moment=moment):
                item = self.one(record({**fresh(), "lastHolderStalledAt": moment}))
                self.assertEqual((item["code"], item["reason"], item["fields"]),
                                 ("test_gate_probe_error", "invalid_watch", ["lastHolderStalledAt"]))
                self.assertIsNone(diagnostics.notification(GROUP, item))
                for field, value in (("lastHolderStalledPid", 77), ("holderStalledCount", 2)):
                    watch = {**fresh(), "lastHolderStalledAt": moment, field: value}
                    holder, error = self.examine(record(watch)).items
                    self.assertEqual((holder["code"], holder[field]), ("test_gate_lock_holder_stalled", value))
                    self.assertNotIn("lastHolderStalledAt", holder)
                    self.assertEqual(error["reason"], "invalid_watch")
                    self.assertIsNotNone(diagnostics.notification(GROUP, holder))
        item = self.one(record({**fresh(), "lastHolderStalledAt": stamp(-10)}))
        self.assertEqual((item["code"], item["lastHolderStalledAt"]), ("test_gate_lock_holder_stalled", stamp(-10)))

    def test_the_build_lock_holder_is_named_beside_the_run(self):
        feed = Recorder(-60).feed(-30, b"[xcodebuild-guard] WARNING: lock holder pid=77 appears STALLED\n", is_stderr=True)
        item = self.one(record(feed.at(-5)))
        self.assertEqual((item["code"], item["lastHolderStalledPid"]), ("test_gate_lock_holder_stalled", 77))
        self.assertNotIn("recoveryCommand", item)
        self.assertEqual(self.codes(record(feed.at(-5)), seen=worker()),
                         ["test_gate_run_orphaned", "test_gate_lock_holder_stalled"])

    def test_no_argument_of_a_command_is_shown(self):
        for summary, expected in (("TOKEN=abc /usr/bin/swift test --key s3cret", "swift (+3 arguments)"),
                                  ("pytest", "pytest"), ("'broken", "command"), ("", "command"), (None, "command"),
                                  ("a$b c", "command")):
            self.assertEqual(diagnostics.command_label(summary), expected)
        item = self.one(record(fresh(), commandSummary="curl -H s3cret"), seen=worker())
        self.assertNotIn("s3cret", str(item))


class Probing(Case):
    def test_an_ownership_mismatch_probes_nothing(self):
        def refuse():
            raise ValueError("wrong thread")
        host = Host()
        gate = self.examine(record(fresh()), host=host, seen=worker(), owner=refuse)
        self.assertEqual([(item["reason"], item["detail"]) for item in gate.items], [("ownership_mismatch", "wrong thread")])
        self.assertEqual((host.limits, gate.has_run, gate.is_owned), ([], None, False))

    def test_a_worktree_without_a_run_needs_no_proof(self):
        def refuse():
            raise ValueError("unused")
        scan = diagnostics.Scan(now=NOW, system=Host())
        for gate in (None, {}, {"activeRun": None}):
            self.assertEqual(diagnostics.examine(scan, SUBJECT, gate, worker(), check_owner=refuse, reread=None),
                             diagnostics.Gate([], False))

    def test_damaged_records(self):
        for changes in (dict(runId=""), dict(pid=True), dict(pgid=-1), dict(pid="1"), dict(startedAt="x"),
                        dict(runnerStart=""), dict(cancel={"members": [{"pid": 0, "start": "x"}]})):
            with self.subTest(changes=changes):
                item = self.one({**record(fresh()), **changes})
                self.assertEqual((item["reason"], item["field"]), ("malformed_active_run", next(iter(changes))))
        self.assertEqual(self.one("run")["field"], "activeRun")
        scan = diagnostics.Scan(now=NOW, system=Host())
        gate = diagnostics.examine(scan, SUBJECT, [], worker(), check_owner=lambda: None, reread=None)
        self.assertEqual(gate.items[0]["reason"], "malformed_test_gate")

    def test_the_budget_is_shared_and_its_end_is_visible(self):
        host = Host(cost=0.9)
        scan = diagnostics.Scan(now=NOW, system=host)
        overdue = record(Recorder(-700).at(-600), started=-700)
        found = [self.examine(overdue, scan=scan, seen=worker()).items for _ in range(7)]
        self.assertEqual(len(host.limits), 6)
        self.assertTrue(all(limit <= 1 for limit in host.limits))
        self.assertAlmostEqual(host.limits[-1], 0.5)
        stalled, error = found[-1]
        # Without a look at the processes the deadline still counts, and the run is not called orphaned.
        self.assertEqual((stalled["code"], stalled["abortEligibility"]), ("test_gate_run_stalled", "unknown-inspect"))
        self.assertNotIn("recoveryCommand", stalled)
        self.assertIn("group board --group g1 --task task-1", stalled["recovery"])
        self.assertEqual(error["reason"], "probe_budget_exhausted")

    def test_an_unreadable_process_list_is_an_error_and_no_proof_of_death(self):
        orphan, error = self.examine(record(fresh()), host=Host(is_readable=False), seen=worker()).items
        self.assertEqual((orphan["code"], orphan["abortEligibility"]), ("test_gate_run_orphaned", "unknown-inspect"))
        self.assertEqual(error["reason"], "process_list_unavailable")

    def test_a_change_after_the_probe_withdraws_what_it_proved(self):
        run = record(Recorder(-700).at(-600), started=-700)
        def unreadable():
            raise ValueError("gone")
        progressed = {**run, "watch": Recorder(-700).feed(-3, b"ok\n").at(-2)}
        intent = {**run, "watch": {**run["watch"], "termination": {
            "phase": "terminating", "status": "stalled", "triggeredAt": stamp(0), "members": []}}}
        for name, again, has_run in (("finished", lambda: {"activeRun": None}, False),
                                     ("another run", lambda: {"activeRun": {**run, "runId": "gate-2"}}, True),
                                     ("new output", lambda: {"activeRun": progressed}, True),
                                     ("new intent", lambda: {"activeRun": intent}, True),
                                     ("unreadable", unreadable, None)):
            with self.subTest(case=name):
                gate = self.examine(run, again=again)
                self.assertEqual((gate.items, gate.has_run), ([], has_run))

    def test_a_changed_intent_keeps_the_deadline_without_a_kill_command(self):
        """C6: the proof belongs to the record before the change, so it permits no abort."""
        run = record(Recorder(-700).at(-600), started=-700)
        members = [{"pid": LEADER, "start": f"start-{LEADER}"}]
        marked = {**run, "watch": {**run["watch"], "termination": {
            "phase": "incomplete", "status": "stalled", "triggeredAt": stamp(-60), "members": members}}}
        self.assertEqual(self.one(run)["recoveryCommand"], ABORT + " --kill")
        for name, first, last in (("cancel added", run, {**run, "cancel": {"members": members}}),
                                  ("termination removed", marked, run)):
            with self.subTest(case=name):
                item = self.one(first, again=lambda: {"activeRun": last})
                self.assertEqual((item["code"], item["abortEligibility"]), ("test_gate_run_stalled", "unknown-inspect"))
                self.assertNotIn("recoveryCommand", item)
                self.assertNotIn("--kill", str(item))
                self.assertNotIn("authorized abort", diagnostics.notification(GROUP, item)["summary"])


class Notifications(Case):
    def test_ids_follow_the_recovery_and_nothing_else(self):
        run = record(Recorder(-700).at(-600), started=-700)
        first = diagnostics.notification(GROUP, self.one(run))
        self.assertEqual(validate("group-notification", first), first)
        self.assertEqual((first["state"], first["terminal"], first["originKind"]),
                         ("test_gate_run_stalled", True, "dispatcher-gate"))
        later = diagnostics.Scan(now=NOW + 60, system=Host())
        self.assertEqual(diagnostics.notification(GROUP, self.one(run, scan=later)), first)
        unproven = self.examine(run, host=Host(is_readable=False)).items[0]
        self.assertNotEqual(diagnostics.notification(GROUP, unproven)["notificationId"], first["notificationId"])
        self.assertNotEqual(diagnostics.notification({**GROUP, "epoch": 2}, self.one(run))["notificationId"],
                            first["notificationId"])

    def test_errors_and_uncertain_receipts_are_not_relayed(self):
        for code in (diagnostics.PROBE_ERROR, diagnostics.OBSERVATION_ERROR, diagnostics.RECEIPT_UNCERTAIN):
            self.assertIsNone(diagnostics.notification(GROUP, diagnostics.item(code, SUBJECT, reason="x")))


if __name__ == "__main__":
    unittest.main()
