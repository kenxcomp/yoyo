"""The rows that a user sees before anything is deleted, one for each target."""
from typing import NamedTuple

from policy.cleanup_preferences import TARGETS
from retirement import gitfacts

from . import facts as local, observe, remote
from .eligibility import Case, Subject, examine, some
from .facts import GONE
from .reasons import LOCAL_BRANCH, REMOTE_BRANCH, TABLE, WORKTREE

DELETE, CONDITIONAL, KEEP = "delete", "conditional", "keep"
READY = "every check that is possible before the cleanup has passed"
CLEARED = "untracked_changes"       # the one finding that the task cleanup removes by itself


def destination(network, main):
    """The destination of origin, None without an origin, or the failure to name one."""
    try:
        return remote.destination(network, main)
    except remote.Unavailable as exc:
        return exc


def subject_at(repository, path, target):
    """The live identity of a registered worktree. A paused operation can detach it, and it still owns its branch."""
    row = repository.registered[path]
    branch = row["branch"]
    if branch is None:
        directory = gitfacts.git_directory(path, repository.common)
        if directory and local.unfinished_operation(directory):
            branch = local.own_branch(directory)
    return Subject(path, branch, row["head"], target)


def need(uses, subjects, found, **fields):
    """What a plan for these worktrees has to know about origin."""
    branches = tuple(dict.fromkeys(subject.branch for subject in subjects if subject.branch))
    known = found if isinstance(found, remote.Destination) else None
    return observe.Need(uses, branches, known, origin=known is not None, **fields)


def case_of(repository, subject, found, facts, **fields):
    """The checks of one worktree with the saved answers. An answer that was asked for in vain is unreadable."""
    origin = facts.origin
    if origin is None and isinstance(found, remote.Destination):
        origin = remote.Unavailable("evidence_unreadable", "the observation of origin is not usable")
    return Case(repository, subject, found, origin, facts.pull_requests.get(subject.branch), **fields)


def origin_facts(found, origin):
    """What an operation binds of origin, without its URL. None stands for a repository without one."""
    if found is None:
        return None
    known, seen = (kind if isinstance(kind, wanted) else None
                   for kind, wanted in ((found, remote.Destination), (origin, remote.Origin)))
    return {"destination": known and known.digest, "routing": known and known.routing, "host": known and known.host,
            "repository": known and known.repository, "default": seen and seen.default}


# ---- rows ----
def row(target, subject, observed, disposition, reason, detail, inventory=None):
    place = {"path": subject.path} if target == WORKTREE else {
        "ref": local.HEADS + subject.branch if subject.branch else None}
    found = {"target": target, **place, "expectedSha": subject.expected, "observedSha": observed,
             "disposition": disposition, "reason": reason, "detail": detail}
    if target == WORKTREE:
        found["inventory"] = (inventory or local.Inventory()).shown()
    return found


_NAMES = {WORKTREE: "worktree", LOCAL_BRANCH: "local branch", REMOTE_BRANCH: "branch on origin"}


def describe(found, outcome, *, full=False):
    """One row as a sentence for people. Only the `full` form has the detail, which can differ between two looks at the
    same facts."""
    place = found.get("path") or found.get("ref") or "(none is recorded)"
    reason = f" ({found['reason']}: {TABLE[found['reason']].text})" if found["reason"] else ""
    expected = f", expected {found['expectedSha']}" if found["expectedSha"] else ""
    detail = f". {found['detail']}" if full and found["detail"] else ""
    return f"{_NAMES[found['target']]} {place}: {outcome}{reason}{expected}{detail}"


def keep_all(subject, code, detail, *, observed=None):
    """Three rows for a task whose targets all stay for one reason."""
    return [row(target, subject, (observed or {}).get(target), KEEP, code, detail) for target in TARGETS]


def _keep(target, subject, result, code, detail=None, inventory=None):
    return row(target, subject, result.observed[target], KEEP, code, detail or TABLE[code].text, inventory)


class Obstacles(NamedTuple):
    """What speaks against one target: the first reason that stays, and the files that the task cleanup can clear."""
    hard: tuple             # (code, detail), or None
    untracked: str          # names, or None
    ignored: str            # names, or an empty text


