"""The Project Group board and the post-merge settlement preview (contract, section 9.2). It never submits a command."""
from communication.contracts import digest
from crossrepo import guard
from kerrigan import inbox, store as hub_store, wire
from retirement import gitfacts
from sidebar import layout, records

from . import Refused, operations
from .contexts import RECORD_LIMIT
from .hub import is_active

PHASES = ("plan", "implement", "review", "deliver")
TEXTS = {
    "decision_open": "A decision of the user is open.", "command_queued": "A command waits for the Dispatcher.",
    "command_held": "A command is on hold.", "cleanup_requested": "The cleanup was requested and is not finished.",
    "convergence_pending": "A result is being handed over.", "worker_active": "The Worker is running.",
    "settled": "The task is settled.", "finished": "The task is finished.",
    "no_evidence": "No record shows the current state.", "record_damaged": "The record of this task is damaged.",
}


# ---- one task ----
def _published(use):
    """The recorded publication, or None. It proves no merge."""
    for name in ("reportedPublication", "completedPublication"):
        row = use.flow.get(name) or use.entry.get(name)
        if isinstance(row, dict) and isinstance(row.get("prUrl"), str):
            return row
    return None


def _merged(use):
    """Whether the Dispatcher has verified and finished the merge of this task."""
    return any(row.get("op") == "pr.merge" and row.get("status") == "completed" and row.get("taskId") == use.task_id
               for row in (use.group.get("commands") or {}).values())


def _is_delivered(use, published, merged):
    return bool(published or merged or use.flow.get("event") == "task.completed")


def _is_finished(use):
    """Whether the work has ended. A new Worker stands on a merged commit too, so a merge proof alone says nothing."""
    return _is_delivered(use, _published(use), _merged(use)) or not use.is_open


def _steps(use, published, merged):
    """(phase, steps) from the execution path and the recorded milestones. A step that nothing proves stays unknown."""
    flow, stage, direct = use.flow, use.task.get("stage"), use.flow.get("direct") is True
    # A direct or Standard task implements in its only stage, and no plan step is recorded for it.
    single, completed = direct or "standard" in flow, flow.get("event") == "task.completed"
    delivered = _is_delivered(use, published, merged)
    at = 3 if delivered or use.intent else None if stage not in (1, 2, 3) else 1 if single else stage - 1
    # Only a dispatched stage proves the ones before it. `verify_success` needs a review for all but direct tasks.
    staged = flow.get("authorized") is True and not single
    proven = (staged, staged or delivered, staged or bool(published or completed or merged and flow) and not direct)
    # A task that ends without a PR has nothing left to deliver.
    ended = use.intent.get("settled") or use.task.get("status") == "settled" or completed and not published

    def state(number):
        if at is None:
            return "unknown"
        if number == at:
            return "done" if ended else "current"
        return "open" if number > at else "done" if proven[number] else "unknown"

    return "unknown" if at is None else PHASES[at], [
        {"name": name, "state": state(number)} for number, name in enumerate(PHASES)]


def _state(use, decisions, damaged):
    """(state, code, recorded text or None), the first match of what a person has to know."""
    commands = [row for _name, row in records.open_commands(use.group) if row.get("taskId") == use.task_id]
    held = next((row for row in commands if row.get("status") in ("held", "reconcile_required")), None)
    if any(row.get("taskId") == use.task_id for _name, row in decisions):
        return "needs_user", "decision_open", None
    if damaged:
        return "unknown", "record_damaged", None
    if use.task.get("pendingGroupConvergence") is not None:
        return "waiting", "convergence_pending", None
    if held:
        reasons = [item for item in held.get("holdReasons") or () if isinstance(item, str)]
        return "waiting", "command_held", "; ".join(reasons)[:500] or None
    if use.intent and use.intent.get("settled") is not True:
        return "waiting", "cleanup_requested", None
    if commands:
        return "waiting", "command_queued", None
    if use.intent.get("settled") or use.task.get("status") == "settled":
        return "done", "settled", None
    if not use.is_open:
        return "done", "finished", None
    if use.task.get("status") == "running" and use.flow.get("event") != "stage.completed":
        return "running", "worker_active", None
    return "unknown", "no_evidence", None


def _worktree(use):
    """The recorded worktree of a task on this machine. Raises Refused with the reason of `settle-preview`."""
    try:
        remote = guard.frozen_target(use.repository.cwd, use.group, use.task_id)
    except guard.READ_ERRORS:
        raise Refused("owner_refused", data={"reason": "inputs_unreadable"}) from None
    local = any(environment == layout.LOCAL for environment, _thread in use.bindings)
    if remote or use.bindings and not local:
        raise Refused("owner_refused", data={"reason": "remote_task"})
    path = use.task.get("worktreePath")
    if not isinstance(path, str) or not path:
        raise Refused("owner_refused", data={"reason": "worktree_missing"})
    return path


