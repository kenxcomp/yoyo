"""Cancel a managed run: intent, escalation, closing and the lease rules.

The intent `activeRun.cancel` orders the race with the end of the command. If it is committed first, the run counts as
cancelled whatever its command does afterwards. If the settlement is committed first, the real result stays.
"""
from collections import namedtuple
import os
from pathlib import Path
import signal
import subprocess
from uuid import uuid4

from policy import process_identity
from policy.process_identity import OWNED_LIVE, PROVEN_GONE

CANCEL_SECONDS = 6.0
TERM_SECONDS = 2.0
KILL_SECONDS = 1.0
POLL_SECONDS = 0.05
# What a wait for somebody else leaves of the time limit for the own write.
CLOSE_SECONDS = 1.0
CANCELLED_HISTORY = 20
# `cancel.leaseRevision` of an intent that names no lease. Every issued lease has a higher revision. A null names a
# lease of an older version, which has no revision.
NO_LEASE = 0

NEWER_STATE, DECISION_REQUIRED, OPERATOR_ABORT = "newer-state", "decision-required", "operator-abort"

# The status of a cancellation.
CANCELLED = "cancelled"      # The run is closed with one record in cancelledRuns.
SETTLED = "settled"          # The run ended by itself first and its real result stays.
CLEARED = "cleared"          # The record had no living process and was removed without a signal.
RETAINED = "retained"        # No proof of ownership. Neither an intent nor a signal, the record stays.
INCOMPLETE = "incomplete"    # The time limit ended. The intent stays and the next caller continues.

# How a cancelled run ended. An executor that finds an earlier intent and an empty group cannot know whether a signal
# was sent. It records TERMINATED, so the death of the first executor leaves no trace in the record.
TERMINATED, KILLED, ENDED = "terminated", "killed", "ended"


# A run that is the only obstacle of an admission and has to end first.
OlderRun = namedtuple("OlderRun", "run")


class Expired(ValueError):
    """The time limit of the operation has ended."""


class Gate:
    """The testGate of one worktree under one time limit, which also limits the wait for the state lock."""

    def __init__(self, cwd, seconds, system=None, checkpoint=None):
        self.system = system or process_identity.SYSTEM
        self.deadline = self.system.monotonic() + seconds
        self.checkpoint = checkpoint or (lambda name: None)
        # Why the run is only waited for. An expired wait has decided nothing.
        self.waits_for = None
        try:
            found = subprocess.run(
                ["git", "rev-parse", "--show-toplevel", "--absolute-git-dir"], cwd=cwd, capture_output=True, text=True,
                timeout=max(self.remaining(), 0.01), env={k: v for k, v in os.environ.items() if k[:4] != "GIT_"})
        except subprocess.TimeoutExpired:
            raise Expired("the time limit ended") from None
        lines = found.stdout.splitlines()
        if found.returncode or len(lines) != 2:
            raise ValueError("no Git worktree at this path")
        self.worktree, self.git_dir = Path(lines[0]).resolve(), Path(lines[1]).resolve()

    def remaining(self):
        return self.deadline - self.system.monotonic()

    def require_time(self):
        if self.remaining() <= 0:
            raise Expired("the time limit ended")

    def pause(self):
        self.require_time()
        self.system.sleep(POLL_SECONDS)

    def read(self):
        """A private copy of the stored testGate, or None without an active workflow."""
        from policy import test_gate
        state = test_gate._read_workflow_state_file(self.git_dir / "t3-workflow-state.json")
        if state is None or state.get("stage") in ("completed", "cleaned-up"):
            return None
        return state["testGate"]

    def write(self, change, name):
        """Commit `change(test_gate)` with a CAS and return its result. The result None means that nothing changes."""
        while True:
            self.require_time()
            gate = self.read()
            if gate is None:
                raise ValueError("no active Yoyo workflow state in this worktree")
            revision = int(gate.get("revision", 0))
            result = change(gate)
            if result is None:
                return None
            if name:
                self.checkpoint(name)
            if self.save(gate, revision):
                return result

    def save(self, gate, revision):
        """Write `gate` if the stored revision is still this one. False after a conflict."""
        from policy import test_gate
        self.require_time()
        try:
            test_gate._save_test_gate_cas(self.worktree, gate, revision, seconds=self.remaining())
            return True
        except test_gate.ConflictError:
            return False
        except subprocess.TimeoutExpired:
            raise Expired("the time limit ended") from None
        except ValueError as exc:
            if test_gate.LOCK_IS_BUSY in str(exc) or self.remaining() <= 0:
                raise Expired("the state lock is busy") from None
            raise

    def observe(self, run, members=None):
        """Observe the run. By default with the members of its intent, which prove a group without its leader."""
        self.require_time()
        if members is None:
            members = _members(run) if run.get("cancel") else ()
        return process_identity.observe(run, members=members, system=self.system, timeout=self.remaining())


