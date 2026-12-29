"""The commands around an inquiry: `register`, `status` and `audit`."""
import os
import time

from communication.contracts import require
from crossrepo import discovery
from retirement import gitfacts
from sidebar.records import common_directory

from . import peers, probe, sessions, wire
from .journal import OWNED, RECEIVED, RELEASING, SENT, Journal, leftover


# ---- register ----
def _open_task(repository, root):
    """The one open task of an active group that has this worktree, or None."""
    found = [use for use in repository.uses if use.is_open and use.group["status"] == "active" and any(
        probe.is_one(root, path) for path in (peers.worktree_of(use), *peers.children_of(peers.workflow_state(use))))]
    return found[0] if len(found) == 1 else None


def _check_holder(resource, seen, root, task, budget):
    """Refuse a holder that this worktree cannot have started."""
    holder, port = seen.holder, resource["kind"] == wire.PORT
    require(holder is not None and holder.user == os.getuid(), "no single live process of this user holds the resource")
    folder = seen.directory if port else os.path.dirname(resource["id"])
    require(folder and probe.is_inside(folder, root) and probe.is_one(
        gitfacts.git_line(folder, "rev-parse", "--show-toplevel"), root), "the holder is not in this worktree")
    if port:
        require(seen.ports == {resource["id"]}, "the process listens on another port too")
        require(task is None or holder.start >= int(wire.moment(task.entry["createdAt"])),
                "the process is older than the task")
    else:
        require(not seen.locked, "a process holds a flock on the lockfile")
        # A version or data file can hold a number that is a process ID by chance.
        require(seen.file["changed"] // 10 ** 9 + 1 >= holder.start, "the file is older than the process that it names")
        require(not probe.tracked([resource["id"]], root, budget), "Git tracks the lockfile")


def register(args):
    root = os.path.realpath(gitfacts.git_line(".", "rev-parse", "--show-toplevel"))
    require(args.reason is None or wire.is_text(args.reason), "invalid reason")
    name = os.path.join(os.getcwd(), args.id) if args.kind == wire.LOCKFILE else args.id
    resource, repository = wire.canonical(args.kind, name), discovery.load(".")
    store, budget = Journal(repository.common), probe.Budget(peers.PROBE_SECONDS)
    with store.lock(RECEIVED):
        seen = probe.look(resource, budget)
        stored = store.owned(resource, seen)
        if args.lifetime == "keep" and stored and stored["worktree"] == root and probe.fits(stored, seen):
            record = {**stored, "lifetime": "keep", "reason": args.reason}
        else:
            task = _open_task(repository, root) if root != next(iter(gitfacts.worktrees("."))) else None
            if seen:
                _check_holder(resource, seen, root, task, budget)
            record = {"version": 1, "resource": resource, "lifetime": args.lifetime, "reason": args.reason,
                      "holder": seen and seen.holder.shown(), "file": seen and seen.file, "worktree": root,
                      "groupId": task and task.group["groupId"], "taskId": task and task.task_id,
                      "registeredAt": wire.iso(time.time())}
        store.write(OWNED, wire.key(record["resource"]), record)
    return {"outcome": "registered", **{name: record[name] for name in (
        "resource", "lifetime", "holder", "groupId", "taskId")}}


# ---- status and audit ----
def _rows(store, group_id, inquiry=None):
    """(folder, record name, record) of the inquiries of one group, or of all."""
    for folder in (SENT, RECEIVED):
        for row in store.rows(folder):
            group = (row["source"] if folder == SENT else row["envelope"]["target"])["groupId"]
            if group_id in (None, group) and inquiry in (None, row["inquiryId"]):
                yield folder, sessions.name_of(folder, row), row


def status(args):
    require((args.lead is None) == (args.group is None), "--lead and --group belong together")
    common = common_directory(".")
    require(common is not None, "run this command from a checkout of the caller's repository")
    found = {"outcome": "status", SENT: [], RECEIVED: [], "interrupted": [], "auditPending": []}
    for folder, _name, row in _rows(Journal(common), args.group, args.inquiry):
        shown = {name: row[name] for name in ("inquiryId", "state")}
        found[folder].append({**shown, "outcome": sessions.outcome_of(folder, row),
                              **({"eventId": row["eventId"]} if folder == SENT else {})})
        if row["state"] == RELEASING:
            found["interrupted"].append({**shown, "resource": row["envelope"]["resource"], "leftover": leftover(row)})
        if sessions.is_pending(folder, row):
            found["auditPending"].append({**shown, "sessionId": row["audit"]["sessionId"]})
    return found


def audit(args):
    repository, group = peers.own_group(args)
    store, counts = Journal(repository.common), {"written": 0, "closed": 0, "pending": 0}
    for folder, name, row in list(_rows(store, group["groupId"])):
        if sessions.is_pending(folder, row):
            counts[sessions.conclude(store, folder, name, ".", group["leadThreadId"]) or "pending"] += 1
    return {"outcome": "audited", **counts}
