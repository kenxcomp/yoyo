"""The rows that a user sees before anything is deleted, one for each target."""
from policy.cleanup_preferences import TARGETS
from retirement import gitfacts

from . import facts as local, observe, remote
from .eligibility import GONE, Case, Subject, examine, some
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


def _obstacle(target, result, clears_untracked):
    """(what keeps the target, the untracked files that keep it only until the task cleanup has cleared them). At most one
    of the two is there."""
    found = result.findings.of(target)
    if clears_untracked and result.findings.codes(target) == {CLEARED}:
        return None, found[1]
    return found, None


def _if_cleared(target, subject, result, code, names, inventory=None):
    return row(target, subject, result.observed[target], CONDITIONAL, code,
               f"deleted only if the task cleanup has cleared {names}, kept otherwise", inventory)


def _after_worktree(subject, result, code):
    """The worktree can stay for more files than the ones that keep the branch."""
    return row(LOCAL_BRANCH, subject, result.observed[LOCAL_BRANCH], CONDITIONAL, code,
               "deleted only after the worktree, kept otherwise")


def _worktree(subject, result, _flags, _above, case, clears_untracked):
    if case.tree == GONE:
        return _keep(WORKTREE, subject, result, "already_absent")
    found, untracked = _obstacle(WORKTREE, result, clears_untracked)
    if found:
        # The user can remove the obstacle before the run, and then the worktree goes with these files.
        return _keep(WORKTREE, subject, result, *found, result.inventory)
    unknown = some(result.inventory.unknown)
    if untracked:
        names = f"{untracked} and the ignored {unknown}" if unknown else untracked
        return _if_cleared(WORKTREE, subject, result, CLEARED, names, result.inventory)
    if unknown:
        return _if_cleared(WORKTREE, subject, result, "ignored_files_present", unknown, result.inventory)
    return row(WORKTREE, subject, result.observed[WORKTREE], DELETE, None, READY, result.inventory)


def _local(subject, result, flags, above, case, clears_untracked):
    observed = result.observed[LOCAL_BRANCH]
    found, untracked = _obstacle(LOCAL_BRANCH, result, clears_untracked)
    if found:
        return _keep(LOCAL_BRANCH, subject, result, *found)
    if observed is None:
        return _keep(LOCAL_BRANCH, subject, result, "already_absent")
    if case.tree == GONE:
        return row(LOCAL_BRANCH, subject, observed, DELETE, None, READY)
    if not flags[WORKTREE] or above["disposition"] == KEEP:
        return _keep(LOCAL_BRANCH, subject, result, "worktree_retained")
    if untracked:
        return _after_worktree(subject, result, CLEARED)
    if above["disposition"] == CONDITIONAL:
        return _after_worktree(subject, result, "worktree_retained")
    return row(LOCAL_BRANCH, subject, observed, DELETE, None, READY)


def _remote(subject, result, _flags, _above, case, clears_untracked):
    if case.destination is None:
        return _keep(REMOTE_BRANCH, subject, result, "no_origin")
    if isinstance(case.origin, remote.Origin) and result.observed[REMOTE_BRANCH] is None:
        return _keep(REMOTE_BRANCH, subject, result, "already_absent")
    found, untracked = _obstacle(REMOTE_BRANCH, result, clears_untracked)
    if found:
        return _keep(REMOTE_BRANCH, subject, result, *found)
    if untracked:
        return _if_cleared(REMOTE_BRANCH, subject, result, CLEARED, untracked)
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
            found.append(_ROWS[target](case.subject, result, flags, found[0] if found else None, case,
                                       clears_untracked))
    # An operation may only delete what the user has seen, so it binds the files of the row.
    return found, local.Inventory(**found[0]["inventory"])