# ---- lease rules ----
def covered(issued_revision, fence_revision):
    """Whether a lease or run belongs to the time before a fence. `issued_revision` is None for an older version."""
    return issued_revision is None or issued_revision <= fence_revision


def owns_lease(run, lease):
    """Whether the end of `run` may change `lease`."""
    if not lease:
        return False
    run_revision, lease_revision = run.get("issuedRevision"), lease.get("issuedRevision")
    if run_revision is None and lease_revision is None:
        return run.get("headSha") == lease.get("headSha")
    return run_revision is not None and run_revision == lease_revision


def drop_lease(gate):
    gate["lease"] = None
    gate["scope"] = "focused-only"


def _intent_drops(run, lease):
    """Whether the close of a cancelled run drops this lease. Only the lease that its intent names can go."""
    if not lease:
        return False
    named, revision = run["cancel"]["leaseRevision"], lease.get("issuedRevision")
    if named is not None:
        return revision == named
    # Without a number, the intent names a lease of an older version. A pause has revoked such a lease before.
    return revision is None and (run["cancel"]["reason"] == OPERATOR_ABORT or
                                 run["cancel"]["reason"] == NEWER_STATE and lease.get("headSha") == run.get("headSha"))


# ---- closing ----
def _is_cancelled(gate, run_id):
    return any(row.get("runId") == run_id for row in gate.get("cancelledRuns") or [])


def _active(gate, run_id):
    run = (gate or {}).get("activeRun")
    return run if isinstance(run, dict) and run.get("runId") == run_id else None


def _close(gate, run_id, outcome):
    """Write the end of a run whose group has ended. Every caller can repeat it, and one record remains."""
    from policy.test_gate import now_utc

    def change(stored):
        run = _active(stored, run_id)
        if run is None or not run.get("cancel"):
            return None
        if _intent_drops(run, stored.get("lease")):
            drop_lease(stored)
        stored["activeRun"] = None
        if not _is_cancelled(stored, run_id):
            row = {key: run[key] for key in ("runId", "headSha", "treeHash", "commandSummary")}
            row.update(reason=run["cancel"]["reason"], outcome=outcome, requestedAt=run["cancel"]["requestedAt"],
                       endedAt=now_utc())
            stored["cancelledRuns"] = [*(stored.get("cancelledRuns") or []), row][-CANCELLED_HISTORY:]
        return True

    gate.write(change, "close-try")
    return _is_cancelled(gate.read() or {}, run_id)


def close_run(cwd, run_id, *, seconds=CANCEL_SECONDS, system=None, checkpoint=None, outcome=TERMINATED, grace=0.0):
    """Close a run with an intent once its group is empty. Runner and canceller share it. True when it is closed.

    With `grace`, the canceller gets that many seconds after the end of the group to write its more exact outcome."""
    try:
        gate = Gate(cwd, seconds, system, checkpoint)
        close_after = None
        while True:
            stored = gate.read() or {}
            run = _active(stored, run_id)
            if run is None:
                return _is_cancelled(stored, run_id)
            if not run.get("cancel"):
                return False
            if close_after is None and gate.observe(run).group_ended:
                close_after = min(gate.system.monotonic() + grace, gate.deadline - CLOSE_SECONDS)
            if close_after is not None and gate.system.monotonic() >= close_after:
                return _close(gate, run_id, outcome)
            gate.pause()
    except (ValueError, OSError):
        return False


# ---- cancellation ----
def _members(run):
    return tuple((row["pid"], row["start"]) for row in run["cancel"]["members"])


def _write_intent(gate, run_id, reason, members, lease):
    """Commit the intent, or accept the one that is already there. None if the run has ended in the meantime.

    `lease` is the one that an abort has found at its start. The stored one can be newer and is not read here."""
    from policy.test_gate import now_utc

    def change(stored):
        run = _active(stored, run_id)
        if run is None or run.get("cancel"):
            return None
        if reason == OPERATOR_ABORT:
            lease_revision = lease.get("issuedRevision") if lease else NO_LEASE
        else:
            lease_revision = run.get("issuedRevision")
        run["cancel"] = {"operationId": str(uuid4()), "reason": reason, "requestedAt": now_utc(),
                         "leaseRevision": lease_revision,
                         "members": [{"pid": pid, "start": start} for pid, start in members]}
        return run["cancel"]["operationId"]

    return gate.write(change, "intent-try")


def _clear(gate, run_id, name):
    def change(stored):
        run = _active(stored, run_id)
        if run is None or run.get("cancel"):
            return None
        stored["activeRun"] = None
        return True
    return gate.write(change, name)


def _signal(gate, run, signum, members, seconds):
    """Send one verified signal and wait for the end of the group. Returns the last observation and known members."""
    gate.require_time()
    seen = process_identity.signal_group(run, signum, members=members, system=gate.system, timeout=gate.remaining())
    has_signalled = seen.status == OWNED_LIVE
    until = gate.system.monotonic() + seconds
    while not seen.group_ended and gate.system.monotonic() < until:
        members = seen.members or members
        gate.pause()
        seen = gate.observe(run, members)
    return seen, seen.members or members, has_signalled


