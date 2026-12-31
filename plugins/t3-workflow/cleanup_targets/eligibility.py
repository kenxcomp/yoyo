"""The one set of checks before a deletion. Planning projects its result, and the executor repeats it for each target."""
from dataclasses import dataclass, field
import os

from inquiry import probe
from policy.cleanup_preferences import TARGETS
from retirement import gitfacts

from . import claims, facts as local, remote
from .facts import GONE, PRESENT
from .reasons import LOCAL_BRANCH, REMOTE_BRANCH, WORKTREE, Findings

PROTECTED = ("main", "master")
UNREADABLE = (OSError, ValueError, LookupError, TypeError, AttributeError, RecursionError)


@dataclass(frozen=True)
class Subject:
    """The task checkout and the branch behind one set of targets."""
    path: str
    branch: str                         # None for a detached worktree
    expected: str                       # the commit that every target has to show
    target: str                         # the target branch, or None when no record names it


@dataclass
class Case:
    """Everything that the checks look at. `bound` holds the frozen facts of an operation, and is empty for a plan."""
    repository: local.Repository
    subject: Subject
    destination: object                 # remote.Destination, remote.Unavailable, or None without an origin
    origin: object                      # remote.Origin or remote.Unavailable
    pull_requests: list                 # None when they are not known
    protected: tuple = ()               # folders whose checkout is never removed
    bound: dict = field(default_factory=dict)
    tree: str = PRESENT                 # how much of the checkout is left, which decides what can be read there
    unanswered: str = None              # what the host was asked for in vain, beside the pull requests


@dataclass
class Result:
    findings: Findings = field(default_factory=Findings)
    observed: dict = field(default_factory=lambda: dict.fromkeys(TARGETS))
    inventory: local.Inventory = field(default_factory=local.Inventory)


def _short(sha):
    return sha[:12] if sha else "nothing"


# ---- the worktree ----
def _is_protected(case, found):
    """This needs no folder, so it holds for the rest of a checkout too."""
    path = case.subject.path
    if path == case.repository.main or any(probe.is_inside(place, path) for place in case.protected):
        found.add("protected_checkout", f"{path} is the main checkout or the one of a Coordinator")
        return True
    return False


def _place(case, found):
    """Whether the path is the own worktree. Without that nothing else is read there."""
    path, repository = case.subject.path, case.repository
    kind = gitfacts.path_class(path, repository.common, repository.registered)
    if kind == gitfacts.MISSING:
        found.add("removal_incomplete", f"the registration of {path} is left, but the folder is gone")
        # Nobody can tell any more whether it was clean.
        found.add("evidence_unreadable", f"the folder {path} is gone", REMOTE_BRANCH)
    elif kind == gitfacts.FOREIGN:
        found.add("foreign_repository", f"{path} is no worktree of this repository")
    elif inner := [name for name in repository.registered if name != path and probe.is_inside(name, path)]:
        found.add("ownership_unproven", f"another worktree is inside: {inner[0]}")
    else:
        return True
    return False


def _checkout(case, found, observed):
    """The registration, a paused operation, the branch and the commit."""
    subject = case.subject
    directory = gitfacts.git_directory(subject.path, case.repository.common)
    row = case.repository.registered[subject.path]
    observed[WORKTREE] = row["head"]
    paused = local.unfinished_operation(directory)
    if paused:
        # A paused operation can detach HEAD, so it explains the differences below.
        found.add("git_operation_active", f"{paused} exists in the private Git directory")
    if case.bound.get("registration", current := local.registration(directory)) != current:
        found.add("confirmed_facts_changed", "the worktree was added again")
    if row["branch"] != subject.branch:
        found.add("confirmed_facts_changed", f"the worktree has {row['branch'] or 'no branch'} checked out")
    if row["head"] != subject.expected:
        found.add("local_tip_moved", f"HEAD is {_short(row['head'])}, expected {_short(subject.expected)}")
    if row["locked"] is not None:
        found.add("worktree_locked", f"Git has a lock on it: {row['locked'] or 'no reason was given'}")


def _files(case, result):
    """Changes that a removal would lose. `git worktree remove` would delete an ignored file without a word."""
    path, found = case.subject.path, result.findings
    hidden = local.hidden_from_status(path)
    if hidden:
        found.add("index_visibility_unknown", hidden)
    changes, _ignored = gitfacts.tree_status(path)
    for code, reason in ((False, "tracked_changes"), (True, "untracked_changes")):
        names = [change[1] for change in changes if (change[0] == "??") is code]
        if names:
            found.add(reason, some(names))
    try:
        result.inventory = local.inventory(path, case.repository.main)
    except local.TooLarge as exc:
        found.add("ignored_files_present", str(exc))
        return
    if case.bound:
        left = result.inventory
        extra = left.unknown + [name for name in left.copies if name not in case.bound["ignored"]["copies"]]
        if extra:
            found.add("ignored_files_present", some(extra))


def some(names):
    shown = ", ".join(os.fsencode(name).decode("utf-8", "backslashreplace") for name in names[:5])
    return shown + (f" and {len(names) - 5} more" if len(names) > 5 else "")


