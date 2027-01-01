"""The one action of each step, the facts stored before it is returned, and the work of others that it waits for."""
from communication import cleanup_correction, transport
from communication.contracts import ROOT, digest
from communication.group_store import TERMINAL_COMMAND_STATUSES, group_transaction, load_frozen_command
from sidebar import archive, layout

from . import direct, gitfacts, preflight, scope as ownership, settled

FLOW = str(ROOT / "scripts/t3-flow.py")
AUTONOMOUS = str(ROOT / "scripts/t3-autonomous-state.sh")
CLI = str(ROOT / "scripts/t3-coordinator-cleanup.py")
FAILED = ("rejected", "held", "reconcile_required")
THREAD_FACTS = ("threadId", "archived", "latestRunId", "activeRunId", "runCount", "pendingRequestCount")


class Stop(Exception):
    """Ends one `next` without an action."""

    def __init__(self, state, reason, subject=None, detail="", changes=()):
        super().__init__(reason)
        self.state, self.reason, self.subject, self.detail = state, reason, subject, detail
        self.changes = list(changes)


def halt(reason, subject=None, detail="", changes=()):
    return Stop("halt", reason, subject, detail, changes)


def wait(reason, subject=None, detail=""):
    return Stop("wait", reason, subject, detail)


def command_id(confirmation, subject):
    """Stable within one confirmation, so that a replay after a crash creates no second command."""
    return f"retire-{digest([confirmation['id'], subject])[:32]}"


def expected_commands(unit, confirmation):
    """{group ID: {command ID: task ID}} of every cleanup that this confirmation can submit."""
    found = {}
    for view in unit.workers.values():
        for item in view.items:
            if item.group:
                found.setdefault(item.scope_name, {})[command_id(confirmation, item.name)] = item.task_id
    return found


def _command(step, argv, before, files=None):
    return {"step": step.step, "kind": "command", "argv": argv, "files": files or {}}, before


def _host(step, call, before):
    return {"step": step.step, "kind": "host", "tool": call["tool"], "args": call["args"]}, before


def _thread_before(thread):
    return {name: thread[name] for name in THREAD_FACTS}


def _settle_task(unit, step, ledger):
    view, item = step.target
    confirmation = ledger["confirmation"]
    name = command_id(confirmation, item.name)
    command = {"version": 1, "groupId": item.scope_name, "targetRef": item.group["targetRef"], "commandId": name,
               "op": "task.settle", "authSource": "user-confirmed",
               "evidenceRef": f"coordinator-cleanup:{confirmation['id']}", "taskId": item.task_id,
               "workerThreadId": view.key[1]}
    payload = {"worktreePath": view.place.path, "archiveBy": "lead", "inputDigest": gitfacts.input_digest(view.tree)}
    stored = unit.scope.repository.envelopes.get((item.scope_name, name))
    if stored:
        # A repetition must be the same command, and its Worker compares the inputs with the first one.
        command, payload = stored["command"], stored["payload"]
    return _command(step, ["python3", "-B", FLOW, "group", "submit", "--file", "{command}", "--payload", "{payload}",
                           "--lead", unit.scope.thread, "--deliver"],
                    {"commandId": name, "inputDigest": payload["inputDigest"]},
                    {"command": command, "payload": payload})


def _send_cleanup(unit, step, ledger):
    view, item = step.target
    confirmation, inputs = ledger["confirmation"], gitfacts.input_digest(view.tree)
    text = direct.message(confirmation["digest"], item, view.place.path, view.tree["head"], inputs, CLI)
    request = f"coordinator-cleanup-{digest([confirmation['id'], item.name])[:32]}"
    call = {"tool": "t3_thread_send", "args": {"threadId": view.key[1], "mode": "queue", "clientRequestId": request,
                                               "message": text}}
    return _host(step, call, {
        "item": item.name, "marker": direct.marker(confirmation["digest"], item.name), "worktree": view.place.path,
        "head": view.tree["head"], "latestRunId": view.thread["latestRunId"], "inputDigest": inputs})


def _answered(unit, view):
    """Reasons of the archive predicate that come only from tasks whose cleanup is proven outside of their records."""
    repository, found = unit.scope.repository, set()
    # The predicate knows no version 1 Worker, so each of its records is an orphan there.
    if all(row["version"] == 1 and row["coordinator"] == unit.scope.thread for row in repository.orphans
           if (layout.LOCAL, row.get("thread")) == view.key):
        found.add("orphan_record")
    proven = [item.use for item in view.items if item.name in unit.proofs and item.name in view.runs]
    failing = [use for use in repository.uses if view.key in use.threads and archive.cleanup_failures(use)]
    if not view.uncleaned and all(any(use is row for row in proven) for use in failing):
        found |= preflight.CLEARED
    return found


