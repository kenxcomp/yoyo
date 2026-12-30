"""The frozen target of a declared cross-repo task, the proofs for its Worker, and the strict session rule.

The `before_*` functions are the hooks of `communication`. They read files and Git before the group lock and return a
check for the locked record. A failed read is raised only by that check, so a replay never depends on it.
"""
import hashlib
from pathlib import Path
import re
import subprocess

from communication import host_response, settlement
from communication.contracts import decode, digest, require
from communication.group_store import (
    load_verified_frozen_command, normalize_target_ref, normalize_worktree_path, now_iso, ref_digest,
)
from communication.state import common, git
from retirement import messages
from sidebar import records
from sidebar.layout import LOCAL
from sidebar.observations import is_text
from standing.context import STATE_LIMIT, git_dir_of, resolve
from standing.location import MissingLocation, open_directory

REMOTE_LEGACY = "remote-legacy"
RUNTIME = ("running", "awaiting_remote_recheck")
DELIVERED = ("task.resolve", "task.steer")
NO_FLOW = ("plan.approve", "stage.advance", "pr.merge")
REJECTIONS = ("host_refused:", "run_ended:", "user_confirmed_absent:")
ENDED = ("failed", "cancelled", "interrupted")
# Everything that an unreadable file, repository or session can raise.
READ_ERRORS = (ValueError, OSError, RecursionError, subprocess.SubprocessError)
_PLACEHOLDER = re.compile(r"(?<!\w)<[A-Z][A-Z0-9_ -]+>")
_SESSION_ID = re.compile(r"(?!.*\.\.)[A-Za-z0-9][A-Za-z0-9._:-]{3,79}")


def marker(group_id, command_id):
    return f"[t3-xrepo:{group_id}:{command_id}]"


def request_id(prefix, *parts):
    return prefix + digest(list(parts))[:32]


def launch_request_id(group_id, command_id):
    return request_id("xrepo-worker-", group_id, command_id)


# ---- the declared target ----
def _closed(data, name, required, optional=()):
    require(isinstance(data, dict) and {*required} <= data.keys() <= {*required, *optional}, f"invalid {name} fields")


def check_model(selection):
    _closed(selection, "modelSelection", ("instanceId", "model"), ("options",))
    options = selection.get("options", {})
    require(is_text(selection["instanceId"]) and is_text(selection["model"]) and isinstance(options, dict)
            and all(is_text(key) and isinstance(value, (str, bool)) for key, value in options.items()),
            "invalid modelSelection")


def declares(payload):
    return isinstance(payload, dict) and "crossRepo" in payload


def check_payload(payload, group_id, command_id):
    """The closed shape of a declared launch. It opens no path."""
    _closed(payload, "payload", ("crossRepo", "launch"))
    target, launch = payload["crossRepo"], payload["launch"]
    texts = ("projectId", "workspaceRoot", "environmentId", "targetBranch")
    _closed(target, "crossRepo", ("version", "repository", *texts), ("trigger",))
    require(type(target["version"]) is int and target["version"] == 1, "unsupported crossRepo version")
    require(all(is_text(target[name]) for name in texts), "invalid crossRepo")
    linked = target["environmentId"] != LOCAL
    require(target["repository"] is None if linked else is_text(target["repository"]), "invalid crossRepo repository")
    require(normalize_target_ref(target["targetBranch"]) == "refs/heads/" + target["targetBranch"],
            "invalid crossRepo targetBranch")
    if "trigger" in target:
        _closed(target["trigger"], "trigger", ("source", "statement"))
        require(target["trigger"]["source"] == "user" and is_text(target["trigger"]["statement"]), "invalid trigger")
    _closed(launch, "launch", ("title", "message"), ("modelSelection",))
    require(is_text(launch["title"]) and is_text(launch["message"]), "invalid launch")
    if "modelSelection" in launch:
        require(not linked, "a linked target takes no modelSelection")
        check_model(launch["modelSelection"])
    require(launch["message"].split("\n", 1)[0] == marker(group_id, command_id),
            "launch.message does not start with the marker of this command")
    require("_routing" not in launch["message"], "launch.message must not contain _routing")
    require(not _PLACEHOLDER.search(launch["message"]), "launch.message has an unfilled placeholder")


def _task(group, task_id):
    return (group.get("tasks") or {}).get(task_id) or {}


def _launch_of(group, task_id):
    """The command that can hold a declared target, or None."""
    task = _task(group, task_id)
    return task.get("launchCommandId") if task.get("transportMode") == REMOTE_LEGACY else None