def _settle(use, state):
    """{available, reason} of the settlement."""
    reason = ("settled" if state == "settled" else "cleanup_requested" if use.intent else
              "group_closed" if use.group.get("status", "active") != "active" else None)
    try:
        reason = reason or _worktree(use) and (None if _is_finished(use) else "task_unfinished")
    except Refused as exc:
        reason = exc.data["reason"]
    return {"available": reason is None, "reason": reason}


def _text(value):
    return value if isinstance(value, str) and value else None


def _task(use, decisions, unreadable):
    name = digest([use.group["groupScopeId"], use.task_id]) + ".json"
    published, merged = _published(use), _merged(use)
    phase, steps = _steps(use, published, merged)
    state, code, recorded = _state(use, decisions, name in unreadable)
    return {
        "taskId": use.task_id, "workerThreadId": _text(use.task.get("workerThreadId")), "phase": phase, "state": state,
        "reason": {"code": code, "text": recorded or TEXTS[code]}, "steps": steps,
        "branch": _text(use.flow.get("branch")), "commit": _text(use.flow.get("receivedHead")),
        "runId": _text(use.task.get("activeRunId")),
        "pr": {"url": published["prUrl"] if published else None,
               "state": "integrated" if merged else "published" if published else "unknown"},
        "finished": state == "done", "settle": _settle(use, code)}


# ---- the board ----
def _hub_items():
    """{(repository, group ID, decision ID): version} of the open items of an active hub."""
    try:
        state = hub_store.read()
    except hub_store.Damaged:
        state = None
    return {(item["source"]["repository"], item["source"]["groupId"], item["envelope"].get("decision")):
            hub_store.version(state, item) for item in state[hub_store.ITEMS]
            if item["state"] == hub_store.OPEN} if is_active(state) else {}


def _group(repository_id, repository, group, items, task_id):
    source, decisions = inbox.source_of(repository.common, group), records.open_decisions(group)
    unreadable = {name for name, _error in repository.unreadable}
    active = group.get("status", "active") == "active"
    return {
        "repositoryId": repository_id, "repository": wire.repository(repository.common), "groupId": group["groupId"],
        "project": group["project"], "branch": wire.slot(group["targetRef"], ""), "stream": source["stream"],
        "status": "active" if active else "closed", "leadThreadId": group["leadThreadId"], "link": source["link"],
        "decisions": [{"decisionId": name, "taskId": row.get("taskId"), "options": row.get("options") or [],
                       "recommendation": row.get("recommendation"), "createdAt": row.get("createdAt"),
                       "hubItem": items.get((source["repository"], group["groupId"], name))}
                      for name, row in decisions],
        "tasks": [_task(use, decisions, unreadable) for use in repository.uses if use.group is group
                  and task_id in (None, use.task_id)]}


def read(service, query):
    wanted, group_id, task_id = (query.get(name) for name in ("repositoryId", "groupId", "taskId"))
    known = [service.contexts.repository(wanted)] if wanted else service.contexts.repositories()
    items, groups, problems, readable = _hub_items(), [], [], 0
    for repository_id, _common, path in known:
        if path is None:
            problems.append({"scope": repository_id, "code": "unreadable"})
            continue
        repository = records.load_repository(path, limit=RECORD_LIMIT)
        if repository.unreadable:
            problems.append({"scope": repository_id, "code": "damaged"})
        readable += bool(repository.groups or not repository.unreadable)
        groups += [_group(repository_id, repository, group, items, task_id) for group in repository.groups
                   if group_id in (None, group["groupId"])]
    if group_id and not groups or task_id and not any(group["tasks"] for group in groups):
        raise Refused("unknown_target")
    groups.sort(key=lambda row: (row["status"] != "active", row["repository"], row["branch"], row["stream"],
                                 row["groupId"]))
    waiting = sorted((str(row["createdAt"] or ""), group["groupId"], row["taskId"] or "", row["decisionId"],
                      group["repositoryId"]) for group in groups if group["status"] == "active"
                     for row in group["decisions"])
    focus = None
    if waiting:
        _at, group, task, decision, repository_id = waiting[0]
        focus = {"repositoryId": repository_id, "groupId": group, "taskId": task or None, "decisionId": decision}
    status = ("missing" if not known else "damaged" if not readable else "partial" if problems else
              "ok" if groups else "empty")
    data = {"groups": groups, "focus": focus, "problems": problems}
    return status, data, digest(data)