def archive_failures(unit, view, accepted=()):
    """Why the archive predicate does not accept this cleaned Worker. `accepted` are the names of the confirmed plan."""
    last = next(item for item in view.items if view.runs.get(item.name) == view.run)
    missing = None if view.row else "thread_not_listed"
    if last.use and last.use.intent.get("cleanupRunId") == view.run:
        reasons = archive.worker_failures(unit.scope.repository, [], view.key, last.use, view.thread, view.row, missing)
    else:
        reasons = archive.state_failures(view.thread, view.key, view.run, view.worker.worktree)
        reasons += [missing] if missing else archive.row_failures(view.row, view.run, alone=False)
    answered = _answered(unit, view)
    if accepted:
        # The predicate leaves out the command of the same cleanup.
        exempt = (last.scope_name, last.use.intent.get("commandId")) if last.use else None
        answered |= settled.waived(unit, view.key, accepted, exempt)
    return [code for code in dict.fromkeys(reasons) if code not in answered]


def is_archived(unit, view, accepted):
    """Whether the archive of this Worker has the proof that `archive-worker` needs, whoever made it."""
    return bool(view.archived and not view.uncleaned
                and set(archive_failures(unit, view, accepted)) <= {"already_archived", "thread_not_listed"})


def action_id(confirmation, name, subject, revision):
    return f"{name}-{digest([confirmation['id'], name, subject, revision])[:12]}"


def _archive_worker(unit, step, ledger):
    view = step.target
    reasons = archive_failures(unit, view, ledger["plan"]["accepted"])
    if reasons:
        raise halt("archive_unproven", step.subject, "Failed checks: " + ", ".join(reasons))
    return _host(step, layout.organize("archive", view.key[1], view.key[0]), _thread_before(view.thread))


def _archive_dispatcher(unit, step, _ledger):
    thread, row = unit.thread(step.target.thread), unit.row((layout.LOCAL, step.target.thread))
    reasons = archive.state_failures(thread, (layout.LOCAL, step.target.thread), None, None)
    reasons += archive.row_failures(row, None, alone=False) if row else ["thread_not_listed"]
    # A Dispatcher settles itself, and its place in the sidebar is nobody's proof.
    rest = [code for code in dict.fromkeys(reasons) if code not in ("not_settled", "in_other_group")]
    if rest:
        raise halt("archive_unproven", step.subject, "Failed checks: " + ", ".join(rest))
    return _host(step, layout.organize("archive", step.target.thread), _thread_before(thread))


def _organize_worker(unit, step, _ledger):
    thread, environment = step.target.key[1], step.target.key[0]
    call = layout.organize("settle", thread, environment) if step.step == "settle-worker" \
        else layout.ungroup(thread, environment)
    return _host(step, call, {})


def _delete_schedule(_unit, step, _ledger):
    call = {"tool": "delete_scheduled_task", "args": {"scheduledTaskId": step.subject}}
    return _host(step, call, {"session": step.target["id"]})


def disable_session(unit, step, ledger, failed=None):
    """`failed` is the schedule that could not be deleted."""
    session = step.target
    bound = session["schedule"]
    status = "none" if not bound else "failed" if failed else "deleted" if bound in ledger["deletedSchedules"] \
        else "not-found"
    group = next((group for group in unit.scope.groups if ["--group", group["groupId"]] == session["select"][:2]), None)
    argv = ["bash", AUTONOMOUS, "disable", "--session", session["id"], *session["select"],
            *(["--lead", group["leadThreadId"]] if group else []),
            "--schedule-cleanup-status", status]
    return _command(step, argv, {"failedSchedule": failed})


def _close_group(unit, step, ledger):
    group = step.target
    prefix = f"{group['groupId']}/"
    items = [(name.partition(":")[0], name.partition(":")[2]) for name in ledger["plan"]["accepted"]]
    items = [(code, name) for code, name in items if name.startswith(prefix)
             and code in ("open_command", "open_task", "open_decision")]
    expected = ownership.record_digest(group, unit.scope.repository)
    argv = ["python3", "-B", FLOW, "group", "close", "--group", group["groupId"], "--lead", unit.scope.thread,
            "--expect-record", expected]
    if any(code != "open_decision" for code, _name in items):
        argv.append("--force")
    if items:
        argv += ["--reason", "Coordinator retirement, accepted by the user: "
                 + "; ".join(f"{code} {name}" for code, name in items)]
    return _command(step, argv, {"recordDigest": expected})


