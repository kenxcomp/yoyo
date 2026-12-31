"""Read-only facts of local worktrees: path class, tree, workflow state, child worktrees and the input digest."""
import os
from pathlib import Path
import stat
import subprocess

from communication.contracts import ROOT, decode, digest, require

WORKFLOW = ROOT / "scripts/t3-workflow-state.sh"
VALID, MISSING, FOREIGN = "valid", "missing", "foreign"
OWNED_KINDS = ("allDelegates", "replaySlots", "simulators", "buildOutputs")
KEPT = ("retain", "retained")
DONE = ("cleaned", "deleted")


class GitError(ValueError):
    """A failed Git command. It proves nothing about the repository."""


def isolate_environment():
    """Drop the Git and workflow settings of the caller, and keep Git from refreshing an index as a side effect."""
    for name in list(os.environ):
        if name.startswith(("GIT_", "T3_WF_")):
            del os.environ[name]
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"
    os.environ["GIT_NO_LAZY_FETCH"] = "1"


def git(cwd, *args, ok=(0,), env=None):
    """(exit code, stdout as text). File names that are not UTF-8 survive as surrogates. `env` adds variables."""
    try:
        # A file monitor would start a process that writes into the Git directory.
        proc = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=cwd, capture_output=True, timeout=30,
                              env={**os.environ, **env} if env else None)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(f"git {args[0]} failed: {type(exc).__name__}") from None
    if proc.returncode not in ok:
        raise GitError(f"git {args[0]} failed")
    return proc.returncode, os.fsdecode(proc.stdout)


def git_line(cwd, *args):
    return git(cwd, *args)[1].strip("\n")


def registrations(cwd):
    """Every registered worktree by resolved path, the main checkout first. `locked` and `prunable` hold the text that Git
    shows, which can be empty, or None."""
    found, entry = {}, None
    for line in git(cwd, "worktree", "list", "--porcelain", "-z")[1].split("\0"):
        name, _, value = line.partition(" ")
        if name == "worktree":
            entry = found.setdefault(os.path.realpath(value), {
                "head": None, "branch": None, "locked": None, "prunable": None})
        elif name == "HEAD":
            entry["head"] = value
        elif name == "branch":
            entry["branch"] = value.removeprefix("refs/heads/")
        elif name in ("locked", "prunable"):
            entry[name] = value
    return found


def worktrees(cwd):
    """Registered worktrees by resolved path, the main checkout first."""
    return {path: {"head": row["head"], "branch": row["branch"]} for path, row in registrations(cwd).items()}


def git_directory(path, common):
    """The Git directory of a worktree, read without Git. None when it is not a worktree of `common`.

    The `.git` file of a main checkout with a separate Git directory points to `common` itself."""
    pointer = Path(path) / ".git"
    try:
        mode = pointer.lstat().st_mode
        if stat.S_ISDIR(mode):
            found = pointer.resolve()
            return found if found == common else None
        if not stat.S_ISREG(mode):
            return None
        text = pointer.read_text().removesuffix("\n")
        found = (Path(path) / text.removeprefix("gitdir: ")).resolve(strict=True)
    except (OSError, ValueError):
        return None
    known = found == common or found.parent == common / "worktrees"
    return found if text.startswith("gitdir: ") and known else None


def path_class(path, common, registered):
    """`valid`, `missing` or `foreign`. No Git command may run at a foreign path."""
    if not isinstance(path, str) or not path.strip():
        return MISSING
    try:
        mode = os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return MISSING
    except (OSError, ValueError):
        return FOREIGN
    known = os.path.isabs(path) and stat.S_ISDIR(mode) and os.path.realpath(path) in registered
    return VALID if known and git_directory(path, common) else FOREIGN


