"""One rule for each drift code of communication/drift.py, on checked facts only (design section 6).

A rule whose facts are missing or damaged gives nothing. The caller reports the damage once for the repository.
"""
from dataclasses import dataclass, field

from communication.continuation import (
    classify_receipt_state, cleanup_needs_worker_wake, is_conflict_marker_live, is_receipt_rejected,
)
from communication.group_outbox import is_pending_outbox
from communication.group_store import OPEN_COMMAND_STATUSES, TERMINAL_COMMAND_STATUSES
from communication.transport import canonical_wake_tuple, is_actionable_outbox_debt

from .pending import ON_ITS_WAY, ended_with_task, is_live_gate, names

DELAYED, IMMEDIATE, NOTICE, SILENT = "delayed", "immediate", "notice", "silent"

# Every code that drift.py can emit, and how the Hub treats it. A unit test compares the names.
DRIFT_CODES = {
    "unacked_outbox_lead": DELAYED,
    "unacked_outbox_dispatcher": DELAYED,
    "pending_group_convergence": DELAYED,
    "pending_continuation_check": DELAYED,  # and immediate for its three failed states
    "unconsumed_continuation_receipt": DELAYED,
    "unconsumed_publication_receipt": DELAYED,
    "unconsumed_result_receipt": DELAYED,
    "worker_wake_unacked": DELAYED,
    "receipt_conflict": IMMEDIATE,
    "worktree_milestone_unreported": DELAYED,
    "worktree_pr_published_unreported": DELAYED,
    "stop_breaker_tripped": IMMEDIATE,
    "flow_read_error": NOTICE,
    "corrupt_sidecar": NOTICE,
    "worktree_probe_error": NOTICE,
    # Its only debts are unsent messages and convergences, which have their own rules.
    "stop_breaker_tripped_group": SILENT,
    # It records a receipt that was already rejected.
    "late_receipt_conflict": SILENT,
    # The Hub does not contact Kenotex.
    "kenotex_completed_without_report": SILENT,
}

UNSENT = "有一条消息长时间没有送达"
UNSYNCED = "任务进度长时间没有同步"
NO_NEWS = "后续进展长时间没有更新"
UNSURE = "后续进展无法确认，请查看任务"
UNUSED = "任务结果还没有更新到进度中"
CONFLICT = "收到了互相矛盾的任务结果，需要核对"
UNREPORTED = "任务有新进展，但还没有同步"
STOPPED = "自动处理已停下，需要查看原因"
FAILED = "任务遇到问题，已停下"
UNFINISHED = "有一个请求没有完成，需要查看"
SLOW = "有一个请求长时间没有处理完"

OUTBOX_KINDS = ("command.wake", "dispatcher.init", "dispatcher.refresh", "notification.deliver")
OUTBOX_STATES = (None, "pending", "claimed", "superseded")
FLOW_EVENTS = ("stage.completed", "task.completed", "blocked", "failed", "decision.required")
WORKFLOW_STAGES = ("stage1-planning", "stage2-implementing", "stage2-calibrated", "stage3-cr-pr", "completed",
                   "cleaned-up")
FAILED_CHECKS = ("wait_timeout_no_next", "host_wait_unsupported", "terminal_error")

# As in policy/stop_debt.py: which published result reports a finished workflow stage.
MILESTONE_REPORTS = {
    "stage1-planning": (1, ("stage.completed", "decision.required", "blocked", "failed")),
    "stage2-calibrated": (2, ("stage.completed", "decision.required", "blocked", "failed", "task.completed")),
    "completed": (None, ("task.completed",)),
}


@dataclass(frozen=True)
class Problem:
    """A condition that is true now. A delayed one is shown only after its age is known and long enough."""
    code: str
    sentence: str
    since: object = None
    task: str = None
    immediate: bool = False


@dataclass
class Health:
    problems: list = field(default_factory=list)
    # Something is going on that is not itself a problem.
    live: bool = False
    unknown: bool = False

    def add(self, *args, **options):
        self.problems.append(Problem(*args, **options))

    def add_unknown(self):
        self.live = self.unknown = True


def evaluate(group, receipts, markers=()):
    """group: checks.Group, receipts: checks.Receipts, markers: checked Stop markers of its Workers."""
    health = Health()
    _outbox(health, group, _known_messages(health, group))
    for command_id, command in sorted(_known_commands(health, group)):
        _open_command(health, group, command_id, command)
    for task_id, task in sorted(group.tasks.items()):
        if task.unreadable:
            continue
        if (task.flow or {}).get("pendingGroupConvergence") is not None:
            health.add("pending_group_convergence", UNSYNCED, task.flow["pendingGroupConvergence"].get("recordedAt"),
                       task_id)
        if task.is_closed or not task.is_v2:
            continue
        _continuation_check(health, receipts, task)
        if task.flow is None:
            continue
        if task.flow.get("event") not in (None, *FLOW_EVENTS):
            health.add_unknown()
        _failure(health, group, receipts, task)
        _receipts(health, group, receipts, task)
        _worktree(health, task)
        for marker in markers:
            if marker["taskId"] == task_id and _marker_is_live(marker, receipts, task):
                health.add("stop_breaker_tripped", STOPPED, marker.get("recordedAt"), task_id, True)
    return health


