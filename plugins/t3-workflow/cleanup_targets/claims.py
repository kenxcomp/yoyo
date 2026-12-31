"""Who else owns a worktree or a branch: the task groups, their Coordinators and the confirmed retirements of this
repository."""
from concurrent.futures import ThreadPoolExecutor
import os
import time

from communication.contracts import require
from communication.group_store import ensure_private_dir, read_private_json
from inquiry import probe
from retirement import ledger
from sidebar import records

from .facts import HEADS

PASSES = 3                              # of the host reads, because a group can start during them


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


def leads(repository):
    """The Coordinator thread of every active group."""
    return sorted({group["leadThreadId"] for group in repository.groups if _is_active(group)})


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


# ---- the active Coordinators ----
class Coordinators:
    """Where the active Coordinators of a repository work: the one lookup of every plan and before every deletion.

    An idle Coordinator is in no listing of active threads and can have no process, so no other check finds it. An entry
    names only its own exemption and its policy.

    `invoking` is the thread that works in the target itself, so its own group needs no host read. `without` has its checkout
    bound by the entry, and `also` counts without an active group. When an answer `is_required`, a Coordinator without one
    keeps every target. Otherwise only an answer protects."""

    def __init__(self, main, *, invoking=None, without=None, also=None, is_required=False):
        self.main, self.invoking, self.without, self.also = main, invoking, without, also
        self.is_required = is_required

    def _names(self):
        """Read each time, because a group can start at any moment."""
        found = {*leads(load(self.main)), self.also} - {self.without, None}
        return [self.invoking] if self.invoking in found else sorted(found)

    def _asked(self):
        return [name for name in self._names() if name != self.invoking]

    @property
    def evidence(self):
        """The threads whose host reads the entry has to have."""
        return tuple(self._asked()) if self.is_required else ()

    def ask(self, read, *, timestamps=None):
        """{name: thread, or None for a deleted one} of all that answer. `read` returns (whether it is known, the thread).

        Each pass queries newly discovered leads concurrently and records each answer's completion timestamp when
        `timestamps` is provided. A group can start during these reads, so the names are compared again.
        """
        answers, asked = {}, set()
        for _pass in range(PASSES):
            new = [name for name in self._asked() if name not in asked]
            if not new:
                break
            asked.update(new)
            if len(new) == 1:
                name = new[0]
                is_known, thread = read(name)
                if is_known:
                    answers[name] = thread
                    if timestamps is not None:
                        timestamps[name] = time.monotonic()
            else:
                def look(lead_name):
                    found = read(lead_name)
                    return lead_name, found, time.monotonic()

                with ThreadPoolExecutor(max_workers=len(new)) as pool:
                    for name, (is_known, thread), finished_at in [f.result() for f in [pool.submit(look, n) for n in new]]:
                        if is_known:
                            answers[name] = thread
                            if timestamps is not None:
                                timestamps[name] = finished_at
        return answers

    def judge(self, path, answers):
        """(the folders in which the Coordinators of now work, those whose missing answer keeps the targets)."""
        names = self._names()
        if self.invoking in names:
            return (path,), ()
        folders = [answers[name]["worktreePath"] for name in names if answers.get(name)]
        silent = [name for name in names if name not in answers] if self.is_required else ()
        return tuple(filter(None, folders)), tuple(silent)
