"""The redacted reading for `wip inspect`, `group board` and the queued answer. It creates nothing (I-6)."""
from policy.preferences import read_wip_limits

from . import allocator, code_of, delivery, origins, storage


def _place(folder):
    return {"projectKey": origins.project_key(folder), "name": origins.project_name(folder)}


def _scope(origin):
    return {"taskId": origin["taskId"], "groupId": origin["groupId"],
            "coordinator": None if origin["groupId"] else origin["scope"]}


def _reason(usage, ticket, now):
    if ticket["offer"]:
        return "offered"
    if now < ticket["deferUntil"]:
        return "owner_unreachable" if ticket["unreachable"] else "deferred"
    return usage.blocked(ticket["project"]) or "older_ticket"


def _ticket(registry, usage, ticket, now):
    reason = _reason(usage, ticket, now)
    return {"ticketId": ticket["ticketId"], "position": allocator.position(registry, ticket),
            "eligible": reason not in ("deferred", "owner_unreachable", "project_full"), "reason": reason,
            **_scope(ticket["origin"]), "stage": ticket["stage"], "operation": ticket["operation"],
            "commandId": ticket["ref"]["commandId"], "sourceProject": _place(ticket["origin"]["common"]),
            "executionProject": _place(ticket["project"]), "offerId": (ticket["offer"] or {}).get("offerId")}


def _lease(lease):
    return {"admissionId": lease["admissionId"], "state": lease["state"], "mode": lease["mode"],
            "operation": lease["operation"], "stage": lease["stage"], **_scope(lease["origin"]),
            "sourceProject": _place(lease["origin"]["common"]), "executionProject": _place(lease["project"]),
            "threadId": lease["threadId"], "runId": lease["runId"],
            "commands": [item["commandId"] for item in lease["commands"]],
            **{name: lease[name] for name in ("suspect", "orphan", "excess")}}


def _projects(registry, limits, usage):
    names = {origins.project_key(folder): folder for folder in
             (*(row["project"] for row in registry["leases"]), *(row["project"] for row in registry["tickets"]))}
    used = {key: usage.used(folder) for key, folder in names.items()}
    keys = [key for key in dict.fromkeys((*limits[1], *names)) if limits[1].get(key) is not None or used.get(key)]
    return [{"projectKey": key, "limit": limits[1].get(key), "used": used.get(key, 0)} for key in sorted(keys)]


def read():
    """The object of section 6 of the reference."""
    now, diagnostics, limits = storage.now(), [], (None, {})
    try:
        limits = read_wip_limits()
    except (ValueError, OSError) as exc:
        diagnostics.append(code_of(exc))
    try:
        reading = storage.snapshot()
    except (ValueError, OSError) as exc:
        reading = storage.Reading(storage.DAMAGED, diagnostics=[code_of(exc)])
    registry = reading.registry if reading.state == storage.READY else None
    rows = registry or storage.empty()
    usage = allocator.Usage(rows, limits)
    return {"state": reading.state, "generation": registry["generation"] if registry else None,
            "ceilings": {"global": {"limit": limits[0], "used": usage.used()}, "projects": _projects(rows, limits, usage)},
            "leases": [_lease(row) for row in sorted(rows["leases"], key=lambda row: row["sequence"])],
            "tickets": [_ticket(rows, usage, row, now) for row in allocator.ordered(rows)],
            "recovery": delivery.recovery(registry, now), "override": rows["override"],
            "diagnostics": [*reading.diagnostics, *diagnostics]}


def queued(registry, limits, now, ticket):
    """The control answer of a request that waits."""
    usage = allocator.Usage(registry, limits)
    return {"outcome": "queued_for_wip_slot", "ticketId": ticket["ticketId"],
            "position": allocator.position(registry, ticket), "stage": ticket["stage"],
            "reason": usage.blocked(ticket["project"]) or "older_ticket",
            "ceilings": {"global": limits[0], "project": usage.ceiling(ticket["project"])},
            "recovery": delivery.recovery(registry, now, calls=True)}


def tickets_of(group_id):
    """The waiting tickets of a group, for `group claim`."""
    return [row for row in read()["tickets"] if row["groupId"] == group_id]


def on_board(answer, items):
    """Add the shared object to a board, and the scheduling of each waiting task to its entry."""
    answer["wip"] = found = read()
    waiting = {(row["groupId"], row["taskId"]): row for row in found["tickets"] if row["groupId"]}
    for item in items:
        for task_id, entry in item["tasks"].items():
            row = waiting.get((item["groupId"], task_id))
            if row:
                entry["scheduling"] = {"outcome": "queued_for_wip_slot",
                                       **{name: row[name] for name in ("ticketId", "position", "reason")}}
    return answer
