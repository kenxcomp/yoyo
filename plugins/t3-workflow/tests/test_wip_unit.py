"""Rules of the machine-wide coding cap: allocator, classification, release predicate, storage and projection."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from home_isolation import isolate_home
from communication import group_store
from communication.contracts import decode, digest
from policy import preferences
from wip import allocator, code_of, delivery, evidence, flow, origins, projection, recovery, repair, storage

NOW = 1_800_000_000
HOME_A, HOME_B = "/sample/a/.git", "/sample/b/.git"
OPEN = (None, {})


def work(task="t1", project=HOME_A, *, scope="coord", group=None, command=None, stage=2, mode=None):
    return {"origin": {"common": project, "scope": scope, "taskId": task, "environment": "local", "groupId": group,
                       "slot": "slot" if group else None},
            "project": project, "mode": mode or ("local-v2" if group else "v1"), "operation": "stage.resume", "stage": stage,
            "ref": {"commandId": command, "request": None, "receipt": None}}


def limits(top=None, **projects):
    return top, {origins.project_key({"a": HOME_A, "b": HOME_B}[name]): value for name, value in projects.items()}


def marked(name, *, pending=False, sender="dispatcher"):
    return {"commandId": name, "operation": "task.steer", "marker": f"[t3-xrepo:g:{name}]", "sender": sender,
            "pending": pending}


def tasks(rows):
    return [row["origin"]["taskId"] for row in rows]


class Machine:
    """A registry in memory with the calls of the real commands."""

    def __init__(self, bounds=OPEN):
        self.registry, self.limits, self.now = storage.empty(), bounds, NOW

    def ask(self, item, *, request="r", commands=()):
        """One admission: a lease, or None for a ticket that waits."""
        waited = allocator.ticket_of(self.registry, item["origin"]) is not None
        ticket = allocator.request_ticket(self.registry, item, self.now)
        lease = None
        if allocator.allocate(self.registry, self.limits, self.now, claim=ticket):
            lease = allocator.reserve(self.registry, ticket, self.now, request=request, commands=list(commands),
                                      waited=waited)
            allocator.confirm(lease)
        storage.check(self.registry)
        return lease

    def tick(self, seconds=0):
        self.now += seconds
        allocator.allocate(self.registry, self.limits, self.now)
        storage.check(self.registry)

    def offered(self):
        return tasks(row for row in allocator.ordered(self.registry) if row["offer"])


# ---- pure rules ----
class Allocation(unittest.TestCase):
    def test_ceilings(self):
        a, b = HOME_A, HOME_B
        for label, bounds, projects, admitted in (
            ("default", limits(3), [a, a, b, b], [1, 1, 1, 0]),
            ("no ceiling", limits(0), [a] * 5, [1] * 5),
            ("project only", limits(0, a=1), [a, a, b, b], [1, 0, 1, 1]),
            ("both", limits(2, a=1), [a, a, b, b], [1, 0, 1, 0]),
            ("project zero adds none", limits(2, a=0), [a, a, a], [1, 1, 0]),
        ):
            with self.subTest(label):
                machine = Machine(bounds)
                got = [bool(machine.ask(work(f"t{n}", project))) for n, project in enumerate(projects)]
                self.assertEqual(got, [bool(value) for value in admitted])

    def test_a_full_project_does_not_hold_up_another(self):
        machine = Machine(limits(3, a=1))
        first = machine.ask(work("a1"))
        self.assertIsNone(machine.ask(work("a2")))
        self.assertIsNotNone(machine.ask(work("b1", HOME_B)))
        allocator.release(machine.registry, first)
        machine.tick()
        self.assertEqual(machine.offered(), ["a2"])

    def test_release_offers_in_sequence_and_a_newcomer_never_passes(self):
        machine = Machine(limits(1))
        lease = machine.ask(work("t1"))
        for name in ("t2", "t3"):
            self.assertIsNone(machine.ask(work(name)))
        allocator.release(machine.registry, lease)
        machine.tick()
        self.assertEqual(machine.offered(), ["t2"])
        for name in ("t4", "t3"):
            self.assertIsNone(machine.ask(work(name)))
        self.assertEqual(machine.ask(work("t2"))["sequence"], 2)
        self.assertEqual(tasks(allocator.ordered(machine.registry)), ["t3", "t4"])
        self.assertEqual(machine.registry["wakes"], [])

    def test_deferral_doubles_up_to_the_limit_and_keeps_the_place(self):
        machine = Machine(limits(1))
        lease = machine.ask(work("t1"))
        machine.ask(work("t2"))
        allocator.release(machine.registry, lease)
        for minutes in (10, 20, 40, 80, 160, 240, 240):
            with self.subTest(minutes=minutes):
                machine.tick()
                self.assertEqual(machine.offered(), ["t2"])
                machine.tick(allocator.OFFER_SECONDS - 1)
                self.assertEqual(machine.offered(), ["t2"])
                machine.tick(1)
                self.assertEqual(machine.offered(), [])
                machine.tick(minutes * 60 - 1)
                self.assertEqual(machine.offered(), [])
                machine.now += 1
        self.assertEqual(machine.registry["tickets"][0]["sequence"], 2)
        self.assertIsNotNone(machine.ask(work("t2")))

    def test_an_expired_offer_goes_to_the_next_ticket(self):
        machine = Machine(limits(1))
        lease = machine.ask(work("t1"))
        machine.ask(work("t2"))
        machine.ask(work("t3"))
        allocator.release(machine.registry, lease)
        machine.tick()
        machine.tick(allocator.OFFER_SECONDS)
        self.assertEqual(machine.offered(), ["t3"])
        self.assertIsNone(machine.ask(work("t2")))
        self.assertEqual(allocator.position(machine.registry, allocator.ticket_of(machine.registry, work("t2")["origin"])), 1)

    def test_escalation(self):
        for label, acknowledged, reasons in (
            ("never delivered", False, [None, "wake_undelivered"]),
            ("delivered but unanswered", True, [None, None, "offer_unanswered"]),
        ):
            with self.subTest(label):
                machine = Machine(limits(1))
                lease = machine.ask(work("t1"))
                machine.ask(work("t2"))
                allocator.release(machine.registry, lease)
                got = []
                for _reason in reasons:
                    machine.tick(machine.registry["tickets"][0]["deferUntil"] and allocator.DEFER_LIMIT)
                    wake = machine.registry["wakes"][0]
                    got.append(wake["reason"])
                    self.assertEqual(wake["kind"], "attention" if wake["reason"] else "offer")
                    if acknowledged:
                        allocator.acknowledge(machine.registry, wake["wakeId"], "coord")
                    machine.tick(allocator.OFFER_SECONDS)
                self.assertEqual(got, reasons)
                self.assertEqual(machine.registry["tickets"][0]["unreachable"], not acknowledged)

    def test_a_lowered_ceiling_takes_back_the_youngest_offer(self):
        machine = Machine(limits(2))
        leases = [machine.ask(work(name)) for name in ("t1", "t2")]
        for name in ("t3", "t4"):
            machine.ask(work(name))
        for lease in leases:
            allocator.release(machine.registry, lease)
        machine.tick()
        self.assertEqual(machine.offered(), ["t3", "t4"])
        machine.limits = limits(1)
        machine.tick()
        self.assertEqual(machine.offered(), ["t3"])

    def test_recount_above_the_ceiling_is_an_excess(self):
        machine = Machine(limits(1))
        first = machine.ask(work("t1"))
        extra = allocator.recount(machine.registry, work("t2"), machine.limits, machine.now, admission_id="wip-old",
                                  request="r2", commands=[])
        self.assertTrue(extra["excess"])
        allocator.release(machine.registry, first)
        machine.tick()
        self.assertFalse(extra["excess"])

    def test_a_recount_never_removes_a_row(self):
        for label, bounds, holders in (("a lease and its wake", OPEN, ["t1"]), ("a ticket", limits(1), ["t0", "t1"])):
            with self.subTest(label):
                machine = Machine(bounds)
                for name in holders:
                    machine.ask(work(name))
                allocator.attention(machine.registry, machine.registry["leases"][0], machine.now)
                before = deepcopy(machine.registry)
                counted = allocator.recount(machine.registry, work("t1"), machine.limits, machine.now,
                                            admission_id="wip-new", request="r2", commands=[])
                storage.check(machine.registry)
                self.assertEqual({name: machine.registry[name] for name in ("tickets", "wakes")},
                                 {name: before[name] for name in ("tickets", "wakes")})
                self.assertEqual(machine.registry["leases"], before["leases"] + ([counted] if counted else []))
                self.assertEqual(counted is None, label.startswith("a lease"))

    def test_an_unsent_reservation_returns_with_its_sequence(self):
        machine = Machine(limits(1))
        ticket = allocator.request_ticket(machine.registry, work("t1"), machine.now)
        self.assertTrue(allocator.allocate(machine.registry, machine.limits, machine.now, claim=ticket))
        lease = allocator.reserve(machine.registry, ticket, machine.now, request="r", commands=[], waited=False)
        self.assertTrue(allocator.has_obligation(machine.registry))
        machine.ask(work("t2"))
        allocator.give_back(machine.registry, lease)
        machine.tick()
        self.assertEqual([(row["origin"]["taskId"], row["sequence"]) for row in allocator.ordered(machine.registry)],
                         [("t1", 1), ("t2", 2)])
        self.assertEqual(machine.offered(), ["t1"])


class TicketKey(unittest.TestCase):
    """What keeps the place of a waiting request, and what is another one (I-3)."""

    def test_key(self):
        base = work("t1", group="g", command="c1")
        for label, other, is_same in (
            ("the same request", work("t1", group="g", command="c1"), True),
            ("a newer command of the task", work("t1", group="g", command="c2"), True),
            ("a later stage", work("t1", group="g", command="c1", stage=3), True),
            ("another task", work("t2", group="g", command="c1"), False),
            ("another scope", work("t1", scope="other"), False),
            ("another repository", work("t1", HOME_B, group="g"), False),
        ):
            with self.subTest(label):
                machine = Machine(limits(1))
                machine.ask(work("holder"))
                machine.ask(base)
                before = machine.registry["tickets"][0]["ticketId"]
                machine.ask(other)
                self.assertEqual(len(machine.registry["tickets"]), 1 if is_same else 2)
                self.assertEqual(machine.registry["tickets"][0]["ticketId"], before)
                if is_same:
                    self.assertEqual(machine.registry["tickets"][0]["ref"], other["ref"])


class Classification(unittest.TestCase):
    def test_flow_requests(self):
        for tier, direct, authorized, stage, expected in (
            ("tdd", False, False, 1, False), ("tdd", False, True, 1, False), ("tdd", False, True, 2, True),
            ("tdd", False, True, 3, True), ("small-direct", True, True, 1, True), ("small-direct", True, False, 1, True),
            ("single-track", False, False, 1, False), ("single-track", False, True, 1, True),
            ("single-track", False, True, 2, True), (None, False, False, 2, True),
        ):
            with self.subTest(tier=tier, authorized=authorized, stage=stage):
                record = {"workflowTier": tier, "direct": direct, "authorized": authorized}
                self.assertEqual(flow.is_counted(record, stage), expected)

    def test_records_without_lease_fields(self):
        """Records of every released version are read without the new fields."""
        old = {"command": {"request": "r2"}, "history": [{"request": "r1"}], "task": "t1", "coordinator": "coord"}
        self.assertTrue(origins.has_ended(old, "r1"))
        self.assertFalse(origins.has_ended(old, "r2"))
        self.assertTrue(origins.holds(old, "r2"))
        self.assertTrue(origins.has_ended({**old, "event": "blocked"}, "r2"))
        self.assertFalse(origins.holds({**old, "event": "blocked"}, "r2"))
        for record in ({}, origins.GONE, origins.UNREADABLE, {"history": None, "command": None}):
            self.assertFalse(origins.has_ended(record, "r1"))
            self.assertFalse(origins.holds(record, "r1"))
        self.assertTrue(origins.is_open({}))
        self.assertTrue(origins.is_over(origins.GONE))
        self.assertFalse(origins.is_over(origins.UNREADABLE))
        self.assertEqual(origins.task({"tasks": None}, "t1"), {})
        self.assertEqual(origins.command({}, "c1"), {})


class Registration(unittest.TestCase):
    def test_states(self):
        stale = allocator.STALE_SECONDS
        for label, fields, expected in (
            ("none", {}, "idle"),
            ("unconfirmed", {"armId": "a"}, "arming"),
            ("unconfirmed for long", {"armId": "a", "createdAt": NOW - 9 * stale}, "arming"),
            ("confirmed", {"armId": "a", "confirmedAt": NOW - stale}, "armed"),
            ("silent", {"armId": "a", "confirmedAt": NOW - stale - 1}, "stale"),
            ("a late tick", {"armId": "a", "confirmedAt": NOW - 9 * stale, "tickAt": NOW - 1}, "armed"),
            ("no schedule tools", {"armId": "a", "createdAt": NOW - 9 * stale, "unavailable": True}, "unavailable"),
        ):
            with self.subTest(label):
                registry = storage.empty()
                registry["recovery"].update(fields)
                self.assertEqual(allocator.registration(registry, NOW), expected)
                allocator.ensure_arm(registry, NOW)
                self.assertEqual(registry["recovery"]["armId"] == fields.get("armId"), expected not in ("idle", "stale"))

    def test_only_the_current_id_confirms(self):
        registry = storage.empty()
        self.assertFalse(allocator.confirm_arm(registry, None, NOW))
        allocator.ensure_arm(registry, NOW)
        self.assertFalse(allocator.confirm_arm(registry, "arm-foreign", NOW))
        current = registry["recovery"]["armId"]
        self.assertTrue(allocator.confirm_arm(registry, current, NOW, tick=True))
        self.assertEqual(allocator.registration(registry, NOW), "armed")
        self.assertEqual(allocator.retire(registry), current)
        self.assertIsNone(allocator.retire(registry))

    def test_calls_are_shown_only_while_unconfirmed(self):
        registry = storage.empty()
        self.assertEqual(delivery.recovery(registry, NOW, calls=True), {"state": "idle", "armId": None})
        allocator.ensure_arm(registry, NOW)
        arm_id = registry["recovery"]["armId"]
        shown = delivery.recovery(registry, NOW, calls=True)
        args = shown["hostCall"]["args"]
        self.assertEqual(args["title"], f"Yoyo WIP recovery {arm_id}")
        self.assertIn(arm_id, args["prompt"])
        self.assertIs(args["bindToCurrentThread"], False)
        self.assertNotIn("hostCall", delivery.recovery(registry, NOW))
        allocator.mark_unavailable(registry, NOW)
        self.assertEqual(delivery.recovery(registry, NOW, calls=True),
                         {**shown, "state": "unavailable", "warning": "wake_recovery_unavailable"})
        allocator.confirm_arm(registry, arm_id, NOW)
        self.assertEqual(delivery.recovery(registry, NOW, calls=True), {"state": "armed", "armId": arm_id})


class ReleasePredicate(unittest.TestCase):
    """The end of a marked lease: every command proven and the thread idle (I-4)."""

    def lease(self, *commands, **fields):
        registry = storage.empty()
        item = work("t1", group="g", mode="cross-repo", stage=None)
        ticket = allocator.request_ticket(registry, item, NOW)
        lease = allocator.reserve(registry, ticket, NOW, request=None, commands=list(commands), waited=False)
        lease.update(state="active", ticket=None, threadId="worker")
        lease.update(fields)
        return lease

    def pages(self, *runs, thread="worker", sender="dispatcher", **head):
        items = [{"type": "user_message", "text": f"[t3-xrepo:g:{name}]\nwork", "position": n, "sourceThreadId": thread,
                  "senderThreadId": sender, "runId": f"run-{n}", "messageId": f"m{n}", "itemId": f"i{n}", "textTruncated": False}
                 for n, (name, _status) in enumerate(runs)]
        return {"thread": {"threadId": thread, "latestRunId": f"run-{len(runs) - 1}", "activeRunId": None, **head},
                "recentRuns": [{"runId": f"run-{n}", "ordinal": n + 1, "status": status}
                               for n, (_name, status) in reversed(list(enumerate(runs)))],
                "items": items, "nextPosition": None, "hasMore": False, "earlierPosition": None}

    def judge(self, lease, group=None, **observation):
        with patch.object(origins, "group", return_value=group or {"groupId": "g"}):
            return evidence.judge(lease, lease["threadId"], {"environmentId": "local", "threadId": "worker", **observation})

    def test_pages(self):
        both = marked("launch"), marked("steer")
        for label, commands, runs, idle, expected in (
            ("one ended run", both[:1], [("launch", "completed")], True, True),
            ("a failed run is an end", both[:1], [("launch", "failed")], True, True),
            ("both ended", both, [("launch", "completed"), ("steer", "interrupted")], True, True),
            ("a rolled-back run is an end", both[:1], [("launch", "rolled_back")], True, True),
            ("an old rolled-back run", both[:1], [("old", "rolled_back"), ("launch", "completed")], True, True),
            ("an old run is active", both[:1], [("old", "running"), ("launch", "completed")], True, False),
            ("a run is pending", both[:1], [("launch", "completed"), ("next", "pending")], True, False),
            ("the steer is missing", both, [("launch", "completed")], True, False),
            ("the steer still runs", both, [("launch", "completed"), ("steer", "running")], True, False),
            ("the thread is not idle", both[:1], [("launch", "completed")], False, False),
            ("a repeated marker is ambiguous", both, [("launch", "completed"), ("steer", "completed"), ("steer", "completed")],
             True, False),
            ("an unconfirmed send", (both[0], marked("steer", pending=True)),
             [("launch", "completed"), ("steer", "completed")], True, False),
        ):
            with self.subTest(label):
                got = self.judge(self.lease(*deepcopy(commands)), pages=self.pages(*runs), idle=idle)
                self.assertEqual(got.is_over, expected, got.reason)

    def test_the_header_of_the_newest_page_can_contradict_idle(self):
        for label, head, expected in (
            ("an active run", {"activeRunId": "run-9"}, False), ("a pending request", {"pendingRequestCount": 1}, False),
            ("idle", {"pendingRequestCount": 0}, True), ("no fields", {}, True),
        ):
            with self.subTest(label):
                page = self.pages(("launch", "completed"), **head)
                if not head:
                    del page["thread"]["activeRunId"]
                got = self.judge(self.lease(marked("launch")), pages=page, idle=True)
                self.assertEqual((got.is_over, got.reason), (True, "marked_runs_ended") if expected else (False, "not_idle"))
                self.assertEqual(evidence.shows_idle(page), expected and bool(head))

    def test_a_rejected_steer_needs_no_run_and_never_ends_the_launch(self):
        group = {"groupId": "g", "commands": {"steer": {"status": "rejected"}}}
        lease = self.lease(marked("launch"), marked("steer"))
        running = self.judge(lease, group, pages=self.pages(("launch", "running")), idle=False)
        self.assertEqual((running.is_over, running.taken), (False, ["steer"]))
        self.assertTrue(self.judge(lease, group, pages=self.pages(("launch", "completed")), idle=True).is_over)

    def test_errors_and_foreign_threads(self):
        def error(code):
            return {"error": {"_tag": "Failure", "code": code, "message": "text"}}
        lease = self.lease(marked("launch"))
        self.assertTrue(self.judge(lease, **error("thread_not_found")).is_over)
        for label, item, observation in (
            ("another error", lease, error("environment_unavailable")),
            ("another thread", lease, {**error("thread_not_found"), "threadId": "other"}),
            ("another environment", lease, {**error("thread_not_found"), "environmentId": "linked"}),
            ("no recorded thread", self.lease(marked("launch"), threadId=None), error("thread_not_found")),
            ("an unconfirmed send", self.lease(marked("launch", pending=True)), error("thread_not_found")),
            ("a run without marker", lease, {"run": {"runId": "run-0", "status": "completed", "idle": True}}),
        ):
            with self.subTest(label):
                self.assertFalse(self.judge(item, **observation).is_over)

    def test_flow_run(self):
        for status, idle, run_id, expected in (
            ("completed", True, "run-1", True), ("cancelled", True, "run-1", True), ("completed", False, "run-1", False),
            ("rolled_back", True, "run-1", True), ("running", True, "run-1", False), ("completed", True, "run-0", False),
        ):
            with self.subTest(status=status, idle=idle, run=run_id):
                lease = self.lease(request="r1", runId="run-1")
                got = self.judge(lease, run={"runId": run_id, "status": status, "idle": idle})
                self.assertEqual(got.is_over, expected)

    def test_closed_shape(self):
        base = {"environmentId": "local", "threadId": "worker"}
        good = ({"run": {"runId": "r", "status": "completed", "idle": True}}, {"pages": [{}], "idle": False},
                {"error": {"_tag": "a", "code": "b", "message": "c"}})
        for form in good:
            self.assertEqual(evidence.check_observation({**base, **form}), {**base, **form})
        for bad in (None, base, {**base, **good[0], **good[1]}, {**good[0], "threadId": "worker"}, {**base, "pages": [{}]},
                    {**base, "run": {"runId": "r", "status": "completed"}}, {**base, "error": {"code": "thread_not_found"}},
                    {**base, **good[2], "note": "x"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                evidence.check_observation(bad)


# ---- the store ----
class StoreCase(unittest.TestCase):
    def setUp(self):
        self.home = isolate_home(self)
        self.folder = self.home / ".config/t3-workflow/wip"

    def fill(self, *names):
        """One lease for each name through the storage."""
        for name in names:
            with storage.transaction(create=True) as registry:
                ticket = allocator.request_ticket(registry, work(name), NOW)
                allocator.confirm(allocator.reserve(registry, ticket, NOW, request="r", commands=[], waited=False))

    def file(self, name):
        return self.folder / name

    @contextmanager
    def refused(self, code):
        with self.assertRaises(ValueError) as caught:
            yield
        self.assertEqual(code_of(caught.exception), code)

    def leases(self):
        return tasks(storage.snapshot().registry["leases"])


class Storage(StoreCase):
    def test_modes_and_links(self):
        self.fill("t1")
        self.assertEqual({path.name: path.stat().st_mode & 0o777 for path in self.folder.iterdir()},
                         {storage.REGISTRY: 0o600, storage.MIRROR: 0o600, storage.LOCK: 0o600})
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        for name in (storage.REGISTRY, storage.MIRROR, storage.LOCK):
            path, aside = self.file(name), self.home / "aside"
            with self.subTest(file=name, problem="open mode"):
                path.chmod(0o644)
                with self.refused("wip_registry_unsafe"):
                    self.fill("t2")
                path.chmod(0o600)
            with self.subTest(file=name, problem="symbolic link"):
                path.rename(aside)
                path.symlink_to(aside)
                with self.refused("wip_registry_unsafe"):
                    self.fill("t2")
                path.unlink()
                aside.rename(path)
            with self.subTest(file=name, problem="hard link"):
                os.link(path, aside)
                with self.refused("wip_registry_unsafe"):
                    self.fill("t2")
                aside.unlink()
        self.assertEqual(self.leases(), ["t1"])

    def test_a_file_replaced_during_the_reading_is_no_second_link(self):
        self.fill("t1")
        with patch.object(storage.os, "stat", return_value=SimpleNamespace(st_nlink=0)):
            storage._single(SimpleNamespace(fd=None), storage.REGISTRY)

    def test_foreign_owner_and_linked_folder(self):
        self.fill("t1")
        with patch("standing.location.os.getuid", return_value=os.getuid() + 1), self.refused("wip_registry_unsafe"):
            storage.snapshot()
        moved = self.home / "moved"
        self.folder.rename(moved)
        self.folder.symlink_to(moved)
        with self.refused("wip_registry_unsafe"):
            storage.snapshot()

    def test_a_home_behind_a_link_is_no_problem(self):
        link = self.home.parent / (self.home.name + "-link")
        link.symlink_to(self.home)
        self.addCleanup(link.unlink)
        with patch.dict(os.environ, HOME=str(link)):
            self.fill("t1")
        self.assertEqual(self.leases(), ["t1"])

    def test_readers_and_empty_changes_create_nothing(self):
        self.assertEqual(storage.snapshot().state, "fresh")
        with storage.transaction() as registry:
            self.assertIsNone(registry)
        projection.read()
        self.assertFalse((self.home / ".config").exists())
        self.fill("t1")
        before = {path.name: path.read_bytes() for path in self.folder.iterdir()}
        with storage.transaction(create=True):
            pass
        self.assertEqual({path.name: path.read_bytes() for path in self.folder.iterdir()}, before)

    def test_a_failed_change_writes_nothing(self):
        self.fill("t1")
        before = self.file(storage.REGISTRY).read_bytes()
        for change in (lambda rows: rows["leases"].clear() or rows["tickets"].append({}), lambda rows: 1 / 0):
            with self.assertRaises((ValueError, ZeroDivisionError)), storage.transaction() as registry:
                change(registry)
        self.assertEqual(self.file(storage.REGISTRY).read_bytes(), before)

    def test_every_interrupted_write_keeps_a_usable_store(self):
        """Stop before and after each publication, during initialization and later."""
        for count in (0, 1):
            for stop in range(1, 5):
                with self.subTest(leases=count, stop=stop):
                    self.home = isolate_home(self)
                    self.folder = self.home / ".config/t3-workflow/wip"
                    self.fill(*["t0"][:count])
                    calls, real = [], os.replace

                    def replace(*args, **kwargs):
                        calls.append(args)
                        if len(calls) * 2 - 1 == stop:
                            raise KeyboardInterrupt
                        real(*args, **kwargs)
                        if len(calls) * 2 == stop:
                            raise KeyboardInterrupt
                    with patch("os.replace", replace), self.assertRaises(KeyboardInterrupt):
                        self.fill("t1")
                    self.assertIn(storage.snapshot().state, ("fresh", "ready"))
                    self.fill("t2")
                    self.assertEqual(self.leases(), [*["t0"][:count], *(["t1"] if count and stop == 4 else []), "t2"])
                    self.assertEqual(storage.snapshot().diagnostics, [])
                    self.assertEqual([path.name for path in self.folder.iterdir() if path.name.startswith(".tmp-")], [])

    def test_damage_repair_and_loss(self):
        self.fill("t1", "t2")
        good = self.file(storage.REGISTRY).read_bytes()
        for label, raw in (("cut", good[:-9]), ("no JSON", b"\x00"), ("another shape", b'{"version":1}'), ("missing", None)):
            with self.subTest(label):
                self.file(storage.REGISTRY).unlink()
                if raw is not None:
                    self.file(storage.REGISTRY).write_bytes(raw)
                    self.file(storage.REGISTRY).chmod(0o600)
                with self.refused("wip_registry_damaged"):
                    self.fill("t3")
                self.assertEqual(repair.repair(), {"outcome": "restored", "generation": 1})
                self.assertEqual(self.file(storage.REGISTRY).read_bytes(), good)
                self.assertEqual(repair.repair()["outcome"], "not_needed")
        self.file(storage.REGISTRY).unlink()
        self.file(storage.MIRROR).unlink()
        with self.refused("wip_registry_lost"):
            repair.repair()
        self.assertEqual(repair.repair(accept_loss=True), {"outcome": "reset", "generation": 2})
        self.assertEqual(storage.snapshot().registry["override"]["generation"], 2)

    def test_a_missing_field_is_damage_that_the_mirror_repairs(self):
        with storage.transaction(create=True) as registry:
            for name in ("ended", "reserved", "active", "waiting"):
                ticket = allocator.request_ticket(registry, work(name, group="g", command=name), NOW)
                if name != "waiting":
                    lease = allocator.reserve(registry, ticket, NOW, request=None, commands=[marked(name)], waited=False)
                    if name != "reserved":
                        allocator.confirm(lease)
                    if name == "ended":
                        allocator.release(registry, lease, observed=True)
            allocator.attention(registry, lease, NOW)
            allocator.allocate(registry, OPEN, NOW)
        good = json.loads(self.file(storage.REGISTRY).read_bytes())
        self.assertTrue(good["tickets"][0]["offer"])

        def fields(value, *path):
            """The path of every field of the rows."""
            for key, item in value.items() if isinstance(value, dict) else enumerate(value):
                if isinstance(value, dict):
                    yield *path, key
                if isinstance(item, (dict, list)):
                    yield from fields(item, *path, key)

        def changed(path, change):
            registry = deepcopy(good)
            row = registry
            for key in path[:-1]:
                row = row[key]
            change(row, path[-1])
            self.file(storage.REGISTRY).write_text(json.dumps(registry))
            return projection.read()["state"]
        for path in [(kind, *rest) for kind in ("leases", "tickets", "wakes", "ended") for rest in fields(good[kind])]:
            with self.subTest(field=".".join(map(str, path))):
                self.assertEqual(changed(path, lambda row, key: row.pop(key)), "damaged")
                self.assertEqual(repair.repair()["outcome"], "restored")
                self.assertEqual(changed(path, lambda row, _key: row.update(later="x")), "ready", "a further field is allowed")

    def test_a_newer_version_is_left_alone(self):
        self.fill("t1")
        newer = json.dumps({"version": storage.VERSION + 1}).encode()
        self.file(storage.REGISTRY).write_bytes(newer)
        for action in (lambda: self.fill("t2"), repair.repair, lambda: repair.repair(accept_loss=True)):
            with self.refused("wip_registry_unsupported"):
                action()
        self.assertEqual(self.file(storage.REGISTRY).read_bytes(), newer)

    def test_the_lock_is_a_leaf(self):
        with storage.transaction(create=True):
            for kind in ("group", "task"):
                with self.subTest(inner=kind), self.assertRaises(ValueError), group_store.lock_rank_guard(kind):
                    pass
        for kind in ("group", "task"):
            with group_store.lock_rank_guard(kind), storage.transaction(create=True):
                pass

    def test_a_busy_lock_is_reported(self):
        self.fill("t1")
        holder = subprocess.Popen([sys.executable, "-B", "-c", "import fcntl,sys; f=open(sys.argv[1],'rb');"
                                   "fcntl.flock(f,2); print('ready',flush=True); sys.stdin.read()",
                                   str(self.file(storage.LOCK))], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.stdin.close)
        self.assertEqual(holder.stdout.readline(), b"ready\n")
        with patch.object(storage, "LOCK_SECONDS", 0.2), self.refused("wip_registry_busy"):
            self.fill("t2")
        self.assertEqual(self.leases(), ["t1"])


class Origins(StoreCase):
    """Verdicts over real files of origin records."""

    def setUp(self):
        super().setUp()
        self.common = self.home / "repo/.git"
        for name in (origins.FLOWS, origins.GROUPS):
            (self.common / name).mkdir(parents=True)
        self.registry = storage.empty()

    def write(self, path, record):
        path.with_suffix(".lock").touch()
        path.write_text(json.dumps(record))

    def lease(self, **fields):
        item = work("t1", str(self.common))
        ticket = allocator.request_ticket(self.registry, item, NOW)
        lease = allocator.reserve(self.registry, ticket, NOW, request="r2", commands=[], waited=True)
        lease.update(fields)
        return lease

    def test_flow_lease(self):
        base = {"task": "t1", "coordinator": "coord", "history": [], "version": 1}
        sent = {**base, "command": {"request": "r2"}, "thread": "w", "run": "run-2"}
        unsent = {**base, "command": {"request": "r1"}, "event": "stage.completed"}
        for label, record, state, locked, act in (
            ("committed", sent, "reserved", True, "confirm"),
            ("ended", {**sent, "event": "blocked"}, "active", False, "release"),
            ("superseded", {**base, "command": {"request": "r3"}, "history": [{"request": "r2"}]}, "active", False, "release"),
            ("running", sent, "active", False, "keep"),
            ("unsent under the lock", unsent, "reserved", True, "give_back"),
            ("unsent without the lock", unsent, "reserved", False, None),
            ("a missing record of a sent run", None, "active", True, "keep"),
        ):
            with self.subTest(label):
                self.registry = storage.empty()
                lease = self.lease(state=state, **({} if state == "reserved" else {"ticket": None}))
                path = origins.flow_path(lease["origin"])
                path.unlink(missing_ok=True)
                if record:
                    self.write(path, record)
                found = recovery.examine(self.registry, locked=locked)
                self.assertEqual([row["act"] for row in found["leases"]], [act] if act else [])
                recovery.apply(self.registry, found)
                storage.check(self.registry)
                self.assertEqual(len(self.registry["leases"]), act not in ("release", "give_back"))
                self.assertEqual(len(self.registry["tickets"]), act == "give_back")
                self.assertEqual(lease["suspect"], label.startswith("a missing"))

    def test_a_changed_lease_ignores_an_old_verdict(self):
        lease = self.lease(state="active", ticket=None)
        self.write(origins.flow_path(lease["origin"]), {"task": "t1", "coordinator": "coord", "history": [{"request": "r2"}]})
        found = recovery.examine(self.registry)
        lease["revision"] += 1
        self.assertFalse(recovery.apply(self.registry, found))
        self.assertEqual(len(self.registry["leases"]), 1)

    def test_a_busy_origin_is_skipped_quickly(self):
        lease = self.lease()
        path = origins.flow_path(lease["origin"])
        self.write(path, {"task": "t1", "coordinator": "coord", "history": []})
        holder = subprocess.Popen([sys.executable, "-B", "-c", "import fcntl,sys; f=open(sys.argv[1],'rb');"
                                   "fcntl.flock(f,2); print('ready',flush=True); sys.stdin.read()",
                                   str(path.with_suffix(".lock"))], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.stdin.close)
        self.assertEqual(holder.stdout.readline(), b"ready\n")
        started = time.monotonic()
        self.assertEqual(recovery.examine(self.registry, locked=True)["leases"], [])
        self.assertLess(time.monotonic() - started, 3)


class Preferences(StoreCase):
    def test_limits_and_revisions(self):
        key = digest("sample")
        self.assertEqual(preferences.read_wip_limits(), (3, {}))
        shown = preferences.read_wip("global", key)
        self.assertEqual(shown["configured"], {"global": None, "project": None})
        saved = preferences.save_wip("project", key, 2, shown["revision"])
        self.assertEqual(saved["effective"], {"global": 3, "project": 2})
        with self.assertRaisesRegex(ValueError, "reload"):
            preferences.save_wip("global", key, 5, shown["revision"])
        saved = preferences.save_wip("global", key, 0, saved["revision"])
        self.assertEqual(preferences.read_wip_limits(), (0, {key: 2}))
        preferences.save_wip("project", key, None, saved["revision"])
        self.assertEqual(preferences.read_wip_limits(), (0, {}))
        self.assertNotIn(preferences.WIP_CAP, json.dumps(preferences.read_preferences(
            {"project": key, "thread": "", "task": ""})["effective"]))

    def test_invalid_values(self):
        path = self.home / ".config/t3-workflow/strategy.json"
        path.parent.mkdir(parents=True)
        for value in (-1, 1025, True, "3", 1.5, None):
            with self.subTest(value=value):
                path.write_text(json.dumps({"v": 1, "metrics": False, "global_layer": {"wipCap": value}, "project": {},
                                            "thread": {}, "task": {}}))
                path.chmod(0o600)
                with self.assertRaisesRegex(ValueError, "invalid wip cap"):
                    preferences.read_wip_limits()


class Projection(StoreCase):
    def test_redaction(self):
        secret = "/sample/secret-parent/visible/.git"
        with storage.transaction(create=True) as registry:
            ticket = allocator.request_ticket(registry, work("t1", secret, group="g", command="c1"), NOW)
            allocator.reserve(registry, ticket, NOW, request="hidden-request", commands=[marked("c1", sender="hidden-sender")],
                              waited=False)
            allocator.request_ticket(registry, work("t2", secret), NOW)
        shown = projection.read()
        text = json.dumps(shown)
        for word in ("secret-parent", "hidden-request", "hidden-sender", "t3-xrepo", str(self.home)):
            self.assertNotIn(word, text)
        lease, ticket = shown["leases"][0], shown["tickets"][0]
        self.assertEqual(set(lease), {
            "admissionId", "state", "mode", "operation", "stage", "taskId", "groupId", "coordinator", "sourceProject",
            "executionProject", "threadId", "runId", "commands", "suspect", "orphan", "excess"})
        self.assertEqual(set(ticket), {
            "ticketId", "position", "eligible", "reason", "taskId", "groupId", "coordinator", "stage", "operation",
            "commandId", "sourceProject", "executionProject", "offerId"})
        self.assertEqual(lease["sourceProject"], {"projectKey": origins.project_key(secret), "name": "visible"})
        self.assertEqual((lease["commands"], lease["coordinator"], ticket["coordinator"]), (["c1"], None, "coord"))

    def test_damage_is_shown_and_not_raised(self):
        self.fill("t1")
        self.file(storage.REGISTRY).write_bytes(b"{")
        shown = projection.read()
        self.assertEqual((shown["state"], shown["generation"], shown["leases"]), ("damaged", None, []))
        self.assertEqual(shown["diagnostics"], ["wip_registry_damaged"])
        self.assertEqual(decode(json.dumps(shown).encode()), shown)


if __name__ == "__main__":
    unittest.main()
