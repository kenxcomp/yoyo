"""What the origin records already prove, and the tick of the recovery schedule (I-4, I-10).

`examine` reads the records without the registry lock and returns verdicts. `apply` uses each one only at the lease
revision that it was made for, so a request that arrived in the meantime always wins.
"""
import shlex
import time

from communication import continuation, transport

from . import allocator, delivery, origins, storage


# ---- verdicts ----
def _verdict(row, act, *, taken=(), sent=(), **fields):
    return {"id": row["admissionId"], "revision": row["revision"], "act": act, "taken": list(taken), "sent": list(sent),
            "fields": {name: value for name, value in fields.items() if row[name] != value}}


def _group_of(origin):
    return origins.group(origin) if origin["groupId"] else None


def _is_settled(group, origin):
    """The verified settlement proves the end of the whole Worker."""
    return bool((origins.task(group, origin["taskId"]).get("cleanupIntent") or {}).get("settled"))


def _is_cancelled(lease, group):
    """Whether nobody can repeat this request any more."""
    command = lease["ref"]["commandId"]
    return origins.is_over(group) or bool(command) and origins.is_command_over(group, command)


def _flow_lease(lease, locked):
    origin, request = lease["origin"], lease["request"]
    is_reserved = lease["state"] == "reserved"
    record, is_held = origins.locked_flow(origin) if locked and is_reserved else (origins.flow(origin), False)
    group = _group_of(origin)
    is_orphan = lease["orphan"] or bool(group) and origins.is_over(group)
    if origins.has_ended(record, request) or _is_settled(group, origin):
        return _verdict(lease, "release")
    if origins.holds(record, request):
        return _verdict(lease, "confirm" if is_reserved else "keep", threadId=record.get("thread") or lease["threadId"],
                        runId=record.get("run") or lease["runId"], orphan=is_orphan)
    if is_reserved:
        if not is_held or record == origins.UNREADABLE:
            return None
        return _verdict(lease, "release" if _is_cancelled(lease, group) else "give_back")
    return _verdict(lease, "keep", suspect=True, orphan=is_orphan)


def _marked_lease(lease, locked):
    origin, is_held = lease["origin"], False
    if locked and any(item["pending"] for item in lease["commands"]):
        group, is_held = origins.locked_group(origin)
    else:
        group = origins.group(origin)
    if group == origins.UNREADABLE:
        return _verdict(lease, "keep", suspect=True)
    if _is_settled(group, origin):
        return _verdict(lease, "release")
    taken, sent = [], []
    for item in lease["commands"]:
        entry = origins.command(group, item["commandId"])
        if entry.get("status") == "rejected":
            taken.append(item["commandId"])
        elif item["pending"] and entry.get("sendIntentAt") and entry.get("wipAdmission") == lease["admissionId"]:
            sent.append(item["commandId"])
        elif item["pending"] and is_held and entry and not entry.get("sendIntentAt"):
            taken.append(item["commandId"])
    if len(taken) == len(lease["commands"]):
        is_unsent = lease["ticket"] is not None and not _is_cancelled(lease, group)
        return _verdict(lease, "give_back" if is_unsent else "release")
    thread = origins.task(group, origin["taskId"]).get("workerThreadId") or lease["threadId"]
    is_sent = lease["state"] == "reserved" and all(not item["pending"] or item["commandId"] in (*sent, *taken)
                                                   for item in lease["commands"])
    return _verdict(lease, "confirm" if is_sent else "keep", taken=taken, sent=sent, threadId=lease["threadId"] or thread,
                    orphan=lease["orphan"] or origins.is_over(group))


def _is_void(ticket):
    """Whether the request of a ticket can never be repeated."""
    origin, command = ticket["origin"], ticket["ref"]["commandId"]
    group = _group_of(origin)
    if group == origins.UNREADABLE:
        return False
    if group is not None and (origins.is_over(group) or origins.is_task_closed(group, origin["taskId"])
                              or command and (not origins.command(group, command)
                                              or origins.is_command_over(group, command))):
        return True
    if ticket["mode"] not in ("local-v2", "v1"):
        return False
    record = origins.flow(origin)
    # A request in flight or a delivered task leaves nothing to prepare.
    return isinstance(record, dict) and bool(record.get("command")) and record.get("event") in (None, "task.completed")


