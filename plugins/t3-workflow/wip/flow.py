"""Admission of `prepare` for grouped `local-v2` and ungrouped v1 tasks.

Order (I-1): reservation in the registry, commit of the flow record, confirmation, payload. A process that dies between
two of them leaves a counted reservation, which the same request takes over and `wip recover` resolves.
"""
from communication.state import common
from policy.preferences import read_wip_limits

from . import Waiting, allocator, delivery, failure, origins, projection, recovery, storage

MODES = {1: "v1", 2: "local-v2"}


def is_counted(record, stage):
    """Whether this run can write code or verify a build. `record` has the prospective authorization."""
    if record.get("direct") or stage != 1:
        return True
    return record.get("workflowTier") != "tdd" and bool(record.get("authorized"))


def work_of(repo, record, command, *, group=None, command_id=None):
    """The scheduling identity of a request. Epoch, batch and model selection are no part of it (I-3)."""
    folder = str(common(repo))
    before = record["history"][-1] if command["op"] != "task.start" and record["history"] else {}
    host = record.get("host") or [None]
    return {"origin": origins.of_flow(folder, record["coordinator"], record["task"], host[0], group), "project": folder,
            "mode": MODES[record["version"]], "operation": command["op"], "stage": command["stage"],
            "ref": {"commandId": command_id, "request": before.get("request"), "receipt": before.get("receipt")}}


def commands_of(work, *, pending):
    """The command that a flow request covers. Its end is proven by its request, so it needs no marker."""
    name = work["ref"]["commandId"]
    return [{"commandId": name, "operation": work["operation"], "marker": None, "sender": None,
             "pending": pending}] if name else []


def acquire(registry, limits, now, ticket, *, waited, request, commands):
    """Give the claimed ticket a place, or answer why it waits."""
    if allocator.allocate(registry, limits, now, claim=ticket):
        return allocator.reserve(registry, ticket, now, request=request, commands=commands, waited=waited)
    allocator.ensure_arm(registry, now)
    return projection.queued(registry, limits, now, ticket)


class Gate:
    """The scheduler side of one `prepare`."""

    def __init__(self, repo, *, group=None, command_id=None):
        self.repo, self.group, self.command_id = repo, group, command_id
        self.note, self.found, self.reserved = delivery.Note(), None, None

    def sweep(self):
        """Before any origin lock: terminal results that nobody released yet are applied with the admission."""
        try:
            registry = storage.snapshot().registry
            self.found = recovery.examine(registry) if registry else None
        except (ValueError, OSError):
            self.found = None  # The admission itself reports what is wrong.

    def admit(self, record, command):
        """The hook at the end of `prepare`. It names the admission in the record, or raises `Waiting`."""
        record.pop("wipAdmission", None)
        if not is_counted(record, command["stage"]):
            return
        work = work_of(self.repo, record, command, group=self.group, command_id=self.command_id)
        request, commands = command["request"], commands_of(work, pending=True)

        def change(registry, now):
            if self.found:
                recovery.apply(registry, self.found)
            lease = allocator.lease_of(registry, work["origin"])
            if lease and origins.has_ended(record, lease["request"]):
                # The place was used, whether or not its send was ever confirmed. The oldest ticket comes first.
                allocator.release(registry, lease)
                lease = None
            if lease:
                # This record is locked and does not have the request, so nothing was sent for the place.
                allocator.reuse(lease, work, request=request, commands=commands, now=now)
                return lease
            waited = allocator.ticket_of(registry, work["origin"]) is not None
            return allocator.request_ticket(registry, work, now), waited

        def claim(registry, limits, now, result):
            if isinstance(result, dict):
                allocator.allocate(registry, limits, now)
                return result
            return acquire(registry, limits, now, result[0], waited=result[1], request=request, commands=commands)
        result = self.note.update(change, create=True, claim=claim)
        if "outcome" in result:
            raise Waiting(result)
        self.reserved = result
        record["wipAdmission"] = result["admissionId"]

    def abort(self):
        """The command failed before its commit was known. A place that nobody waited for is free again at once."""
        mine = self.reserved
        if mine is None or origins.holds(origins.flow(mine["origin"]), mine["request"]):
            return  # A write can fail after the record was replaced, and then the place stays counted.

        def change(registry, _now):
            lease = allocator.find_lease(registry, mine["admissionId"])
            if lease is None or lease["revision"] != mine["revision"] or lease["revision"] != 1:
                return None
            (allocator.give_back if lease["ticket"]["waited"] else allocator.release)(registry, lease)
            return True
        self.note.attempt(self.note.update, change)
        self.note.attempt(self.note.answer)

    def confirm(self, record):
        """The lease check before the payload of a new or repeated request (I-11). A failure withholds the payload."""
        require_open(count(self.note, self.repo, record, group=self.group))


