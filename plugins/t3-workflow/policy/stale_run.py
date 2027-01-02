"""Cancel a managed run: intent, escalation, closing and the lease rules.

The intent `activeRun.cancel` orders the race with the end of the command. If it is committed first, the run counts as
cancelled whatever its command does afterwards. If the settlement is committed first, the real result stays.

The marker `activeRun.watch.termination` is the intent of a timeout. A run has at most one of the two, and every write
checks this inside its CAS. Whoever finds the marker settles the timeout and never cancels or clears the run.
"""
from collections import namedtuple
import os
from pathlib import Path
import subprocess
from uuid import uuid4

from platform_compat import FORCE_SIGNAL, GRACEFUL_SIGNAL, signal_name
from policy import process_identity
from policy.process_identity import OWNED_LIVE, PROVEN_GONE

CANCEL_SECONDS = 6.0
TERM_SECONDS = 2.0
KILL_SECONDS = 1.0
POLL_SECONDS = 0.05
# What a wait for somebody else leaves of the time limit for the own write.
CLOSE_SECONDS = 1.0
# What a living runner gets to settle its own timeout.
GRACE_SECONDS = 2.0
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
ALIVE = "alive"              # Only without the right to signal: the group lives, and nothing was changed.

# How a cancelled run ended. An executor that finds an earlier intent and an empty group cannot know whether a signal
# was sent. It records TERMINATED, so the death of the first executor leaves no trace in the record.
TERMINATED, KILLED, ENDED = "terminated", "killed", "ended"


# A run that is the only obstacle of an admission and has to end first.
OlderRun = namedtuple("OlderRun", "run")


class Expired(ValueError):
    """The time limit of the operation has ended."""


class Limit:
    """One time limit and the processes that are observed under it."""

    def __init__(self, seconds, system=None, checkpoint=None):
        self.system = system or process_identity.SYSTEM
        self.deadline = self.system.monotonic() + seconds
        self.checkpoint = checkpoint or (lambda name: None)

    def remaining(self):
        return self.deadline - self.system.monotonic()

    def require_time(self):
        if self.remaining() <= 0:
            raise Expired("the time limit ended")

    def pause(self):
        self.require_time()
        self.system.sleep(POLL_SECONDS)

    def observe(self, run, members=None):
        """Observe the run. By default with the members of its intent, which prove a group without its leader."""
        self.require_time()
        if members is None:
            members = witness_members(run)
        return process_identity.observe(run, members=members, system=self.system, timeout=self.remaining())


class Gate(Limit):
    """The testGate of one worktree under one time limit, which also limits the wait for the state lock."""

    def __init__(self, cwd, seconds, system=None, checkpoint=None):
        super().__init__(seconds, system, checkpoint)
        # Why the run is only waited for. An expired wait has decided nothing.
        self.waits_for = None
        try:
            found = subprocess.run(
                ["git", "rev-parse", "--show-toplevel", "--absolute-git-dir"],
                cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="strict",
                timeout=max(self.remaining(), 0.01), env={k: v for k, v in os.environ.items() if k[:4] != "GIT_"})
        except subprocess.TimeoutExpired:
            raise Expired("the time limit ended") from None
        lines = found.stdout.splitlines()
        if found.returncode or len(lines) != 2:
            raise ValueError("no Git worktree at this path")
        self.worktree, self.git_dir = Path(lines[0]).resolve(), Path(lines[1]).resolve()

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
def has_termination_marker(run):
    """Whether a timeout of this run has won. Its end then belongs to the settlement of the timeout."""
    return isinstance(run, dict) and bool((run.get("watch") or {}).get("termination"))


def witness_members(run):
    """The witnesses that the cancellation or the timeout of this run has recorded. The drift scan reads them too."""
    intent = run.get("cancel") or (run.get("watch") or {}).get("termination") or {}
    return tuple((row["pid"], row["start"]) for row in intent.get("members") or ())


def _write_intent(gate, run_id, reason, members, lease):
    """Commit the intent, or accept the one that is already there. None if the run has ended in the meantime.

    `lease` is the one that an abort has found at its start. The stored one can be newer and is not read here."""
    from policy.test_gate import now_utc

    def change(stored):
        run = _active(stored, run_id)
        if run is None or run.get("cancel") or has_termination_marker(run):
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
        if run is None or run.get("cancel") or has_termination_marker(run):
            return None
        stored["activeRun"] = None
        return True
    return gate.write(change, name)


def _signal(gate, run, signum, members, seconds, own_child, sent):
    """Send one verified signal and wait for the end of the group. Returns the last observation and known members."""
    gate.require_time()
    delivery = []
    seen = process_identity.signal_group(
        run, signum, members=members, system=gate.system, timeout=gate.remaining(), on_delivery=delivery.append)
    state = delivery[-1] if delivery else ("delivered" if seen.status == OWNED_LIVE else "not_attempted")
    if state == "delivered":
        sent.append(signal_name(signum))
    elif state == "unavailable":
        return seen, seen.members or members
    elif own_child and not seen.group_ended:
        if own_child(signum) is False:
            return seen, seen.members or members
        sent.append(signal_name(signum))
    until = gate.system.monotonic() + seconds
    while not seen.group_ended and gate.system.monotonic() < until:
        members = seen.members or members
        gate.pause()
        seen = gate.observe(run, members)
    return seen, seen.members or members


