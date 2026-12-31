"""Who uses a worktree now: the processes of this user, and the active threads of the host."""
import os
import time

from inquiry import probe

from .facts import Unreadable

WAIT_SECONDS, POLL_SECONDS = 30, 1
PROBE_SECONDS = 20


def _inside(path, exempt_self):
    budget = probe.Budget(PROBE_SECONDS)
    table = probe.processes(budget)
    # Its ancestors started this run, and its descendants are the readers of this very check.
    own = probe._family(os.getpid(), table) if exempt_self else set()
    return [table[pid] for pid, folder in sorted(probe.working_directories(budget, table).items())
            if pid in table and pid not in own and probe.is_inside(folder, path)]


def processes(path, *, exempt_self=False, deadline=None):
    """`<pid> <program>` of each process that works inside. After an archive one can live on for a moment, so this waits
    until `deadline`, a time of the monotonic clock."""
    while True:
        try:
            found = _inside(path, exempt_self)
        except (probe.Unverifiable, probe.OutOfTime, KeyError) as exc:
            raise Unreadable(f"the processes are not visible: {exc}") from None
        if not found or deadline is None or time.monotonic() >= deadline:
            return [f"{item.pid} {item.program}" for item in found]
        time.sleep(POLL_SECONDS)


def threads(path, reads):
    """The threads among these host reads that are attached to the worktree. `reads` is {thread ID: thread or None}."""
    return sorted(name for name, thread in reads.items()
                  if thread and thread["worktreePath"] and probe.is_inside(thread["worktreePath"], path))
