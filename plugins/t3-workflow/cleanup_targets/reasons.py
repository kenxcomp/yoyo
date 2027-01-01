"""Why a target stays: the closed table of reason codes, with what each one retains and what it does to a retirement."""
from typing import NamedTuple

from policy.cleanup_preferences import TARGETS

WORKTREE, LOCAL_BRANCH, REMOTE_BRANCH = TARGETS
ALL, LOCAL = TARGETS, (WORKTREE, LOCAL_BRANCH)
VOID, CONTINUE = "void", "continue"
SKIPPED = ("already_absent", "no_origin")


class Reason(NamedTuple):
    veto: tuple             # the targets that it retains, or () for the target that it names
    transition: str         # what a terminal retained row does to a confirmed retirement
    text: str


def _rows(veto, transition, **texts):
    return {code: Reason(veto, transition, text) for code, text in texts.items()}


TABLE = {
    **_rows(ALL, VOID,
            merge_unproven="nothing proves that the work is on the target branch",
            pr_open="a pull request of the branch is open",
            commits_after_merge="the branch has commits after its merged pull request",
            tracked_changes="the worktree has changes in tracked files",
            untracked_changes="the worktree has untracked files",
            index_visibility_unknown="the index hides files from the status",
            git_operation_active="a Git operation is unfinished in the worktree",
            cleanup_unfinished="the task cleanup is not finished",
            resource_open="a resource of the task is still open",
            archive_unproven="the archive of the thread is not proven",
            protected_branch="the branch is protected",
            default_branch_unproven="the default branch of origin is unknown",
            protected_checkout="the checkout is protected",
            foreign_repository="the path belongs to another repository",
            ownership_unproven="the ownership is not proven",
            owned_by_workflow="a running task group or retirement owns the worktree",
            branch_checked_out="another checkout holds the branch",
            local_tip_moved="the branch is not at the expected commit",
            remote_tip_moved="the branch on origin is not at the expected commit",
            confirmed_facts_changed="a fact differs from the bound one"),
    **_rows(ALL, CONTINUE,
            worktree_in_use="another thread or process uses the worktree",
            remote_unreachable="origin gives no answer",
            remote_destination_ambiguous="origin names no single destination",
            evidence_unreadable="an observation gives no usable answer",
            linked_machine="the task belongs to a linked machine or another repository",
            worker_retained="the user keeps this Worker"),
    **_rows(LOCAL, CONTINUE,
            ignored_files_present="the worktree has ignored files that nothing else keeps",
            worktree_locked="Git has a lock on the worktree",
            removal_incomplete="the removal did not finish"),
    **_rows((LOCAL_BRANCH,), CONTINUE, worktree_retained="the worktree that has the branch stays"),
    **_rows((REMOTE_BRANCH,), CONTINUE,
            pr_base_open="an open pull request uses the branch as its base",
            remote_rejected="the server or a hook refused the deletion"),
    **_rows((), CONTINUE,
            not_selected="not selected",
            no_origin="the repository has no origin",
            already_absent="already gone"),
}


def status_of(code):
    """The terminal status of a target that stays for this reason."""
    return "skipped" if code in SKIPPED else "retained"


class Findings:
    """What speaks against each target, in the order of the checks."""

    def __init__(self):
        self._found = {target: [] for target in TARGETS}

    def add(self, code, detail, *targets):
        """`targets` replaces the veto of the table for a finding that holds for less than the table says."""
        scope = targets or TABLE[code].veto
        for target in scope:
            row = (code, detail)
            if scope == LOCAL and target == LOCAL_BRANCH:
                # Such a reason only says that the worktree stays, and the branch is checked out there.
                row = ("worktree_retained", f"the worktree stays: {code}")
            self._found[target].append((len(scope) != len(ALL), row))

    def extend(self, other):
        """Append findings from another Findings bag while preserving target scopes and priority ordering."""
        for target in TARGETS:
            self._found[target].extend(other._found[target])

    def all(self, target):
        """[(code, detail)]. A shared reason goes first, because it says more than one about this target alone."""
        return [row for _is_partial, row in sorted(self._found[target], key=lambda pair: pair[0])]

    def of(self, target):
        """The first (code, detail), or None when nothing speaks against the target."""
        return next(iter(self.all(target)), None)
