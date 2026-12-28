"""Admission and release of runs without a flow record: direct legacy tasks and declared tasks in another repository.

Their group command names the admission. A marker line in the message ties each command to its run (I-4, I-7).
"""
from communication.contracts import require
from communication.group_store import (
    CLOSED_TASK_STATUSES, TERMINAL_COMMAND_STATUSES, authorize_command, find_group, group_transaction,
    is_recent_send, now_iso,
)
from communication.state import common
from crossrepo import guard
from sidebar.layout import LOCAL

from . import Waiting, allocator, delivery, evidence, flow, origins, recovery, storage

DIRECT, CROSS = "local-direct-legacy", "cross-repo"
OPS = ("task.launch", *guard.DELIVERED)


def _item(group, command_id, operation, sender, *, pending):
    return {"commandId": command_id, "operation": operation, "marker": guard.marker(group["groupId"], command_id),
            "sender": sender, "pending": pending}


def _work(folder, group, command, mode, repository):
    return {"origin": origins.of_group(folder, group, command["taskId"]), "project": str(repository or folder),
            "mode": mode, "operation": command["op"], "stage": None,
            "ref": {"commandId": command["commandId"], "request": None, "receipt": None}}


def _is_rejected(group, item):
    return origins.command(group, item["commandId"]).get("status") == "rejected"


def _proven(group, item):
    """Whether the locked group record shows that this command is no run: never sent, or rejected."""
    entry = origins.command(group, item["commandId"])
    return _is_rejected(group, item) or bool(entry) and not entry.get("sendIntentAt")


def _observation(lease, thread):
    return {"outcome": "wip_observation_required", "admissionId": lease["admissionId"], "threadId": thread,
            "environmentId": "local", "observeCommand": recovery.observe_command(lease["admissionId"])}


class Gate:
    """The scheduler side of one group command that can send a run."""

    def __init__(self, repo, command_id, dispatcher, *, worker_read=None, no_send=False):
        self.folder, self.command_id, self.dispatcher = str(common(repo)), command_id, dispatcher
        self.worker_read, self.note = worker_read, delivery.Note(no_send=no_send)
        self.admission = self.repository = None

    def admit(self, group, command, task, target):
        """Count the command and name its admission, or raise `Waiting`. The caller holds the group lock (I-1).

        `target` is the frozen target of a cross-repo task, or None for a direct one.
        """
        if target and target["environmentId"] != LOCAL:
            return
        self.repository = target and target["repository"]
        work = _work(self.folder, group, command, CROSS if target else DIRECT, self.repository)
        item = _item(group, command["commandId"], command["op"], self.dispatcher, pending=True)
        thread = task.get("workerThreadId")
        reading = storage.snapshot()
        storage.require_usable(reading)
        known = allocator.lease_of(reading.registry, work["origin"]) if reading.registry else None
        is_live = known is not None and command["op"] == "task.steer" and evidence.is_running(
            known, known["threadId"] or thread, self.worker_read)
        found = recovery.examine(reading.registry, wanted=lambda origin: origin != work["origin"]) if reading.registry else None

        def change(registry, now):
            if found:
                recovery.apply(registry, found)
            lease = allocator.lease_of(registry, work["origin"])
            others = [row for row in lease["commands"] if row["commandId"] != item["commandId"]
                      and not _proven(group, row)] if lease else []
            if lease and not others and (lease["state"] == "active"
                                         or any(_is_rejected(group, row) for row in lease["commands"])):
                # It was used or given up. The place is free, and the oldest ticket comes first.
                allocator.release(registry, lease)
                lease = None
            if lease:
                if not others:
                    # Nothing of this place was ever sent, so the request of the current Dispatcher takes it over.
                    allocator.reuse(lease, work, request=None, commands=[item], now=now)
                elif is_live and (lease["admissionId"], lease["revision"]) == (known["admissionId"], known["revision"]):
                    lease.update(commands=[*others, item], revision=lease["revision"] + 1)
                else:
                    raise Waiting(_observation(lease, lease["threadId"] or thread))
                return lease
            waited = allocator.ticket_of(registry, work["origin"]) is not None
            return allocator.request_ticket(registry, work, now), waited

        def claim(registry, limits, now, result):
            if isinstance(result, dict):
                allocator.allocate(registry, limits, now)
                return result
            return flow.acquire(registry, limits, now, result[0], waited=result[1], request=None, commands=[item])
        result = self.note.update(change, create=True, claim=claim)
        if "outcome" in result:
            raise Waiting(result)
        command["wipAdmission"] = result["admissionId"]
        self.admission = result["admissionId"]

    def check_dispatched(self, group, command):
        _check_dispatched(self.folder, group, command)

    def finish(self, group, status):
        """After the commit: confirm a send, or release what the record or the pages prove."""
        entry = origins.command(group, self.command_id)
        task_id = entry.get("taskId")
        if not task_id:
            return
        if self.admission:
            self.note.attempt(check, self.note, self.folder, group, entry, repository=self.repository)
        elif status in TERMINAL_COMMAND_STATUSES:
            self.note.attempt(recovery.refresh, self.note, self.folder, group_id=group["groupId"], task=task_id)
            if self.worker_read is not None:
                self.note.attempt(self._read, group, task_id)

    def _read(self, group, task_id):
        registry = storage.snapshot().registry
        lease = allocator.lease_of(registry, origins.of_group(self.folder, group, task_id)) if registry else None
        thread = lease and recovery.thread_of(lease)
        if thread and evidence.shows_idle(self.worker_read):
            observe(lease["admissionId"], {"environmentId": "local", "threadId": thread, "pages": self.worker_read,
                                           "idle": True}, note=self.note, is_strict=False)


