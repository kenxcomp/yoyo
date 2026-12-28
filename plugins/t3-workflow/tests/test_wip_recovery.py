"""Recovery obligations across publication, delivery and schedule lifetimes."""
from concurrent.futures import ThreadPoolExecutor
import json
import shlex
import subprocess

from wip_support import CodingFixture


class Crashes(CodingFixture):
    def test_crash_at_each_boundary(self):
        self.cap(8)
        for destination, boundary, state in (
            ("registry.mirror.json", "before", None),
            # The reservation was provably never sent, so it returns to its ticket and wakes the owner (design.md).
            ("registry.json", "after", "offered"),
            ("origin", "before", "offered"),
            ("origin", "after", "active"),
        ):
            with self.subTest(destination=destination, boundary=boundary):
                name = self.request(f"crash-{destination.replace('.', '-')}-{boundary}")
                with self.request_context(name):
                    if destination == "origin":
                        # Existing status does not publish a request, so use the identity of a real origin.
                        destination = self.flow_origin()
                    before = self.inspect()["ceilings"]["global"]["used"]
                    self.expect_crash(destination, boundary, *self.initial_args)
                    tick = self.flow("wip", "recover")
                    view = self.inspect()
                    self.assertEqual([row["state"] for row in view["leases"] if row["taskId"] == name],
                                     ["active"] if state == "active" else [])
                    self.assertEqual([row["reason"] for row in view["tickets"] if row["taskId"] == name],
                                     ["offered"] if state == "offered" else [])
                    self.assertEqual(sum(row["kind"] == "deliver_wake" for row in tick["actions"]), int(state == "offered"))
                    self.used(before + (state is not None))
                    if state != "active":
                        self.assertIn("clientRequestId", self.prepare())
                        self.used(before + 1)

    def test_crash_after_bind_commit_and_lost_launch_reply(self):
        name = self.request("bind-crash")
        self.start(name)
        with self.request_context(name):
            original = self.flow("wip", "inspect", "--json")
            first = self.payload
            self.assertEqual(self.flow(*self.retry_arguments()), first, "retry must replay the lost host reply")
            retried = self.flow("wip", "inspect", "--json")
            self.expect_crash(self.flow_origin(), "after", "bind", *self.flow_flags(),
                              "--thread", "worker-A", "--run", "run-A", "--worker", self.worker,
                              "--request", first["clientRequestId"], "--selection", self.file("selection", self.selection))
            self.flow("wip", "recover")
            recovered, = self.inspect()["leases"]
            lease, = original["leases"]
            self.assertEqual(retried["leases"][0]["admissionId"], lease["admissionId"])
            self.assertEqual(recovered["admissionId"], lease["admissionId"])
            self.assertEqual((recovered["threadId"], recovered["runId"]), ("worker-A", "run-A"))

    def release_crash(self, destination, boundary):
        self.cap(1)
        holder = self.request("release-holder")
        self.start(holder, bind=True)
        successor = self.request("release-successor")
        ticket = self.queued(self.start(successor), 1)
        with self.request_context(holder):
            lease, = self.inspect()["leases"]
            event = self.worker_result(dict(event="failed", summary="Fixture ended", retryable=False))
            args = self.consume_arguments(event)
            name = self.flow_origin() if destination == "origin" else destination
            self.expect_crash(name, boundary, *args)
            if destination != "origin":
                # Repair is harmless when both copies still agree.
                self.flow("wip", "repair")
            tick = self.flow("wip", "recover", "--arm", ticket["recovery"]["armId"])
            wake, = [item for item in tick["actions"] if item["kind"] == "deliver_wake"]
            # `kind` names the action here. The tag of the message still shows an offer.
            self.wake({"wip": {"wakes": [{**wake, "kind": "offer"}]}}, ticket, "dispatcher-release-successor")
        self.assertIn("clientRequestId", self.start(successor))
        with self.request_context(holder):
            self.assertEqual(self.flow(*args)["action"], "duplicate")
        remaining, = self.inspect()["leases"]
        self.assertNotEqual(remaining["admissionId"], lease["admissionId"])
        self.assertEqual(remaining["taskId"], successor)

    def test_crash_after_terminal_origin_commit(self):
        self.release_crash("origin", "after")

    def test_crash_around_release_registry_publication(self):
        for destination in ("registry.mirror.json", "registry.json"):
            for boundary in ("before", "after"):
                with self.subTest(destination=destination, boundary=boundary):
                    # Each interrupted publication needs its own HOME and repositories.
                    case = Crashes()
                    try:
                        case.setUp()
                        case.release_crash(destination, boundary)
                    finally:
                        case.doCleanups()

    def test_drain_keeps_unconfirmed_reservation(self):
        self.fill(bind_first=True)
        waiter = self.request("last")
        ticket = self.queued(self.start(waiter), 1)
        arm = ticket["recovery"]["armId"]
        self.wake(self.finish_run("holder-0"), ticket, "dispatcher-last")
        with self.request_context(waiter):
            origin = self.flow_origin()
            with self.pause_before_replace(origin, *self.initial_args):
                interim = self.outcome(self.flow("wip", "recover", "--arm", arm), "active")
                self.assertFalse(any(item["kind"] == "delete_schedules" for item in interim["actions"]))
        tick = self.outcome(self.flow("wip", "recover", "--arm", arm), "active")
        self.assertFalse(any(item["kind"] == "delete_schedules" for item in tick["actions"]))
        restored, = self.inspect()["tickets"]
        self.assertEqual((restored["ticketId"], restored["position"]), (ticket["ticketId"], 1))
        self.assertIn("clientRequestId", self.start(waiter))


