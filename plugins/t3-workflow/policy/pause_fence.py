"""The pause of one decision.required report: its fence, its single right to exist and its recovery.

`testGate.pause` is the fence for new leases and runs, and the durable record of the work that is still open. The fence
is the testGate revision from before the report was checked. Whatever has a higher `issuedRevision` belongs to the
resumed task and stays.
"""
from collections import namedtuple
import hashlib
import os
from pathlib import Path
import subprocess
import sys

from policy import stale_run
from policy.process_identity import is_living
from policy.stale_run import CANCEL_SECONDS

FENCE_SECONDS = 1.0
CLAIM_DIRECTORY = "t3-pause-claims"
PREPARED, ACTIONABLE = "prepared", "actionable"
# What a broken state, record or Git call can raise. None of it may stop a report.
PROBLEMS = (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError)

# Where a report is stored. `kind` is normal, human-direct or ungrouped, `receipt` names the receipt or claim file.
# `is_free()` checks the Worker binding and tells whether a pause can open. `holds_decision()` tells whether the slot
# holds a decision.required event. Both only read. An ungrouped slot has neither, but the path of its claim file.
Slot = namedtuple("Slot", "kind receipt is_free holds_decision claim", defaults=(None,))


class NoPause(ValueError):
    """This report opens no pause. The report itself goes on."""


def claim_file(git_dir, request):
    return Path(git_dir) / CLAIM_DIRECTORY / hashlib.sha256(request.encode("utf-8")).hexdigest()


# ---- the holder ----
def _is_held_by_another(pause, system, timeout):
    """Whether another living process holds the pause. Without a proof of its end it counts as living."""
    pid, start = pause["holderPid"], pause["holderStart"]
    if pid == system.own_pid() and start in ("", system.start_identity(pid)):
        return False
    processes = system.snapshot(max(timeout, 0.01))
    if processes and system.own_pid() in processes:
        # The holder never changes its user, and macOS does not tell the start identity of another user's process.
        # An unreadable owner (uid is None on Windows) stays unknown rather than proving the holder ended.
        proc = processes.get(pid)
        if not is_living(proc) or (proc.uid is not None and proc.uid != system.own_uid()):
            return False
    elif system.is_absent(pid):
        return False
    identity = system.start_identity(pid)
    return not (start and identity and start != identity)


def _is_same(pause, other):
    """Whether both are one pause. Only its state can change."""
    return bool(pause and other) and {**pause, "state": ""} == {**other, "state": ""}


# ---- opening ----
def _wait_for_place(gate, pause, finish_seconds):
    """Wait a moment for the living holder of a pause, or finish the pause of a dead one."""
    if _is_held_by_another(pause, gate.system, gate.remaining()):
        gate.pause()
        return
    started = gate.system.monotonic()
    earlier = finish_pause(gate.worktree, seconds=finish_seconds, system=gate.system, checkpoint=gate.checkpoint)
    if earlier["status"] == "incomplete":
        raise NoPause(f"an earlier pause could not be finished: {earlier['reason']}")
    # The earlier pause has its own time limit.
    gate.deadline += gate.system.monotonic() - started


def _open(gate, request, slot, state, fence, finish_seconds):
    """Write the pause of this report. A grouped slot reads a new fence before each check of the slot. An ungrouped
    report brings the one from before its validation."""
    pid = gate.system.own_pid()
    pause = None
    try:
        while True:
            stored = gate.read()
            if stored is None:
                raise NoPause("this worktree has no active workflow state")
            revision = int(stored.get("revision", 0))
            if slot.is_free:
                fence = revision
                gate.checkpoint("fence-read")
                is_free = slot.is_free()
                gate.checkpoint("slot-checked")
                if not is_free:
                    raise NoPause("a report of this request is stored already")
            if stored.get("pause"):
                _wait_for_place(gate, stored["pause"], finish_seconds)
                continue
            pause = {"state": state, "request": request, "slot": {"kind": slot.kind, "receipt": slot.receipt},
                     "holderPid": pid, "holderStart": gate.system.start_identity(pid) or "", "revision": fence}
            stored["pause"] = pause
            gate.checkpoint("pause-try")
            if gate.save(stored, revision):
                return pause
    except stale_run.Expired as exc:
        # The helper can have written before it was ended at the limit.
        if pause and _is_same(pause, (gate.read() or {}).get("pause")):
            return pause
        raise NoPause(f"the pause could not be written in time: {exc}") from None