def _is_forgotten(row):
    """Whether no later step can adopt an observed end again."""
    if row["request"]:
        return origins.has_ended(origins.flow(row["origin"]), row["request"])
    group = _group_of(row["origin"])
    return origins.is_over(group) or _is_settled(group, row["origin"])


def examine(registry, *, locked=False, wanted=lambda origin: True):
    """Verdicts for all rows whose origin is `wanted`. With `locked` also that a reservation was never sent."""
    leases = [(_flow_lease if row["request"] else _marked_lease)(row, locked)
              for row in registry["leases"] if wanted(row["origin"])]
    return {"leases": [row for row in leases if row],
            "tickets": [(row["ticketId"], row["ref"]) for row in registry["tickets"] if wanted(row["origin"]) and _is_void(row)],
            "ended": [row["admissionId"] for row in registry["ended"] if wanted(row["origin"]) and _is_forgotten(row)]}


def apply(registry, found):
    """Apply verdicts to rows that are still the examined ones. True when something changed."""
    is_changed = False
    for ticket_id, ref in found["tickets"]:
        ticket = next((row for row in registry["tickets"] if row["ticketId"] == ticket_id and row["ref"] == ref), None)
        if ticket:
            allocator.drop_ticket(registry, ticket)
            is_changed = True
    for verdict in found["leases"]:
        lease = allocator.find_lease(registry, verdict["id"])
        if lease is None or lease["revision"] != verdict["revision"]:
            continue
        if verdict["act"] == "release":
            allocator.release(registry, lease)
        elif verdict["act"] == "give_back":
            allocator.give_back(registry, lease)
        else:
            is_changed |= bool(verdict["fields"] or verdict["taken"] or verdict["sent"] or verdict["act"] == "confirm")
            lease.update(verdict["fields"])
            take_off(lease, verdict["taken"])
            for item in lease["commands"]:
                item["pending"] = item["pending"] and item["commandId"] not in verdict["sent"]
            if verdict["act"] == "confirm":
                allocator.confirm(lease)
            if lease["orphan"]:
                # Nobody has authority over its group any more, so nobody can answer.
                registry["wakes"] = [row for row in registry["wakes"] if row["admissionId"] != lease["admissionId"]]
            continue
        is_changed = True
    known = len(registry["ended"])
    registry["ended"] = [row for row in registry["ended"] if row["admissionId"] not in found["ended"]]
    return is_changed or len(registry["ended"]) != known


def take_off(lease, commands):
    if commands:
        lease["commands"] = [item for item in lease["commands"] if item["commandId"] not in commands]
        lease["revision"] += 1


def refresh(note, common, *, task=None, group_id=None, scope=None, locked=False):
    """Bring the rows of one task or group up to date with its committed records, and wake the next in line."""
    reading = storage.snapshot()
    storage.require_usable(reading)
    if reading.registry is None:
        return

    def wanted(origin):
        return (origin["common"] == str(common) and (task is None or origin["taskId"] == task)
                and (group_id is None or origin["groupId"] == group_id) and (scope is None or origin["scope"] == scope))
    found = examine(reading.registry, locked=locked, wanted=wanted)
    if any(found.values()):
        note.update(lambda registry, _now: apply(registry, found) or None)


def retired(note, common, thread):
    """A proven retirement of a Worker ends its lease, whatever its records still name."""
    reading = storage.snapshot()
    storage.require_usable(reading)
    if reading.registry is None:
        return
    found = [(row["admissionId"], row["revision"]) for row in reading.registry["leases"]
             if row["origin"]["common"] == str(common) and thread_of(row) == thread]

    def change(registry, _now):
        leases = [row for row in registry["leases"] if (row["admissionId"], row["revision"]) in found]
        for lease in leases:
            allocator.release(registry, lease, observed=True)
        return bool(leases) or None
    if found:
        note.update(change)