# ---- the lease check ----
def check(note, folder, group, entry, *, repository=None):
    """The last step before a launch or send of this command leaves the machine's control (I-11).

    False when the command is over. One without an admission was sent before the cap existed and stays valid.
    """
    if not entry.get("wipAdmission"):
        return True
    command_id, origin = entry["commandId"], origins.of_group(folder, group, entry["taskId"])

    def ended(registry):
        return {name for row in registry["ended"] for name in row["commands"] if row["origin"]["groupId"] == group["groupId"]}

    def confirm(registry, source):
        if command_id in ended(registry):
            return False
        lease = allocator.lease_of(registry, origin)
        item = next((row for row in lease["commands"] if row["commandId"] == command_id), None) if lease else None
        if item is None:
            return None
        if not item["pending"]:
            return False
        item["pending"] = False
        lease["threadId"] = lease["threadId"] or origins.task(source, entry["taskId"]).get("workerThreadId")
        if all(not row["pending"] for row in lease["commands"]):
            allocator.confirm(lease)
        return True

    def live():
        current = origins.group(origin)
        is_live = (origins.is_open(current) and _may_run(origins.command(current, command_id))
                   and not recovery.is_settled(current, origin))
        return current if is_live else None

    def fill(registry, now, current):
        task = origins.task(current, entry["taskId"])
        work = _work(folder, group, entry, DIRECT if task.get("transportMode") == DIRECT else CROSS, repository)
        lease = allocator.lease_of(registry, origin) or allocator.recount(
            registry, work, flow._limits(), now, admission_id=entry["wipAdmission"], request=None, commands=[])
        # After a loss every sent command of the task may still run.
        known = ended(registry) | {row["commandId"] for row in lease["commands"]}
        lease["commands"] += [_item(group, name, row["op"], row.get("sendIntentBy"), pending=False)
                              for name, row in current["commands"].items()
                              if row.get("taskId") == entry["taskId"] and _may_run(row) and name not in known]
        lease.update(revision=lease["revision"] + 1, threadId=lease["threadId"] or task.get("workerThreadId"))
        return True
    return flow.ensure(note, group, origin, confirm=confirm, live=live, fill=fill)


def _may_run(entry):
    return entry.get("op") in OPS and bool(entry.get("sendIntentAt")) and entry.get("status") != "rejected"


def before_payload(folder, group, entry, answer, *, repository):
    """`worker-launch` and `worker-send`: count, then return the call. A refusal returns no call."""
    note = delivery.Note()
    flow.require_open(check(note, str(folder), group, entry, repository=repository))
    return note.attach(answer)


