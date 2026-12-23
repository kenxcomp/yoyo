"""Decide which project a standing call belongs to and whether any session could own its decision (SR-I-6).

resolve() runs every Git command first. The functions after it are called under locks. Inactivity must be
positively established: a missing state file is fine, an unreadable one is not.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import subprocess
import time

from communication.contracts import decode, require
from communication.group_receipts import authoritative_task_binding
from communication.group_store import (
    autonomous_project_key, group_slot_key, groups_dir, lock_rank_guard, normalize_target_ref,
    normalize_worktree_path, read_private_json, ref_digest, repo_groups_lock, scan_groups, validate_group_record,
    wait_flock,
)
from communication.state import common, git

from .location import LOCK_TIMEOUT, MissingLocation, open_directory, state_base

STATE_LIMIT = 64 * 1024 * 1024
_WORKTREE_FIELDS = ("HEAD", "branch", "detached", "bare", "locked", "prunable")


class OwnerActive(ValueError):
    """A session owns, or may own, this decision."""


@dataclass(frozen=True)
class Context:
    repo: Path
    project_key: str
    common_dir: object      # Path, or None outside Git
    git_dir: object         # the worktree's private Git directory, or None
    checkouts: tuple        # every checkout of the project
    base: Path              # resolved state root

    @property
    def lock_dir(self):
        return self.common_dir or self.repo


def _cwd_key(path):
    # Matches t3-autonomous-state.sh for directories outside Git.
    raw = f"cwd:{path}"
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-")[:32]
    return f"{slug}-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:12]}"


def _in_git(repo):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    proc = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=repo, capture_output=True,
                          text=True, timeout=30, env={**env, "LC_ALL": "C"})
    # Any other failure, such as an unsafe owner, leaves the project identity unknown.
    require(proc.returncode == 0 or "not a git repository" in proc.stderr, "cannot identify the repository")
    return proc.returncode == 0


def _checkouts(repo):
    found = []
    for line in git(repo, "worktree", "list", "--porcelain").splitlines():
        field, _, value = line.partition(" ")
        if field == "worktree":
            found.append(Path(value))
        else:
            require(not line or field in _WORKTREE_FIELDS, "cannot read the worktree list")
    require(found, "cannot read the worktree list")
    if git(repo, "rev-parse", "--is-inside-work-tree") == "true":
        # With a separate Git directory the list names that directory instead of the checkout.
        found.append(Path(git(repo, "rev-parse", "--show-toplevel")))
    return tuple({*found, *(Path(os.path.realpath(item)) for item in found)})


def git_dir_of(worktree):
    return Path(git(worktree, "rev-parse", "--absolute-git-dir")).resolve(strict=True)


def resolve(repo=".", *, expected_project_key=None):
    """Run all Git work and return the Context. Call this before taking any lock."""
    root = Path(repo).resolve(strict=True)
    require(root.is_dir(), "--repo is not a directory")
    if _in_git(root):
        ctx = Context(root, autonomous_project_key(root), common(root), git_dir_of(root), _checkouts(root),
                      state_base(root))
    else:
        ctx = Context(root, _cwd_key(root), None, None, (), state_base(root))
    require(expected_project_key in (None, ctx.project_key), "the caller resolved a different project")
    return ctx


@contextmanager
def project_enable(ctx):
    """Serialize with `enable`. The lock is the project directory itself, so it never depends on the state root."""
    with lock_rank_guard("project_enable"):
        fd = os.open(ctx.lock_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            wait_flock(fd, "project_enable", timeout=LOCK_TIMEOUT)
            yield
        finally:
            os.close(fd)


def _group_slot(group_id, target_ref):
    return f"{group_id}-{ref_digest(target_ref)[:8]}"


@contextmanager
def session_slot_lock(ctx, group_id, target_ref):
    """The group's session slot lock, opened through the safe location helper (SR-I-17)."""
    with open_directory(ctx, ctx.project_key, "groups", create=True) as directory:
        with directory.lock(_group_slot(group_id, target_ref) + ".lock", "autonomous_session"):
            yield


def _names_slot(ctx, data, kind, slot):
    """Whether a disabled session says that it belongs to this project and slot. Every release writes these fields."""
    session_id, group_id, target_ref = (data.get(key) for key in ("sessionId", "groupId", "targetRef"))
    return (data.get("status") == "disabled" and data.get("projectKey") == ctx.project_key
            and data.get("coordinatorKey") == slot and isinstance(session_id, str) and len(session_id) >= 4
            and (kind != "groups" or (isinstance(group_id, str) and isinstance(target_ref, str)
                                      and _group_slot(group_id, target_ref) == slot)))