def frozen_target(repo, group, task_id):
    """The verified `crossRepo` object, or None for a task without one. A damaged envelope is an error (I-9)."""
    command_id = _launch_of(group, task_id)
    if not command_id:
        return None
    entry = (group.get("commands") or {}).get(command_id) or {}
    frozen = load_verified_frozen_command(repo, group["groupId"], command_id, entry.get("digest"))
    if not declares(frozen.get("payload")):
        return None
    scope = tuple(frozen["command"].get(name) for name in ("groupId", "commandId", "taskId", "op"))
    require(scope == (group["groupId"], command_id, task_id, "task.launch"), "the launch envelope has another scope")
    check_payload(frozen["payload"], group["groupId"], command_id)
    return frozen["payload"]["crossRepo"]


def is_live(task):
    return bool(task.get("workerThreadId")) and task.get("status") in RUNTIME and task.get("cleanupIntent") is None


class Declared:
    """The target of one task, read before the group lock."""

    def __init__(self, repo, group, task_id):
        self.task_id, self.launch = task_id, _launch_of(group, task_id)
        self.target = self.error = None
        try:
            self.target = frozen_target(repo, group, task_id)
        except READ_ERRORS as exc:
            self.error = records.error_text(exc)

    def current(self, group):
        """The target under the lock, or None for a task without one."""
        launch = _launch_of(group, self.task_id)
        if not launch:
            return None
        require(launch == self.launch, "the launch command of this task has just changed; run the command again")
        require(self.error is None, f"cannot verify the launch of task {self.task_id}: {self.error}")
        return self.target


# ---- hooks ----
def _pass(*_args, **_kwargs):
    return None


def before_submit(repo, group, command, payload):
    op, task_id = command["op"], command.get("taskId")
    if op == "task.launch":
        return _before_launch(repo, group, command, payload)
    if op not in (*DELIVERED, *NO_FLOW):
        return _pass
    declared = Declared(repo, group, task_id)

    def check(locked):
        if declared.current(locked) is None:
            return
        require(op in DELIVERED, f"{op} does not apply to a cross-repo task")
        require(is_live(_task(locked, task_id)), "the cross-repo task is not live")
        require(op != "task.resolve" or all(
            row.get("op") != op or row.get("decisionId") != command["decisionId"]
            for _id, row in records.open_commands(locked)), "another open command already resolves this decision")
    return check


def _before_launch(repo, group, command, payload):
    mode, task_id, error = command["transportMode"], command["taskId"], None
    declared = Declared(repo, group, task_id)
    if declares(payload) and mode == REMOTE_LEGACY:
        try:
            _check_admitted(repo, group, command["commandId"], payload)
        except READ_ERRORS as exc:
            error = records.error_text(exc)

    def check(locked):
        # Only a local-v2 payload is validated, so any other mode could hide a launch in another repository.
        require(mode == "local-v2" or command["authSource"] == "user-confirmed",
                f"a {mode} task.launch needs authSource user-confirmed")
        require(not declares(payload) or mode == REMOTE_LEGACY, "a crossRepo target needs transportMode remote-legacy")
        require(error is None, error)
        require(not declares(payload) or locked["leadThreadId"] == group["leadThreadId"],
                "the lead of this group has just changed; run the command again")
        task = _task(locked, task_id)
        if task and (declares(payload) or declared.current(locked) is not None):
            require(task.get("status") == "rejected" and not task.get("workerThreadId"),
                    "a cross-repo task is launched again only when it was rejected without a Worker")
    return check


def _check_admitted(repo, group, command_id, payload):
    check_payload(payload, group["groupId"], command_id)
    target = payload["crossRepo"]
    if target["environmentId"] == LOCAL:
        require(Path(target["workspaceRoot"]).is_absolute(), "crossRepo workspaceRoot is not absolute")
        found = records.common_directory(target["workspaceRoot"])
        require(found is not None and str(found) == target["repository"],
                "crossRepo repository is not the repository of workspaceRoot")
        require(found != common(repo), "the crossRepo target is this repository")
    else:
        require(target["environmentId"] != group.get("environment"), "the crossRepo environment is this machine")
    active = enabled_session(repo, group)
    require(active is None or "trigger" in target, "an autonomous session is enabled; a cross-repo launch needs the user")


def before_notify(repo, group, notification):
    task_id = notification.get("taskId")
    if notification["kind"] != "decision.required" or not task_id:
        return _pass
    declared = Declared(repo, group, task_id)

    def check(locked):
        if declared.current(locked) is None:
            return
        # The ID names one question of one Worker run, so a second notification would only ask it again.
        require(notification["decisionId"] not in (locked.get("decisions") or {}), "this question was already relayed")
        require(is_live(_task(locked, task_id)), "the cross-repo task is not live; relay this question as a milestone")
    return check


