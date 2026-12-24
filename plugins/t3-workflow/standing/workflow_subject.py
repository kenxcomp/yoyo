"""The live subject of an ungrouped workflow.advance action: one task at one exact plan or commit (SR-I-2).

Reading it runs Git and the workflow engine, so callers do it before taking any lock.
"""
from pathlib import Path

from communication import state
from communication.contracts import require
from communication.group_store import normalize_target_ref

# transition: (required stage, readiness gate)
TRANSITIONS = {
    "plan-approval": ("stage1-planning", None),
    "stage-1-to-2": ("stage1-planning", "stage2"),
    "stage-2-to-3": ("stage2-calibrated", "stage3"),
}


def _plan_digest(root, current):
    meta = current["taskMeta"]
    if not meta["hasTrellis"]:
        # plan_guard leaves outside documents to the coordinator; a standing approval must be able to read them.
        plan = root / meta["planDocRef"] if meta["planDocRef"] else None
        require(plan and plan.resolve().is_relative_to(root) and plan.is_file(),
                "the plan document is missing or outside the worktree")
    guard = state.plan_guard(root, current)
    require(guard, "the plan is missing or incomplete")
    return guard


def advance_subject(ctx, transition, worktree):
    """Return the complete workflow.advance action for the live state, or raise ValueError."""
    require(transition in TRANSITIONS, "unknown transition")
    require(ctx.common_dir is not None, "workflow approval needs a Git repository")
    root = Path(worktree).resolve(strict=True)
    require(state.common(root) == ctx.common_dir, "the worktree belongs to another project")
    require(Path(state.git(root, "rev-parse", "--show-toplevel")).resolve() == root, "not a worktree root")
    stage, gate = TRANSITIONS[transition]
    head, current = state.snapshot(root, gate)
    require(current["stage"] == stage, f"the task is not in {stage}")
    return {
        "kind": "workflow.advance", "transition": transition, "worktree": str(root),
        "targetRef": normalize_target_ref(current["taskMeta"]["targetBranch"]), "headSha": head,
        "subjectDigest": _plan_digest(root, current) if transition == "plan-approval" else state.fingerprint(current),
    }
