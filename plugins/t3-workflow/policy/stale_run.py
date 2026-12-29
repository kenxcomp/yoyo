"""Cancel a managed run: intent, escalation, closing and the lease rules.

Contract stub: every cancellation is refused and changes nothing.
"""
CANCEL_SECONDS = 6.0
TERM_SECONDS = 2.0
KILL_SECONDS = 1.0
CANCELLED_HISTORY = 20

NEWER_STATE, DECISION_REQUIRED, OPERATOR_ABORT = "newer-state", "decision-required", "operator-abort"

# The status of a cancellation.
CANCELLED = "cancelled"      # The run is closed with one record in cancelledRuns.
SETTLED = "settled"          # The run ended by itself first and its real result stays.
CLEARED = "cleared"          # The record had no living process and was removed without a signal.
RETAINED = "retained"        # No proof of ownership. Neither an intent nor a signal, the record stays.
INCOMPLETE = "incomplete"    # The time limit ended. The intent stays and the next caller continues.


def covered(issued_revision, fence_revision):
    """Whether a lease or run belongs to the time before a fence. `issued_revision` is None for an older version."""
    return False


def owns_lease(run, lease):
    """Whether the end of `run` may change `lease`."""
    return False


def cancel_run(cwd, run_id, reason, *, seconds=CANCEL_SECONDS, system=None, checkpoint=None):
    """End one recorded run. Returns {"status", "runId", "reason"} and never raises for a refusal."""
    return {"status": RETAINED, "runId": run_id, "reason": "contract stub"}


def close_run(cwd, run_id, *, seconds=CANCEL_SECONDS, system=None, checkpoint=None):
    """Close a run with an intent once its group is empty. Runner and canceller share it. True when it is closed."""
    return False