def _require_disabled(ctx, directory, kind, name):
    """Accept a missing file or an identified disabled session. Refuse all else."""
    try:
        raw = directory.read(name, STATE_LIMIT)
        if raw is None:
            return
        data = decode(raw.decode("utf-8"))
        # Python treats true as 1, so the version type needs its own check.
        require(isinstance(data, dict) and type(data.get("schemaVersion")) is int and data["schemaVersion"] == 1
                and isinstance(data.get("enabled"), bool), "corrupt session state")
        require(data["enabled"] or _names_slot(ctx, data, kind, name.removesuffix(".json")),
                "unidentified session state")
    except (ValueError, OSError, RecursionError) as exc:
        raise OwnerActive("an autonomous session file cannot be verified as inactive") from exc
    if data["enabled"]:
        raise OwnerActive("an autonomous session is active; use that session")


def require_group_slot_inactive(ctx, group_id, target_ref):
    try:
        with open_directory(ctx, ctx.project_key, "groups") as directory:
            _require_disabled(ctx, directory, "groups", _group_slot(group_id, target_ref) + ".json")
    except MissingLocation:
        pass


def _require_no_session(ctx):
    for kind in ("sessions", "groups"):
        try:
            with open_directory(ctx, ctx.project_key, kind) as directory:
                for name in directory.names():
                    if name.endswith(".json"):
                        _require_disabled(ctx, directory, kind, name)
        except MissingLocation:
            continue


def worktree_group(git_dir):
    """(groupId, targetBranch) that the worktree's workflow state names, or (None, None)."""
    if git_dir is None:
        return None, None
    path = git_dir / "t3-workflow-state.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None, None
    with os.fdopen(fd, "rb") as handle:
        state = decode(handle.read().decode("utf-8"))
    require(isinstance(state, dict) and isinstance(state.get("taskMeta"), dict), "corrupt workflow state")
    meta = state["taskMeta"]
    config = meta.get("modelConfig") or {}
    routing = config.get("_routing") or {} if isinstance(config, dict) else None
    require(isinstance(routing, dict), "corrupt workflow routing")
    group_id, branch = routing.get("groupId") or None, meta.get("targetBranch") or None
    require(all(item is None or isinstance(item, str) for item in (group_id, branch)), "corrupt workflow routing")
    return group_id, branch


def _find_active_group(ctx, group_id, target_refs):
    require(ctx.common_dir is not None, "project groups need a Git repository")
    records = [item for item in scan_groups(ctx.repo, strict=True) if item["groupId"] == group_id]
    require(len(records) == 1, "the project group cannot be resolved")
    group = records[0]
    require(group.get("status", "active") == "active", "the project group is closed")
    require(all(normalize_target_ref(ref) == group["targetRef"] for ref in target_refs if ref),
            "the target ref does not match the project group")
    return group


def require_inactive_owner(ctx, *, group_id=None, target_ref=None, git_dirs=()):
    """Return the caller's active group, or None in a standalone context. Raises when any session may own it.

    Call under project_enable. git_dirs adds the worktree of the action to the caller's own.
    """
    hints = [worktree_group(item) for item in (ctx.git_dir, *git_dirs)]
    names = {item for item in (group_id, *(hint[0] for hint in hints)) if item}
    require(len(names) <= 1, "the call names more than one project group")
    if not names:
        require(target_ref is None, "--target-ref requires --group")
        _require_no_session(ctx)
        return None
    group = _find_active_group(ctx, names.pop(), [target_ref, *(ref for name, ref in hints if name)])
    require_group_slot_inactive(ctx, group["groupId"], group["targetRef"])
    return group


@contextmanager
def active_groups_lock(ctx):
    """One rank step: every active group's exclusive lock, in slot-name order. Needs repo_groups held.

    This cannot deadlock: other code holds at most one group lock and never asks for repo_groups while holding it.
    """
    slots = sorted(group_slot_key(item["targetRef"], item.get("stream"))
                   for item in scan_groups(ctx.repo, strict=True) if item.get("status", "active") == "active")
    root = groups_dir(ctx.repo) if slots else None
    deadline = time.monotonic() + LOCK_TIMEOUT
    with lock_rank_guard("group"), ExitStack() as held:
        for slot in slots:
            fd = os.open(root / f"{slot}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            held.callback(os.close, fd)
            wait_flock(fd, "group", timeout=max(0, deadline - time.monotonic()))
        paths = [root / f"{slot}.json" for slot in slots]
        yield [validate_group_record(read_private_json(path), expected_path=path) for path in paths]


@contextmanager
def outside_every_group(ctx, *, thread_id, worktree, target_ref):
    """Refuse a task that any active group may own, and keep that true until exit (SR-I-6)."""
    worktree = normalize_worktree_path(worktree)
    with repo_groups_lock(ctx.repo), active_groups_lock(ctx) as groups:
        for group in groups:
            require(group["targetRef"] != target_ref, "an active project group owns this target branch")
            require(thread_id not in (group["leadThreadId"], group.get("activeDispatcherThreadId")),
                    "this thread coordinates an active project group")
            for task_id in group.get("tasks") or {}:
                worker, bound, _env = authoritative_task_binding(ctx.repo, group, task_id, strict=True)
                require(worker != thread_id and (not bound or normalize_worktree_path(bound) != worktree),
                        "this task belongs to an active project group")
        yield
