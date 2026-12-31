"""Who else owns a worktree or a branch: the task groups and the confirmed retirements of this repository."""
import os

from communication.contracts import require
from communication.group_store import ensure_private_dir, read_private_json
from inquiry import probe
from retirement import ledger
from sidebar import records

from . import observe
from .facts import HEADS


def _paths(use):
    return filter(None, (use.task.get("worktreePath"), use.flow.get("worker"), use.intent.get("expectedWorktree")))


def _is_active(group):
    return group.get("status", "active") == "active"


def _is_settled(use):
    """Whether the group has finished with the worktree. A completed task still waits for its settlement, but not in a
    closed group."""
    if use.is_open or use.leftovers():
        return False
    return use.intent.get("settled") is True or not _is_active(use.group)


def _retirements(common):
    """Every active retirement. A damaged ledger raises."""
    folder = common / ledger.DIRECTORY
    if not os.path.lexists(folder):
        return
    ensure_private_dir(folder)
    for name in sorted(os.listdir(folder)):
        if name.endswith(".json"):
            data = read_private_json(folder / name)
            require(isinstance(data, dict) and isinstance(data.get("thread"), str), "damaged ledger")
            data = ledger.load(common, data["thread"])
            if ledger.is_active(data):
                yield data


def unreadable(repository):
    """Why the records of the groups do not tell everything, or None."""
    return f"the workflow record {repository.unreadable[0][0]} is not readable" if repository.unreadable else None


def integrating(repository, branch):
    """The active group that merges its tasks into this branch, or None."""
    return next((group["groupId"] for group in repository.groups
                 if _is_active(group) and group["targetRef"] == HEADS + branch), None)


def is_led(repository, path, thread):
    """Whether this is the checkout of an active Coordinator: the invoking `thread` is one, or the host shows one in it.
    A Coordinator that the host does not show now is not found."""
    leads = {group["leadThreadId"] for group in repository.groups if _is_active(group)}
    if thread in leads:
        return True
    for name in sorted(leads):
        is_known, lead = observe.live_thread(name)
        if is_known and lead and lead["worktreePath"] and probe.is_inside(lead["worktreePath"], path):
            return True
    return False


def running(repository, path, *, task=None, coordinator=None):
    """Why a running workflow owns this worktree, or None. A record that cannot be read may be such a one.

    `task` is one (group ID, task ID) and `coordinator` one thread whose own records do not count."""
    if repository.unreadable:
        return unreadable(repository)
    for use in repository.uses:
        name = use.group["groupId"], use.task_id
        if (name != task and use.group["leadThreadId"] != coordinator and not _is_settled(use)
                and any(probe.is_same(found, path) for found in _paths(use))):
            return f"the task {'/'.join(name)} is not settled"
    for record in repository.orphans:
        if (record.get("worker") and probe.is_same(record["worker"], path) and record.get("event") != "task.completed"
                and record["coordinator"] != coordinator):
            return f"the task {record['task']} has an unfinished flow record"
    try:
        for data in _retirements(repository.common):
            if data["thread"] != coordinator and any(
                    row["worktree"] and probe.is_same(row["worktree"], path)
                    for row in data["plan"]["facts"]["workers"].values()):
                return f"the retirement of {data['thread']} is active"
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError):
        return "a retirement ledger is not readable"
    return None


def load(cwd):
    return records.load_repository(cwd)