# Unknown values. The shared predicates accept them, so they are sorted out before a rule sees the item.

def _known_messages(health, group):
    epoch = group.record["epoch"]
    for item in group.record["outbox"]:
        current_refresh = item.get("kind") == "dispatcher.refresh" and item.get("epoch") in (None, epoch)
        if item.get("kind") in OUTBOX_KINDS and item.get("state") in OUTBOX_STATES:
            yield item, current_refresh
        elif is_pending_outbox(item) or current_refresh:
            health.add_unknown()


def _known_commands(health, group):
    for command_id, command in group.record["commands"].items():
        status = command.get("status")
        if status in TERMINAL_COMMAND_STATUSES or _command_ended(group, command):
            continue
        if status in OPEN_COMMAND_STATUSES:
            yield command_id, command
        else:
            health.add_unknown()


# Rules for the group record.

def _gate_of(group, command):
    decision = group.record["decisions"].get(command.get("confirmDecisionId") or "")
    task = group.tasks.get(command.get("taskId"))
    return bool(decision and names(command, command.get("confirmDecisionId"))
                and is_live_gate(decision, task.flow if task else None))


def _command_ended(group, command):
    return ended_with_task(command, group.tasks.get(command.get("taskId"))) and not _gate_of(group, command)


def _open_command(health, group, command_id, command):
    health.live = True
    task = group.tasks.get(command.get("taskId"))
    if task and not _gate_of(group, command) and (task.is_closed or not task.entry):
        # An unreadable entry cannot prove that its task is still running.
        return
    task_id = command.get("taskId") if task else None
    if command["status"] in ("held", "reconcile_required"):
        health.add("command", UNFINISHED, command.get("createdAt"), task_id, True)
    else:
        health.add("command", SLOW, command.get("createdAt"), task_id)


def _outbox(health, group, messages):
    commands = group.record["commands"]
    for item, current_refresh in messages:
        command_id = item.get("commandId")
        command = commands.get(command_id) if command_id else None
        payload = item.get("frozenPayload")
        task_id = command.get("taskId") if command else payload.get("taskId") if isinstance(payload, dict) else None
        task_id = task_id if isinstance(task_id, str) and task_id in group.tasks else None
        if current_refresh and item.get("state") not in ("claimed", "superseded"):
            # An acknowledged refresh stays open until the Dispatcher claims it.
            health.add("dispatcher_refresh", SLOW, item.get("createdAt"), task_id)
        if command_id in group.damaged_commands or command and _command_ended(group, command):
            continue
        if is_actionable_outbox_debt(group.record, item):
            health.add("unacked_outbox", UNSENT, item.get("createdAt"), task_id)


# Rules for one unsettled local-v2 task.

def _state_of(receipts, task, receipt_id, data):
    """The lifecycle state of a receipt, or None if the facts do not prove one."""
    accepted = task.worktree or {}
    state = classify_receipt_state(data, task.flow, receipt_id=receipt_id, current_pr_url=accepted.get("prUrl"),
                                   current_head=accepted.get("head"))
    if state != "actionable":
        return state
    if "receipts" in task.gaps or data.get("kind") == "pr.published" and not task.worktree:
        return None
    return state


def _continuation_check(health, receipts, task):
    check = task.entry.get("pendingContinuationCheck")
    if check is None:
        return
    receipt_id, state = check.get("receiptId"), check.get("state")
    data = receipts.find(task.task_id, receipt_id) if task.flow else None
    lifecycle = _state_of(receipts, task, receipt_id, data) if data else None
    if lifecycle not in (None, "actionable"):
        return  # The normal delivery path never removes the marker, so an old one is common.
    health.live = True
    if state != "waiting" and state not in FAILED_CHECKS:
        health.add_unknown()
    elif lifecycle == "actionable" or data is None and task.flow and receipts.complete(task.task_id):
        since = (data or {}).get("recordedAt")
        if state == "waiting":
            health.add("pending_continuation_check", NO_NEWS, since, task.task_id)
        else:
            health.add("pending_continuation_check", UNSURE, since, task.task_id, True)


