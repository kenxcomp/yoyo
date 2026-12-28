"""Edge cases of the machine-wide cap that a review found. Each test names the behavior that was wrong."""
from contextlib import contextmanager
import fcntl
import json
from unittest.mock import patch

from sidebar_support import DISPATCHER, WORKER
from wip_support import CodingFixture, MarkedFixture
from communication import group_commands
from communication.state import common
from wip import delivery, flow, marked, origins, storage

REJECTED = ("--status", "rejected", "--error", "user_confirmed_absent: fixture")
MISSED_SWEEP = """
import runpy, sys
from pathlib import Path
script, *args = sys.argv[1:]
sys.path.insert(0, str(Path(script).resolve().parents[1]))
from wip import flow
flow.Gate.sweep = lambda gate: None
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""


class LateChecks:
    """A check with a record that was read before the request ended."""

    def lose_registry(self):
        for name in ("registry.json", "registry.mirror.json"):
            (self.registry / name).unlink()
        self.outcome(self.flow("wip", "repair", "--accept-lost-registry"), "reset")

    @contextmanager
    def untouched(self):
        """No write at all: a later repair of a wrong first write would hide it."""
        def files():
            return {name: ((self.registry / name).stat().st_ino, (self.registry / name).read_bytes())
                    for name in ("registry.json", "registry.mirror.json")}
        before = files()
        yield json.loads(before["registry.json"][1])
        self.assertEqual(files(), before)

    @contextmanager
    def busy(self, path):
        """Another process holds the lock of the record. The check reads without it."""
        with path.with_suffix(".lock").open("rb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    @contextmanager
    def after_readings(self, kind, *steps):
        """Run one step after each reading of the origin record, before the check uses the reading."""
        read, waiting = getattr(origins, kind), list(steps)

        def reading(origin):
            record = read(origin)
            if waiting:
                waiting.pop(0)()
            return record
        with patch.object(origins, kind, reading):
            yield
        self.assertEqual(waiting, [])

    @contextmanager
    def ended_during_the_count(self, kind, end):
        """The request ends after its last open reading. The offer of another task must survive the count and its release."""
        def offers():
            registry = json.loads((self.registry / "registry.json").read_bytes())
            return [row["offer"] for row in registry["tickets"]], registry["wakes"], len(registry["leases"])

        def counted():
            self.assertEqual(offers(), (*before[:2], 1), "the count itself moves no offer")
        before = offers()
        self.assertEqual((len(before[0]), bool(before[0][0]), before[2]), (1, True, 0))
        with self.after_readings(kind, end, counted), self.assertRaisesRegex(ValueError, "wip_request_closed"):
            yield
        self.assertEqual(offers(), before)

    def change_registry(self):
        with storage.transaction() as registry:
            registry["sequence"] += 1


class LateFlowChecks(LateChecks, CodingFixture):
    def record(self):
        return json.loads((self.repo / ".git/t3-flow-v1" / self.flow_origin()).read_bytes())

    def late(self, name, record):
        """The delayed `bind` and the delayed payload check of an ended request."""
        with self.request_context(name):
            with self.subTest("bind"), self.untouched():
                note = delivery.Note(no_send=True)
                flow.bound(note, self.repo, record)
                self.assertIsNone(note.answer())
            with self.subTest("payload"), self.untouched(), self.assertRaisesRegex(ValueError, "wip_request_closed"):
                flow.Gate(self.repo).confirm(record)

    def test_a_late_check_leaves_every_other_place_alone(self):
        self.cap(1)
        for name in ("first", "second"):
            self.request(name)
        self.start("first", bind=True)
        ticket = self.queued(self.start("second"), 1)
        with self.request_context("first"):
            record = self.record()
            paused = self.pause()
            args = self.continuation(paused)
        self.wake(paused, ticket, "dispatcher-second")
        with self.subTest("another task holds an offer"):
            with self.untouched() as registry:
                self.assertEqual((len(registry["leases"]), bool(registry["tickets"][0]["offer"])), (0, True))
            self.late("first", record)
        self.start("second", bind=True)
        with self.request_context("first"):
            ticket = self.queued(self.flow(*args), 1)
        with self.subTest("the next request waits"):
            self.late("first", record)
        self.wake(self.finish_run("second"), ticket, "dispatcher-first")
        with self.request_context("first"):
            self.assertIn("clientRequestId", self.flow(*args))
        with self.subTest("the next request runs"):
            self.late("first", record)

    def test_an_open_request_is_counted_after_a_loss(self):
        self.request("lost")
        first = self.start("lost")
        with self.request_context("lost"):
            record = self.record()
            path = self.repo / ".git/t3-flow-v1" / self.flow_origin()
        self.lose_registry()
        with self.subTest("the record is in use"), self.busy(path), self.request_context("lost"):
            flow.Gate(self.repo).confirm(record)
            self.used(1)
        self.lose_registry()
        with self.subTest("a repeated payload"):
            self.assertEqual(self.retry("lost"), first)
            self.assertEqual([row["admissionId"] for row in self.inspect()["leases"]], [record["wipAdmission"]])
        self.lose_registry()
        with self.subTest("the binding"), self.request_context("lost"):
            self.bind()
            lease, = self.inspect()["leases"]
            self.assertEqual((lease["admissionId"], lease["threadId"], lease["runId"]),
                             (record["wipAdmission"], "worker-A", "run-A"))

    def test_a_change_during_the_reading_repeats_the_check(self):
        self.request("lost")
        self.start("lost")
        with self.request_context("lost"):
            record = self.record()
            self.lose_registry()
            with self.subTest("every time"), self.after_readings("flow", *[self.change_registry] * 3):
                with self.assertRaisesRegex(ValueError, "wip_registry_busy"):
                    flow.Gate(self.repo).confirm(record)
            self.used(0)
            with self.subTest("once"), self.after_readings("flow", self.change_registry):
                flow.Gate(self.repo).confirm(record)
            self.used(1)

    def lost_and_offered(self):
        """A running request that a reset registry does not count, and the only place offered to another task."""
        for name in ("lost", "holder", "waiter"):
            self.request(name)
        self.start("lost", bind=True)
        self.lose_registry()
        self.cap(1)
        self.start("holder", bind=True)
        ticket = self.queued(self.start("waiter"), 1)
        self.wake(self.finish_run("holder"), ticket, "dispatcher-waiter")
        return ticket

    def test_an_end_during_the_count_is_released_again(self):
        self.lost_and_offered()
        with self.request_context("lost"):
            record = self.record()
            with self.ended_during_the_count("flow", self.pause):
                flow.Gate(self.repo).confirm(record)

    def test_a_count_takes_the_offer_of_a_waiting_request(self):
        ticket = self.lost_and_offered()
        with self.request_context("lost"):
            flow.Gate(self.repo).confirm(self.record())
        self.used(1)
        self.wake(self.finish_run("lost"), ticket, "dispatcher-waiter")


class Replays(CodingFixture):
    def counted(self):
        registry = json.loads((self.registry / "registry.json").read_bytes())
        return {name: registry[name] for name in ("leases", "tickets", "sequence")}

    def test_a_replayed_bind_of_an_ended_request_counts_nothing(self):
        self.cap(1)
        for name in ("first", "second"):
            self.request(name)
        self.start("first", bind=True)
        waiting = self.queued(self.start("second"), 1)
        with self.request_context("first"):
            bind = ["bind", *self.flow_flags(), "--thread", "worker-A", "--run", "run-A", "--worker", self.worker,
                    "--request", self.payload["clientRequestId"], "--selection", self.file("replayed", self.selection)]
            paused = self.pause()
        self.wake(paused, waiting, "dispatcher-second")
        self.start("second", bind=True)
        with self.request_context("first"):
            with self.subTest("without a ticket"):
                before = self.counted()
                self.flow(*bind)
                self.assertEqual(self.counted(), before)
            args = self.continuation(paused)
            ticket = self.queued(self.flow(*args), 1)
            with self.subTest("with the ticket of the next request"):
                before = self.counted()
                self.flow(*bind)
                self.assertEqual(self.counted(), before)
        self.wake(self.finish_run("second"), ticket, "dispatcher-first")
        with self.request_context("first"):
            self.assertIn("clientRequestId", self.flow(*args))

    def test_an_ended_reservation_is_no_place_for_the_next_request(self):
        """Its confirmation and its release were both missed, also by the sweep before the next request."""
        for label, older in (("an older ticket", True), ("a lowered ceiling", False)):
            with self.subTest(label):
                case = Replays()
                try:
                    case.setUp()
                    case.end_an_unconfirmed_reservation(older)
                finally:
                    case.doCleanups()

    def end_an_unconfirmed_reservation(self, older):
        self.cap(1 if older else 2)
        for name in ("holder", "older"):
            self.request(name)
        if not older:
            self.start("holder", bind=True)
        self.request("first")
        with self.request_context("first"):
            self.expect_crash(self.flow_origin(), "after", *self.initial_args)
            record = json.loads((self.repo / ".git/t3-flow-v1" / self.flow_origin()).read_bytes())
            self.payload = {"clientRequestId": record["command"]["request"]}
        if older:
            # Its sweep ran before the first request was committed.
            with self.request_context("older"):
                ticket = self.queued(self.answer(self.wrapped(MISSED_SWEEP, [], *self.initial_args), "older request"), 1)
        self.cap(1)
        with self.request_context("first"):
            (self.registry / "registry.json").write_bytes(b"damaged")
            self.bind()
            args = self.continuation(self.pause())
            self.outcome(self.flow("wip", "repair"), "restored")
            self.assertEqual([row["state"] for row in self.inspect()["leases"] if row["taskId"] == "first"], ["reserved"])
            answer = self.queued(self.answer(self.wrapped(MISSED_SWEEP, [], *args), "the next request"), 2 if older else 1)
        if older:
            self.wake(answer, ticket, "dispatcher-older")
        self.used(1)


class NoSend(CodingFixture):
    def setUp(self):
        super().setUp()
        self.cap(1)

    def record_transport(self):
        """From here on the commands can reach a host, which records each call."""
        script, self.log = self.fake_wake_host()
        self.env.pop("T3_ACP_MCP_NODE", None)
        self.env.update(T3_FLOW_AUTO_DELIVER="1", T3_ACP_MCP_CALL=str(script))

    def test_reconcile(self):
        self.fill(1, bind_first=True)
        for name in ("second", "third"):
            self.request(name)
        second, third = (self.queued(self.start(name)) for name in ("second", "third"))
        self.record_transport()
        with self.request_context("holder-0"):
            self.worker_result(dict(event="failed", summary="Fixture ended", retryable=False))
            self.wake(self.reconcile_event(), second, "dispatcher-second")
        self.assertFalse(self.log.exists(), "--no-send must make no host call")
        self.start("second", bind=True)
        sent, = self.finish_run("second")["wip"]["wakes"]
        self.assertEqual(sent["status"], "delivered", "a command without the option keeps its delivery")
        self.assertIn(third["ticketId"], self.log.read_text(encoding="utf-8"))

    def test_bootstrap(self):
        self.request("closed")
        with self.request_context("closed"):
            self.expect_crash(self.flow_origin(), "before", *self.initial_args)
        self.request("waiter")
        ticket = self.queued(self.start("waiter"), 1)
        with self.request_context("closed"):
            # The closure cannot release the unsent reservation, so this is left to the next bootstrap.
            (self.registry / "registry.json").write_bytes(b"damaged")
            closed = self.flow("group", "close", "--group", self.group_id, "--lead", "lead-closed", "--force",
                               "--reason", "fixture")
            self.assertEqual(closed["wip"]["debt"], "wip_registry_damaged")
            self.outcome(self.flow("wip", "repair"), "restored")
            self.record_transport()
            answer = self.flow("group", "bootstrap", "--target", "main", "--stream", "closed", "--lead", "lead-closed",
                               "--project", "demo-project", "--no-send")
        self.wake(answer, ticket, "dispatcher-waiter")
        self.assertFalse(self.log.exists(), "--no-send must make no host call")


class LateMarkedChecks(LateChecks, MarkedFixture):
    def stale(self, gid, command):
        """The arguments of a check, as they were read now."""
        group = self.group(gid)
        return str(common(self.repo)), group, group["commands"][command]

    def late(self, stale):
        with self.subTest("after the commit"), self.untouched():
            note = delivery.Note(no_send=True)
            marked.check(note, *stale)
            self.assertIsNone(note.answer())
        with self.subTest("payload"), self.untouched(), self.assertRaisesRegex(ValueError, "wip_request_closed"):
            marked.before_payload(*stale, {"outcome": "ready"}, repository=None)

    def test_a_late_check_leaves_every_other_place_alone(self):
        self.cap(1)
        gid = self.source()
        launch = self.direct(gid)
        self.outcome(self.prepare_direct(gid, launch), "ready")
        stale = self.stale(gid, launch)
        older = self.direct(gid, "older", task="older")
        ticket = self.queued(self.prepare_direct(gid, older), 1, stage=None)
        self.wake(self.finish(gid, launch, *REJECTED), ticket, DISPATCHER)
        with self.subTest("another task holds an offer"):
            self.late(stale)
        self.outcome(self.prepare_direct(gid, older), "ready")
        again = self.direct(gid, "direct-again")
        ticket = self.queued(self.prepare_direct(gid, again), 1, stage=None)
        with self.subTest("the next command waits"):
            self.late(stale)
        self.wake(self.finish(gid, older, *REJECTED), ticket, DISPATCHER)
        self.outcome(self.prepare_direct(gid, again), "ready")
        with self.subTest("the next command runs"):
            self.late(stale)

    def live_launch(self, gid):
        """A bound direct launch, and the pages that show its run."""
        launch = self.direct(gid)
        ready = self.outcome(self.prepare_direct(gid, launch), "ready")
        self.bind_worker(gid, task="task-b")
        message = self.message(ready["marker"])
        return launch, self.file(self.pages([message], self.worktree, project="project-a", runs={1: "running"},
                                            status="running", activeRunId=message["runId"]))

    def test_a_late_check_of_a_rejected_steer_keeps_the_live_launch(self):
        gid = self.source()
        launch, live = self.live_launch(gid)
        steer = self.choice(gid, launch, "task.steer")
        self.outcome(self.prepare_direct(gid, steer, "--worker-read", live), "ready")
        stale = self.stale(gid, steer)
        self.finish(gid, steer, *REJECTED)
        self.assertEqual(self.lease(launch)["commands"], [launch])
        self.late(stale)

    def test_a_rejection_before_the_payload_check_returns_no_marker(self):
        gid = self.source()
        launch, check = self.direct(gid), marked.check

        def check_late(*args, **kwargs):
            self.finish(gid, launch, *REJECTED)
            return check(*args, **kwargs)
        with patch.object(marked, "check", check_late), self.assertRaisesRegex(ValueError, "wip_request_closed"):
            marked.prepare_direct(self.repo, group_id=gid, command_id=launch, dispatcher_thread=DISPATCHER, epoch=1)
        self.used(0)

    def test_a_command_joins_the_newer_lease_after_a_loss(self):
        gid = self.source()
        launch, _live = self.live_launch(gid)
        self.lose_registry()
        steer = self.choice(gid, launch, "task.steer")
        self.outcome(self.prepare_direct(gid, steer), "ready")
        newer = self.lease(steer)
        self.assertEqual(newer["commands"], [steer])
        path = origins.group_path(origins.of_group(*self.stale(gid, launch)[:2], "task-b"))
        with self.busy(path):
            marked.before_payload(*self.stale(gid, launch), {}, repository=None)
        joined = self.lease(launch)
        self.assertEqual((joined["admissionId"], joined["commands"]), (newer["admissionId"], [steer, launch]))
        self.used(1)

    def test_an_end_observed_during_the_reading_is_respected(self):
        gid = self.source()
        launch, _live = self.live_launch(gid)
        self.lose_registry()
        stale = self.stale(gid, launch)

        def count_and_end():
            marked.check(delivery.Note(no_send=True), *stale)
            self.outcome(self.deleted_observation(self.lease(launch)), "released")
        with self.after_readings("group", count_and_end):
            marked.check(delivery.Note(no_send=True), *stale)
        self.used(0)

    def test_a_rejection_during_the_count_is_released_again(self):
        gid = self.source()
        launch = self.direct(gid)
        self.outcome(self.prepare_direct(gid, launch), "ready")
        self.lose_registry()
        self.cap(1)
        holder, waiter = (self.direct(gid, name, task=name) for name in ("holder", "waiter"))
        self.outcome(self.prepare_direct(gid, holder), "ready")
        ticket = self.queued(self.prepare_direct(gid, waiter), 1, stage=None)
        self.wake(self.finish(gid, holder, *REJECTED), ticket, DISPATCHER)
        stale = self.stale(gid, launch)
        with self.ended_during_the_count("group", lambda: self.finish(gid, launch, *REJECTED)):
            marked.before_payload(*stale, {}, repository=None)


class MarkedLeases(LateChecks, MarkedFixture):
    def test_a_decision_after_a_completed_launch_frees_the_place(self):
        self.cap(1)
        gid = self.source()
        launch, path, messages = self.bound(gid)
        older = self.declared(gid, task="older", request="older")
        ticket = self.queued(self.intent(gid, older), 1, stage=None)
        self.ask(gid, f"xd-1-{launch}")
        self.used(1)
        answer = self.finish(gid, launch, "--worker-read", self.file(self.pages(messages, path)))
        self.assertTrue(answer["idempotent"], "the launch was completed after its binding")
        self.wake(answer, ticket, DISPATCHER)

    def test_a_running_resolution_shows_its_thread(self):
        gid = self.source()
        launch = self.direct(gid)
        self.outcome(self.prepare_direct(gid, launch), "ready")
        self.bind_worker(gid, task="task-b")
        self.finish(gid, launch)
        self.outcome(self.deleted_observation(self.lease(launch)), "released")
        resolve = self.choice(gid, launch)
        for label in ("confirmed", "counted again"):
            with self.subTest(label):
                self.outcome(self.prepare_direct(gid, resolve), "ready")
                self.assertEqual(self.lease(resolve)["threadId"], WORKER)
            self.lose_registry()

    def test_a_reset_before_the_confirmation_keeps_the_target_repository(self):
        gid = self.source()
        launch, finish = self.declared(gid), marked.Gate.finish

        def finish_after_loss(gate, *args):
            self.lose_registry()
            return finish(gate, *args)
        with patch.object(marked.Gate, "finish", finish_after_loss):
            group_commands.complete(self.repo, group_id=gid, command_id=launch, dispatcher_thread=DISPATCHER, epoch=1,
                                    status="dispatched", no_send=True)
        lease = self.lease(launch)
        self.assertEqual((lease["sourceProject"]["name"], lease["executionProject"]["name"]),
                         (self.repo.name, self.other.name))

    def test_a_rejected_active_lease_gives_its_place_to_the_older_ticket(self):
        self.cap(1)
        gid = self.source()
        launch = self.direct(gid)
        self.outcome(self.prepare_direct(gid, launch), "ready")
        older = self.declared(gid, task="older", request="older")
        ticket = self.queued(self.intent(gid, older), 1, stage=None)
        # The rejection cannot release the lease, so the next command of the task finds it.
        (self.registry / "registry.json").write_bytes(b"damaged")
        self.finish(gid, launch, "--status", "rejected", "--error", "user_confirmed_absent: fixture")
        self.outcome(self.flow("wip", "repair"), "restored")
        again = self.direct(gid, "direct-again")
        answer = self.queued(self.prepare_direct(gid, again), 2, stage=None)
        self.wake(answer, ticket, DISPATCHER)
        self.used(1)

    def test_a_rejected_reservation_is_no_place_for_the_next_command(self):
        self.cap(2)
        gid = self.source()
        self.outcome(self.prepare_direct(gid, self.direct(gid, "holder", task="holder")), "ready")
        launch = self.direct(gid)
        origin, = self.records()
        self.expect_crash(origin, "after", "group", "prepare-direct", *self.owner(gid, launch))
        self.assertEqual(self.lease(launch)["state"], "reserved")
        self.cap(1)
        (self.registry / "registry.json").write_bytes(b"damaged")
        self.finish(gid, launch, "--status", "rejected", "--error", "user_confirmed_absent: fixture")
        self.outcome(self.flow("wip", "repair"), "restored")
        self.assertEqual(self.lease(launch)["state"], "reserved")
        self.queued(self.prepare_direct(gid, self.direct(gid, "direct-again")), 1, stage=None)
        self.used(1)


class Unavailable(CodingFixture):
    def setUp(self):
        super().setUp()
        self.cap(1)
        self.fill(1, bind_first=True)

    def test_the_mark_warns_and_hides_no_call(self):
        """The first host has no schedule tools, the second one has them."""
        for name in ("waiter", "later"):
            self.request(name)
        first = self.queued(self.start("waiter"), 1)
        call, arm = first["recovery"]["hostCall"], first["recovery"]["armId"]
        for seconds in (0, 1000, 3800):
            with self.subTest(seconds=seconds):
                answer = self.outcome(self.clock(seconds, "wip", "arm", "--unavailable"), "unavailable")
                self.assertEqual(answer["recovery"]["warning"], "wake_recovery_unavailable")
                with self.request_context("later"):
                    shown = self.queued(self.clock(seconds, *self.initial_args), 2)["recovery"]
                self.assertEqual((shown["state"], shown["armId"], shown["hostCall"]), ("unavailable", arm, call))
                self.assertEqual(shown["warning"], "wake_recovery_unavailable")
                self.assertIn(arm, shown["armCommand"])
        released = self.finish_run("holder-0")
        self.wake(released, first, "dispatcher-waiter")
        self.assertEqual(released["wip"]["recovery"]["hostCall"], call)
        armed = self.outcome(self.flow("wip", "arm", "--arm", arm), "armed")
        self.assertEqual(armed["recovery"], {"state": "armed", "armId": arm})
        self.outcome(self.flow("wip", "arm", "--unavailable"), "armed")
        self.assertNotIn("hostCall", self.queued(self.start("later"), 2)["recovery"])

    def test_without_a_wait_nothing_is_marked(self):
        self.assertEqual(self.flow("wip", "arm", "--unavailable"),
                         {"outcome": "idle", "recovery": {"state": "idle", "armId": None}})


class PlanApproval(CodingFixture):
    def test_a_counted_approval_completes_only_after_its_dispatch(self):
        self.cap(1)
        self.fill(1, bind_first=True)
        self.request("plan", tier="single-track", authorized=False)
        self.start("plan", bind=True)
        with self.request_context("plan"):
            args = self.approval()
            complete = ["group", "complete", *self.group_flags("continue"), "--no-send"]
            with self.subTest("before prepare"):
                self.failure(self.raw("t3-flow.py", *complete), "wip_dispatch_missing")
            ticket = self.queued(self.flow(*args), 1)
            with self.subTest("while it waits"):
                self.failure(self.raw("t3-flow.py", *complete), "wip_dispatch_missing")
        self.wake(self.finish_run("holder-0"), ticket, "dispatcher-plan")
        with self.request_context("plan"):
            self.assertIn("clientRequestId", self.flow(*args))
            self.assertEqual(self.flow(*complete)["command"]["status"], "completed")

    def test_a_tdd_approval_is_exempt(self):
        self.request("plan", tier="tdd", authorized=False)
        self.start("plan", bind=True)
        with self.request_context("plan"):
            self.approval()
            answer = self.flow("group", "complete", *self.group_flags("continue"), "--no-send")
            self.assertEqual(answer["command"]["status"], "completed")


class Drop(CodingFixture):
    def drop(self, ticket, expected):
        answer = self.outcome(self.flow("wip", "drop", "--ticket", ticket), expected)
        self.assertEqual(answer["ticketId"], ticket)
        return answer

    def test_an_abandoned_ticket_is_dropped(self):
        self.drop("ticket-unknown", "not_waiting")
        self.assertFalse(self.registry.exists(), "nothing to drop creates no store")
        self.cap(1)
        self.fill(1, bind_first=True)
        self.request("abandoned", grouped=False)
        self.request("next")
        abandoned, following = (self.queued(self.start(name)) for name in ("abandoned", "next"))
        self.wake(self.finish_run("holder-0"), abandoned, "coordinator-abandoned")
        self.outcome(self.flow("wip", "recover"), "active")
        dropped = self.drop(abandoned["ticketId"], "dropped")
        self.wake(dropped, following, "dispatcher-next")
        self.assertEqual([row["ticketId"] for row in self.inspect()["tickets"]], [following["ticketId"]])
        self.assertIn("clientRequestId", self.start("next", bind=True))
        before = (self.registry / "registry.json").read_bytes()
        for ticket in (abandoned["ticketId"], following["ticketId"]):
            self.assertNotIn("wip", self.drop(ticket, "not_waiting"))
        self.assertEqual((self.registry / "registry.json").read_bytes(), before)
        self.outcome(self.flow("wip", "recover"), "retired")
        (self.registry / "registry.json").write_bytes(b"damaged")
        self.failure(self.raw("t3-flow.py", "wip", "drop", "--ticket", abandoned["ticketId"]), "wip_registry_damaged")
