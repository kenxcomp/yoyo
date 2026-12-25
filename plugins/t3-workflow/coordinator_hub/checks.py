"""Check each raw record once and keep only what later rules can trust (design section 4, "Child").

A value that fails is removed and counted. Its healthy neighbours stay.
"""
from dataclasses import dataclass, field

from communication import continuation
from communication.contracts import digest, require
from communication.group_store import SAFE_ID_RE, TERMINAL_DECISION_STATUSES
from communication.groups import overlay_v2_task, task_is_open
from sidebar.records import _check_flow, _check_group

CONTAINERS = {"tasks": dict, "commands": dict, "decisions": dict, "notifications": dict, "outbox": list,
              "previousLeads": list, "retiredDispatchers": list, "historicalExcludedWorkers": list}
CLOSED = ("settled", "closed", "rejected")
CLEANUP_STATUSES = ("pending_run_verification", "verified", "blocked")
# Receipt file prefix -> (the kind for validate_receipt_shape, the kinds that the record itself can name).
RECEIPT_KINDS = {"result": ("result", (None, "result")), "cont": ("continuation", ("continuation",)),
                 "pub": ("pr.published", ("pr.published",)), "cleanup": ("cleanup", None),
                 "conflict": (None, None), "wake-ack": (None, None)}


class Notes:
    """What one repository could not show."""

    def __init__(self):
        self.unreadable = self.unknown = False

    def damage(self, *_reason):
        self.unreadable = True


def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def _texts(data, *names):
    for name in names:
        require(data.get(name) is None or isinstance(data[name], str), f"invalid {name}")


def _objects(data, *names):
    for name in names:
        require(data.get(name) is None or isinstance(data[name], dict), f"invalid {name}")


@dataclass
class Task:
    task_id: str
    entry: dict = field(default_factory=dict)
    flow: dict = None
    unreadable: bool = False
    # Parts of the flow record that were damaged: "receipts" and "publications".
    gaps: set = field(default_factory=set)
    worktree: dict = None

    @property
    def is_v2(self):
        return self.entry.get("transportMode") == "local-v2"

    @property
    def is_closed(self):
        """Settled, closed or rejected. Problems of such a task do not count."""
        return self.entry.get("status") in CLOSED or (self.entry.get("cleanupIntent") or {}).get("settled") is True

    @property
    def view(self):
        return overlay_v2_task(self.entry, self.flow)

    @property
    def is_open(self):
        return not self.unreadable and task_is_open(self.view)


@dataclass
class Group:
    record: dict
    tasks: dict = field(default_factory=dict)
    damaged_commands: set = field(default_factory=set)
    # Damaged decisions stay visible, so their raw records are kept apart from the checked ones.
    damaged_decisions: dict = field(default_factory=dict)
    # Command ID -> the verified immutable command file, or None.
    envelopes: dict = field(default_factory=dict)

    @property
    def id(self):
        return self.record["groupId"]


def _check_task(entry):
    _texts(entry, "launchCommandId")
    settled = (entry.get("cleanupIntent") or {}).get("settled")
    require(settled is None or isinstance(settled, bool), "invalid cleanupIntent")


def _check_command(command):
    _texts(command, "op", "digest", "decisionId", "confirmDecisionId", "supersededWorkerDecisionId")


def _check_decision(decision):
    _texts(decision, "decisionId", "notificationId", "originKind", "originRequest", "originRunId", "originReceiptId")


def _check_message(item):
    _texts(item, "outboxId", "commandId", "kind", "state", "targetThreadId")


ITEM_CHECKS = {"tasks": _check_task, "commands": _check_command, "decisions": _check_decision,
               "outbox": _check_message}


def check_group(data, path, notes):
    """Return a Group whose containers hold only checked items. Raise if the group itself is damaged."""
    require(isinstance(data, dict), "corrupt project group record")
    base = {name: value for name, value in data.items() if name not in CONTAINERS}
    _check_group(base, path)
    group = Group(dict(base))
    for name, kind in CONTAINERS.items():
        value = data.get(name, kind())
        if not isinstance(value, kind):
            notes.damage(name)
            value = kind()
        group.record[name] = value
        if name in ITEM_CHECKS:
            group.record[name] = _checked_items(group, base, path, name, value, notes)
    for name in ("previousLeads", "retiredDispatchers", "historicalExcludedWorkers"):
        try:
            _check_group({**base, name: group.record[name]}, path)
        except Exception:
            notes.damage(name)
            group.record[name] = []
    return group


