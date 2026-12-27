"""The two bounded release actions, and the locks under which all gates are evaluated a second time."""
from contextlib import ExitStack, contextmanager
import os
import select
import signal
import subprocess
import time

from communication.contracts import require
from communication.group_store import (
    GROUPS_DIR_NAME, ensure_private_dir, lock_rank_guard, read_private_json, wait_flock,
)
from retirement import gitfacts
from sidebar import records
from standing import context

from . import gates, peers, probe, sessions, wire
from .journal import ABORTED, ANSWERED, RECEIVED, RELEASING, leftover

SECONDS = 3
ERRORS = (gates.Missing, ValueError, KeyError, TypeError, OSError, RecursionError, subprocess.SubprocessError)


# ---- the actions ----
def _attach(pid, held):
    """A function that stops exactly the process that has this ID now. Without that process it refuses."""
    try:
        if hasattr(signal, "pidfd_send_signal"):
            descriptor = os.pidfd_open(pid)
            held.callback(os.close, descriptor)
            return lambda: signal.pidfd_send_signal(descriptor, signal.SIGTERM)
        queue = select.kqueue()
        held.callback(queue.close)
        queue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)], 0)
    except OSError:
        queue = None

    def stop():
        # Without an exit event the ID still belongs to the checked process.
        require(queue is not None and not queue.control(None, 1, 0), "the process has ended")
        os.kill(pid, signal.SIGTERM)
    return stop


def _require_same(handle, path, wanted):
    """The path must lead to the open file, and the file must have the recorded content."""
    info, found = os.stat(path, follow_symlinks=False), probe.identity(handle)
    require((info.st_dev, info.st_ino) == (found["device"], found["inode"])
            and all(found[name] == value for name, value in wanted.items()), "the lockfile was replaced")


def _remove(row, renamed, git_directory, budget):
    """Rename the lockfile, check it again and only then delete it. Any failure puts it back."""
    path, content = row["resource"]["id"], {name: value for name, value in row["file"].items() if name != "changed"}
    with probe.open_lockfile(path) as handle:
        require(probe.try_flock(handle) and not os.path.lexists(renamed), "the lockfile is in use")
        _require_same(handle, path, row["file"])
        os.rename(path, renamed)
        try:
            _require_same(handle, renamed, content)
            # Git holds index.lock from before it reads a file until the new index is in place. No later command can
            # find the renamed file, so the file cannot become tracked after these two checks.
            require(not os.path.lexists(git_directory / "index.lock"), "Git is updating its index")
            require(not probe.tracked([path, renamed], row["worktree"], budget), "Git tracks the lockfile")
            os.unlink(renamed)
        except BaseException:
            os.link(renamed, path)      # It never replaces a new file.
            os.unlink(renamed)
            raise


# ---- the locks ----
@contextmanager
def _group_locks(root, state_lock, budget):
    """All group records and one workflow state, shared. Yields the record names and a stack for more handles.

    This is one rank step like `standing.context.active_groups_lock`, which starts Git and has a fixed wait.
    """
    with ExitStack() as held:
        def take(path, kind, timeout):
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            held.callback(os.close, descriptor)
            wait_flock(descriptor, kind, write=False, timeout=timeout)

        with lock_rank_guard("repo_groups"):
            take(root / "groups.lock", "repo_groups", budget.left())
            names = sorted(name for name in os.listdir(root / "groups") if name.endswith(".json"))
            with lock_rank_guard("group"):
                for name in names:
                    take(root / "groups" / f"{name[:-5]}.lock", "group", budget.left())
                take(state_lock, "workflow state", 0)
                yield names, held


def _reload(before, names, budget):
    """The group and flow records as they are under the locks. `records.load_repository` would start Git."""
    found, flows = records.Repository(before.cwd, before.common), before.common / records.FLOW_DIR_NAME

    def load(path, check):
        budget.left()
        data = read_private_json(path)
        check(data, path)
        return data
    found.groups = [load(before.common / GROUPS_DIR_NAME / "groups" / name, records._check_group) for name in names]
    # A repository with only legacy tasks has no such directory.
    stored = sorted(os.listdir(ensure_private_dir(flows))) if records._present(flows) else []
    found.flows = [(name, load(flows / name, records._check_flow)) for name in stored if name.endswith(".json")]
    records._join_flows(found)
    found.envelopes = before.envelopes
    return found


# ---- the release ----
def _decide_and_act(case, record, evidence, budget, checkouts, ctx):
    """The second verdict. When its status is None, the action was done."""
    row, common = record["attempt"]["registration"], case.repository.common
    directory = gitfacts.git_directory(row["worktree"], common)
    task = next(use for use in case.repository.uses if use.group is case.group and use.task_id == row["taskId"])
    state_lock = gitfacts.git_directory(peers.worktree_of(task), common) / "t3-workflow-state.lock"
    with _group_locks(common / GROUPS_DIR_NAME, state_lock, budget) as (names, held):
        repository = _reload(case.repository, names, budget)
        group = repository.find(case.group["groupId"])
        require(group is not None and group["status"] == "active" and peers.peer(group) == peers.peer(case.group)
                and sessions.covered(ctx, group, record["audit"]), "the owner changed")
        stop = _attach(row["holder"]["pid"], held) if row["resource"]["kind"] == wire.PORT else None
        facts = gates.gather(repository, group, row["resource"], checkouts, evidence, budget, True)
        verdict = gates.evaluate(facts)
        if verdict[0] is None:
            require(facts.registration == row and all(
                (item["groupId"], command) in repository.envelopes for item in repository.groups
                for command, _data in records.open_commands(item)), "the records changed")
            require(time.time() <= wire.moment(case.data["deadline"]), "the deadline has passed")
            budget.left()
            ACTIONS[row["resource"]["kind"]](row, record["attempt"]["renamed"], directory, budget, stop)
        return verdict


ACTIONS = {wire.PORT: lambda row, renamed, directory, budget, stop: stop(),
           wire.LOCKFILE: lambda row, renamed, directory, budget, stop: _remove(row, renamed, directory, budget)}


def _observe(resource):
    """The state of the resource, at the latest when the time for the holder's end is over."""
    end = time.monotonic() + SECONDS
    while True:
        state = probe.state(resource, probe.Budget(SECONDS))
        if state == probe.FREE or time.monotonic() > end:
            return state
        time.sleep(0.1)


def release(case, record, facts, evidence, first):
    """(state, status, reason, evidence) of the one attempt. The caller holds the `received` lock."""
    row = facts.registration
    renamed = f"{row['resource']['id']}.{case.name}" if row["file"] else None
    record = {**record, "state": RELEASING, "attempt": {
        "registration": row, "gates": first["gates"], "renamed": renamed}}
    case.store.write(RECEIVED, case.name, record)
    budget = None
    try:
        checkouts, ctx = tuple(gitfacts.worktrees(".")), context.resolve(".")
        budget = probe.Budget(SECONDS)
        status, reason, shown = _decide_and_act(case, record, evidence, budget, checkouts, ctx)
    except ERRORS:
        late = budget and budget.end <= time.monotonic()
        # A new file can have taken the path before the renamed one was put back.
        return ABORTED, gates.DECLINED, "time_budget" if late else "changed_during_release", {
            **first, "leftover": leftover(record)}
    if status:
        return ABORTED, status, reason, shown
    state = _observe(row["resource"])
    shown.update(holderBefore=row["holder"], stateAfter=state, taskId=row["taskId"],
                 auditId=record["audit"] and record["audit"]["decisionId"])
    done = state == probe.FREE
    return ANSWERED, "released" if done else gates.DECLINED, None if done else "release_failed", shown