def summary_facts(unit, ledger):
    """What this retirement did and what stays, for the final message."""
    found = {"removedWorktrees": [], "deletedBranches": [], "retainedByCleanup": [], "diskFree": None}
    for view in unit.workers.values():
        for item in view.items:
            receipt = unit.proofs.get(item.name) or unit.cleanup_receipt(item)
            if receipt and item.name in view.runs:
                # A correction reports only its own run, so the refused receipts name the earlier removals.
                for refused in unit.refused_receipts(item):
                    found["removedWorktrees"] += refused["removedWorktrees"]
                    found["deletedBranches"] += refused["deletedBranches"]
                found["removedWorktrees"] += receipt["removedWorktrees"]
                found["deletedBranches"] += receipt["deletedBranches"]
                found["retainedByCleanup"] += receipt.get("retained") or []
                found["diskFree"] = receipt["diskFreeSummary"]
    archived = [view.subject for view in unit.workers.values() if view.archived]
    archived += [row.thread for row in unit.scope.dispatchers if (unit.thread(row.thread) or {}).get("archived")]
    return {**{name: value if not isinstance(value, list) else list(dict.fromkeys(value))
               for name, value in found.items()},
            "archived": [{"threadId": name, "link": ledger["plan"]["links"].get(name)} for name in archived],
            "closedGroups": [group["groupId"] for group in unit.scope.groups if not ownership.is_active(group)],
            "disabledSessions": [row["id"] for row in unit.sessions if not row["enabled"]],
            "deletedSchedules": ledger["deletedSchedules"], "retainedWorkers": ledger["plan"]["retained"],
            "stays": ledger["plan"]["stays"], "selfArchive": "next"}


def deliver_summary(unit, step, ledger, attempt, targets=None):
    """`targets` has the row of every cleanup target, or None for a plan without them."""
    facts = summary_facts(unit, ledger)
    if targets is not None:
        # Each target has one row, and its last state replaces the planned one.
        facts.update(targets=targets, stays=[row for row in facts["stays"] if row["kind"] != "cleanup_target"])
    code = f"continue-{digest([ledger['confirmation']['id'], attempt])[:10]}"
    parts = [*facts["removedWorktrees"], *facts["deletedBranches"], *facts["disabledSessions"],
             *facts["deletedSchedules"], *facts["closedGroups"], *facts["retainedWorkers"],
             *(row["link"] or row["threadId"] for row in facts["archived"]), *facts["retainedByCleanup"],
             *(row["subject"] for row in facts["stays"]), *(row["text"] for row in targets or ())]
    must = [*dict.fromkeys(filter(None, parts)), code]
    action = {"step": step.step, "kind": "message", "mustInclude": must, "code": code}
    return action, {"mustInclude": must, "code": code}, facts


def _unarchive(_unit, step, _ledger):
    return _host(step, layout.organize("unarchive", step.key[1], step.key[0]), {})


def _own(action):
    return lambda _unit, step, _ledger: _host(step, layout.organize_self(action), {})


BUILDERS = {
    "settle-task": _settle_task, "send-cleanup": _send_cleanup, "settle-worker": _organize_worker,
    "ungroup-worker": _organize_worker, "archive-worker": _archive_worker, "delete-schedule": _delete_schedule,
    "disable-session": disable_session, "close-group": _close_group, "archive-dispatcher": _archive_dispatcher,
    "unarchive-worker": _unarchive, "unarchive-dispatcher": _unarchive,
    "unpin-self": _own("unpin"), "archive-self": _own("archive")}


def is_reached(unit, step):
    """Whether the facts show the target state of the outstanding step."""
    name, subject = step["step"], step["subject"]
    if name == "settle-task":
        group = unit.scope.repository.find(subject.partition("/")[0])
        return bool(group and step["before"]["commandId"] in (group.get("commands") or {}))
    if name in ("settle-worker", "ungroup-worker", "archive-worker", "unarchive-worker"):
        view = unit.workers.get((step["environmentId"], step["threadId"]))
        if view is None or not view.thread:
            return False
        if name == "ungroup-worker":
            return bool(view.row) and archive.row_failures(view.row, None, alone=False).count("in_other_group") == 0
        return view.thread["settled"] if name == "settle-worker" else view.archived == (name == "archive-worker")
    if name in ("archive-dispatcher", "unarchive-dispatcher"):
        thread = unit.thread(subject)
        return bool(thread) and thread["archived"] == (name == "archive-dispatcher")
    if name == "delete-schedule":
        return unit.schedules is not None and subject not in unit.schedules
    if name == "disable-session":
        return any(row["id"] == subject and not row["enabled"] for row in unit.sessions)
    if name == "close-group":
        group = unit.scope.repository.find(subject)
        return bool(group) and not ownership.is_active(group)
    if name == "unpin-self":
        return unit.row(unit.own_key)["pinned"] is False
    return name == "archive-self" and unit.coordinator["archived"]