def end_group(gate, run, members, sent, *, own_child=None):
    """SIGTERM, a moment, SIGKILL and a moment for a recorded group. Returns the last observation and known members.
    The list `sent` gets the name of each signal, also when the time limit ends this early.

    Each signal needs a new proof of ownership. Only a run without a record can pass `own_child(signum)`. It signals the
    group of a direct child that is not reaped yet, whose ID therefore cannot belong to somebody else."""
    # Half of the time at most, so that a short limit still reaches the second signal.
    seen, members = _signal(gate, run, GRACEFUL_SIGNAL, members, min(TERM_SECONDS, max(gate.remaining(), 0) / 2),
                            own_child, sent)
    gate.checkpoint("terminated")
    if not seen.group_ended:
        seen, members = _signal(gate, run, FORCE_SIGNAL, members, min(KILL_SECONDS, max(gate.remaining(), 0)),
                                own_child, sent)
        gate.checkpoint("killed")
    return seen, members


def outcome_of(sent, unsignalled=ENDED):
    return KILLED if "SIGKILL" in sent else TERMINATED if sent else unsignalled


def _escalate(gate, run, is_own):
    """End the group of a run with a committed intent and close the run."""
    run_id, sent = run["runId"], []
    seen, _ = end_group(gate, run, witness_members(run), sent)
    outcome = outcome_of(sent, ENDED if is_own else TERMINATED)
    if not seen.group_ended:
        return (INCOMPLETE if seen.status == OWNED_LIVE else RETAINED), seen.reason
    if _close(gate, run_id, outcome):
        return CANCELLED, "the process group has ended"
    return INCOMPLETE, "the run could not be closed"


def _settle_timeout(gate, run_id, outcome):
    """Record the timeout of a marked run whose group has ended. The output of the command is not known here."""
    from policy import test_gate

    def change(stored):
        run = _active(stored, run_id)
        if run is None or run.get("cancel") or not has_termination_marker(run):
            return None
        test_gate.record_timeout(stored, run, outcome)
        return True

    return gate.write(change, "timeout-try")


def _mark_incomplete(gate, run_id, members):
    def change(stored):
        run = _active(stored, run_id)
        if run is None or run.get("cancel") or not has_termination_marker(run):
            return None
        run["watch"]["termination"].update(
            phase=INCOMPLETE, members=[{"pid": pid, "start": start} for pid, start in members])
        return True

    gate.write(change, "timeout-try")


def recover_marked_timeout(gate, run_id, *, allow_signal):
    """Settle a run whose timeout has won, for a runner that did not do it itself. Returns (status, reason).

    With allow_signal=False nothing is signalled, and only a group that has ended is settled."""
    outcome, settle_at = TERMINATED, None
    while True:
        run = _active(gate.read(), run_id)
        if run is None or not has_termination_marker(run):
            return SETTLED, "the run has settled by itself"
        seen = gate.observe(run)
        gate.waits_for = seen.reason if seen.is_pending and not seen.group_ended else None
        if seen.group_ended:
            now = gate.system.monotonic()
            # A living runner knows the output as well, so it gets a moment to settle by itself.
            is_waiting = run["watch"]["termination"]["phase"] == "terminating" and seen.status != PROVEN_GONE
            if settle_at is None:
                settle_at = min(now + GRACE_SECONDS, gate.deadline - CLOSE_SECONDS)
            if is_waiting and now < settle_at:
                gate.pause()
            elif _settle_timeout(gate, run_id, outcome):
                return SETTLED, "its timeout is recorded"
            else:
                gate.pause()
        elif seen.status == OWNED_LIVE:
            if not allow_signal:
                return ALIVE, seen.reason
            sent = []
            seen, members = end_group(gate, run, witness_members(run) or seen.members, sent)
            outcome = outcome_of(sent, TERMINATED)
            if not seen.group_ended:
                _mark_incomplete(gate, run_id, members)
                return (INCOMPLETE if seen.status == OWNED_LIVE else RETAINED), seen.reason
        elif allow_signal and seen.is_pending:
            gate.pause()
        else:
            return RETAINED, seen.reason


def _cancel(gate, run_id, reason, start, allow_signal):
    is_own = False
    while True:
        stored = gate.read() or {}
        start = start or stored
        run = _active(stored, run_id)
        if run is None:
            return ((CANCELLED, "the run was cancelled") if _is_cancelled(stored, run_id)
                    else (SETTLED, "the run has settled by itself"))
        if run.get("cancel") and allow_signal:
            return _escalate(gate, run, is_own)
        if has_termination_marker(run) and not run.get("cancel"):
            return recover_marked_timeout(gate, run_id, allow_signal=allow_signal)
        seen = gate.observe(run)
        if run.get("cancel") or not allow_signal and seen.status == OWNED_LIVE:
            if not seen.group_ended:
                return (ALIVE if seen.status == OWNED_LIVE else RETAINED), seen.reason
            if _close(gate, run_id, TERMINATED):
                return CANCELLED, "the process group has ended"
            return INCOMPLETE, "the run could not be closed"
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
            gate.pause()  # The run has changed since the observation.
        elif not seen.is_pending:
            return RETAINED, seen.reason
        else:
            gate.pause()


def cancel_run(cwd, run_id, reason, *, start=None, seconds=CANCEL_SECONDS, system=None, checkpoint=None,
               allow_signal=True):
    """End one recorded run. Returns {"status", "runId", "reason"} and never raises for a refusal.

    With allow_signal=False no process gets a signal, and only a run whose group has ended is closed or settled.

    `start` is the testGate on which an OPERATOR_ABORT was decided, by default the one that this call reads first. The
    abort revokes the lease in it and no later one. Other reasons go by the run."""
    gate = None
    try:
        gate = Gate(cwd, seconds, system, checkpoint)
        status, text = _cancel(gate, run_id, reason, start, allow_signal)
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
    if has_termination_marker(run) and not run.get("cancel"):
        # It is never dead or replaced before its timeout is recorded.
        if is_same_state:
            raise run_in_progress(run, "its timeout is not settled yet")
        return OlderRun(run)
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