def _split(target, result, clears_untracked):
    """The one place that tells a hard obstacle from a clearable one. Every row is derived from it."""
    found = result.findings.all(target)
    untracked = [detail for code, detail in found if clears_untracked and code == CLEARED]
    hard = [row for row in found if not (untracked and row[0] == CLEARED)]
    return Obstacles(next(iter(hard), None), next(iter(untracked), None),
                     some(result.inventory.unknown) if target == WORKTREE else "")


def _if_cleared(target, subject, result, code, names, inventory=None):
    return row(target, subject, result.observed[target], CONDITIONAL, code,
               f"deleted only if the task cleanup has cleared {names}, kept otherwise", inventory)


def _worktree(subject, result, obstacles, _flags, _above, case):
    if case.tree == GONE:
        return _keep(WORKTREE, subject, result, "already_absent")
    hard, untracked, ignored = obstacles
    if hard:
        # The user can remove the obstacle before the run, and then the worktree goes with these files.
        return _keep(WORKTREE, subject, result, *hard, result.inventory)
    if untracked:
        names = f"{untracked} and the ignored {ignored}" if ignored else untracked
        return _if_cleared(WORKTREE, subject, result, CLEARED, names, result.inventory)
    if ignored:
        return _if_cleared(WORKTREE, subject, result, "ignored_files_present", ignored, result.inventory)
    return row(WORKTREE, subject, result.observed[WORKTREE], DELETE, None, READY, result.inventory)


def _local(subject, result, obstacles, flags, above, case):
    observed = result.observed[LOCAL_BRANCH]
    if obstacles.hard:
        return _keep(LOCAL_BRANCH, subject, result, *obstacles.hard)
    if observed is None:
        return _keep(LOCAL_BRANCH, subject, result, "already_absent")
    if case.tree != GONE:
        # The worktree can stay for more files than the ones that keep the branch, so its row decides.
        if not flags[WORKTREE] or above["disposition"] == KEEP:
            return _keep(LOCAL_BRANCH, subject, result, "worktree_retained")
        if above["disposition"] == CONDITIONAL:
            return row(LOCAL_BRANCH, subject, observed, CONDITIONAL,
                       CLEARED if above["reason"] == CLEARED else "worktree_retained",
                       "deleted only after the worktree, kept otherwise")
    return row(LOCAL_BRANCH, subject, observed, DELETE, None, READY)


def _remote(subject, result, obstacles, _flags, _above, case):
    if case.destination is None:
        return _keep(REMOTE_BRANCH, subject, result, "no_origin")
    if isinstance(case.origin, remote.Origin) and result.observed[REMOTE_BRANCH] is None:
        return _keep(REMOTE_BRANCH, subject, result, "already_absent")
    if obstacles.hard:
        return _keep(REMOTE_BRANCH, subject, result, *obstacles.hard)
    if obstacles.untracked:
        return _if_cleared(REMOTE_BRANCH, subject, result, CLEARED, obstacles.untracked)
    return row(REMOTE_BRANCH, subject, result.observed[REMOTE_BRANCH], DELETE, None, READY)


_ROWS = {WORKTREE: _worktree, LOCAL_BRANCH: _local, REMOTE_BRANCH: _remote}


def rows(case, flags, *, clears_untracked):
    """(the three rows, the ignored files that they show) of a worktree. Every shared check counts for every selected
    target. One that an earlier cleanup has removed leaves only its branches to decide.

    `clears_untracked` says that the operation still deletes a target after the task cleanup has removed the untracked files
    of now. A retirement does not: it executes only the rows that it has confirmed."""
    result, found = examine(case), []
    for target in TARGETS:
        is_selected = flags[target] and (target == WORKTREE or case.subject.branch is not None)
        if not is_selected and not (target == WORKTREE and case.tree == GONE):
            found.append(_keep(target, case.subject, result, "not_selected"))
        else:
            found.append(_ROWS[target](case.subject, result, _split(target, result, clears_untracked), flags,
                                       found[0] if found else None, case))
    # An operation may only delete what the user has seen, so it binds the files of the row.
    return found, local.Inventory(**found[0]["inventory"])