# ---- work of others ----
def _ended_without_receipt(unit, item, name, run):
    """Whether the first cleanup run left no receipt, by one reading that no settlement can interrupt.

    The facts of the unit come from different moments, and `settle-cleanup` can have moved the receipt between them.
    """
    try:
        with group_transaction(unit.local.cwd, item.group["targetRef"], stream=item.group.get("stream"),
                               write=False) as group:
            intent = ((group.get("tasks") or {}).get(item.task_id) or {}).get("cleanupIntent") or {}
            return (intent.get("commandId") == name and intent.get("cleanupRunId") == run
                    and not cleanup_correction.attempt_of(intent)
                    and cleanup_correction.phase(unit.local.cwd, group["groupId"], intent) != cleanup_correction.REFUSING
                    and unit.receipt_of(item, name) is None)
    except (ValueError, OSError):
        return False


def progress(unit, confirmation, view, item):
    """The `Stop` of the cleanup that this confirmation has submitted for the task, or None without unfinished work.

    A wait names who has to act. Without this rule a user would wait for a thread that does nothing.
    """
    name = command_id(confirmation, item.name)
    command = ((item.group or {}).get("commands") or {}).get(name)
    if not command:
        return None
    receipt, intent, status = unit.receipt_of(item, name), item.use.intent, command.get("status")
    is_ours = intent.get("commandId") == name
    run = intent.get("cleanupRunId") if is_ours else None
    attempt = cleanup_correction.attempt_of(intent) if is_ours else 0
    correction = f"Correction {attempt} of the cleanup receipt is open." if attempt else ""
    if receipt and receipt["gitStatusClean"] is not True:
        return halt("inputs_changed" if _inputs_changed(unit, view, item, name, receipt) else "cleanup_failed", item.name)
    if status in FAILED:
        return halt("cleanup_failed", item.name, f"The command is {status}.")
    open_, dispatcher = status not in TERMINAL_COMMAND_STATUSES, item.group.get("activeDispatcherThreadId")
    waiting = [row["kind"] for row in transport.select_deliverable_outbox(item.group)
               if name in (row.get("commandId"), (row.get("frozenPayload") or {}).get("commandId"))]
    if open_ and not ownership.is_active(item.group):
        return halt("cleanup_failed", item.name, "The group was closed before the command ended.")
    if open_ and attempt and intent["correction"].get("exhausted"):
        return halt("cleanup_failed", item.name, f"{correction} The limit is reached, and the user has to decide.")
    if open_ and "command.wake" in waiting:
        return wait("wake_unsent", item.name)
    if open_ and view.busy:
        return wait("cleanup_running", view.subject, correction)
    if (open_ and run and not receipt and not attempt and view.thread["latestRunId"] == run
            and _ended_without_receipt(unit, item, name, run)):
        return halt("cleanup_receipt_missing", item.name)
    if open_ or waiting:
        if dispatcher and unit.is_busy(dispatcher):
            return wait("dispatcher_working", item.name, correction)
        missing = f"The command {name} is still {status}" if open_ else \
            f"The delivery of {', '.join(dict.fromkeys(waiting))} for the command {name} is not acknowledged"
        return wait("dispatcher_stalled", item.name, f"{missing}. The Dispatcher is {dispatcher or 'not bound'}."
                                                     + (f" {correction}" if correction else ""))
    if receipt and run and intent.get("settled") is True and item.name not in view.runs:
        # The cleanup was finished, and somebody has changed the task since then.
        return halt("confirmation_void", item.name, changes=[{"subject": item.name, "field": "tasks"}])
    if not (receipt and item.name in view.runs):
        return halt("cleanup_failed", item.name, "The command ended without a settled cleanup.")
    return None


def background(unit, confirmation):
    """Raise the `Stop` of the first unfinished cleanup. One whose wake never left is prepared for its repetition."""
    expected = expected_commands(unit, confirmation)
    for view in unit.workers.values():
        for item in view.items:
            stop = progress(unit, confirmation, view, item)
            if stop and stop.reason == "wake_unsent":
                _forget(item.group, command_id(confirmation, item.name))
            elif stop:
                raise stop
    for group in unit.scope.groups:
        if ownership.is_active(group) and set(expected.get(group["groupId"], ())) & set(group.get("commands") or {}):
            dispatcher_idle(unit, group.get("activeDispatcherThreadId"))


def _forget(group, name):
    """Evaluate the unit as it was before this cleanup was submitted, so that its step passes the comparison again.

    The archive predicate of `sidebar/` reads the open commands of the record itself and can exempt none of them.
    """
    del group["commands"][name]
    group["outbox"] = [row for row in group["outbox"] if row.get("commandId") != name]


def dispatcher_idle(unit, thread):
    if thread and unit.is_busy(thread):
        raise wait("dispatcher_working", thread)


def _inputs_changed(unit, view, item, name, receipt):
    if "inputs_" in receipt.get("summary", ""):
        return True
    wanted = ((load_frozen_command(unit.local.cwd, item.scope_name, name) or {}).get("payload") or {}).get("inputDigest")
    return view.tree is None or bool(view.tree_error) or gitfacts.input_digest(view.tree) != wanted