def _checked_items(group, base, path, name, items, notes):
    kept = {} if isinstance(items, dict) else []
    for key, item in items.items() if isinstance(items, dict) else enumerate(items):
        try:
            _check_group({**base, name: {key: item} if isinstance(items, dict) else [item]}, path)
            ITEM_CHECKS[name](item)
        except Exception:
            notes.damage(name)
            if name == "tasks":
                group.tasks[key] = Task(key, unreadable=True)
            elif name == "commands":
                group.damaged_commands.add(key)
            elif name == "decisions":
                status = item.get("status") if isinstance(item, dict) else None
                if not (isinstance(status, str) and status in TERMINAL_DECISION_STATUSES):
                    group.damaged_decisions[key] = item
            continue
        if isinstance(items, dict):
            kept[key] = item
        else:
            if item.get("outboxId") is None:
                # Every writer stores an ID. The message itself is still usable.
                notes.damage(name)
            kept.append(item)
        if name == "tasks":
            group.tasks[key] = Task(key, _with_checked_marker(item, notes))
    return kept


def _with_checked_marker(entry, notes):
    check = entry.get("pendingContinuationCheck")
    if check is None or is_text(check.get("state")) and isinstance(check.get("receiptId", ""), str):
        return entry
    notes.damage("pendingContinuationCheck")
    return {**entry, "pendingContinuationCheck": {}}


def _checked_list(data, name, fields, notes):
    """The entries of an evidence list whose identifying fields are texts, and whether one was dropped."""
    entries = data.get(name) or []
    kept = [item for item in entries if all(item.get(f) is None or isinstance(item[f], str) for f in fields)]
    if len(kept) != len(entries):
        notes.damage(name)
    return kept, len(kept) != len(entries)


def _is_bound(settlement, commands):
    """Does this confirmation settlement belong to its recorded command? Only then can it end a decision."""
    if not isinstance(settlement, dict) or not is_text(settlement.get("confirmCommandId")):
        return False
    command = commands.get(settlement["confirmCommandId"]) or {}
    decision, superseded = settlement.get("confirmDecisionId"), settlement.get("supersededWorkerDecisionId")
    return (command.get("op") == "reconcile.confirm" and is_text(decision)
            and command.get("confirmDecisionId") == decision
            and is_text(command.get("digest")) and command["digest"] == settlement.get("confirmCommandDigest")
            and (superseded is None or superseded == command.get("supersededWorkerDecisionId")))


def _can_close(item, decisions, task_id):
    """reconcile.py closes only the Worker pauses of the same task. Another target is damage and hides nothing."""
    if not (isinstance(item, dict) and is_text(item.get("decisionId"))
            and item.get("action") in TERMINAL_DECISION_STATUSES):
        return False
    decision = decisions.get(item["decisionId"])
    return decision is None or (decision.get("taskId") == task_id
                                and decision.get("originKind", "worker-pause") == "worker-pause")


def check_convergence(conv, group, task_id, notes):
    """Keep the valid closing actions of an unfinished convergence. The rest proves nothing."""
    actions = conv.get("groupActions")
    if not isinstance(actions, dict):
        notes.damage("groupActions")
        actions = {}
    valid = {"closeDecisions": lambda item: _can_close(item, group.record["decisions"], task_id),
             "rejectQueuedCommands": is_text}
    kept = {}
    for name, accept in valid.items():
        value = actions.get(name)
        if not isinstance(value, list):
            notes.damage(name)
            value = []
        kept[name] = [item for item in value if accept(item)]
        if len(kept[name]) != len(value):
            notes.damage(name)
    settlement = conv.get("confirmSettlement")
    if settlement is not None and not _is_bound(settlement, group.record["commands"]):
        notes.damage("confirmSettlement")
        settlement = None
    return {**conv, "groupActions": kept, "confirmSettlement": settlement}