def before_complete(repo, group, command_id, *, status, dispatcher, error, worker_read, admit=_pass):
    entry = (group.get("commands") or {}).get(command_id) or {}
    op, task_id = entry.get("op"), entry.get("taskId")
    if status not in ("completed", "dispatched", "rejected"):
        return _pass
    if not entry:
        def check_new(locked):
            require(locked["commands"][command_id].get("op") not in ("task.launch", *DELIVERED),
                    "this command was submitted just now; run the command again")
        return check_new
    if op not in ("task.launch", *DELIVERED):
        return _pass
    # Only a declared command has a send intent, so a rejection needs no envelope.
    declared = None if status == "rejected" else Declared(repo, group, task_id)

    def check(locked):
        command, task = locked["commands"][command_id], _task(locked, task_id)
        if status == "rejected":
            if command.get("sendIntentAt"):
                _check_rejection(locked, command, task, dispatcher, error, worker_read)
        elif declared.current(locked) is None or status == "dispatched" and command.get("sendIntentAt"):
            return
        elif status == "dispatched":
            _check_intent(locked, command, task)
            admit(locked, command, task, declared.target)
            command.update(sendIntentAt=now_iso(), sendIntentBy=dispatcher)
        elif op == "task.launch":
            require(task.get("launchCommandId") == command_id and task.get("workerThreadId")
                    and task.get("launchClientRequestId") == launch_request_id(locked["groupId"], command_id),
                    "bind the Worker with remote-state before this launch is completed")
        else:
            require(_marked_run(locked, command, task, worker_read) == "completed",
                    "the run with the marker of this command is not completed")
    return check


def _check_intent(group, command, task):
    if command["op"] == "task.launch":
        require(task.get("launchCommandId") == command["commandId"] and task.get("status") == "queued"
                and not task.get("workerThreadId"), "this launch no longer belongs to a queued task without a Worker")
        return
    require(is_live(task), "the cross-repo task is not live")
    if command["op"] == "task.resolve":
        decision = (group.get("decisions") or {}).get(command.get("decisionId")) or {}
        require(decision.get("status") == "open", "the decision is no longer open")


def _check_rejection(group, command, task, dispatcher, error, worker_read):
    code = next((code for code in REJECTIONS if (error or "").startswith(code)), None)
    require(code, f"the send intent is recorded; --error must begin with one of: {', '.join(REJECTIONS)}")
    require(code != "host_refused:" or dispatcher == command.get("sendIntentBy"),
            "only the thread that recorded the send intent can report host_refused")
    if code == "run_ended:":
        require(command["op"] in DELIVERED, "run_ended applies only to a choice or steer")
        require(_marked_run(group, command, task, worker_read) in ENDED, "the marked run has not failed or stopped")


def _saved_pages(saved, option="--worker-read"):
    """The message pages of `option`, newest first. The cursors show that no page between them is missing."""
    require(saved is not None, f"{option} is required")
    if isinstance(saved, dict):
        return [saved]
    require(isinstance(saved, list) and saved and all(
        isinstance(item, dict) and set(item) == {"requestedCursor", "page"} and isinstance(item["page"], dict)
        for item in saved), option + ' must be one page or a JSON array of {"requestedCursor", "page"} objects')
    seen, expected = [], None
    for item in saved:
        cursor = item["requestedCursor"]
        require(type(cursor) is type(expected) and cursor == expected, f"{option} misses a page: the first "
                "requestedCursor is null and each later one is the earlierPosition of the page before it")
        require(cursor not in seen, f"{option} repeats a requestedCursor")
        seen.append(cursor)
        expected = item["page"].get("earlierPosition")
    return [item["page"] for item in saved]


def _complete_lines(item):
    """A cut item without its last visible line, because the rest of that line can be missing."""
    if not messages.is_cut([item]):
        return item
    return {**item, "text": "\n".join((messages.text_of(item) + ".").splitlines()[:-1])}


def _worker_messages(pages, thread):
    found = messages.parse(pages, thread)
    require(found.whole, "--worker-read does not reach the start of the thread")
    found.items = [_complete_lines(item) for item in found.items]
    return found


def _marked_run(group, command, task, worker_read):
    require(command.get("sendIntentAt"), "the send intent of this command is not recorded")
    found = _worker_messages(_saved_pages(worker_read), task.get("workerThreadId"))
    return marked_status(found, marker(group["groupId"], command["commandId"]), command.get("sendIntentBy"))


