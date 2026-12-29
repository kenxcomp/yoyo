"""The resume instruction for whoever sees work while the patrol schedule is paused, missing or in other hands.

Everything here runs after the locks of the command are released, reads only, and never changes the command.
"""
import argparse

from communication.contracts import digest, encode
from communication.group_store import find_group, is_pending_outbox

from . import idle, session
from .session import DAMAGED

LEAD, DISPATCHER, UNKNOWN = "lead", "dispatcher", "unknown"
PREFIX = "patrol-"
SUMMARY = ("The hourly patrol of this project group is paused or not settled while work is open. Run patrol-check of "
           "t3-autonomous-state.sh as the lead now and follow its answer until it says active or idle_paused.")


def _needs_check(group, data):
    return bool(session.operation(data)) or session.has_open_takeover(group, data)


def _is_work(repo, group, data):
    """The group record is enough in most cases. Only without open work in it the other records are read."""
    return idle.has_open_records(group) or idle.scan(repo, group, data, with_sources=False).is_work


def _notification(group, data):
    """A milestone for the lead. Its ID is new once every earlier one for the same need was delivered."""
    found = session.operation(data)
    need = found["id"] if found else "takeover-" + digest(group["leadThreadId"])[:12]
    prefix = f"{PREFIX}{need}-e{group['epoch']}-"
    pending = {(row.get("frozenPayload") or {}).get("notificationId") for row in group.get("outbox") or []
               if is_pending_outbox(row)}
    sent = [name for name in group.get("notifications") or {} if name.startswith(prefix) and name not in pending]
    return {"version": 1, "groupId": group["groupId"], "notificationId": f"{prefix}{len(sent) + 1}", "kind": "milestone",
            "terminal": True, "epoch": group["epoch"], "summary": SUMMARY}


def instruction(repo, group, role, *, names_pull_request=False):
    """The instruction for one role, or None when nothing has to be done.

    Only the check can ask the host for a pull request, so one that the command has just named counts as possible work.
    """
    data = session.enabled(repo, group)
    if not data or not _needs_check(group, data):
        return None
    is_takeover = session.has_open_takeover(group, data)
    if not is_takeover and not names_pull_request and not _is_work(repo, group, data):
        return None
    found = session.operation(data)
    answer = {"operationId": found["id"] if found else None}
    if role == DISPATCHER:
        return {"action": "notify", **answer, "notification": _notification(group, data)}
    command = session.check_command(group["groupId"], group["targetRef"], data["sessionId"],
                                    group["leadThreadId"] if role == LEAD else None)
    if role == LEAD and session.is_settled_pause(data) and not is_takeover:
        return {"action": "resume", **answer, "hostCall": session.resume_call(data),
                "request": session.request("settle", operation_id=found["id"]), "checkCommand": command}
    return {"action": "settle", **answer, "checkCommand": command}


def attach(repo, result, *, group_id, role, names_pull_request=False):
    """Add the key `autonomousPatrol` to the answer of a group command. No error in it reaches the command."""
    try:
        group = find_group(repo, group_id=group_id, strict=False)
        found = instruction(repo, group, role, names_pull_request=names_pull_request) if group else None
    except Exception as exc:
        found = {"action": "unavailable", "reason": " ".join(str(exc).split())[:300] or type(exc).__name__}
    return {**result, "autonomousPatrol": found} if found and isinstance(result, dict) else result


def needs_dispatcher(repo, group_id):
    """Whether a Worker has to wake the Dispatcher, who then tells the lead. An unreadable session counts as yes."""
    try:
        group = find_group(repo, group_id=group_id, strict=False)
        data = session.enabled(repo, group) if group else None
        return bool(data) and _needs_check(group, data)
    except DAMAGED:
        return True


def wake_dispatcher(repo, **wake):
    """The wake that a Worker normally asks for with `--deliver`. Its failure never fails the published result."""
    from communication import transport
    try:
        return transport.deliver_worker_wake(repo, **wake)
    except Exception as exc:
        return {"status": "failed", "delivered": False, "reason": " ".join(str(exc).split())[:300],
                "hostCall": None, "ackCommand": None}


def pointer(argv, repo="."):
    """The lines that the shell commands `queue-pending` and `record-patrol` print. They know no lead."""
    parser = argparse.ArgumentParser(prog="t3-autonomous-patrol pointer")
    parser.add_argument("command", choices=("queue-pending", "record-patrol"))
    for option in ("--group", "--target-ref", "--session"):
        parser.add_argument(option, required=True)
    args = parser.parse_args(argv)
    command = session.check_command(args.group, args.target_ref, args.session)
    if args.command == "record-patrol":
        return ["PATROL_CHECK_COMMAND=" + command]
    group = find_group(repo, group_id=args.group, strict=False)
    data = session.enabled(repo, group) if group else None
    found = session.operation(data) if data else None
    if not found or data["sessionId"] != args.session:
        return []
    return ["PATROL_HINT_JSON=" + encode({"action": "settle", "operationId": found["id"], "checkCommand": command})]