class Offers(CodingFixture):
    def test_unclaimed_offer_expires_and_defers(self):
        self.fill(bind_first=True)
        for name in ("oldest", "second", "third"):
            self.request(name)
        first = self.queued(self.start("oldest"), 1)
        second = self.queued(self.start("second"), 2)
        third = self.queued(self.start("third"), 3)
        self.wake(self.finish_run("holder-0"), first, "dispatcher-oldest")
        self.clock(601, "wip", "recover")
        tickets = self.inspect()["tickets"]
        self.assertEqual([item["ticketId"] for item in tickets],
                         [first["ticketId"], second["ticketId"], third["ticketId"]])
        self.assertEqual(tickets[0]["reason"], "deferred")
        self.assertTrue(tickets[1]["offerId"])
        with self.request_context("second"):
            result = self.clock(601, *self.initial_args)
            self.assertIn("clientRequestId", result)
            self.payload = result
            self.bind()
            terminal = self.worker_result(dict(event="failed", summary="Fixture ended", retryable=False))
            self.wake(self.clock(602, *self.consume_arguments(terminal)), third, "dispatcher-third")
        self.clock(1203, "wip", "recover")
        self.assertTrue(self.clock(1203, "wip", "inspect")["tickets"][0]["offerId"])
        self.clock(1804, "wip", "recover")
        self.assertEqual(self.clock(2405, "wip", "inspect")["tickets"][0]["reason"], "deferred")
        self.clock(3005, "wip", "recover")
        self.assertTrue(self.clock(3005, "wip", "inspect")["tickets"][0]["offerId"],
                        "second deferral must expire after twenty minutes")

    def test_lost_and_disabled_delivery_is_replayed(self):
        self.fill(bind_first=True)
        name = self.request("waiter")
        ticket = self.queued(self.start(name), 1)
        release = self.finish_run("holder-0")
        wake, = release["wip"]["wakes"]
        self.assertEqual(wake["status"], "fallback_host_call")
        host, log = self.fake_wake_host(lose_reply=True)
        delivery = lambda call: subprocess.run([str(host), call["tool"], "-"],
                                                input=json.dumps(call["args"]), text=True,
                                                capture_output=True, timeout=5)
        self.assertNotEqual(delivery(wake["hostCall"]).returncode, 0,
                            "host may receive the wake while the caller loses its reply")
        tick = self.flow("wip", "recover", "--arm", ticket["recovery"]["armId"])
        replay, = [item for item in tick["actions"] if item["kind"] == "deliver_wake"]
        self.assertEqual(replay["wakeId"], wake["wakeId"])
        self.assertEqual(replay["hostCall"]["args"]["clientRequestId"],
                         wake["hostCall"]["args"]["clientRequestId"])
        host, _ = self.fake_wake_host()
        self.assertEqual(delivery(replay["hostCall"]).returncode, 0)
        attempts = [json.loads(row) for row in log.read_text().splitlines()]
        self.assertEqual(attempts[0]["clientRequestId"], attempts[1]["clientRequestId"])
        with self.request_context(name):
            replacement = "dispatcher-replacement"
            self.flow("group", "bind-dispatcher", "--group", self.group_id, "--dispatcher", replacement,
                      "--rotate", "--dead-evidence", "confirmed dead", "--no-send")
            tick = self.flow("wip", "recover", "--arm", ticket["recovery"]["armId"])
            rotated, = [item for item in tick["actions"] if item["kind"] == "deliver_wake"
                        and item["targetThreadId"] == replacement]
            self.assertNotEqual(rotated["hostCall"]["args"]["clientRequestId"],
                                wake["hostCall"]["args"]["clientRequestId"])
            self.assertTrue(self.flow("wip", "ack-wake", "--wake", rotated["wakeId"],
                                      "--target", replacement)["acked"])
            self.flow("group", "claim", "--group", self.group_id, "--dispatcher", replacement,
                      "--epoch", 2, "--command", self.launch_id)
            args = list(self.initial_args)
            for flag, value in (("--dispatcher-thread", replacement), ("--epoch", 2)):
                args[args.index(flag) + 1] = value
            self.assertIn("clientRequestId", self.flow(*args), "new epoch must be able to claim the offer")

    def test_attention_for_dead_dispatchers(self):
        self.fill(bind_first=True)
        waiter = self.request("waiter")
        ticket = self.queued(self.start(waiter), 1)
        arm = ticket["recovery"]["armId"]
        with self.request_context("holder-0"):
            receipt = self.worker_result(dict(event="failed", summary="Fixture ended", retryable=False))
            releasing = self.clock(901, "wip", "recover", "--arm", arm)
            lead_actions = [item for item in releasing["actions"] if item["kind"] == "deliver_wake"
                            and item["targetThreadId"] == "lead-holder-0"]
            self.assertTrue(any('"receipt_unconsumed"' in item["hostCall"]["args"]["message"]
                                for item in lead_actions),
                            "an unconsumed terminal receipt must escalate to the holder's lead")
            self.consume(receipt)
        attention = []
        for seconds in (601, 1202):
            tick = self.clock(seconds, "wip", "recover", "--arm", arm)
            attention = [item for item in tick["actions"]
                         if item["kind"] == "deliver_wake" and item["targetThreadId"] == "lead-waiter"]
            if attention:
                break
        self.assertTrue(attention, "an unanswered wake must escalate to the group's lead")
        tag, payload = attention[0]["hostCall"]["args"]["message"].split("\n", 1)
        self.assertEqual(tag, "T3_WIP_ATTENTION_V1")
        self.assertEqual(json.loads(payload)["ticketId"], ticket["ticketId"])

    def test_rotation_with_unmatched_send_intent(self):
        # Use the declared route to persist an intent with no matching host run.
        with self.marked_fixture() as marked:
            group = marked.source()
            launch = marked.declared(group)
            marked.intent(group, launch)
            marked.lease(launch)
            replacement = "mcp:launch:replacement"
            marked.rotate(group, replacement)
            marked.claimed(group, launch, replacement, 2)
            marked.outcome(marked.worker("worker-launch", group, launch, replacement, 2),
                           "reconcile_required")
            marked.finish(group, launch, "--status", "reconcile_required",
                          dispatcher=replacement, epoch=2)
            other = marked.declared(group, task="unrelated", request="unrelated",
                                    dispatcher=replacement, epoch=2)
            marked.intent(group, other, replacement, 2)
            marked.outcome(marked.worker("worker-launch", group, other, replacement, 2), "ready")
            marked.lease(launch)
            marked.used(2)


