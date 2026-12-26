"""What the settlement of a task closes with it, and how every reader sees a publication that it has closed.

After a settlement nobody works on held commands, open questions and unread publications of the task. The settlement
closes them in the same write of the group record. The receipt files, frozen commands and flow records stay as they are.
"""
from . import continuation
from .group_outbox import is_pending_outbox
from .group_store import (
    SETTLED_HOLD, TERMINAL_DECISION_STATUSES, command_matches_convergence_targets, extract_convergence_targets,
    is_settled_hold, upsert_or_transition_decision,
)

REASON = "task-settled"
COMMAND_REASON = "superseded_by_settlement"
KINDS = ("commands", "decisions", "receipts")
# Everything that a damaged flow record can raise while it is read or interpreted.
_DAMAGED = (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError)


# ---- shared readers ----
def _rows(group, name):
    return [(key, row) for key, row in (group.get(name) or {}).items() if isinstance(row, dict)]


def owner(group, item):
    """The task of a command or decision, or None if it names none or its command names another one."""
    own = item.get("taskId")
    command = (group.get("commands") or {}).get(item.get("commandId")) or {}
    if own and command.get("taskId") and command["taskId"] != own:
        return None
    return own or command.get("taskId")


def is_closed(entry):
    """Whether a task is over, so that its worktree says nothing about its receipts any more."""
    return bool((entry.get("cleanupIntent") or {}).get("settled") or entry.get("status") in ("settled", "closed"))


def open_decisions(group, task_id):
    return [key for key, row in _rows(group, "decisions")
            if row.get("status") not in TERMINAL_DECISION_STATUSES and owner(group, row) == task_id]


def is_superseded(entry, data, receipt_id):
    """Whether a settlement of the task has closed exactly this content. A changed file is new again.

    The digest covers the whole file. No reader verifies its stored `payloadDigest`, and old files have none.
    """
    rows = [row for row in (entry or {}).get("supersededReceipts") or [] if isinstance(row, dict)
            and row.get("receiptId") == receipt_id]
    return bool(rows) and continuation.canonical_payload_digest(data) in {row.get("contentDigest") for row in rows}


def receipt_state(entry, data, record, *, receipt_id=None, current_pr_url=None, current_head=None):
    """`continuation.classify_receipt_state` for a receipt file as it was read, with the settlements of its task.

    `entry` is the task of the group record and `record` its flow record.
    """
    state = continuation.classify_receipt_state(data, record, receipt_id=receipt_id, current_pr_url=current_pr_url,
                                                current_head=current_head)
    if state == "actionable" and is_superseded(entry, data, data.get("receiptId") or receipt_id):
        return "superseded_stale"
    return state


# ---- the unfinished convergence of a task ----
def flow_record(repo, group, task_id):
    """The flow record of the task, {} without one, or None for a damaged one. Raises `store.Busy`."""
    from . import store
    if ((group.get("tasks") or {}).get(task_id) or {}).get("transportMode") != "local-v2":
        return {}
    try:
        return store.read(repo, group["groupScopeId"], task_id)
    except store.Busy:
        raise
    except _DAMAGED:
        return None


class Convergence:
    """What the unfinished convergence of a task still has to finish itself."""

    def __init__(self, record, task_id):
        self.data = record.get("pendingGroupConvergence")
        conv = self.data or {}
        self.targets = extract_convergence_targets(conv, task_id)
        notification = (conv.get("groupActions") or {}).get("notification") or {}
        self.decisions = (self.targets["closingWorkerDids"] | self.targets["closingConfirmDids"]
                          | {notification.get("decisionId")})
        self.receipt = conv.get("receiptId")

    def owns_command(self, name, command):
        # The matcher leaves out the confirmation that the convergence completes.
        return name in self.targets["activeConfirmCmds"] or command_matches_convergence_targets(name, command,
                                                                                               self.targets)


def check_replaceable(repo, group, task_id):
    """Refuse a new cleanup while the settled one is the only fact that stops a held command of the task."""
    held = [(name, row) for name, row in _rows(group, "commands")
            if row.get("taskId") == task_id and is_settled_hold(group, row)]
    if not held:
        return
    try:
        conv = Convergence(flow_record(repo, group, task_id) or {}, task_id)
        owned = [name for name, row in held if conv.owns_command(name, row)]
    except _DAMAGED:
        conv, owned = None, []
    left = sorted({name for name, _row in held} - set(owned))
    ways = [f"reject {', '.join(left)} with group complete --status rejected"] if left else []
    if owned:
        ways.append(f"finish the convergence {conv.data.get('convergenceId')} of {', '.join(sorted(owned))} with "
                    "group reconcile --resume-convergence")
    raise ValueError(f"{SETTLED_HOLD}: the cleanup of task {task_id} cannot be replaced yet; {' and '.join(ways)}")