def marked_status(found, code, sender):
    """The status of the one run that a message of `sender` with this marker started."""
    # The oldest user message is the launch. In any other one a missing part could hide a second run of this command.
    later = [item for item in found.items if item["type"] == "user_message"][1:]
    require(not any(messages.is_cut([item]) and item.get("senderThreadId") == sender
                    and code not in messages.text_of(item).splitlines() for item in later),
            "--worker-read has a cut message that can hide the marker of this command; "
            "save the pages again with maxCharsPerItem: 20000")
    runs = messages.marked_runs(found, found.items, code, sender)
    require(len(runs) == 1 and runs[0], "--worker-read must show exactly one run with the marker of this command")
    return found.runs.get(runs[0], {}).get("status")


def _environment(target, group, value):
    """The frozen environment ID. For a local target the group's own ID also means this machine."""
    if target["environmentId"] == LOCAL and value == group.get("environment"):
        value = LOCAL
    require(value == target["environmentId"], "the environment is not the frozen one of this task")
    return value


def before_state(repo, group, task_id, *, worktree, worker_read, status):
    declared, error = Declared(repo, group, task_id), None
    if declared.target and declared.target["environmentId"] == LOCAL and worktree:
        try:
            _check_worktree(worktree, Path(declared.target["repository"]))
        except READ_ERRORS as exc:
            error = records.error_text(exc)

    def check(locked, update):
        """Correct the planned update of a declared task, or refuse it."""
        target = declared.current(locked)
        if target is None:
            return
        task, thread = _task(locked, task_id), update["workerThreadId"]
        expected = launch_request_id(locked["groupId"], declared.launch)
        require(update.get("launchClientRequestId", expected) == expected, "wrong launch request ID")
        update.update(environmentId=_environment(target, locked, update["environmentId"]), launchClientRequestId=expected,
                      status=status or RUNTIME[update["awaitingRemoteRecheck"]])
        require(update["status"] in RUNTIME, f"a cross-repo task takes only the status {' or '.join(RUNTIME)}")
        if task.get("workerThreadId"):
            require(task.get("status") in RUNTIME, "the cross-repo task is closed")
            require(thread == task["workerThreadId"], "a bound cross-repo Worker is never replaced")
            require(update.get("worktreePath", task["worktreePath"]) == task["worktreePath"],
                    "the worktree of a bound cross-repo Worker never changes")
            return
        require(task.get("status") == "queued", "the cross-repo task is not queued")
        require(worktree, "the first binding of a cross-repo Worker needs --worktree")
        require(error is None, f"the worktree does not belong to the frozen repository: {error}")
        _check_binding(locked, declared.launch, target, thread, worktree, worker_read)
    return check


def _check_worktree(worktree, repository):
    path = Path(worktree).resolve(strict=True)
    require(common(path) == repository, "it is a checkout of another repository")
    require(Path(git(path, "rev-parse", "--show-toplevel")).resolve() == path, "it is not the root of a worktree")
    require(git_dir_of(path) != repository, "it is the main checkout")


def _check_binding(group, command_id, target, thread, worktree, worker_read):
    """The first message proves that this thread came from this launch, and not only from Repo B (I-5)."""
    pages = _saved_pages(worker_read)
    found, head = _worker_messages(pages, thread), {}
    for page in pages:
        # The newest page shows both. An older one can show only the thread itself, but what it does show has to agree.
        head = {**head, **host_response.header(page["thread"])}
        require(head.get("projectId") == target["projectId"], "the Worker is in another project")
        shown = head.get("worktreePath")
        # Links of this machine say nothing about a path on a linked one.
        require(shown == worktree or target["environmentId"] == LOCAL and is_text(shown)
                and normalize_worktree_path(shown) == normalize_worktree_path(worktree), "the Worker has another worktree")
    sender = (group["commands"].get(command_id) or {}).get("sendIntentBy")
    require(sender, "the send intent of this launch is not recorded")
    require(messages.is_launched(found, marker(group["groupId"], command_id), sender),
            "the first message of the Worker does not come from this launch")


def before_freeze(repo, group, task_id):
    declared = Declared(repo, group, task_id)

    def check(locked, environment):
        """The environment ID for the cleanup."""
        target = declared.current(locked)
        if target is None:
            return environment
        task = _task(locked, task_id)
        require(task.get("workerThreadId") and task.get("worktreePath"),
                "the cleanup of a cross-repo task needs its recorded Worker and worktree")
        require(not any(row.get("op") in DELIVERED and row.get("taskId") == task_id
                        for _id, row in records.open_commands(locked)),
                "finish or reject the open task.resolve and task.steer commands of this task first")
        return _environment(target, locked, environment or target["environmentId"])
    return check


