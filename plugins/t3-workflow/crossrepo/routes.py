"""The routes to Repo B. Each command returns one exact host call, or none with the reason.

The order in `handoff`, `launch` and `dispatch` is fixed: input files and source group, Repo B, the session rule, and
then the checks of the route.
"""
from datetime import datetime, timezone
import os
import signal
import subprocess
import sys

from communication.contracts import ROOT, require, validate
from communication.group_store import (
    TERMINAL_COMMAND_STATUSES, authorize_command, canonicalize_slot, find_group, normalize_target_ref,
    require_active_dispatcher, require_active_group,
)
from sidebar.layout import LOCAL
from sidebar.observations import is_text
from sidebar.placement import is_subagent
from sidebar.records import Index

from . import discovery, guard, host, payload

DISCOVER_AGE, HANDOFF_AGE = 300, 60
SEND_AGE = 300
PROBE_TIMEOUT = 10
_CANDIDATE = {"targetRef", "stream", "groupId", "projectId", "threadId", "link"}
_ORIGIN_HEAD = "refs/remotes/origin/"


def _source(args):
    """Repo A's active group."""
    require(is_text(args.request_id), "--request-id is empty")
    require(args.user_trigger is None or is_text(args.user_trigger), "--user-trigger is empty")
    return require_active_group(find_group(".", group_id=args.group, strict=True), args.group)


def _confirmation(args, source, route, target):
    return guard.confirmation(".", source, route=route, target=target, request=args.request_id,
                              trigger=args.user_trigger)


def _call(tool, environment=LOCAL, **args):
    return {"tool": tool, "args": {**args, **({} if environment == LOCAL else {"environmentId": environment})}}


def _workspace(branch, origin=True):
    return {"type": "worktree", "baseRef": f"origin/{branch}" if origin else branch, "startFromOrigin": origin}


def _handoff_id(source, args, target):
    return guard.request_id("xh-", source["groupId"], args.request_id, target)


# ---- read-only commands ----
def resolve(args):
    return host.Selection(args).resolve()


def discover(args):
    require(args.branch is not None or args.stream is None, "--stream requires --branch")
    slot = canonicalize_slot(target_ref=args.branch, stream=args.stream) if args.branch is not None else None
    if slot and args.stream is None:
        slot["stream"] = None
    selected = resolve(args)
    if selected["outcome"] != "local":
        return selected
    return discovery.discover(selected, slot, host.Reads(args.read, DISCOVER_AGE))


# ---- handoff ----
def handoff(args):
    return _named_handoff(args) if args.named_thread is not None else _group_handoff(args)


def _group_handoff(args):
    require(args.projects and args.candidate, "handoff needs --projects and --candidate, or --named-thread")
    require(any(value is not None for value in (args.project, args.path, args.name)),
            "one of the arguments --project --path --name is required")
    brief, candidate = payload.read(args.brief, "--brief", payload.BRIEF), host.load(args.candidate, "--candidate")
    require(isinstance(candidate, dict) and candidate.keys() == _CANDIDATE
            and all(isinstance(value, str) and (value.strip() or name == "stream") for name, value in candidate.items()),
            "--candidate is not one unchanged row of discover")
    source, selected = _source(args), resolve(args)
    if selected["outcome"] != "local":
        return selected
    target = {"form": "existing", "groupId": candidate["groupId"], "targetRef": candidate["targetRef"],
              "stream": candidate["stream"], "leadThreadId": candidate["threadId"]}
    question = _confirmation(args, source, "handoff", payload.target_lines(target))
    if question:
        return question
    handoff_id = _handoff_id(source, args, target)
    repository = discovery.load_target(selected)
    index = Index([discovery.load("."), repository])
    group = repository.find(candidate["groupId"])
    reason, link = _changed(group, candidate), None
    if reason is None:
        state, reason, link = discovery.judge(group, index, host.Reads(args.read, HANDOFF_AGE), selected["projects"])
        if state == discovery.MISSING:
            return host.evidence_required({candidate["threadId"]: reason})
    if reason:
        return {"outcome": "target_changed", "reason": reason, "handoffId": handoff_id}
    return _send(source, target, brief, handoff_id, {**candidate, "link": link})


def _changed(group, candidate):
    if group is None or group["status"] != "active":
        return "group_closed"
    if (group["targetRef"], group.get("stream") or "") != (candidate["targetRef"], candidate["stream"]):
        return "slot_changed"
    return None if group["leadThreadId"] == candidate["threadId"] else "lead_changed"