class Registration(CodingFixture):
    def test_registration_survives_crash_and_drain_race(self):
        self.fill(bind_first=True)
        old = self.request("old")
        first = self.queued(self.start(old), 1)
        old_arm = first["recovery"]["armId"]
        released = self.finish_run("holder-0")
        self.assertEqual(released["wip"]["recovery"]["armId"], old_arm)
        self.assertEqual(released["wip"]["recovery"]["hostCall"], first["recovery"]["hostCall"],
                         "a release must repeat a lost arming call")
        self.wake(released, first, "dispatcher-old")
        self.start(old, bind=True)
        self.finish_run(old)
        self.assertEqual(self.inspect()["tickets"], [], "the release must leave no outstanding ticket")
        # Fill the freed slot without creating another ticket before racing the drain.
        replacement = self.request("replacement-holder")
        self.assertIn("clientRequestId", self.start(replacement))
        new = self.request("new")
        request = self.requests[new]
        with ThreadPoolExecutor(max_workers=2) as pool:
            drain = pool.submit(self.raw, "t3-flow.py", "wip", "recover", "--arm", old_arm)
            arrival = pool.submit(self.raw, "t3-flow.py", *request["initial_args"], repo=request["repo"])
            retired = self.answer(drain.result(), "recovery tick must finish")
            queued = self.queued(self.answer(arrival.result(), "new waiter must finish"), 1)
        new_arm = queued["recovery"]["armId"]
        if retired["outcome"] == "retired":
            self.assertIn({"kind": "delete_schedules", "titleContains": old_arm}, retired["actions"])
            self.assertNotEqual(new_arm, old_arm)
            previous = self.outcome(self.flow("wip", "recover", "--arm", old_arm), "foreign_arm")
            self.assertEqual(previous["actions"], [{"kind": "delete_schedules", "titleContains": old_arm}])
        else:
            self.outcome(retired, "active")
            self.assertEqual(new_arm, old_arm)
            self.assertFalse(any(item["kind"] == "delete_schedules" for item in retired["actions"]))
        self.assertEqual(self.inspect()["recovery"]["armId"], new_arm)

    def test_arming_calls_ticks_and_retirement(self):
        self.fill(bind_first=True)
        for name in ("first", "second"):
            self.request(name)
        first = self.queued(self.start("first"), 1)
        second = self.queued(self.start("second"), 2)
        recovery = first["recovery"]
        arm = recovery["armId"]
        self.assertEqual(recovery["state"], "arming")
        self.assertEqual(second["recovery"]["armId"], arm)
        self.assertEqual(second["recovery"]["hostCall"], recovery["hostCall"])
        call = recovery["hostCall"]
        self.assertEqual(call["tool"], "schedule_task")
        args = call["args"]
        self.assertEqual(args["title"], f"Yoyo WIP recovery {arm}")
        self.assertEqual(args["clientRequestId"], f"wip-recovery-{arm}")
        self.assertFalse(args["bindToCurrentThread"])
        self.assertTrue(args["freshSession"])
        self.assertEqual(args.get("schedule"), {"type": "interval", "everyMs": 900000})
        self.assertIn(arm, args["prompt"], "recovery prompt must identify its own registration")
        self.assertIn(arm, shlex.split(recovery["armCommand"]))
        self.flow("wip", "arm", "--arm", arm)
        waiting = self.request("third")
        armed = self.queued(self.start(waiting), 3)["recovery"]
        self.assertEqual(armed["armId"], arm)
        self.assertNotIn("hostCall", armed, "confirmed registration must not request another host call")
        for _ in range(2):
            tick = self.outcome(self.flow("wip", "recover", "--arm", arm, "--json"), "active")
            self.assertEqual(tick["recovery"]["state"], "armed")
        foreign = self.outcome(self.flow("wip", "recover", "--arm", "foreign"), "foreign_arm")
        self.assertEqual(foreign["actions"], [{"kind": "delete_schedules", "titleContains": "foreign"}])
        self.assertEqual(self.inspect()["recovery"]["armId"], arm)
        self.finish_run("holder-0")
        for name in ("first", "second", "third"):
            self.assertIn("clientRequestId", self.start(name, bind=True))
            if name != "third":
                self.finish_run(name)
        # Delivery debt is also part of the drain fence.
        pending = self.flow("wip", "recover", "--arm", arm)
        for action in pending["actions"]:
            if action["kind"] == "deliver_wake":
                self.flow("wip", "ack-wake", "--wake", action["wakeId"], "--target", action["targetThreadId"])
        retired = pending if pending["outcome"] == "retired" else self.flow("wip", "recover", "--arm", arm)
        self.outcome(retired, "retired")
        self.assertIn({"kind": "delete_schedules", "titleContains": arm}, retired["actions"])
        new = self.request("fresh-arm")
        self.assertNotEqual(self.queued(self.start(new), 1)["recovery"]["armId"], arm)

    def test_stale_and_unavailable_registration(self):
        self.fill(bind_first=True)
        name = self.request("waiting")
        first = self.queued(self.start(name), 1)
        arm = first["recovery"]["armId"]
        self.flow("wip", "arm", "--arm", arm)
        stale = self.clock(2701, "wip", "inspect", "--json")
        self.assertEqual(stale["recovery"]["state"], "stale")
        with self.request_context(name):
            again = self.queued(self.clock(2701, *self.initial_args), 1)
        self.assertEqual(again["ticketId"], first["ticketId"])
        self.assertNotEqual(again["recovery"]["armId"], arm)
        self.flow("wip", "arm", "--unavailable")
        self.assertEqual(self.inspect()["recovery"]["warning"], "wake_recovery_unavailable")
        self.wake(self.finish_run("holder-0"), first, "dispatcher-waiting")