def ensure(note, record, origin, *, confirm, live, fill):
    """Whether a sent request has its place or its observed end. False when its record has it no longer open (I-11).

    `confirm(registry, record)` is None without the request, otherwise whether it changed something. `live()` reads the
    origin record again, or answers None. `fill(registry, now, record)` counts the request.
    """
    for _attempt in range(3):
        seen = None  # The state of the registry in which the request had no place.

        def known(registry, _now):
            nonlocal seen
            changed = confirm(registry, record)
            if changed is None:
                seen = registry["generation"], registry["revision"]
            return changed or None
        note.update(known, create=True)
        if seen is None:
            return True
        # `record` can be old. A release follows the commit of its end, so this reading shows an end that took the place.
        current = live()
        if current is None:
            return False
        with storage.transaction() as registry:
            # A later request may have come in since the reading.
            is_filled = registry is not None and (registry["generation"], registry["revision"]) == seen
            if is_filled:
                fill(registry, storage.now(), current)
        if is_filled:
            if live() is None:  # It ended during the count, and its own release found nothing yet.
                recovery.refresh(note, origin["common"], task=origin["taskId"], scope=origin["scope"])
                return False
            # Only now can the count take the offer of another task, which an ended request must not do.
            note.update(lambda _registry, _now: True)
            return True
    raise failure("wip_registry_busy", "repeat the command")


def require_open(is_open):
    if not is_open:
        raise failure("wip_request_closed", "the record no longer shows this request as open")


def count(note, repo, record, *, group=None):
    """Ensure that the admission of a committed record is counted, and store its thread and run."""
    admission, request = record.get("wipAdmission"), record["command"]["request"]
    if not admission:
        return True
    if origins.has_ended(record, request):
        return False
    work = work_of(repo, record, record["command"], group=group,
                   command_id=(record.get("authorizedBy") or {}).get("commandId"))

    def bind(lease, source):
        known = {"threadId": source.get("thread") or lease["threadId"], "runId": source.get("run") or lease["runId"]}
        if lease["state"] == "active" and known.items() <= lease.items():
            return False
        allocator.confirm(lease)
        lease.update(known)
        return True

    def confirm(registry, source):
        lease, end = allocator.find_lease(registry, admission), allocator.ended_of(registry, admission)
        if end and end["request"] == request:
            return False
        return bind(lease, source) if lease and lease["request"] == request else None

    def live():
        current = origins.flow(work["origin"])
        return current if origins.holds(current, request) else None

    def fill(registry, now, current):
        lease = allocator.recount(registry, work, _limits(), now, admission_id=admission, request=request,
                                  commands=commands_of(work, pending=False))
        if lease:
            bind(lease, current)
        return lease
    return ensure(note, record, work["origin"], confirm=confirm, live=live, fill=fill)


def _limits():
    try:
        return read_wip_limits()
    except (ValueError, OSError):
        return None


def bound(note, repo, record, *, group=None):
    note.attempt(count, note, repo, record, group=group)


def finished(note, repo, *, coordinator, task):
    """After every commit that can carry a terminal result: consume, its duplicate, reconcile and its resumption (I-8)."""
    note.attempt(recovery.refresh, note, common(repo), scope=coordinator, task=task)