def thread_of(lease):
    """The thread recorded on the lease or in its origin record, or None."""
    if lease["threadId"]:
        return lease["threadId"]
    origin = lease["origin"]
    if lease["request"]:
        record = origins.flow(origin)
        return record.get("thread") if isinstance(record, dict) else None
    return origins.task(origins.group(origin), origin["taskId"]).get("workerThreadId")


# ---- the tick ----
def _unconsumed(registry):
    """Leases whose Worker reported a result longer than one tick ago that nobody has consumed."""
    found = []
    for lease in registry["leases"]:
        origin = lease["origin"]
        if not lease["request"] or not origin["groupId"]:
            continue
        record = origins.flow(origin)
        if not origins.holds(record, lease["request"]) or not origins.is_open(origins.group(origin)):
            continue
        try:
            path, _data = continuation.find_active_normal_result(
                origin["common"], origin["groupId"], origin["taskId"], lease["request"], record)
            if path and time.time() - path.stat().st_mtime > allocator.TICK_SECONDS:
                found.append(lease["admissionId"])
        except (*origins.READ_ERRORS, continuation.subprocess.SubprocessError):
            continue
    return found


def observe_command(admission_id):
    return f"{transport.flow_cli_prefix()} wip observe --admission {shlex.quote(admission_id)} --file <OBSERVATION>"


def _threads(registry):
    """One read for each lease with a known thread. Only a waiting ticket is worth its cost."""
    if not registry["tickets"]:
        return []
    found = [(row, thread_of(row)) for row in registry["leases"] if row["state"] == "active"]
    return [{"kind": "read_thread", "admissionId": row["admissionId"], "threadId": thread, "environmentId": "local",
             "runId": row["runId"], "observeCommand": observe_command(row["admissionId"])} for row, thread in found if thread]


def _deletion(arm_id):
    return {"kind": "delete_schedules", "titleContains": arm_id}


def recover(arm_id=None):
    """One tick: confirm the schedule, resolve what the origins prove, replay wakes, or retire (I-10)."""
    reading = storage.snapshot()
    storage.require_usable(reading)
    note = delivery.Note()
    is_current = arm_id is None or bool(note.update(
        lambda registry, now: allocator.confirm_arm(registry, arm_id, now, tick=True) or None))
    if not is_current:
        reading = storage.snapshot()
        return {"outcome": "foreign_arm", "actions": [_deletion(arm_id)],
                "recovery": delivery.recovery(reading.registry, storage.now())}
    registry = storage.snapshot().registry
    if registry:
        found, late = examine(registry, locked=True), _unconsumed(registry)

        def change(live, now):
            apply(live, found)
            for lease in live["leases"]:
                if lease["admissionId"] in late:
                    allocator.attention(live, lease, now)
            return True
        note.update(change)
    # Under the lock again: a request that arrived since then keeps the registration.
    retired_id = None
    with storage.transaction() as live:
        is_active = bool(live) and allocator.has_obligation(live)
        if live and not is_active:
            retired_id = allocator.retire(live)
    if is_active:
        answer = _replay(live)
    else:
        answer = {"outcome": "retired", "actions": [_deletion(retired_id)] if retired_id else [],
                  "recovery": delivery.recovery(live, storage.now())}
    return {**answer, "wip": {"debt": note.debt}} if note.debt else answer


def _replay(registry):
    wakes = delivery.send(registry, registry["wakes"])
    is_calling = bool(wakes)
    if is_calling:
        with storage.transaction() as live:
            if live and allocator.has_obligation(live):
                allocator.ensure_arm(live, storage.now())
            registry = live or registry
    # A delivered wake needs no action. The kind of the action takes the place of the kind of the wake.
    actions = [{**wake, "kind": "deliver_wake"} for wake in wakes if wake["status"] != "delivered"]
    return {"outcome": "active", "actions": actions + _threads(registry),
            "recovery": delivery.recovery(registry, storage.now(), calls=is_calling)}
