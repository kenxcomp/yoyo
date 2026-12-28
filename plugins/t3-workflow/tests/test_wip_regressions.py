"""Edge cases of the machine-wide cap that a review found. Each test names the behavior that was wrong."""
import json
from unittest.mock import patch

from sidebar_support import DISPATCHER, WORKER
from wip_support import CodingFixture, MarkedFixture
from communication import group_commands
from wip import delivery, flow, marked


class Replays(CodingFixture):
    def counted(self):
        registry = json.loads((self.registry / "registry.json").read_bytes())
        return {name: registry[name] for name in ("leases", "tickets", "sequence")}

    def edit_registry(self, change):
        registry = json.loads((self.registry / "registry.json").read_bytes())
        change(registry)
        for name in ("registry.mirror.json", "registry.json"):
            (self.registry / name).write_text(json.dumps(registry), encoding="utf-8")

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

    def test_a_late_bind_leaves_the_next_request_alone(self):
        self.cap(1)
        for name in ("first", "second"):
            self.request(name)
        self.start("first", bind=True)
        self.queued(self.start("second"), 1)
        with self.request_context("first"):
            path, = (self.repo / ".git/t3-flow-v1").glob(self.flow_origin())
            bound = json.loads(path.read_bytes())
            args = self.continuation(self.pause())

        def count_late():
            before = self.counted()
            with self.request_context("first"):
                flow.bound(delivery.Note(no_send=True), self.repo, bound)
            self.assertEqual(self.counted(), before)
        self.start("second", bind=True)
        with self.request_context("first"):
            ticket = self.queued(self.flow(*args), 1)
        with self.subTest("the next request waits"):
            count_late()
        with self.request_context("second"):
            other = (self.repo, json.loads(((self.repo / ".git/t3-flow-v1") / self.flow_origin()).read_bytes()))
        self.wake(self.finish_run("second"), ticket, "dispatcher-first")
        with self.request_context("first"):
            self.assertIn("clientRequestId", self.flow(*args))
        with self.subTest("the next request runs"):
            count_late()
        with self.subTest("a later request holds the place"):
            self.edit_registry(lambda registry: registry["leases"][0]["ref"].update(request="a-request-in-between"))
            count_late()
        with self.subTest("nothing follows"):
            flow.bound(delivery.Note(no_send=True), *other)
            self.assertEqual([row["taskId"] for row in self.inspect()["leases"]], ["first"])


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


class MarkedLeases(MarkedFixture):
    def lose_registry(self):
        for name in ("registry.json", "registry.mirror.json"):
            (self.registry / name).unlink()
        self.outcome(self.flow("wip", "repair", "--accept-lost-registry"), "reset")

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

    def armed_anew(self, answer, *known):
        self.assertEqual(answer["recovery"]["state"], "arming")
        self.assertIn("hostCall", answer["recovery"])
        self.assertNotIn(answer["recovery"]["armId"], known)

    def test_the_mark_ends_with_its_wait(self):
        for name in ("waiter", "later"):
            self.request(name)
        first = self.queued(self.start("waiter"), 1)
        marked_answer = self.outcome(self.flow("wip", "arm", "--unavailable"), "unavailable")
        self.assertEqual(marked_answer["recovery"]["warning"], "wake_recovery_unavailable")
        self.wake(self.finish_run("holder-0"), first, "dispatcher-waiter")
        self.assertEqual(self.inspect()["recovery"]["state"], "unavailable", "the offer still waits")
        self.start("waiter")
        self.assertEqual(self.inspect()["recovery"], {"state": "idle", "armId": None})
        self.armed_anew(self.queued(self.start("later"), 1), first["recovery"]["armId"])

    def test_without_a_wait_nothing_is_marked(self):
        self.assertEqual(self.flow("wip", "arm", "--unavailable"),
                         {"outcome": "idle", "recovery": {"state": "idle", "armId": None}})
        self.request("waiter")
        self.armed_anew(self.queued(self.start("waiter"), 1))

    def test_the_mark_expires(self):
        self.request("waiter")
        arm = self.queued(self.start("waiter"), 1)["recovery"]["armId"]
        self.clock(1000, "wip", "arm", "--unavailable")
        self.assertEqual(self.clock(3000, "wip", "arm", "--unavailable")["outcome"], "unavailable")
        self.assertEqual(self.clock(3600, "wip", "inspect")["recovery"]["state"], "unavailable")
        self.assertEqual(self.clock(3800, "wip", "inspect")["recovery"]["state"], "stale")
        self.outcome(self.clock(3800, "wip", "arm", "--unavailable"), "stale")
        with self.request_context("waiter"):
            self.armed_anew(self.queued(self.clock(3800, *self.initial_args), 1), arm)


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