def _escalate(gate, run, is_own):
    """End the group of a run with a committed intent and close the run."""
    run_id, members = run["runId"], _members(run)
    # Half of the time at most, so that a short limit still reaches the second signal.
    seen, members, has_signalled = _signal(gate, run, signal.SIGTERM, members,
                                           min(TERM_SECONDS, max(gate.remaining(), 0) / 2))
    gate.checkpoint("terminated")
    outcome = TERMINATED if has_signalled or not is_own else ENDED
    if not seen.group_ended:
        seen, members, has_signalled = _signal(gate, run, signal.SIGKILL, members,
                                               min(KILL_SECONDS, max(gate.remaining(), 0)))
        gate.checkpoint("killed")
        outcome = KILLED if has_signalled else outcome
    if not seen.group_ended:
        return (INCOMPLETE if seen.status == OWNED_LIVE else RETAINED), seen.reason
    if _close(gate, run_id, outcome):
        return CANCELLED, "the process group has ended"
    return INCOMPLETE, "the run could not be closed"


def _cancel(gate, run_id, reason, start):
    is_own = False
    while True:
        stored = gate.read() or {}
        start = start or stored
        run = _active(stored, run_id)
        if run is None:
            return ((CANCELLED, "the run was cancelled") if _is_cancelled(stored, run_id)
                    else (SETTLED, "the run has settled by itself"))
        if run.get("cancel"):
            return _escalate(gate, run, is_own)
        seen = gate.observe(run)
        gate.checkpoint("observed")
        gate.waits_for = seen.reason if seen.is_pending else None
        if seen.status == OWNED_LIVE:
            is_own = _write_intent(gate, run_id, reason, seen.members, start.get("lease")) is not None
            if is_own:
                gate.checkpoint("intent-written")
        elif seen.status == PROVEN_GONE:
            if seen.reused and reason != OPERATOR_ABORT:
                return RETAINED, "a recorded ID belongs to another process now"
            if _clear(gate, run_id, "close-try"):
                return CLEARED, seen.reason
        elif not seen.is_pending:
            return RETAINED, seen.reason
        else:
            gate.pause()


def cancel_run(cwd, run_id, reason, *, start=None, seconds=CANCEL_SECONDS, system=None, checkpoint=None):
    """End one recorded run. Returns {"status", "runId", "reason"} and never raises for a refusal.

    `start` is the testGate on which an OPERATOR_ABORT was decided, by default the one that this call reads first. The
    abort revokes the lease in it and no later one. Other reasons go by the run."""
    gate = None
    try:
        gate = Gate(cwd, seconds, system, checkpoint)
        status, text = _cancel(gate, run_id, reason, start)
    except (ValueError, OSError) as exc:
        waits_for = gate and gate.waits_for
        status, text = (RETAINED, waits_for) if waits_for else (INCOMPLETE, str(exc) or type(exc).__name__)
    return {"status": status, "runId": run_id, "reason": text}


# ---- admission of a newer state ----
def run_in_progress(run, text):
    return ValueError(
        f"RUN_ALREADY_IN_PROGRESS: active run {run['runId']} (pid={run.get('pid')}, pgid={run.get('pgid') or 0}) "
        f"on HEAD {run['headSha'][:12]}: {text}. abort-run clears it when it has ended, abort-run --kill ends it")


def older_run(run, head, *, refuses_same_state=True, keeps_dead=True, system=None):
    """The OlderRun that has to end before a lease or run for `head`, or None. A living run of `head` itself refuses.

    A record without any process is dead and the next claim replaces it. With keeps_dead=False it is cleared first."""
    if not isinstance(run, dict):
        return None
    is_same_state = run.get("headSha") == head
    if is_same_state and not refuses_same_state:
        return None
    if run.get("cancel"):
        # Its end is decided already, whatever its HEAD is.
        return OlderRun(run)
    seen = process_identity.observe(run, system=system)
    if seen.status == PROVEN_GONE and not seen.reused:
        return None if is_same_state or keeps_dead else OlderRun(run)
    if is_same_state:
        raise run_in_progress(run, "a recorded ID belongs to another process now" if seen.status == PROVEN_GONE
                              else "it is still running")
    return OlderRun(run)


def end_older_run(cwd, run, *, system=None, checkpoint=None):
    ended = cancel_run(cwd, run["runId"], NEWER_STATE, system=system, checkpoint=checkpoint)
    if ended["status"] == RETAINED:
        raise run_in_progress(run, f"it was not ended, because {ended['reason']}")
    if ended["status"] == INCOMPLETE:
        raise ValueError(f"CANCELLATION_INCOMPLETE: run {run['runId']} has not ended in time: {ended['reason']}. "
                         "Retry, or end it with abort-run --kill")