def check_flow(data, path, group, task, notes):
    """Attach the checked flow record to its task. Raise if the record itself is damaged."""
    _check_flow(data, path)
    require(data.get("groupId") == group.id, "wrong dispatch scope")
    _texts(data, "receipt", "sidecarReceiptId", "branch")
    _objects(data, "reportedPublication", "completedPublication", "authorizedBy")
    _texts(data.get("command") or {}, "request")
    for name in ("history", "settledPublications", "rejectedReceipts"):
        entries = data.get(name, [])
        require(isinstance(entries, list) and all(isinstance(item, dict) for item in entries), f"invalid {name}")
    audit = data.get("continuationAudit") or []
    audits = [audit] if isinstance(audit, dict) else audit
    require(isinstance(audits, list) and all(isinstance(item, dict) for item in audits), "invalid continuationAudit")
    flow = {**data, "continuationAudit": audits}
    for name, fields, gaps in (
            ("history", ("receipt", "sidecarReceiptId", "run", "request"), {"receipts"}),
            ("rejectedReceipts", ("receiptId",), {"receipts"}),
            ("continuationAudit", ("receiptId",), {"receipts"}),
            ("settledPublications", ("receiptId", "prUrl", "head"), {"receipts", "publications"})):
        flow[name], dropped = _checked_list(flow, name, fields, notes)
        if dropped:
            task.gaps |= gaps
    for name in ("reportedPublication", "completedPublication"):
        url = (flow.get(name) or {}).get("prUrl")
        if url is not None and not isinstance(url, str):
            notes.damage(name)
            task.gaps.add("publications")
            flow[name] = None
    if "pendingGroupConvergence" in flow:
        flow["pendingGroupConvergence"] = check_convergence(
            flow["pendingGroupConvergence"], group, task.task_id, notes)
    task.flow = flow


@dataclass
class Receipts:
    """The checked receipts of one group, and which of its receipts exist but cannot be read."""
    available: bool = True
    records: dict = field(default_factory=lambda: {kind: [] for kind in RECEIPT_KINDS})
    damaged: list = field(default_factory=list)

    def of(self, task_id, *kinds):
        """[(receipt ID, record)] of one task. A cleanup is identified by its file name, as in drift.py."""
        return [(stem if kind == "cleanup" else data.get("receiptId") or stem, data)
                for kind in kinds for stem, data in self.records[kind] if data.get("taskId") == task_id]

    def find(self, task_id, receipt_id):
        return next((data for rid, data in self.of(task_id, "result", "cont", "pub") if rid == receipt_id), None)

    def complete(self, task_id):
        """Can the absence of a result, continuation or publication of this task prove something?"""
        return self.available and not any(
            kind in ("result", "cont", "pub") and rest.startswith(_task_part(kind, task_id))
            for kind, rest in self.damaged)

    def has_cleanup(self, command_id):
        """True also for a damaged file, because the Worker did write one."""
        return (("cleanup", command_id) in self.damaged
                or any(data["commandId"] == command_id for _stem, data in self.records["cleanup"]))

    def is_acknowledged(self, group, task_id, receipt_id, expected):
        """The rules of continuation.has_valid_wake_ack on checked records. None means that it cannot be known."""
        if not self.available or ("wake-ack", receipt_id) in self.damaged:
            return None
        return any(ack["receiptId"] == receipt_id and ack["taskId"] == task_id
                   and ack["epoch"] == group.record["epoch"]
                   and ack["targetThreadId"] == group.record["activeDispatcherThreadId"]
                   and ack["receiptDigest"] == expected["receiptDigest"]
                   and ack["clientRequestId"] == expected["clientRequestId"]
                   for _stem, ack in self.records["wake-ack"])


def _task_part(kind, task_id):
    return digest([task_id])[:12] if kind == "result" else digest(task_id)[:16]