# ---- closing ----
def _candidates(repo, group, task_id, command_id, record):
    """({command ID}, {decision ID}, {receipt ID: [file content]}) that wait for nobody after the settlement."""
    from . import drift
    entry = group["tasks"][task_id]
    receipts = {}
    for _file, stem, data in drift._scan_group_sidecars_failsoft(repo, group["groupId"])["publications"]:
        name = data.get("receiptId") or stem
        # Without the worktree, a publication of an older commit is one that nobody has read either.
        if (data.get("groupId") == group["groupId"] and data.get("taskId") == task_id
                and receipt_state(entry, data, record, receipt_id=name) == "actionable"):
            receipts.setdefault(name, []).append(data)
    commands = {name for name, row in _rows(group, "commands")
                if row.get("status") == "held" and row.get("taskId") == task_id and name != command_id}
    return commands, set(open_decisions(group, task_id)), receipts


def _split(repo, group, task_id, command_id, record):
    """(items to close, IDs that stay open), or None if the flow record makes no sense."""
    try:
        commands, decisions, receipts = _candidates(repo, group, task_id, command_id, record)
        conv = Convergence(record, task_id)
    except _DAMAGED:
        return None
    kept = ({name for name in commands if conv.owns_command(name, group["commands"][name])},
            decisions & conv.decisions, {conv.receipt} & receipts.keys())
    closing = (commands - kept[0], decisions - kept[1],
               {name: rows for name, rows in receipts.items() if name not in kept[2]})
    return closing, kept


def close_decisions(group, names, command_id, at=None):
    """Close open decisions and the questions about them that were not delivered."""
    for name in names:
        row = upsert_or_transition_decision(group, decision_id=name, action="superseded", reason=REASON,
                                            command_id=command_id)["decision"]
        if at:
            row["resolvedAt"] = at
    for item in group.get("outbox") or []:
        if (item.get("kind") == "notification.deliver" and is_pending_outbox(item)
                and (item.get("frozenPayload") or {}).get("decisionId") in names):
            item["state"] = "superseded"


def _close_commands(group, names, command_id, at):
    for name in names:
        group["commands"][name].update(status="rejected", rejectedReason=COMMAND_REASON, rejectedAt=at,
                                       supersededByCommandId=command_id, supersededFromStatus="held")
    for item in group.get("outbox") or []:
        if item.get("commandId") in names and is_pending_outbox(item):
            item["state"] = "superseded"


def _close_receipts(entry, receipts, command_id, at):
    for name, files in sorted(receipts.items()):
        for data in files:
            row = {"receiptId": name, "contentDigest": continuation.canonical_payload_digest(data),
                   "kind": data.get("kind"), "reason": REASON, "supersededByCommandId": command_id, "supersededAt": at}
            check = entry.get("pendingContinuationCheck")
            if isinstance(check, dict) and check.get("receiptId") == name:
                # It waits for this receipt alone, so nobody would ever finish it.
                row["continuationCheck"] = entry.pop("pendingContinuationCheck")
            entry.setdefault("supersededReceipts", []).append(row)


def _shown(items):
    return dict(zip(KINDS, map(sorted, items)))


def close(repo, group, task_id, command_id, record, at):
    """Close what the settled task leaves behind, in `group` only. Return the IDs closed and those left open.

    `record` is the answer of `flow_record`. With a damaged one nobody knows what an unfinished convergence owns, so
    everything stays open.
    """
    found = _split(repo, group, task_id, command_id, record) if record is not None else None
    if found is None:
        return _shown(((), (), ())), _shown(_candidates(repo, group, task_id, command_id, {}))
    (commands, decisions, receipts), kept = found
    _close_commands(group, commands, command_id, at)
    close_decisions(group, decisions, command_id, at)
    _close_receipts(group["tasks"][task_id], receipts, command_id, at)
    return _shown((commands, decisions, receipts)), _shown(kept)
