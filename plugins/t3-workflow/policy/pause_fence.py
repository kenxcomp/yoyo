"""The pause of one decision.required report: its fence, its single right to exist and its recovery.

Contract stub: a report is published as before and no pause is opened.
"""
from collections import namedtuple
import hashlib
from pathlib import Path

from policy.stale_run import CANCEL_SECONDS

FENCE_SECONDS = 1.0
CLAIM_DIRECTORY = "t3-pause-claims"

# Where a report is stored. `kind` is normal, human-direct or ungrouped, `receipt` the name of the receipt or claim file.
# `is_free()` checks the Worker binding and tells whether a pause can open. `holds_decision()` tells whether the slot
# holds a decision.required event. Both only read. An ungrouped slot has neither.
Slot = namedtuple("Slot", "kind receipt is_free holds_decision")


def claim_file(git_dir, request):
    return Path(git_dir) / CLAIM_DIRECTORY / hashlib.sha256(request.encode("utf-8")).hexdigest()


def run_report(cwd, *, request, slot, publish, emit, seconds=CANCEL_SECONDS, system=None, checkpoint=None):
    """Publish one report. `slot` is None when it opens no pause. `publish()` validates and stores the report,
    `emit(value)` sends the wake and prints it. A failure of the pause never changes either."""
    value = publish()
    emit(value)
    return value


def finish_pause(cwd, *, seconds=CANCEL_SECONDS, system=None, checkpoint=None):
    """Finish the open pause of this worktree, whoever opened it. Returns {"status", "reason"} with the status
    none, held (another process lives), finished, dropped (its report was never stored) or incomplete."""
    return {"status": "none", "reason": ""}
