"""Ownership proof for a recorded managed run, and the one verified group signal.

Contract stub: nothing can be proven, so nothing is ever signalled.
"""
from collections import namedtuple

OWNED_LIVE, PROVEN_GONE, UNKNOWN = "owned-live", "proven-gone", "unknown"

# One process of a snapshot. `stat` is the state column of ps.
Process = namedtuple("Process", "ppid pgid uid stat")

# `status` is OWNED_LIVE, PROVEN_GONE or UNKNOWN. `reused` tells that a recorded ID is held by another process.
# `members` are the verified members of the group as (pid, start identity). `reason` is one sentence for people.
Observation = namedtuple("Observation", "status reused members reason")


class System:
    """What the proof reads from the operating system, and the only place that sends a signal. Tests subclass it."""

    def own_pid(self):
        return 0

    def own_pgid(self):
        return 0

    def own_uid(self):
        return -1

    def start_identity(self, pid):
        """Opaque start identity of a readable process, else None."""
        return None

    def start_time(self, identity):
        """Seconds since the epoch at which the process of this identity started, else None."""
        return None

    def boot_time(self):
        """Seconds since the epoch at which the system booted, else None."""
        return None

    def snapshot(self, timeout=None):
        """Every process as {pid: Process}, or None when the list is not complete."""
        return None

    def session(self, pid):
        return None

    def killpg(self, pgid, signum):
        raise OSError("contract stub")

    def monotonic(self):
        return 0.0

    def sleep(self, seconds):
        return None


SYSTEM = System()


def observe(run, *, members=(), system=None, timeout=None):
    """Observe the processes of an activeRun record. `members` were verified earlier by the same cancellation."""
    return Observation(UNKNOWN, False, (), "contract stub")


def child_group_identity(pgid, *, system=None):
    """Start identity of `pgid` when its leader is a living child of this process in its own session, else None."""
    return None


def signal_group(run, signum, *, members=(), system=None, timeout=None):
    """Prove ownership again and send `signum` to the group. Returns the observation, signals only OWNED_LIVE."""
    return observe(run, members=members, system=system, timeout=timeout)