def _failure(health, group, receipts, task):
    flow = task.flow
    if flow.get("event") not in ("blocked", "failed"):
        return
    own_receipts = {flow.get("receipt"), flow.get("sidecarReceiptId")} - {None, ""}
    started_by = (flow.get("authorizedBy") or {}).get("commandId")
    for command_id, command in group.record["commands"].items():
        if command.get("op") != "task.resolve" or command.get("status") not in ON_ITS_WAY:
            continue
        decision = group.record["decisions"].get(command.get("decisionId") or "") or {}
        same_run = decision.get("originRunId") and decision["originRunId"] == flow.get("run")
        # The command that started the failing request cannot be the answer to its failure. The writers record it for
        # every request that an answer started, so a request without one came from a launch or a stage advance.
        if (same_run or decision.get("originReceiptId") in own_receipts) and command_id != started_by:
            return
    reports = [receipts.find(task.task_id, receipt_id) or {} for receipt_id in sorted(map(str, own_receipts))]
    since = next((report["recordedAt"] for report in reports if report.get("recordedAt")), None)
    health.add("failure", FAILED, since, task.task_id, True)


def _receipts(health, group, receipts, task):
    current = (task.flow.get("command") or {}).get("request")
    for kind, code in (("cont", "unconsumed_continuation_receipt"), ("pub", "unconsumed_publication_receipt"),
                       ("result", "unconsumed_result_receipt")):
        for receipt_id, data in receipts.of(task.task_id, kind):
            if kind == "result" and data.get("request") != current:
                continue
            if _state_of(receipts, task, receipt_id, data) == "actionable":
                health.add(code, UNUSED, data.get("recordedAt"), task.task_id)
    if group.record.get("activeDispatcherThreadId"):
        for receipt_id, data in receipts.of(task.task_id, "cleanup"):
            if cleanup_needs_worker_wake(data):
                expected = canonical_wake_tuple(group.record, task_id=task.task_id, receipt_id=receipt_id,
                                                receipt_data=data, is_cleanup=True)
                if receipts.is_acknowledged(group, task.task_id, receipt_id, expected) is False:
                    health.add("worker_wake_unacked", UNUSED, data.get("recordedAt"), task.task_id)
    if "receipts" in task.gaps or not receipts.complete(task.task_id):
        return
    for _stem, marker in receipts.of(task.task_id, "conflict"):
        sides = [marker["existingReceiptId"], marker["incomingReceiptId"]]
        found = [(side, receipts.find(task.task_id, side)) for side in sides]
        if is_conflict_marker_live(marker, task.flow) and all(
                _state_of(receipts, task, side, data) == "actionable" for side, data in found if data):
            health.add("receipt_conflict", CONFLICT, marker.get("recordedAt"), task.task_id, True)


def _worktree(health, task):
    accepted = task.worktree
    if not accepted:
        return
    if accepted["stage"] not in WORKFLOW_STAGES:
        health.add_unknown()
        return
    event = task.flow.get("event")
    # An unknown event could mean that the task has already reported its end.
    if accepted["stage"] == "completed" and event != "task.completed" and event in (None, *FLOW_EVENTS):
        health.add("worktree_milestone_unreported", UNREPORTED, accepted["updatedAt"], task.task_id)
    reported = {(task.flow.get(name) or {}).get("prUrl") for name in ("reportedPublication", "completedPublication")}
    reported |= {item.get("prUrl") for item in task.flow["settledPublications"]}
    if accepted["prUrl"] and accepted["prUrl"] not in reported and "publications" not in task.gaps:
        health.add("worktree_pr_published_unreported", UNREPORTED, accepted["updatedAt"], task.task_id)


def _marker_is_live(marker, receipts, task):
    keys = {key for debt in marker["debts"] for key in debt.get("debtKeys") or []}
    intent = task.entry.get("cleanupIntent") or {}
    if (intent.get("commandId") and f"cleanup:{intent['commandId']}" in keys and receipts.available
            and not receipts.has_cleanup(intent["commandId"])):
        return True
    accepted = task.worktree
    if not accepted or accepted["stage"] not in MILESTONE_REPORTS or not receipts.complete(task.task_id):
        return False
    return (f"milestone:{accepted['stage']}:{accepted['head']}" in keys
            and not any(_reports(accepted, receipt_id, data, task)
                        for receipt_id, data in receipts.of(task.task_id, "result", "cont")))


def _reports(accepted, receipt_id, data, task):
    stage, events = MILESTONE_REPORTS[accepted["stage"]]
    event = data["event"]
    return (not is_receipt_rejected(task.flow, receipt_id=receipt_id) and event["head"] == accepted["head"]
            and stage in (None, event["stage"]) and event["event"] in events)
