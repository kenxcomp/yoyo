"""Is a recorded decision still a question to the user? Pure rules on checked records (design section 5).

A decision is shown unless one row proves that this exact decision ended. Missing or damaged evidence proves nothing.
"""
from datetime import datetime, timedelta

from communication.continuation import is_receipt_rejected
from communication.group_store import TERMINAL_DECISION_STATUSES, extract_convergence_targets

ANSWER_FIELDS = {"task.resolve": "decisionId", "plan.approve": "decisionId", "reconcile.confirm": "confirmDecisionId"}
ON_ITS_WAY = ("queued", "claimed", "permit_committed", "dispatched")


def utc_time(value):
    """Seconds since 1970 of a recorded UTC time, or None."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        return moment.timestamp() if moment.utcoffset() == timedelta(0) else None
    except (ValueError, OverflowError):
        return None


def names(command, decision_id):
    """Is this command the answer to exactly this decision?"""
    field = ANSWER_FIELDS.get(command.get("op"))
    return bool(field and decision_id and command.get(field) == decision_id)


def _receipt_ids(record):
    return {record.get("receipt"), record.get("sidecarReceiptId")} - {None, ""}


def _audits(flow):
    audit = flow.get("continuationAudit") or []
    return [audit] if isinstance(audit, dict) else audit


def _applied(flow, receipt_id):
    history = flow.get("history") or []
    return (any(receipt_id in _receipt_ids(record) for record in [flow, *history])
            or any(item.get("receiptId") == receipt_id
                   for item in [*(flow.get("settledPublications") or []), *_audits(flow)]))


def is_live_gate(decision, flow):
    """A confirmation can still be rejected after the cleanup. Only its own receipt can prove that it ended."""
    receipt_id = decision.get("originReceiptId")
    if (decision.get("originKind") != "dispatcher-gate" or not receipt_id
            or decision.get("status") in TERMINAL_DECISION_STATUSES):
        return False
    flow = flow or {}
    return not is_receipt_rejected(flow, receipt_id=receipt_id) and not _applied(flow, receipt_id)


def ended_with_task(item, task):
    """Did the user approve the cleanup of this task after the decision or command was recorded?"""
    if task is None or task.unreadable:
        return False
    if task.flow is None and task.is_v2 or (task.flow or {}).get("pendingGroupConvergence") is not None:
        return False
    intent = task.entry.get("cleanupIntent") or {}
    created, settled = utc_time(item.get("createdAt")), utc_time(intent.get("settledAt"))
    return intent.get("settled") is True and None not in (created, settled) and created <= settled


def _worker_moved_on(decision, flow):
    if decision.get("originKind") != "worker-pause" or not flow or not flow.get("run"):
        return False
    receipt, run = decision.get("originReceiptId"), decision.get("originRunId")
    if receipt in _receipt_ids(flow) or run == flow["run"]:
        return False
    history = flow.get("history") or []
    if receipt or run:
        return any(receipt and receipt in _receipt_ids(entry) or run and entry.get("run") == run for entry in history)
    # One request can hold several pauses, so a request alone proves something only after it was replaced.
    request, current = decision.get("originRequest"), (flow.get("command") or {}).get("request")
    return bool(request and current and request != current and any(e.get("request") == request for e in history))


def closing_decisions(flow, task_id):
    conv = (flow or {}).get("pendingGroupConvergence")
    if conv is None:
        return set()
    targets = extract_convergence_targets(conv, task_id)
    return targets["closingWorkerDids"] | targets["closingConfirmDids"]


def is_pending(decision_id, decision, task, answers):
    """answers holds the commands whose verified envelope names this decision."""
    if decision.get("status") in TERMINAL_DECISION_STATUSES:
        return False
    if any(command.get("status") in (*ON_ITS_WAY, "completed") for command in answers):
        return False
    if task is None or task.unreadable:
        return True
    return not (ended_with_task(decision, task) and not is_live_gate(decision, task.flow)
                or _worker_moved_on(decision, task.flow)
                or decision_id in closing_decisions(task.flow, task.task_id))