# ---- the refs ----
def _branch(case, found, observed):
    subject, main = case.subject, case.repository.main
    if subject.branch is None:
        return
    if not local.is_safe_branch(main, subject.branch) or local.is_symbolic(main, subject.branch):
        found.add("ownership_unproven", f"{subject.branch} is no plain branch")
        return
    if subject.branch in (*PROTECTED, subject.target):
        found.add("protected_branch", f"{subject.branch} is never deleted")
    groups = claims.load(main)
    if group := claims.integrating(groups, subject.branch):
        found.add("protected_branch", f"{subject.branch} is the target branch of the active group {group}")
    elif groups.unreadable:
        # The record can be the one of a group with this target branch.
        found.add("owned_by_workflow", claims.unreadable(groups))
    others = local.holders(case.repository, subject.branch, None if case.tree == GONE else subject.path)
    if others:
        found.add("branch_checked_out", f"{others[0]} has or reserves it")
    observed[LOCAL_BRANCH] = local.tip(main, subject.branch)
    if observed[LOCAL_BRANCH] not in (None, subject.expected):
        found.add("local_tip_moved", f"{subject.branch} is at {_short(observed[LOCAL_BRANCH])}, "
                                     f"expected {_short(subject.expected)}")


def _origin(case, found, observed):
    """The default branch and the task branch of a configured origin. Without an answer nothing is deleted."""
    bound, is_bound = case.bound.get("origin"), "origin" in case.bound
    if case.destination is None:
        if bound:
            found.add("confirmed_facts_changed", "origin was removed")
        return
    failed = next((item for item in (case.destination, case.origin) if isinstance(item, remote.Unavailable)), None)
    if failed or case.origin is None:
        found.add(failed.code if failed else "remote_unreachable", str(failed or "origin was not observed"))
        return
    if is_bound and (bound is None or (bound["destination"], bound["routing"])
                     != (case.destination.digest, case.destination.routing)):
        found.add("confirmed_facts_changed", "origin is configured in another way")
    if case.origin.default is None:
        found.add("default_branch_unproven", "origin names no default branch")
    elif case.subject.branch == case.origin.default:
        found.add("protected_branch", f"{case.subject.branch} is the default branch of origin")
    elif bound and bound["default"] not in (None, case.origin.default):
        found.add("confirmed_facts_changed", f"the default branch of origin is now {case.origin.default}")
    tip = case.origin.tip(case.subject.branch)
    observed[REMOTE_BRANCH] = tip
    if tip not in (None, case.subject.expected):
        found.add("remote_tip_moved", f"origin has {_short(tip)}, expected {_short(case.subject.expected)}")
    elif tip and bound and bound.get("onOrigin") is False:
        # Only a retirement binds this. The user has confirmed that origin has no such branch.
        found.add("confirmed_facts_changed", "the branch exists on origin again")


# ---- the merge ----
def _prove(case, tips, pulls):
    subject = case.subject
    _proof, failure = gitfacts.merge_proof(case.repository.main, subject.expected, subject.branch, subject.target, pulls,
                                           tips=tips, strict=True)
    if failure is None:
        return None
    code, detail = failure
    return code if code in ("pr_open", "commits_after_merge") else "merge_unproven", detail


def _merge(case, found):
    """The proof for the local targets may use every known target commit, and the one for origin only its live tip."""
    subject, main = case.subject, case.repository.main
    if subject.target is None:
        found.add("ownership_unproven", "no record names the target branch")
        return
    hosted = isinstance(case.destination, remote.Destination) and case.destination.hosted
    if hosted and subject.branch and case.pull_requests is None:
        found.add("evidence_unreadable", "the pull requests of the branch are not known")
        return
    pulls = [row for row in case.pull_requests or () if row["branch"] == subject.branch
             and not (row["fork"] and row["state"] == "open")]
    live = case.origin.tip(subject.target) if isinstance(case.origin, remote.Origin) else None
    known = [live] if live and gitfacts.exists(main, live) else []
    hint = f". origin has {_short(live)}, which is not available here before git fetch" if live and not known else ""
    failure = _prove(case, [*gitfacts.target_refs(main, subject.target), *known], pulls)
    if failure:
        found.add(failure[0], failure[1] + hint)
    elif subject.branch and case.destination:
        failure = _prove(case, known, pulls)
        if failure:
            found.add(failure[0], f"{failure[1]} on origin{hint}", REMOTE_BRANCH)
    base = next((row for row in case.pull_requests or () if row["base"] == subject.branch and row["state"] == "open"),
                None)
    if base:
        found.add("pr_base_open", f"{base['url']} would be closed")


def examine(case):
    """All findings of one case. No error can skip a check."""
    result = Result()
    found, observed = result.findings, result.observed
    steps = [lambda: _branch(case, found, observed), lambda: _origin(case, found, observed), lambda: _merge(case, found)]
    if case.tree != GONE:
        def tree():
            # The rest of a checkout says nothing about its branch and its files any more.
            if not _is_protected(case, found) and case.tree == PRESENT and _place(case, found):
                _checkout(case, found, observed)
                _files(case, result)
        steps.insert(0, tree)
    for step in steps:
        guard(found, step)
    if case.unanswered:
        found.add("evidence_unreadable", f"no usable answer for {case.unanswered}")
    return result


def guard(found, step):
    """Run one check. One that fails retains every target."""
    try:
        step()
    except UNREADABLE as exc:
        found.add("evidence_unreadable", str(exc) if isinstance(exc, (local.Unreadable, gitfacts.GitError))
                  else type(exc).__name__)