def close_questions(group, task_id, command_id):
    """Settlement leaves no recheck flag, no open decision and no undelivered question (I-6)."""
    group["tasks"][task_id]["awaitingRemoteRecheck"] = False
    settlement.close_decisions(group, settlement.open_decisions(group, task_id), command_id)


# ---- autonomous sessions ----
def _coordinator_key(thread):
    # Matches sanitize_coord_key in t3-autonomous-state.sh.
    if thread == "default":
        return thread
    slug = (re.sub(r"[^A-Za-z0-9._-]+", "-", thread).strip("-") or "coord")[:32]
    return f"{slug}-{hashlib.sha256(thread.encode()).hexdigest()[:10]}"


def _session_files(group):
    """(folder, key, owner, arguments) of each file that can hold a session of this group, in the order of the contract."""
    group_id, target_ref = group["groupId"], group["targetRef"]
    yield "groups", f"{group_id}-{ref_digest(target_ref)[:8]}", None, ["--group", group_id, "--target-ref", target_ref]
    for owner in dict.fromkeys((group["leadThreadId"], group["groupScopeId"], "default")):
        yield "sessions", _coordinator_key(owner), owner, ["--coordinator", owner]


def _read_session(ctx, group, folder, key, owner):
    try:
        with open_directory(ctx, ctx.project_key, folder) as directory:
            raw = directory.read(key + ".json", STATE_LIMIT)
    except MissingLocation:
        return None
    if raw is None:
        return None
    data = decode(raw.decode("utf-8"))
    require(isinstance(data, dict) and type(data.get("schemaVersion")) is int and data["schemaVersion"] == 1
            and type(data.get("enabled")) is bool, "invalid session")
    require(data.get("status") == ("active" if data["enabled"] else "disabled"), "contradictory status")
    require(isinstance(data.get("sessionId"), str) and _SESSION_ID.fullmatch(data["sessionId"])
            and isinstance(data.get("coordinatorThreadId"), str), "invalid session identity")
    require(data.get("projectKey") == ctx.project_key and data.get("coordinatorKey") == key, "wrong session scope")
    if folder == "groups":
        require((data.get("groupId"), data.get("targetRef")) == (group["groupId"], group["targetRef"]),
                "wrong session group")
    else:
        # The script writes default.json with and without an owner, so that file says nothing about its owner.
        require(owner == "default" or data["coordinatorThreadId"] == owner, "wrong session owner")
    return data


def _proven_session(ctx, group, folder, key, owner):
    try:
        return _read_session(ctx, group, folder, key, owner)
    except READ_ERRORS as exc:
        raise ValueError(f"cannot verify the autonomous session {folder}/{key}.json: "
                         f"{exc if isinstance(exc, ValueError) else type(exc).__name__}") from None


def group_session(repo, group):
    """The session in the group's own file, enabled or not, or None. Sessions of other owners have no effect."""
    folder, key, owner, _selector = next(_session_files(group))
    return _proven_session(resolve(repo), group, folder, key, owner)


def enabled_session(repo, group):
    """(session, selecting arguments) of the first enabled session, or None. Every file must be absent or proven."""
    ctx, found = resolve(repo), []
    for folder, key, owner, selector in _session_files(group):
        data = _proven_session(ctx, group, folder, key, owner)
        if data and data["enabled"]:
            found.append((data, selector))
    return found[0] if found else None


def confirmation(repo, group, *, route, target, request, trigger):
    """The question for a human when a session is enabled and the user did not ask in this turn, or None (section 9)."""
    active = enabled_session(repo, group)
    if active is None or trigger is not None:
        return None
    session, selector = active
    lead, link = group["leadThreadId"], session.get("coordinatorLink")
    own = ["--lead", lead] if selector[0] == "--group" else []
    shown = ", ".join(f"{name}: {value}" for name, value in target)
    act = {"handoff": "Send the cross-repo handoff", "launch": "Create the Repo B coordinator",
           "dispatch": "Dispatch the Repo B task"}[route]
    return {"outcome": "confirmation_required", "pendingItem": {
        "threadId": lead, "threadLink": next(filter(is_text, (group.get("leadLink"), link)), lead),
        "branch": group["targetRef"].removeprefix("refs/heads/"),
        "blockingPoint": f"{act} ({shown})",
        "riskReason": "An unattended session never sends work to another repository by itself.",
        "impactAnalysis": "The Repo B part waits. The work in this repository continues.",
        "options": [act, "Do not route this requirement"], "recommendedOption": act,
        "dedupeKey": request_id(f"xrepo-{route}-", target, request),
    }, "queuePending": ["queue-pending", "--session", session["sessionId"], *selector, *own]}