def _named_handoff(args):
    """A thread that the user named. It opens no path of Repo B and claims no discovery."""
    given = (args.projects, args.project, args.path, args.name, args.candidate, *args.linked_projects)
    require(all(value is None for value in given), "--named-thread takes no project selection and no --candidate")
    brief, source, thread = payload.read(args.brief, "--brief", payload.BRIEF), _source(args), args.named_thread
    this_machine, linked = host.environment_links(args.environment_links)
    here = args.environment in (None, LOCAL, this_machine, source.get("environment"))
    environment = LOCAL if here else args.environment
    require(is_text(thread) and is_text(environment), "--named-thread or --environment is empty")
    require(here or linked is None or environment in linked, f"environment {environment} is not linked")
    target = {"form": "named", "threadId": thread, "environmentId": environment}
    question = _confirmation(args, source, "handoff", payload.target_lines(target))
    if question:
        return question
    reads, handoff_id = host.Reads(args.read, HANDOFF_AGE), _handoff_id(source, args, target)
    missing = reads.missing(thread)
    row = None if missing else reads.thread(thread)
    reason = None if missing else host.inactive(row) or ("subagent" if is_subagent(row) else None)
    if reason:
        return {"outcome": "target_changed", "reason": reason, "handoffId": handoff_id}
    if missing or not is_text(row.get("link")):
        return host.evidence_required({thread: missing or "link"}, environment)
    shown = {"threadId": thread, "environmentId": environment, "projectId": row["projectId"], "link": row["link"]}
    return {**_send(source, target, brief, handoff_id, shown, environment), "targetSource": "user_named"}


def _send(source, target, brief, handoff_id, shown, environment=LOCAL):
    return {"outcome": "ready", "handoffId": handoff_id, "target": shown, "hostCall": _call(
        "t3_thread_send", environment, threadId=shown["threadId"], mode="queue",
        clientRequestId=handoff_id.replace("xh-", "xrepo-send-", 1),
        message=payload.handoff(handoff_id, source, target, brief))}


