"""Read-only facts of the flow and group records that own the requests. No registry lock is held here (I-5).

A record is replaced atomically, so a reading without its lock is whole. It proves only what can no longer change: a
terminal event, a committed request, a rejected command, a closed group. That something was *not* sent is proven only
under the lock of the record.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path

from communication.contracts import decode, digest
from communication.group_store import (
    CLOSED_TASK_STATUSES, TERMINAL_COMMAND_STATUSES, group_slot_key, lock_rank_guard, wait_flock,
)

FLOWS, GROUPS = "t3-flow-v1", "t3-project-groups-v1/groups"
LOCK_SECONDS = 0.2
GONE, UNREADABLE = "gone", "unreadable"
READ_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError)


def project_key(common):
    # Matches communication/state.py, which starts Git to find the same folder.
    return hashlib.sha256(json.dumps(common).encode()).hexdigest()


def project_name(common):
    path = Path(common)
    return path.parent.name if path.name == ".git" else path.name


def of_flow(common, coordinator, task, environment, group=None):
    return {"common": str(common), "scope": coordinator, "taskId": task, "environment": environment or "local",
            "groupId": group["groupId"] if group else None,
            "slot": group_slot_key(group["targetRef"], group.get("stream")) if group else None}


def of_group(common, group, task):
    return of_flow(common, group["groupScopeId"], task, group.get("environment"), group)


def flow_path(origin):
    return Path(origin["common"]) / FLOWS / (digest([origin["scope"], origin["taskId"]]) + ".json")


def group_path(origin):
    return Path(origin["common"]) / GROUPS / (origin["slot"] + ".json")


def _read(path):
    if path.is_symlink() or not path.parent.is_dir():
        return UNREADABLE
    try:
        data = decode(path.read_bytes())
    except FileNotFoundError:
        return GONE
    except READ_ERRORS:
        return UNREADABLE
    return data if isinstance(data, dict) else UNREADABLE


def flow(origin):
    """The flow record, GONE without one, or UNREADABLE."""
    data = _read(flow_path(origin))
    if isinstance(data, dict) and (data.get("task"), data.get("coordinator")) != (origin["taskId"], origin["scope"]):
        return UNREADABLE
    return data


def group(origin):
    """The group record, GONE when another group has its slot, or UNREADABLE."""
    data = _read(group_path(origin))
    return GONE if isinstance(data, dict) and data.get("groupId") != origin["groupId"] else data


@contextmanager
def held(path, kind):
    """Yield whether this process holds the lock of a record. It never waits long and creates no file."""
    with lock_rank_guard(kind):
        try:
            fd = os.open(path.with_suffix(".lock"), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            # Every writer creates the lock before it reserves, so without one the scope cannot be judged.
            yield False
            return
        with os.fdopen(fd, "rb") as handle:
            try:
                wait_flock(handle, kind, write=False, timeout=LOCK_SECONDS)
            except ValueError:
                yield False
                return
            yield True


def locked_flow(origin):
    """(record, whether it was read under its lock)"""
    with held(flow_path(origin), "task") as is_held:
        return flow(origin), is_held


def locked_group(origin):
    with held(group_path(origin), "group") as is_held:
        return group(origin), is_held


# ---- predicates ----
def is_open(record):
    return isinstance(record, dict) and record.get("status", "active") == "active"


def is_over(record):
    """Whether a group is closed or gone. An unreadable one says nothing."""
    return record == GONE or isinstance(record, dict) and not is_open(record)


def task(record, task_id):
    return (record.get("tasks") or {}).get(task_id) or {} if isinstance(record, dict) else {}


def command(record, command_id):
    return (record.get("commands") or {}).get(command_id) or {} if isinstance(record, dict) else {}


def is_task_closed(record, task_id):
    entry = task(record, task_id)
    return entry.get("status") in CLOSED_TASK_STATUSES or bool((entry.get("cleanupIntent") or {}).get("settled"))


def is_command_over(record, command_id):
    return command(record, command_id).get("status") in TERMINAL_COMMAND_STATUSES


def has_ended(record, request):
    """The release predicate of `local-v2` and v1: this exact request has a committed terminal result (I-8)."""
    if not isinstance(record, dict) or not request:
        return False
    if any(isinstance(row, dict) and row.get("request") == request for row in record.get("history") or []):
        return True
    return (record.get("command") or {}).get("request") == request and bool(record.get("event"))


def holds(record, request):
    """Whether the committed record has this request in flight, so its payload may have been sent."""
    return (isinstance(record, dict) and (record.get("command") or {}).get("request") == request
            and not record.get("event"))
