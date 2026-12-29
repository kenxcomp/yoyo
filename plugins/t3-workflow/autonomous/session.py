"""The session record of a grouped autonomous session, as the patrol commands read and change it.

Optional fields carry the pause of the schedule. A record without them means an active patrol, and no read adds them.
"""
import os
from pathlib import Path
import re
import shlex
import subprocess

from communication.contracts import ROOT, require
from communication.group_store import atomic_write_json, autonomous_group_paths, now_iso, read_private_json

ACTIVE, IDLE_PAUSED = "active", "idle_paused"
PAUSE, REBIND = "pause", "rebind"
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
# Everything that a damaged record can raise while it is read or interpreted.
DAMAGED = (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError, subprocess.SubprocessError)


def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def is_count(value):
    return type(value) is int and value >= 0


def collection(owner, name, kind):
    """A list or object of a record. Only an absent one is empty: `false` or `""` in its place is damage."""
    rows = owner.get(name, kind())
    require(isinstance(rows, kind), f"damaged field {name}")
    return rows


def reason(code, dimension=None, subject=None):
    return {"code": code, "dimension": dimension, "id": subject}


def _is_operation(value):
    return (isinstance(value, dict) and is_text(value.get("id")) and value.get("kind") in (PAUSE, REBIND)
            and is_text(value.get("issuedAt")) and is_count(value.get("transfers")))


def load(path):
    """The checked record, or None without a file."""
    if not os.path.lexists(path):
        return None
    data = read_private_json(path)
    schedule = data.get("schedule") if isinstance(data, dict) else None
    require(isinstance(schedule, dict) and data.get("schemaVersion") == 1 and isinstance(data.get("enabled"), bool)
            and is_text(data.get("sessionId")) and isinstance(schedule.get("scheduledTaskId"), str)
            and is_count(schedule.get("transfers", 0)) and data.get("patrolState", ACTIVE) in (ACTIVE, IDLE_PAUSED)
            and ("patrolOperation" not in data or _is_operation(data["patrolOperation"]))
            and isinstance(data.get("idleHeartbeats", []), list),
            f"the session record {path.name} is damaged; inspect it before you continue")
    return data


def belongs(data, group):
    return data.get("groupId") == group["groupId"] and data.get("targetRef") == group["targetRef"]


def enabled(repo, group):
    """The enabled session of this active group, or None. Read without a lock."""
    if group.get("status", "active") != "active":
        return None
    data = load(autonomous_group_paths(repo, group["groupId"], group["targetRef"])[0])
    return data if data and data["enabled"] and belongs(data, group) else None


def select(path, group, session_id):
    """The enabled session that the caller named. Everything else is refused."""
    data = load(path)
    require(data is not None, "this group has no autonomous session; run enable first")
    require(belongs(data, group), "the session belongs to another group or target; check the identity options")
    require(data["sessionId"] == session_id, "the session was replaced; read the current one with status")
    require(data["enabled"], "autonomous mode is off for this session")
    return data


def save(path, data):
    data["updatedAt"] = now_iso()
    atomic_write_json(path, data)


# ---- derived facts ----
def patrol_state(data):
    return data.get("patrolState", ACTIVE)


def operation(data):
    return data.get("patrolOperation")


def is_settled_pause(data):
    found = operation(data)
    return bool(found) and found["kind"] == PAUSE and patrol_state(data) == IDLE_PAUSED


def takeovers(group):
    """The number of ownership changes so far. The list only grows, so the number names one ownership period."""
    return len(group.get("previousLeads") or [])


def _settled_transfers(group, data):
    """The ownership changes that need no takeover: the ones seen by a check, and the ones before the session began.

    A lead that was replaced earlier never owned this session. Without two clear times the change counts as later.
    """
    began, earlier = data.get("enabledAt"), 0
    for row in group.get("previousLeads") or []:
        replaced = row.get("replacedAt") if isinstance(row, dict) else None
        if not all(isinstance(value, str) and TIME.fullmatch(value) for value in (began, replaced)) or replaced >= began:
            break
        earlier += 1
    return max(earlier, data["schedule"].get("transfers", 0))


def has_open_takeover(group, data):
    """Whether the schedule was not yet seen with the current lead since the last change of ownership."""
    return takeovers(group) > _settled_transfers(group, data)


def former_leads(group, data):
    """The threads whose turns can still create or change a schedule of this session."""
    rows = (group.get("previousLeads") or [])[_settled_transfers(group, data):]
    found = [row.get("threadId") if isinstance(row, dict) else None for row in rows]
    require(all(map(is_text, found)), "the group record names a previous lead without a thread ID")
    return [thread for thread in dict.fromkeys(found) if thread != group["leadThreadId"]]


def check_command(group_id, target_ref, session_id, lead=None):
    """The shell command of the next check. Without a verified lead the caller adds its own thread ID."""
    script = Path(ROOT) / "scripts/t3-autonomous-state.sh"
    words = ["bash", str(script), "patrol-check", "--group", group_id, "--target-ref", target_ref,
             "--session", session_id, *(["--lead", lead] if lead else [])]
    return " ".join(map(shlex.quote, words))


def resume_call(data):
    return {"tool": "schedule_task", "args": {"scheduledTaskId": data["schedule"]["scheduledTaskId"], "enabled": True}}


def request(purpose, *, snapshot=None, operation_id=None):
    return {"purpose": purpose, "issuedAt": now_iso(), "snapshot": snapshot, "operationId": operation_id}