# ---- direct legacy sends ----
def _check_direct(group, command, task):
    require(task.get("transportMode") == DIRECT, "prepare-direct applies only to a local-direct-legacy task")
    require(command["status"] not in TERMINAL_COMMAND_STATUSES, "the command is closed")
    if command.get("sendIntentAt"):
        return
    if command["op"] == "task.launch":
        require(task.get("launchCommandId") == command["commandId"] and not task.get("workerThreadId"),
                "this launch no longer belongs to a task without a Worker")
        return
    require(task.get("workerThreadId") and task.get("status") not in CLOSED_TASK_STATUSES
            and task.get("cleanupIntent") is None, "the task has no live Worker")
    if command["op"] == "task.resolve":
        decision = (group.get("decisions") or {}).get(command.get("decisionId")) or {}
        require(decision.get("status") == "open", "the decision is no longer open")


def prepare_direct(repo, *, group_id, command_id, dispatcher_thread, epoch, worker_read=None):
    """Admit one direct launch, choice or steer and record its send intent."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    gate = Gate(repo, command_id, dispatcher_thread, worker_read=worker_read)
    ready = {"outcome": "ready", "commandId": command_id, "marker": guard.marker(group_id, command_id)}
    try:
        with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
            command, _frozen = authorize_command(repo, group, group_id, command_id, allowed_ops=OPS,
                                                 dispatcher_thread=dispatcher_thread, epoch=epoch)
            task = origins.task(group, command["taskId"])
            _check_direct(group, command, task)
            if command.get("sendIntentAt"):
                if not is_recent_send(command, dispatcher_thread):
                    return {"outcome": "reconcile_required", "sendIntentBy": command["sendIntentBy"]}
            else:
                gate.admit(group, command, task, None)
                command.update(sendIntentAt=now_iso(), sendIntentBy=dispatcher_thread)
    except Waiting as waiting:
        return gate.note.attach(waiting.answer)
    flow.require_open(check(gate.note, gate.folder, group, command))
    return gate.note.attach(ready)


# ---- completion ----
def _check_dispatched(folder, group, command):
    """A managed choice or approval is completed only after its run was dispatched. Rejecting stays possible."""
    if command["op"] not in ("task.resolve", "plan.approve"):
        return
    name, task_id = command["commandId"], command.get("taskId")
    task = origins.task(group, task_id)
    if task.get("transportMode") == "local-v2":
        record = origins.flow(origins.of_group(folder, group, task_id))
        if not isinstance(record, dict):
            return
        is_sent = (record.get("authorizedBy") or {}).get("commandId") == name or any(
            row.get("authorizedCommandId") == name for row in record.get("history") or [])
        # The approval itself starts the run, so the run before it says nothing.
        is_managed = (flow.is_counted({**record, "authorized": True}, 1) if command["op"] == "plan.approve"
                      else bool(record.get("wipAdmission")))
    else:
        is_sent = bool(command.get("sendIntentAt"))
        is_managed = any(row.get("taskId") == task_id and row.get("wipAdmission") for row in group["commands"].values())
    if is_sent:
        return
    registry = storage.snapshot().registry
    waits = registry and any(row["ref"]["commandId"] == name and row["origin"]["groupId"] == group["groupId"]
                             for row in registry["tickets"])
    require(not is_managed and not waits, f"wip_dispatch_missing: {name} has not been dispatched; dispatch it or reject it")


# ---- observation ----
def observe(admission_id, observation, *, note, is_strict=True):
    """Judge one observation at the revision it is applied to, so a command that joined meanwhile keeps the lease."""
    for _attempt in range(3):
        reading = storage.snapshot()
        storage.require_usable(reading)
        lease = allocator.find_lease(reading.registry, admission_id) if reading.registry else None
        if lease is None:
            return {"outcome": "already_released", "admissionId": admission_id, "reason": "not_held"}
        judgment = evidence.judge(lease, recovery.thread_of(lease), observation)
        if not judgment.is_over and not is_strict and not judgment.taken:
            return {"outcome": "held", "admissionId": admission_id, "reason": judgment.reason}

        def change(registry, _now):
            live = allocator.find_lease(registry, admission_id)
            if live is None or live["revision"] != lease["revision"] or live["generation"] != lease["generation"]:
                return None
            evidence.close(registry, live, judgment)
            return True
        if note.update(change):
            return {"outcome": "released" if judgment.is_over else "held", "admissionId": admission_id,
                    "reason": judgment.reason}
    return {"outcome": "held", "admissionId": admission_id, "reason": "changed_while_observed"}