# ---- settlement ----
def _inspect(path, group_id, task_id):
    """(use, tree, integration, digest) of a finished task. Raises Refused, `reason` names what is missing."""
    repository = records.load_repository(path)
    group = repository.find(group_id)
    if group is None or group.get("status", "active") != "active":
        raise Refused("unknown_target", data={
            "reason": "inputs_unreadable" if group is None and repository.unreadable else "unknown_group"})
    use = next((use for use in repository.uses if use.group is group and use.task_id == task_id), None)
    if use is None:
        raise Refused("unknown_target", data={"reason": "unknown_task"})
    worktree = _worktree(use)
    try:
        registered = gitfacts.worktrees(path)
        kind = gitfacts.path_class(worktree, repository.common, registered)
        if kind != gitfacts.VALID:
            raise Refused("owner_refused", data={"reason": "worktree_missing"})
        if not _is_finished(use):
            raise Refused("owner_refused", data={"reason": "cleanup_requested" if use.intent else "task_unfinished"})
        tree = gitfacts.read_tree(worktree, repository.common, registered,
                                  gitfacts.workflow_state(worktree, repository.common))
        name = gitfacts.input_digest(tree)
        # A recorded PR is no proof, so only the content of the target branch counts here.
        proof, failed = gitfacts.merge_proof(path, tree["head"], tree["branch"],
                                             wire.slot(group["targetRef"], ""), [])
    except (ValueError, OSError, KeyError, RecursionError):
        raise Refused("owner_refused", data={"reason": "inputs_unreadable"}) from None
    return use, tree, {"proof": proof, **({"reason": failed[0]} if failed else {})}, name


def settle_preview(path, group_id, task_id):
    """The fields of the `settle-preview` command."""
    try:
        use, tree, integration, name = _inspect(path, group_id, task_id)
    except Refused as exc:
        return {"outcome": "unavailable", "reason": exc.data["reason"]}
    except (ValueError, OSError):
        return {"outcome": "unavailable", "reason": "inputs_unreadable"}
    return {"outcome": "preview", "groupId": group_id, "taskId": task_id,
            "workerThreadId": use.task.get("workerThreadId"), "headSha": tree["head"], "digest": name,
            "integration": integration}


def _checked(service, call):
    """(use, tree, integration, digest) for a confirmation. The work must be proven as merged."""
    _name, _common, path = service.contexts.repository(call.target["repositoryId"])
    try:
        found = _inspect(path, call.target["groupId"], call.target["taskId"])
    except Refused as exc:
        if exc.code == "owner_refused":
            group = records.load_repository(path).find(call.target["groupId"])
            exc.data["link"] = inbox.source_of(path, group)["link"]
        raise
    use, _tree, integration, _digest = found
    if use.intent or not use.task.get("workerThreadId"):
        raise Refused("owner_refused", data={
            "reason": "cleanup_requested" if use.intent else "no_worker",
            "link": inbox.source_of(path, use.group)["link"]})
    if integration["proof"] is None:
        raise Refused("integration_unproven", "The target branch does not contain this work.")
    return found


def _facts(use, integration):
    """Who acts and why it is allowed. A takeover after the preview needs another confirmation."""
    return [use.group["leadThreadId"], use.task["workerThreadId"], integration]


def prepare(service, call):
    use, tree, integration, name = _checked(service, call)
    ownership = tree["ownership"] or {}

    def rows(kind, label):
        return [{"name": label(row), "removable": row.get("disposition") not in gitfacts.KEPT,
                 "disposition": row.get("disposition")} for row in ownership.get(kind, ())]

    return name, {
        "digest": name, "headSha": tree["head"], "workerThreadId": use.task["workerThreadId"],
        "integration": integration, "changes": tree["changes"],
        "worktrees": [{key: child[key] for key in ("path", "branch", "head", "class", "removable", "disposition",
                                                   "changes")} for child in tree["children"]],
        "simulators": rows("simulators", lambda row: row.get("udid")),
        "buildOutputs": rows("buildOutputs", lambda row: row.get("path"))}, _facts(use, integration)


def instruct(service, lease, call):
    facts = operations.consume(lease, call)
    use, tree, integration, name = _checked(service, call)
    if (name, _facts(use, integration)) != (call.expected, facts):
        raise Refused("state_changed", data={"current": {"digest": name, "headSha": tree["head"]}})
    group, lead = call.target["groupId"], use.group["leadThreadId"]
    text = (f"I confirm post-merge task.settle for group {group}, task {use.task_id}, worker "
            f"{use.task['workerThreadId']}, at head {tree['head']}, preview {name}. Recheck the same ownership and "
            "merge evidence. Stop if anything changed.")
    return operations.instruction("compose", lead, inbox.source_of(use.repository.common, use.group)["link"], text,
                                  module="groups", groupId=group, taskId=use.task_id, expects="settled")