def receipt_name(name, group_ids):
    """(group ID, kind, rest) of a receipt file of these groups, or None."""
    stem = name[:-len(".json")]
    for kind in RECEIPT_KINDS:
        for group_id in group_ids:
            prefix = f"{kind}-{group_id}-"
            if name.endswith(".json") and stem.startswith(prefix):
                return group_id, kind, stem[len(prefix):]
    return None


def check_receipt(data, path, groups):
    """Raise unless the file name, the shape and the scope of a receipt fit one task of these groups."""
    group_id, kind, rest = receipt_name(path.name, groups)
    hint, own_kinds = RECEIPT_KINDS[kind]
    digest(data)  # Raises for a value such as 1e999, which has no canonical form. Later rules hash the receipt.
    if kind == "wake-ack":
        require(isinstance(data, dict) and all(is_text(data.get(name)) for name in (
            "taskId", "receiptId", "receiptDigest", "targetThreadId", "clientRequestId")), "invalid wake-ack")
        require(type(data.get("epoch")) is int and data["receiptId"] == rest, "invalid wake-ack")
        require(data["clientRequestId"].startswith("wake-") and len(data["receiptDigest"]) == 64, "invalid wake-ack")
    else:
        continuation.validate_receipt_shape(data, kind_hint=hint)
        require(own_kinds is None or data.get("kind") in own_kinds, "wrong receipt kind")
    task_id = data.get("taskId")
    require(data.get("groupId") == group_id and is_text(task_id) and task_id in groups[group_id].tasks,
            "wrong receipt scope")
    if kind == "cleanup":
        require(rest == data["commandId"], "wrong receipt scope")
        require(data.get("status") in CLEANUP_STATUSES and data.get("source") in (None, "worker", "dispatcher"),
                "invalid cleanup receipt")
    elif kind == "conflict":
        require(is_text(data.get("existingReceiptId")) and is_text(data.get("incomingReceiptId")),
                "a conflict names two receipts")
    if kind not in ("cleanup", "wake-ack"):
        part = _task_part(kind, task_id)
        require(rest == part or rest.startswith(part + "-"), "wrong receipt scope")


def check_marker(data, path, groups):
    """Raise unless this is the Stop marker of a Worker of one of these groups."""
    require(isinstance(data, dict) and data.get("role") == "worker" and data.get("groupId") in groups,
            "invalid Stop marker")
    require(is_text(data.get("taskId")) and data["taskId"] in groups[data["groupId"]].tasks, "invalid Stop marker")
    debts = data.get("debts")
    require(isinstance(debts, list) and all(isinstance(debt, dict) for debt in debts), "invalid Stop marker")
    for debt in debts:
        keys = debt.get("debtKeys") or []
        require(isinstance(keys, list) and all(isinstance(key, str) for key in keys), "invalid Stop marker")


def original_text(group, decision_id, decision):
    """The notification of a decision if its kind, scope and texts are valid. Raise otherwise."""
    note = group.record["notifications"].get(decision.get("notificationId") or "")
    require(isinstance(note, dict) and note.get("kind") == "decision.required", "invalid notification")
    require(note.get("notificationId") == decision["notificationId"] and note.get("groupId") == group.id
            and note.get("decisionId") == decision_id == decision.get("decisionId", decision_id)
            and note.get("taskId") == decision.get("taskId"), "wrong notification scope")
    options = note.get("options")
    require(is_text(note.get("summary")) and is_text(note.get("recommendation")), "invalid notification")
    require(isinstance(options, list) and all(is_text(item) for item in options), "invalid notification")
    return note


def check_envelope(envelope, group, command_id, command):
    """Raise unless this immutable command file is the one that the group recorded."""
    require(isinstance(envelope, dict) and isinstance(envelope.get("command"), dict), "corrupt command envelope")
    require(digest(envelope) == command.get("digest"), "command envelope digest mismatch")
    own = envelope["command"]
    require(own.get("groupId") == group.id and own.get("commandId") == command_id
            and own.get("op") == command.get("op") and own.get("taskId") == command.get("taskId"),
            "wrong command scope")
    return envelope


def is_safe_id(value):
    return isinstance(value, str) and SAFE_ID_RE.fullmatch(value) is not None