# ---- new coordinator ----
def _git(cwd, *args, timeout=30, **env):
    """(exit code, stdout), or (None, "") after the timeout. Nothing can ask for a password."""
    clean = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    process = subprocess.Popen(["git", *args], cwd=cwd, env={**clean, "LC_ALL": "C", **env}, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
    try:
        output = process.communicate(timeout=timeout)[0]
        return process.returncode, output
    except subprocess.TimeoutExpired:
        # The transport is a child of Git and would keep the pipe open.
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        return None, ""


def _branch(ref, prefix):
    try:
        return normalize_target_ref("refs/heads/" + ref[len(prefix):])[11:] if ref.startswith(prefix) else None
    except ValueError:
        return None


def judge_heads(local, remote):
    """The outcome of the cached and the remote default branch. `remote` is None when `origin` did not answer."""
    if remote is None:
        return {"outcome": "origin_unreachable", "suggested": local}
    if len(remote) != 1 or remote[0] is None:
        return {"outcome": "remote_head_missing", "suggested": local}
    if local is None:
        return {"outcome": "local_head_missing", "suggested": remote[0]}
    if local != remote[0]:
        return {"outcome": "head_stale", "local": local, "remote": remote[0]}
    return {"outcome": "resolved", "branch": local}


def default_branch(args):
    selected = resolve(args)
    return selected if selected["outcome"] != "local" else probe_default(selected["projects"][0]["workspaceRoot"])


def probe_default(cwd):
    """The outcome of the default branch of the repository at `cwd`."""
    if not _has_origin(cwd):
        return {"outcome": "origin_missing"}
    local = _branch(_git(cwd, "symbolic-ref", "--quiet", _ORIGIN_HEAD + "HEAD")[1].strip(), _ORIGIN_HEAD)
    ssh = os.environ.get("GIT_SSH_COMMAND") or _git(cwd, "config", "--get", "core.sshCommand")[1].strip() or "ssh"
    code, output = _git(cwd, "-c", "credential.interactive=false", "ls-remote", "--symref", "origin", "HEAD",
                        timeout=PROBE_TIMEOUT, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="true", SSH_ASKPASS="true",
                        SSH_ASKPASS_REQUIRE="never", GCM_INTERACTIVE="never", GIT_SSH_COMMAND=ssh + " -o BatchMode=yes")
    named = [line[5:].partition("\t") for line in output.splitlines() if line.startswith("ref: ")]
    return judge_heads(local, None if code != 0 else [
        _branch(ref, "refs/heads/") for ref, _tab, name in named if name == "HEAD"])


def _has_origin(cwd):
    code = _git(cwd, "config", "--get", "remote.origin.url")[0]
    require(code in (0, 1), "cannot read the remotes of Repo B")
    return code == 0


def _one_project(selected):
    """The outcome that asks for one project of the repository, or None."""
    if selected["projectId"] is not None:
        return None
    return host.ambiguous([(LOCAL, row) for row in selected["projects"]])


def _handoff_model(workspace):
    """The saved HANDOFF role of Repo B, or None. The caller's thread and task are no scope of Repo B."""
    env = {key: value for key, value in os.environ.items() if not key.startswith(("T3_MODEL_", "GIT_"))}
    process = subprocess.run([sys.executable, "-B", str(ROOT / "model-settings/panel.py"), "handoff", "--repo", workspace],
                             cwd=workspace, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    require(process.returncode == 0, "cannot read the HANDOFF model settings of Repo B: " + process.stderr.strip()[:300])
    return parse_model(process.stdout)


def parse_model(output):
    if not output.strip():
        return None
    fields = output.rstrip("\n").split("\t")
    require(len(fields) == 3, "unexpected HANDOFF model settings")
    selection = {"instanceId": fields[0], "model": fields[1]}
    if fields[2]:
        key, _, value = fields[2].partition("=")
        selection["options"] = {key: value}
    guard.check_model(selection)
    return selection


def slot_holder(groups, target_ref, stream):
    """The active group in exactly this slot, or None."""
    return next((group for group in groups if discovery.in_slot(group, target_ref, stream)), None)


def unshown_groups(groups, shown):
    """The IDs of the active groups that the user has not seen."""
    return [group["groupId"] for group in groups if group["groupId"] not in shown]


def launch_call(project, branch, stream, model, request, message, *, origin=True):
    """The host call that starts a coordinator. Without `origin` it starts from the local branch."""
    return _call("t3_thread_launch", projectId=project,
                 title=f"Coordinator {branch}" + (f" / {stream}" if stream else ""),
                 workspaceStrategy=_workspace(branch, origin), **({"modelSelection": model} if model else {}),
                 clientRequestId=request, message=message)


def launch(args):
    brief, source = payload.read(args.brief, "--brief", payload.BRIEF), _source(args)
    slot = canonicalize_slot(target_ref=args.branch, stream=args.stream)
    branch, stream = slot["targetRef"].removeprefix("refs/heads/"), slot["stream"]
    selected = resolve(args)
    if selected["outcome"] != "local":
        return selected
    question = _one_project(selected)
    target = {"form": "new", "projectId": selected["projectId"], "targetRef": slot["targetRef"], "stream": stream}
    question = question or _confirmation(args, source, "launch", payload.target_lines(target))
    if question:
        return question
    groups = discovery.active_groups(discovery.load_target(selected))
    held = slot_holder(groups, slot["targetRef"], stream)
    if held:
        return {"outcome": "slot_occupied", "groupId": held["groupId"], "targetRef": held["targetRef"],
                "stream": held.get("stream") or "", "threadId": held["leadThreadId"], "link": discovery.lead_link(held)}
    unshown = unshown_groups(groups, args.shown_group)
    if unshown:
        return {"outcome": "groups_changed", "activeGroups": [group["groupId"] for group in groups], "unshown": unshown}
    model, handoff_id = _handoff_model(selected["workspaceRoot"]), _handoff_id(source, args, target)
    message = "/t3-branch-coordinator\n\n" + payload.handoff(handoff_id, source, target, brief)
    request = guard.request_id("xrepo-launch-", source["groupId"], args.request_id, target, message)
    return {"outcome": "ready", "handoffId": handoff_id, "hostCall": launch_call(
        target["projectId"], branch, stream, model, request, message)}


# ---- direct dispatch ----
def dispatch(args):
    card = payload.read(args.card, "--card", payload.CARD)
    model = host.load(args.model_selection, "--model-selection") if args.model_selection else None
    if args.model_selection:
        guard.check_model(model)
    source, branch = _source(args), normalize_target_ref(args.branch).removeprefix("refs/heads/")
    selected = resolve(args)
    linked = selected["outcome"] == "remote_only" and args.environment == selected["environmentId"]
    if selected["outcome"] != "local" and not linked:
        return selected
    question = None if linked else _one_project(selected)
    if question:
        return question
    target = {"version": 1, "projectId": selected["projectId"], "repository": selected.get("repository"),
              "workspaceRoot": selected["workspaceRoot"], "environmentId": selected.get("environmentId", LOCAL),
              "targetBranch": branch}
    question = _confirmation(args, source, "dispatch", [
        ("Project", target["projectId"]), ("Environment", target["environmentId"]), ("Target branch", branch),
        ("Task", args.task)])
    if question:
        return question
    require(linked or _has_origin(target["workspaceRoot"]), "Repo B has no origin remote; a Worker starts from origin")
    if args.user_trigger is not None:
        target["trigger"] = {"source": "user", "statement": args.user_trigger}
    # The ID covers all input, so the same ID always names the same envelope.
    command_id = guard.request_id("xrepo-", source["groupId"], args.request_id, args.task, target, card, model)
    if ((source.get("commands") or {}).get(command_id) or {}).get("status") == "rejected":
        # `group submit` would only replay the rejected command, and nothing would start.
        return {"outcome": "launch_rejected", "commandId": command_id}
    command = {"version": 1, "groupId": source["groupId"], "targetRef": source["targetRef"], "commandId": command_id,
               "op": "task.launch", "authSource": "user-confirmed",
               "evidenceRef": f"cross-repo request {args.request_id}"[:512], "taskId": args.task,
               "transportMode": guard.REMOTE_LEGACY}
    body = {"crossRepo": target, "launch": {
        "title": card["title"].strip(), "message": payload.worker(source["groupId"], command_id, target, card),
        **({"modelSelection": model} if model else {})}}
    validate("group-command", command)
    guard.check_payload(body, source["groupId"], command_id)
    return {"outcome": "ready", "command": command, "payload": body, "diskChecked": not linked}


# ---- Dispatcher calls ----
def _command(args, ops):
    """(group, command entry, task, frozen target) of a declared command of the current Dispatcher."""
    group = find_group(".", group_id=args.group, strict=True)
    require_active_dispatcher(group, args.group, args.dispatcher, args.epoch)
    entry = (group.get("commands") or {}).get(args.command_id) or {}
    require(entry.get("op") in ops, f"unknown command, or not a {' or '.join(ops)}")
    target = guard.frozen_target(".", group, entry["taskId"])
    require(target is not None, "the task has no cross-repo target")
    return group, entry, group["tasks"][entry["taskId"]], target


def _authorized(args, group, entry, ops):
    return authorize_command(".", group, args.group, args.command_id, allowed_ops=ops, dispatcher_thread=args.dispatcher,
                             epoch=args.epoch, expected_task=entry["taskId"])[1]


def _unsafe_repeat(args, entry):
    """Only the thread that recorded the send intent gets a call, and only for a short time (I-15).

    T3 drops a repeated request ID only within one provider session of the caller. A later turn can have a new session,
    where the same call would start a second Worker or run. The age limit stops most of these. The Dispatcher skill
    forbids a repeat in any later turn.
    """
    require(entry.get("sendIntentAt") and entry.get("sendIntentBy"),
            "record the send intent first with group complete --status dispatched")
    sent = datetime.fromisoformat(entry["sendIntentAt"].removesuffix("Z") + "+00:00")
    if entry["sendIntentBy"] != args.dispatcher or (datetime.now(timezone.utc) - sent).total_seconds() > SEND_AGE:
        return {"outcome": "reconcile_required", "sendIntentBy": entry["sendIntentBy"]}
    return None


def worker_launch(args):
    ops = ("task.launch",)
    group, entry, task, target = _command(args, ops)
    require(task.get("launchCommandId") == args.command_id, "this command no longer owns the launch of its task")
    bound = task.get("workerThreadId")
    if not bound or entry.get("status") not in TERMINAL_COMMAND_STATUSES:
        frozen = _authorized(args, group, entry, ops)
    if bound:
        return {"outcome": "already_bound", "workerThreadId": bound}
    refused = _unsafe_repeat(args, entry)
    if refused:
        return refused
    first = frozen["payload"]["launch"]
    return {"outcome": "ready", "hostCall": _call(
        "t3_thread_launch", target["environmentId"], projectId=target["projectId"], title=first["title"],
        message=first["message"], workspaceStrategy=_workspace(target["targetBranch"]),
        clientRequestId=guard.launch_request_id(args.group, args.command_id), notifyOnCompletion=True,
        **({"modelSelection": first["modelSelection"]} if "modelSelection" in first else {}))}


def worker_send(args):
    group, entry, task, target = _command(args, guard.DELIVERED)
    command = _authorized(args, group, entry, guard.DELIVERED)["command"]
    refused = _unsafe_repeat(args, entry)
    if refused:
        return refused
    require(guard.is_live(task), "the cross-repo task is not live")
    text = command["choice"] if command["op"] == "task.resolve" else command["summary"]
    return {"outcome": "ready", "hostCall": _call(
        "t3_thread_send", target["environmentId"], threadId=task["workerThreadId"], mode="queue",
        clientRequestId=guard.request_id("xrepo-worker-send-", args.group, args.command_id),
        message=f"{guard.marker(args.group, args.command_id)}\n{text}")}


COMMANDS = {"resolve": resolve, "discover": discover, "handoff": handoff, "default-branch": default_branch,
            "launch": launch, "dispatch": dispatch, "worker-launch": worker_launch, "worker-send": worker_send}