def _set_actionable(gate, pause):
    """After a failure the pause stays prepared. The stored receipt says the same, and every later step reads it."""
    def change(stored):
        if not _is_same(pause, stored.get("pause")):
            return None
        stored["pause"]["state"] = ACTIONABLE
        return True

    try:
        return bool(gate.write(change, None))
    except PROBLEMS:
        return False


def _claim(path):
    """Take the single right of an ungrouped request to open a pause. The file is never removed."""
    try:
        if not path.parent.is_dir():
            path.parent.mkdir(mode=0o700, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
    except OSError as exc:
        reason = "this request was reported already" if os.path.lexists(path) else (
            f"its claim file cannot be created ({type(exc).__name__})")
        raise NoPause(reason) from None


def _sentence(exc):
    return str(exc) or type(exc).__name__


def _limited(gate):
    gate.deadline = gate.system.monotonic() + FENCE_SECONDS
    return gate


def _report_grouped(cwd, request, slot, publish, seconds, system, notify):
    """Returns the published value and the reason why no pause is open, else None."""
    gate = pause = problem = None
    try:
        gate = stale_run.Gate(cwd, FENCE_SECONDS, system, notify)
        pause = _open(gate, request, slot, PREPARED, None, seconds)
    except PROBLEMS as exc:
        problem = _sentence(exc)
    if pause:
        notify("prepared")
    try:
        value = publish()
    except Exception:
        # Without a stored event the pause is dropped. An event that was stored before the failure keeps it.
        if pause:
            _explain(finish_pause(cwd, seconds=seconds, system=system, checkpoint=notify))
        raise
    notify("published")
    if pause and _set_actionable(_limited(gate), pause):
        notify("actionable")
    return value, problem


def _report_ungrouped(cwd, request, slot, publish, seconds, system, notify):
    gate = fence = problem = None
    try:
        gate = stale_run.Gate(cwd, FENCE_SECONDS, system, notify)
        fence = int((gate.read() or {}).get("revision", 0))
        notify("fence-read")
    except PROBLEMS as exc:
        problem = _sentence(exc)
    value = publish()
    notify("published")
    try:
        # Also without a fence, so that a repeated report cannot take a newer one. The path is known since before the
        # report, so no time limit of the fence can prevent this.
        _claim(slot.claim)
        notify("claimed")
        if problem is None:
            _open(_limited(gate), request, slot, ACTIONABLE, fence, seconds)
            notify("actionable")
    except PROBLEMS as exc:
        problem = problem or _sentence(exc)
    return value, problem


def run_report(cwd, *, request, find_slot, publish, emit, is_decision=lambda value: False, seconds=CANCEL_SECONDS,
               system=None, checkpoint=None):
    """Publish one report. `find_slot()` returns None when it opens no pause. `publish()` validates and stores the
    report, `emit(value)` sends the wake and prints it. A failure of the pause never changes either, also not a failure
    to find the slot.

    Without a slot, `is_decision(value)` tells whether the report repeats a stored decision.required event. Its first
    process can have died, so the repetition finishes the pause that is still open."""
    notify = checkpoint or (lambda name: None)
    slot = problem = None
    try:
        slot = find_slot()
    except PROBLEMS as exc:
        problem = _sentence(exc)
    if slot is None:
        value = publish()
        notify("published")
    else:
        report = _report_grouped if slot.is_free else _report_ungrouped
        value, problem = report(cwd, request, slot, publish, seconds, system, notify)
    failure = None
    try:
        emit(value)
    except Exception as exc:
        failure = exc  # The report is stored, so its pause does not depend on the wake or the output.
    else:
        notify("emitted")
    if slot or is_decision(value):
        _explain(finish_pause(cwd, seconds=seconds, system=system, checkpoint=checkpoint), problem)
    if failure:
        raise failure
    return value


def _explain(ended, problem=None):
    """One line for a pause that is not finished, or that did not open because of `problem`."""
    if ended["status"] == "incomplete":
        # The failure can be from before the state was read, so it is not known that a pause is recorded.
        text = (f"A pause of this task can still be open: {ended['reason']}. The next claim, unlock or override "
                "finishes it. To end the run now, use t3-test-gate.py abort-run --kill")
    elif not problem or ended["status"] == "finished":
        return
    elif ended["status"] == "held":
        text = (f"This report opens no pause, because {ended['reason']} and finishes the pause then. If a managed run "
                "is still active after that, use t3-test-gate.py abort-run --kill")
    else:
        text = (f"This report opens no pause: {problem}. No managed run is ended automatically for it. If one is "
                "active and has to end, use t3-test-gate.py abort-run --kill")
    sys.stderr.write("[T3_PAUSE] " + " ".join(text.split()) + "\n")


# ---- finishing ----
def _holds_decision(gate, pause):
    """Whether the report of a prepared pause was stored after all, read from the flow record of this worktree."""
    from communication import continuation, store
    from policy import test_gate
    state = test_gate._read_workflow_state_file(gate.git_dir / "t3-workflow-state.json") or {}
    route = state["taskMeta"]["modelConfig"]["_routing"]
    slot = pause["slot"]
    return continuation.pause_slot_holds_decision(
        gate.worktree, store.peek(gate.worktree, route["thread"], route["task"]), group_id=route["groupId"],
        task_id=route["task"], request_id=pause["request"],
        human_direct_receipt=slot["receipt"] if slot["kind"] == "human-direct" else None)


def _remove(gate, pause, *, keeps_covered):
    """Remove the pause in one CAS. With keeps_covered=False only when nothing that it covers is left. Else None."""
    def change(stored):
        if not _is_same(pause, stored.get("pause")):
            return None
        if not keeps_covered:
            lease, run = stored.get("lease"), stored.get("activeRun")
            if run and stale_run.covered(run.get("issuedRevision"), pause["revision"]):
                return None
            if lease and stale_run.covered(lease.get("issuedRevision"), pause["revision"]):
                stale_run.drop_lease(stored)
        del stored["pause"]
        return True

    return gate.write(change, None)


def _revoke_lease(gate, pause):
    def change(stored):
        lease = stored.get("lease")
        if not (_is_same(pause, stored.get("pause")) and lease
                and stale_run.covered(lease.get("issuedRevision"), pause["revision"])):
            return None
        stale_run.drop_lease(stored)
        return True

    gate.write(change, None)


def _finish(gate):
    pause = (gate.read() or {}).get("pause")
    if not pause:
        return "none", ""
    if _is_held_by_another(pause, gate.system, gate.remaining()):
        return "held", f"process {pause['holderPid']} still writes another report"
    if pause["state"] == PREPARED and not _holds_decision(gate, pause):
        _remove(gate, pause, keeps_covered=True)
        return "dropped", "its report was never stored"
    _revoke_lease(gate, pause)
    gate.checkpoint("lease-revoked")
    while not _remove(gate, pause, keeps_covered=False):
        stored = gate.read() or {}
        run = stored.get("activeRun")
        if not _is_same(pause, stored.get("pause")):
            break  # Another process has finished it.
        if not run or not stale_run.covered(run.get("issuedRevision"), pause["revision"]):
            continue
        ended = stale_run.cancel_run(gate.worktree, run["runId"], stale_run.DECISION_REQUIRED, seconds=gate.remaining(),
                                     system=gate.system, checkpoint=gate.checkpoint)
        if ended["status"] in (stale_run.RETAINED, stale_run.INCOMPLETE):
            return "incomplete", f"run {run['runId']} was not ended, because {ended['reason']}"
    gate.checkpoint("finished")
    return "finished", ""


def finish_pause(cwd, *, seconds=CANCEL_SECONDS, system=None, checkpoint=None):
    """Finish the open pause of this worktree, whoever opened it. Returns {"status", "reason"} with the status
    none, held (another process lives), finished, dropped (its report was never stored) or incomplete."""
    try:
        status, reason = _finish(stale_run.Gate(cwd, seconds, system, checkpoint))
    except PROBLEMS as exc:
        status, reason = "incomplete", _sentence(exc)
    return {"status": status, "reason": reason}


def finish_after_commit(find_worktree):
    """Finish the pause of a Worker after a consumer has committed. `find_worktree()` returns its path, or None.

    A failure, also of the lookup, is reported and undoes nothing."""
    try:
        worktree = find_worktree()
        if not worktree or not Path(worktree).is_dir():
            return  # The Worker runs on another machine, or its worktree is gone together with its state.
    except PROBLEMS as exc:
        ended = {"status": "incomplete", "reason": _sentence(exc)}
    else:
        ended = finish_pause(worktree)
    if ended["status"] == "incomplete":
        _explain(ended)