def tree_status(path):
    """(changes, ignored paths). Changes are tracked changes and files that Git does not ignore."""
    fields = git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=traditional",
                 "--ignore-submodules=none")[1].split("\0")
    changes, ignored = [], []
    while fields:
        field = fields.pop(0)
        if not field:
            continue
        code, name = field[:2], field[3:]
        if code == "!!":
            ignored.append(name)
        else:
            # A rename or copy has its source as the next field.
            changes.append([code, name, *([fields.pop(0)] if "R" in code or "C" in code else [])])
    return sorted(changes), sorted(ignored)


def _regular(path):
    """Whether a file exists. A symlink or a special file is damage."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    require(stat.S_ISREG(mode), f"unsafe file: {path.name}")
    return True


def workflow_state(path, common):
    """The workflow state of a valid worktree, or None. Damage raises."""
    directory = git_directory(path, common)
    require(directory is not None, "the worktree has no readable Git directory")
    file = directory / "t3-workflow-state.json"
    if not _regular(file):
        return None
    # `check-stage-ready` would create a missing lock.
    require(_regular(directory / "t3-workflow-state.lock"), "the workflow state has no lock file")
    data = decode(file.read_bytes())
    require(isinstance(data, dict) and isinstance(data.get("ownership"), dict)
            and isinstance(data.get("taskMeta"), dict) and isinstance(data.get("stage"), str)
            and isinstance(data["taskMeta"].get("targetBranch"), (str, type(None)))
            and isinstance(data.get("crState"), (dict, type(None))), "invalid workflow state")
    for kind in OWNED_KINDS:
        rows = data["ownership"].get(kind)
        require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows), f"invalid ownership.{kind}")
    for row in data["ownership"]["allDelegates"] + data["ownership"]["replaySlots"]:
        require(all(isinstance(row.get(name), str) for name in ("canonicalWorktreePath", "branch", "headSha",
                                                                "disposition")), "invalid child worktree entry")
    return data


def stage_gate(path):
    """Reasons of the existing cleanup gate. An empty list means ready."""
    try:
        proc = subprocess.run(["bash", str(WORKFLOW), "check-stage-ready", "--for", "cleanup"], cwd=path,
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        raise ValueError(f"the cleanup gate failed: {type(exc).__name__}") from None
    reasons = [line[7:] for line in proc.stdout.splitlines() if line.startswith("REASON=")]
    require(proc.returncode == 0 or proc.returncode == 1 and reasons, "the cleanup gate failed")
    return [] if proc.returncode == 0 else reasons


def child_entries(ownership):
    """The recorded child worktrees as (entry, removable). A kept entry is never touched by a cleanup."""
    if not ownership:
        return []
    rows = [row for row in ownership["allDelegates"] if row["canonicalWorktreePath"]] + ownership["replaySlots"]
    return [(row, row["disposition"] not in KEPT) for row in rows]


def children(ownership, common, registered):
    """Every recorded child worktree with its state on disk."""
    found = []
    for entry, removable in child_entries(ownership):
        path = entry["canonicalWorktreePath"]
        kind = path_class(path, common, registered)
        known = registered.get(os.path.realpath(path), {}) if kind == VALID else {}
        changes, ignored = tree_status(path) if kind == VALID else ([], [])
        found.append({"path": path, "class": kind, "removable": removable, "disposition": entry["disposition"],
                      "listed": bool(path) and os.path.realpath(path) in registered,
                      "recorded": [entry["branch"], entry["headSha"]],
                      "branch": known.get("branch"), "head": known.get("head"), "changes": changes, "ignored": ignored})
    return found


def child_rows(tree):
    """The recorded child worktrees as they are on disk."""
    return [[child["path"], child["class"], child["branch"], child["head"]] for child in tree["children"]]


def leftovers(path, branch, tree):
    """Resources of the ownership manifest that no cleanup has brought to their intended end. `branch` is the one of the
    worktree itself."""
    found = []
    for child in tree["children"]:
        if child["removable"]:
            name = child["recorded"][0]
            kept = name and name != branch and exists(path, f"refs/heads/{name}")
            # A deleted folder that Git still lists is not removed.
            present = child["class"] != MISSING or child["listed"]
            if present or kept:
                found.append(child["path"] if present else name)
    ownership = tree["ownership"]
    found += [f"{row.get('role')} is active" for row in ownership["allDelegates"] if row.get("terminalState") == "active"]
    for row in ownership["simulators"]:
        ended = row.get("disposition") in ("deleted", "retained") or (
            row.get("disposition") == "closed" and row.get("origin") == "pre-existing")
        if not ended:
            found.append(f"simulator {row.get('udid')}")
    for row in ownership["buildOutputs"]:
        if row.get("disposition") not in KEPT and os.path.lexists(os.path.join(path, str(row.get("path")))):
            found.append(str(row.get("path")))
    return found


def same_manifest(before, after):
    """Whether only the disposition of recorded resources moved to a finished one. Cleanup may also decide to keep one."""
    if before is None or after is None:
        return before == after
    for kind in OWNED_KINDS:
        if len(before[kind]) != len(after[kind]):
            return False
        for old, new in zip(before[kind], after[kind]):
            ended = new.get("disposition") in (*DONE, *KEPT, "closed")
            if new != ({**old, "disposition": new["disposition"]} if ended else old):
                return False
    return True


def same_children(before, after):
    """Whether every child worktree is as it was or gone."""
    known = {row[0]: row for row in before}
    return all(row == known.get(row[0]) or row[1] == MISSING for row in after)


def input_digest(tree):
    """Digest of everything that decides what a cleanup may delete. Ignored files are judged one by one there."""
    return digest([
        tree["head"], tree["changes"], tree["ownership"],
        [[child[name] for name in ("path", "class", "branch", "head", "changes")] for child in tree["children"]]])


def read_tree(path, common, registered, state):
    """One snapshot of a valid worktree. `state` is its workflow state or None."""
    changes, ignored = tree_status(path)
    ownership = state["ownership"] if state else None
    known = registered[os.path.realpath(path)]
    return {"head": known["head"], "branch": known["branch"], "changes": changes, "ignored": ignored,
            "stage": state["stage"] if state else None, "ownership": ownership,
            "children": children(ownership, common, registered)}


def check_inputs(cwd, expected):
    """Run by a Worker in its own worktree before the first deletion."""
    try:
        root = git_line(cwd, "rev-parse", "--show-toplevel")
        common = (Path(cwd) / git_line(cwd, "rev-parse", "--git-common-dir")).resolve(strict=True)
        registered = worktrees(root)
        require(path_class(root, common, registered) == VALID, "not a registered worktree")
        found = input_digest(read_tree(root, common, registered, workflow_state(root, common)))
    except (ValueError, OSError, KeyError, RecursionError):
        return {"unchanged": False, "digest": None, "reason": "inputs_unreadable"}
    return {"unchanged": found == expected, "digest": found, "reason": None if found == expected else "inputs_changed"}


# ---- merge proof (design section 7) ----
MAX_PROBED_COMMITS = 500


def _is_ancestor(cwd, commit, of):
    return git(cwd, "merge-base", "--is-ancestor", commit, of, ok=(0, 1))[0] == 0


def exists(cwd, revision):
    return git(cwd, "rev-parse", "-q", "--verify", f"{revision}^{{commit}}", ok=(0, 1, 128))[0] == 0


def target_refs(cwd, branch):
    """Existing local and remote-tracking refs of a target branch. Nothing is fetched."""
    names = [f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"]
    names += [git_line(cwd, "for-each-ref", "--format=%(upstream)", f"refs/heads/{branch}")]
    return [name for name in dict.fromkeys(names) if name and exists(cwd, name)]


def _changed_paths(cwd, old, new):
    # Raw entries compare mode and blob, so a whitespace change is a change.
    fields = git(cwd, "diff-tree", "-r", "-z", "--raw", "--no-renames", old, new)[1].split("\0")
    return set(fields[1::2])


def _exact_content(cwd, head, target):
    """Whether one target commit after the merge base holds exactly the content of `head`."""
    code, base = git(cwd, "merge-base", head, target, ok=(0, 1))
    if code:
        return False
    paths = _changed_paths(cwd, base.strip(), head)
    if not paths:
        # Commits without a net change match every target commit, so a match would prove nothing.
        return False
    commits = git(cwd, "rev-list", f"--max-count={MAX_PROBED_COMMITS + 1}", f"{base.strip()}..{target}")[1].split()
    if len(commits) > MAX_PROBED_COMMITS:
        raise GitError("too many target commits to compare")
    return any(not paths & _changed_paths(cwd, head, commit) for commit in commits)


def merge_proof(cwd, head, branch, target, prs, *, tips=None, strict=False):
    """(proof, None) or (None, (code, evidence)). `target` None allows only the proof by a merged PR.

    A deletion passes the target commits that it accepts as `tips`, and `strict`: then commits after the merged pull
    request are refused before any content is compared."""
    opened = next((pr for pr in prs if pr["state"] == "open"), None)
    if opened:
        return None, ("pr_open", f"{opened['url']} is open")
    after = None
    try:
        refs = tips if tips is not None else target_refs(cwd, target) if target else []
        if target and not refs and tips is None:
            return None, ("target_unproven", f"the target branch {target} does not exist in this repository")
        if any(_is_ancestor(cwd, head, ref) for ref in refs):
            return "ancestor", None
        merged = [pr for pr in prs if pr["state"] == "merged" and pr["branch"] == branch
                  and target in (None, pr["base"])]
        for pr in merged:
            if pr["head"] == head or exists(cwd, pr["head"]) and _is_ancestor(cwd, head, pr["head"]):
                return "merged_pr", None
            if exists(cwd, pr["head"]) and _is_ancestor(cwd, pr["head"], head):
                after = pr["url"]
        if strict and after:
            return None, ("commits_after_merge", f"{head} has commits after the merge of {after}")
        if any(_exact_content(cwd, head, ref) for ref in refs):
            return "exact_content", None
    except GitError as exc:
        return None, ("merge_unproven", str(exc))
    if after:
        return None, ("commits_after_merge", f"{head} has commits after the merge of {after}")
    closed = next((pr for pr in prs if pr["state"] == "closed"), None)
    if closed:
        return None, ("pr_closed_unmerged", f"{closed['url']} is closed and not merged")
    if not target and not merged:
        return None, ("target_unproven", "no record names the target branch, and no merged PR proves it")
    return None, ("merge_unproven", f"{head} is not contained in {target or 'the target branch'}")


def unpushed(cwd, branch, targets):
    """Commits of a checkout that no remote and no other named branch here contains."""
    kept = [ref for name in targets if name and name != branch for ref in target_refs(cwd, name)]
    return int(git_line(cwd, "rev-list", "--count", "HEAD", "--not", "--remotes", *kept))


def origin(cwd):
    """(host, owner/repository) of the `origin` remote in lower case, or None when it names no hosted repository."""
    code, url = git(cwd, "config", "--get", "remote.origin.url", ok=(0, 1))
    return hosted_repository(url.strip()) if code == 0 else None


def hosted_repository(url):
    if "://" in url:
        scheme, _, rest = url.partition("://")
        authority, _, path = rest.partition("/")
        host = authority.rpartition("@")[2].partition(":")[0]
        if scheme == "file":
            return None
    else:
        # The short SSH form, for example git@github.com:owner/repository.git. A local path has no such colon.
        authority, colon, path = url.partition(":")
        host = authority.rpartition("@")[2]
        if not colon or "/" in authority:
            return None
    parts = path.strip("/").removesuffix(".git").split("/")
    return (host.lower(), "/".join(parts[:2]).lower()) if host and len(parts) >= 2 else None
