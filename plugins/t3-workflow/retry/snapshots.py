"""Lightweight hidden-ref Git snapshots and isolated retry worktrees."""
from contextlib import contextmanager, nullcontext
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unicodedata

REF_PREFIX = "refs/t3-snapshots/"
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_COMMIT_ENV = {
    "GIT_AUTHOR_NAME": "T3 Retry",
    "GIT_AUTHOR_EMAIL": "t3-retry@local.invalid",
    "GIT_COMMITTER_NAME": "T3 Retry",
    "GIT_COMMITTER_EMAIL": "t3-retry@local.invalid",
}
_DIFF_CONFIG = (
    "-c", f"diff.orderFile={os.devnull}",
    "-c", "diff.noprefix=false",
    "-c", "diff.mnemonicPrefix=false",
    "-c", "diff.external=",
    "-c", "diff.context=3",
    "-c", "color.ui=false",
    "-c", "color.diff=false",
)
_SAFE_DIFF_FLAGS = ("--no-ext-diff", "--no-color", "--no-textconv", "--ignore-submodules=none")
_SAFE_PATCH_FLAGS = ("-p", "--binary", "--full-index", "--unified=3", "--src-prefix=a/", "--dst-prefix=b/", *_SAFE_DIFF_FLAGS)
_APPLY_CHECK_PHASE_TOKENS = (
    "does not match index",
    "does not exist in index",
    "patch failed:",
    "patch does not apply",
    "already exists in working directory",
    "wrong type",
)
_APPLY_WRITE_PHASE_TOKENS = (
    "unable to ",
    "failed to ",
    "permission denied",
    "read-only file system",
    "no space left",
)


_PRESERVED_GIT_CONFIG_VARS = frozenset({
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_CONFIG_NOSYSTEM",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
})


def _is_git_config_env(key):
    return key in _PRESERVED_GIT_CONFIG_VARS or key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))


def _env(extra=None, *, isolate_config=False):
    if isolate_config:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_NOSYSTEM"] = "1"
    else:
        # Preserve Git config-selection vars (e.g. GIT_CONFIG_GLOBAL for core.excludesFile) while stripping repo/index targeting.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or _is_git_config_env(k)}
    env["LC_ALL"] = "C"
    if extra:
        env.update(extra)
    return env


class AdoptPreMutationError(RuntimeError):
    """Raised when adopt_worktree aborts with target checkout and index guaranteed untouched."""


class NestedGitRetainedError(RuntimeError):
    """Raised when a candidate worktree is retained because it contains initialized nested Git repo(s)."""

    def __init__(self, message, *, worktree_path="", nested_repos=()):
        super().__init__(message)
        self.worktree_path = worktree_path
        self.nested_repos = list(nested_repos)


def _git(cwd, *args, extra_env=None, check=True, input_text=None, isolate_config=False, timeout=30):
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        env=_env(extra_env, isolate_config=isolate_config),
        text=True,
        errors="replace",
        input=input_text,
        capture_output=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"git {' '.join(args)} failed")
    return proc


def _git_bytes(cwd, *args, extra_env=None, check=True, input_bytes=None, isolate_config=False, timeout=30):
    """Run git preserving exact raw bytes (CRLF and non-UTF-8 safe)."""
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        env=_env(extra_env, isolate_config=isolate_config),
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise RuntimeError(err or f"git {' '.join(args)} failed")
    return proc


def _check_id(value, label="id"):
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


def repo_paths(repo):
    root = Path(repo).expanduser().resolve(strict=True)
    top = Path(_git(root, "rev-parse", "--show-toplevel").stdout.strip()).resolve()
    common_raw = _git(top, "rev-parse", "--git-common-dir").stdout.strip()
    common = (top / common_raw).resolve() if not os.path.isabs(common_raw) else Path(common_raw).resolve()
    return top, common


def worktree_base(common_dir):
    base = common_dir / "t3-retry-worktrees"
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    return base.resolve()


def _has_head(repo):
    return _git(repo, "rev-parse", "--verify", "HEAD", check=False).returncode == 0


def commit_exists(repo, sha):
    if not sha or not isinstance(sha, str):
        return False
    top, _ = repo_paths(repo)
    return _git(top, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0


def pin_snapshot_ref(repo, ref_id, sha):
    _check_id(ref_id, "ref_id")
    top, _ = repo_paths(repo)
    ref = REF_PREFIX + ref_id
    _git(top, "update-ref", ref, sha)
    return ref


def create_unique_ref(repo, ref_id, sha):
    """Atomically create refs/t3-snapshots/<ref_id> ONLY if it does not already exist (zero-OID CAS)."""
    _check_id(ref_id, "ref_id")
    top, _ = repo_paths(repo)
    ref = REF_PREFIX + ref_id
    _git(top, "update-ref", ref, sha, "")
    return ref


def commit_sha_of(repo, rev):
    top, _ = repo_paths(repo)
    return _git(top, "--no-optional-locks", "rev-parse", f"{rev}^{{commit}}", isolate_config=True).stdout.strip()


def tree_sha_of(repo, sha):
    top, _ = repo_paths(repo)
    return _git(top, "--no-optional-locks", "rev-parse", f"{sha}^{{tree}}", isolate_config=True).stdout.strip()


def index_commit_sha_of(repo, sha):
    """Read the staged-index parent commit SHA from a capture_tree_commit snapshot, or '' if unavailable."""
    top, _ = repo_paths(repo)
    parents = _git(top, "--no-optional-locks", "rev-list", "--parents", "-n", "1", sha,
                   check=False, isolate_config=True).stdout.strip().split()
    if len(parents) < 2:
        return ""
    # capture_tree_commit always attaches index_commit_sha as the final parent (2nd with HEAD, 1st on unborn repo).
    return parents[-1]


def index_tree_sha_of(repo, sha):
    """Read the staged-index parent commit's tree SHA from a capture_tree_commit snapshot, or '' if unavailable."""
    top, _ = repo_paths(repo)
    idx_commit = index_commit_sha_of(top, sha)
    if not idx_commit:
        return ""
    proc = _git(top, "--no-optional-locks", "rev-parse", f"{idx_commit}^{{tree}}", check=False, isolate_config=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _diff_patch(cwd, a, b):
    """Generate a binary unified-3 patch via plumbing diff-tree immune to user/repo Git diff config."""
    return _git_bytes(cwd, "--no-optional-locks", *_DIFF_CONFIG, "diff-tree", "-r", *_SAFE_PATCH_FLAGS, a, b,
                      isolate_config=True).stdout


def _diff_tree_raw(cwd, a, b):
    """Return {path_bytes: (old_mode, new_mode, old_sha, new_sha, status)} using plumbing diff-tree -r --raw -z."""
    raw = _git_bytes(
        cwd, "--no-optional-locks", *_DIFF_CONFIG,
        "diff-tree", "-r", "--raw", "--no-renames", "-z", *_SAFE_DIFF_FLAGS, a, b,
        isolate_config=True,
    ).stdout
    tokens = raw.split(b"\x00")
    entries = {}
    i = 0
    while i + 1 < len(tokens):
        meta = tokens[i]
        path = tokens[i + 1]
        i += 2
        if not meta or not path:
            continue
        if meta.startswith(b":"):
            parts = meta[1:].decode("ascii", errors="replace").split()
            if len(parts) >= 5:
                entries[path] = (parts[0], parts[1], parts[2], parts[3], parts[4])
    return entries


def _diff_tree_summary(cwd, a, b):
    """Return (name_status_lines, stat_text) via plumbing diff-tree -r."""
    ns = _git(cwd, "--no-optional-locks", *_DIFF_CONFIG,
              "diff-tree", "-r", "--name-status", *_SAFE_DIFF_FLAGS, a, b, isolate_config=True).stdout.splitlines()
    stat = _git(cwd, "--no-optional-locks", *_DIFF_CONFIG,
                "diff-tree", "-r", "--stat", *_SAFE_DIFF_FLAGS, a, b, isolate_config=True).stdout.strip()
    return [line for line in ns if line], stat


def _trees_equal(cwd, a, b):
    ta = _git(cwd, "--no-optional-locks", "rev-parse", f"{a}^{{tree}}", isolate_config=True).stdout.strip()
    tb = _git(cwd, "--no-optional-locks", "rev-parse", f"{b}^{{tree}}", isolate_config=True).stdout.strip()
    return bool(ta) and ta == tb


def _has_gitlink_change(cwd, a, b):
    """Detect submodule (160000 gitlink) changes that index-less `git apply` would silently ignore."""
    return any("160000" in (m1, m2) for (m1, m2, *_rest) in _diff_tree_raw(cwd, a, b).values())


def _gitlinks_in_tree(top, rev):
    """Return {path_str: gitlink_sha} for all 160000 entries in tree/commit rev."""
    if not rev:
        return {}
    proc = _git_bytes(top, "--no-optional-locks", "ls-tree", "-r", "-z", rev, check=False, isolate_config=True)
    if proc.returncode != 0:
        return {}
    out = {}
    for rec in proc.stdout.split(b"\x00"):
        if not rec or b"\t" not in rec:
            continue
        meta, path_b = rec.split(b"\t", 1)
        parts = meta.decode("ascii", errors="replace").split()
        if len(parts) >= 3 and parts[0] == "160000":
            out[path_b.decode("utf-8", errors="surrogateescape")] = parts[2]
    return out


def _inspect_status(top, extra_env=None):
    """Return (dirty_count, dirty_submodules) via status --porcelain=v2 -z --ignore-submodules=none."""
    raw = _git_bytes(
        top, "--no-optional-locks", *_DIFF_CONFIG, "-c", "status.showUntrackedFiles=normal",
        "status", "--porcelain=v2", "-z", "--ignore-submodules=none",
        extra_env=extra_env,
    ).stdout
    tokens = raw.split(b"\x00")
    dirty_count = 0
    dirty_submodules = []
    i = 0
    while i < len(tokens):
        rec = tokens[i]
        i += 1
        if not rec:
            continue
        dirty_count += 1
        kind = rec[:2]
        if kind == b"1 ":
            parts = rec.split(b" ", 8)
            if len(parts) >= 9 and parts[2].startswith(b"S") and parts[2] != b"S...":
                dirty_submodules.append(parts[8].decode("utf-8", errors="replace"))
        elif kind == b"2 ":
            parts = rec.split(b" ", 9)
            if len(parts) >= 10 and parts[2].startswith(b"S") and parts[2] != b"S...":
                dirty_submodules.append(parts[9].decode("utf-8", errors="replace"))
            i += 1  # skip origPath token
        elif kind == b"u ":
            parts = rec.split(b" ", 10)
            if len(parts) >= 11 and parts[2].startswith(b"S"):
                dirty_submodules.append(parts[10].decode("utf-8", errors="replace"))
    return dirty_count, dirty_submodules


def flock_exclusive(handle, kind, wait):
    if wait is None:
        fcntl.flock(handle, fcntl.LOCK_EX)
    else:
        from communication.group_store import wait_flock
        wait_flock(handle, kind, timeout=wait)


@contextmanager
def _checkout_adopt_lock(common_dir, top, wait=None):
    """wait: seconds until a held lock is reported as busy. None waits without a limit."""
    lock_name = f"t3-retry-adopt-{hashlib.sha256(str(top).encode()).hexdigest()[:16]}.lock"
    lock_path = Path(common_dir) / lock_name
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as fh:
        flock_exclusive(fh, "retry_checkout", wait)
        yield


def _find_nested_git_repos(top):
    """Find any nested .git file/directory inside top (excluding top/.git itself)."""
    top_str = str(top)
    found = []
    for root, dirnames, filenames in os.walk(top_str, topdown=True, followlinks=False):
        if root == top_str:
            if ".git" in dirnames:
                dirnames.remove(".git")
            continue
        if ".git" in dirnames or ".git" in filenames:
            found.append(os.path.relpath(root, top_str).replace(os.sep, "/"))
            dirnames[:] = []
    return found


def private_index(top, head_sha, directory, *, config=()):
    """Copy the index into directory and return the environment that selects the copy. The real index stays as it is.

    Clears assume-unchanged (e.g. core.ignoreStat=true) in the copy while preserving sparse-checkout (S). The preview of
    the Native UI Bridge reads through this copy too, so that it shows what capture_tree_commit records.
    config: more `-c` options for Git."""
    idx_raw = _git(top, "--no-optional-locks", "rev-parse", "--git-path", "index").stdout.strip()
    real_idx = Path(idx_raw) if os.path.isabs(idx_raw) else (Path(top) / idx_raw)
    idx = Path(directory) / "index"
    env = {"GIT_INDEX_FILE": str(idx)}
    if real_idx.is_file():
        shutil.copy2(real_idx, idx)
    elif head_sha:
        _git(top, *config, "read-tree", head_sha, extra_env=env)
    ls_raw = _git_bytes(top, "--no-optional-locks", *config, "ls-files", "-v", "-z", extra_env=env).stdout
    assume_unchanged = [rec[2:] for rec in ls_raw.split(b"\x00") if rec.startswith(b"h ") and len(rec) > 2]
    if assume_unchanged:
        _git_bytes(
            top, *config, "-c", "core.ignoreStat=false", "update-index", "--no-assume-unchanged", "-z", "--stdin",
            extra_env=env, input_bytes=b"\x00".join(assume_unchanged) + b"\x00",
        )
    return env


def capture_tree_commit(repo, message="t3-retry snapshot", *, base_sha="", check_nested_git=False):
    """Capture working tree seeded from the real index without mutating or refreshing the real index."""
    top, _ = repo_paths(repo)
    head_sha = _git(top, "--no-optional-locks", "rev-parse", "HEAD").stdout.strip() if _has_head(top) else ""

    with tempfile.TemporaryDirectory(prefix="t3-snap-idx-") as tmp:
        env = private_index(top, head_sha, tmp)
        index_tree_sha = _git(top, "write-tree", extra_env=env).stdout.strip()
        # Inspect status on the cleared temp index so assume-unchanged submodules cannot hide dirty state.
        dirty_count, dirty_submodules = _inspect_status(top, extra_env=env)
        _git(top, "-c", "core.ignoreStat=false", "add", "-A", extra_env=env)
        tree_sha = _git(top, "write-tree", extra_env=env).stdout.strip()

    # Fail-safe boundary for candidate worktrees: parent snapshots record only 160000 gitlink SHAs,
    # never child .git objects or working-tree edits. Main-repo breakpoints/backups skip the full os.walk.
    dirty_set = set(dirty_submodules)
    if check_nested_git:
        dirty_set.update(_find_nested_git_repos(top))
    if base_sha:
        dirty_set.update(_gitlink_changes(top, top, base_sha, captured_tree_sha=tree_sha))
    dirty_submodules = sorted(dirty_set)

    # Commit the staged index tree as a parent (like `git stash create`) so pinning
    # snapshotSha via a ref keeps both the working tree and staged index reachable across git gc.
    idx_args = ["commit-tree", index_tree_sha, "-m", f"{message} (index)"]
    if head_sha:
        idx_args.extend(["-p", head_sha])
    index_commit_sha = _git(top, *idx_args, extra_env=_COMMIT_ENV, isolate_config=True).stdout.strip()

    args = ["commit-tree", tree_sha, "-m", message]
    if head_sha:
        args.extend(["-p", head_sha])
    args.extend(["-p", index_commit_sha])
    snap_sha = _git(top, *args, extra_env=_COMMIT_ENV, isolate_config=True).stdout.strip()
    return dict(
        repoRoot=str(top),
        headSha=head_sha,
        snapshotSha=snap_sha,
        treeSha=tree_sha,
        indexTreeSha=index_tree_sha,
        indexCommitSha=index_commit_sha,
        dirtyCount=dirty_count,
        submoduleDirty=bool(dirty_submodules),
        dirtySubmodules=dirty_submodules,
    )


def create_snapshot(repo, snapshot_id, message="t3-retry snapshot"):
    _check_id(snapshot_id, "snapshot_id")
    top, _ = repo_paths(repo)
    info = capture_tree_commit(top, message=message)
    ref = REF_PREFIX + snapshot_id
    _git(top, "update-ref", ref, info["snapshotSha"])
    info["gitRef"] = ref
    return info


def delete_snapshot(repo, ref):
    if not isinstance(ref, str) or not ref.startswith(REF_PREFIX):
        raise ValueError("ref must be under refs/t3-snapshots/")
    top, _ = repo_paths(repo)
    _git(top, "update-ref", "-d", ref, check=False)


def candidate_worktree_path(repo, session_id, candidate_id):
    _check_id(session_id, "session_id")
    _check_id(candidate_id, "candidate_id")
    _, common = repo_paths(repo)
    base = worktree_base(common)
    dest = (base / session_id / candidate_id).resolve()
    if base not in dest.parents:
        raise ValueError("unsafe worktree target")
    return str(dest)


def create_candidate_worktree(repo, snapshot_sha, session_id, candidate_id):
    dest = Path(candidate_worktree_path(repo, session_id, candidate_id))
    top, _ = repo_paths(repo)
    if dest.exists():
        raise ValueError(f"worktree already exists: {dest}")
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        _git(top, "worktree", "add", "--detach", str(dest), snapshot_sha, timeout=120)
    except Exception as orig_exc:
        retained_msg = ""
        try:
            remove_worktree(top, str(dest), base_sha=snapshot_sha)
        except NestedGitRetainedError as nexc:
            retained_msg = f"; {nexc}"
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            pass
        if retained_msg:
            raise RuntimeError(f"{orig_exc}{retained_msg}") from orig_exc
        raise
    return str(dest)


def candidate_diff_bytes(wt_path, base_sha):
    """Capture raw-byte unified patch and display metadata from base_sha."""
    wt = Path(wt_path).expanduser().resolve()
    if not wt.is_dir():
        return dict(exists=False, files=[], stat="", patchBytes=b"", changedCount=0)
    current = capture_tree_commit(wt, message="t3-retry candidate capture", base_sha=base_sha, check_nested_git=True)
    snap_sha = current["snapshotSha"]
    name_status, stat_text = _diff_tree_summary(wt, base_sha, snap_sha)
    patch_bytes = _diff_patch(wt, base_sha, snap_sha)
    files = []
    for line in name_status:
        parts = line.split("\t")
        if len(parts) >= 2:
            files.append(dict(status=parts[0], path=parts[-1]))
    return dict(
        exists=True,
        snapshotSha=snap_sha,
        changedCount=len(files),
        files=files,
        stat=stat_text,
        patchBytes=patch_bytes,
        submoduleDirty=current["submoduleDirty"],
        dirtySubmodules=current["dirtySubmodules"],
    )


def candidate_diff(wt_path, base_sha):
    """Return JSON-safe diff summary and UTF-8-replaced patch preview."""
    raw = candidate_diff_bytes(wt_path, base_sha)
    patch_bytes = raw.pop("patchBytes", b"")
    raw["patch"] = patch_bytes.decode("utf-8", errors="replace")
    return raw


def _isolated_worktree_three_way_delta(top, live_sha, patch_bytes):
    """Fallback 3-way merge in a throwaway worktree for Git < 2.40 lacking merge-tree --merge-base."""
    with tempfile.TemporaryDirectory(prefix="t3-3way-") as tmp:
        wt = Path(tmp) / "merge"
        _git(top, "worktree", "add", "--detach", str(wt), live_sha, timeout=120)
        try:
            proc = _git_bytes(wt, "-c", "apply.ignoreWhitespace=no", "apply", "--3way", "-p1", "--whitespace=nowarn", "-",
                              check=False, input_bytes=patch_bytes)
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
                raise RuntimeError(err or "3-way merge conflict")
            merged = capture_tree_commit(wt, message="t3-retry 3way merged")
            return merged["treeSha"], _diff_patch(wt, live_sha, merged["snapshotSha"])
        finally:
            _git(top, "worktree", "remove", "--force", str(wt), check=False)
            _git(top, "worktree", "prune", check=False)


def _two_commit_merge_tree(top, base_sha, live_sha, result_sha):
    """Git 2.38/2.39 fallback: anchor two synthetic commits to base_sha so 2-arg `merge-tree --write-tree` uses base_sha."""
    live_tree = _git(top, "--no-optional-locks", "rev-parse", f"{live_sha}^{{tree}}", isolate_config=True).stdout.strip()
    res_tree = _git(top, "--no-optional-locks", "rev-parse", f"{result_sha}^{{tree}}", isolate_config=True).stdout.strip()
    c_live = _git(top, "commit-tree", live_tree, "-p", base_sha, "-m", "t3-retry live",
                  extra_env=_COMMIT_ENV, isolate_config=True).stdout.strip()
    c_res = _git(top, "commit-tree", res_tree, "-p", base_sha, "-m", "t3-retry result",
                 extra_env=_COMMIT_ENV, isolate_config=True).stdout.strip()
    return _git_bytes(top, "merge-tree", "--write-tree", c_live, c_res, check=False, isolate_config=True)


def _object_db_three_way_delta(top, base_sha, live_sha, result_sha, patch_bytes):
    """Compute a base-anchored 3-way merge in Git's object DB; returns (merged_tree_sha, delta_patch_bytes)."""
    proc = _git_bytes(
        top, "merge-tree", "--write-tree", f"--merge-base={base_sha}", live_sha, result_sha,
        check=False, isolate_config=True,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        if "unknown option" in err.lower() or "usage: git merge-tree" in err.lower():
            proc2 = _two_commit_merge_tree(top, base_sha, live_sha, result_sha)
            if proc2.returncode == 0:
                proc = proc2
            else:
                err2 = (proc2.stderr or proc2.stdout).decode("utf-8", errors="replace").strip()
                if "unknown option" in err2.lower() or "usage: git merge-tree" in err2.lower():
                    return _isolated_worktree_three_way_delta(top, live_sha, patch_bytes)
                raise RuntimeError(err2 or "3-way merge conflict")
        else:
            raise RuntimeError(err or "3-way merge conflict")
    merged_tree = proc.stdout.decode("utf-8", errors="replace").splitlines()[0].strip()
    if not merged_tree:
        raise RuntimeError("git merge-tree returned empty tree")
    return merged_tree, _diff_patch(top, live_sha, merged_tree)


def _compose_direct_tree(top, live_sha, patch_bytes):
    """Compose direct target tree purely in memory via throwaway GIT_INDEX_FILE (--cached); returns tree SHA or None."""
    with tempfile.TemporaryDirectory(prefix="t3-compose-") as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "compose.idx")}
        _git(top, "-c", "core.ignorecase=false", "read-tree", live_sha, extra_env=env, isolate_config=True)
        proc = _git_bytes(
            top, "-c", "core.ignorecase=false", "-c", "apply.ignoreWhitespace=no",
            "apply", "--cached", "-p1", "--whitespace=nowarn", "-",
            check=False, input_bytes=patch_bytes, extra_env=env, isolate_config=True,
        )
        if proc.returncode != 0:
            return None
        return _git(top, "-c", "core.ignorecase=false", "write-tree", extra_env=env, isolate_config=True).stdout.strip()


def _case_colliding_deletes(top, delta_raw):
    """Return deleted paths that alias an added path on the target filesystem (ASCII & Unicode casefold / APFS NFD)."""
    deleted = [p for p, (m1, m2, *_r) in delta_raw.items() if m2 == "000000"]
    added = [p for p, (m1, m2, *_r) in delta_raw.items() if m1 == "000000"]
    if not deleted or not added:
        return []
    added_set = set(added)
    added_decoded = [p.decode("utf-8", errors="surrogateescape") for p in added]
    added_folded = [unicodedata.normalize("NFD", s).casefold() for s in added_decoded]
    out = []
    for p in deleted:
        if p in added_set:
            continue
        s = p.decode("utf-8", errors="surrogateescape")
        sf = unicodedata.normalize("NFD", s).casefold()
        if any(af == sf or af.startswith(sf + "/") or sf.startswith(af + "/") for af in added_folded):
            out.append(p)
            continue
        del_path = top / s
        if os.path.lexists(del_path):
            for a_str in added_decoded:
                add_path = top / a_str
                try:
                    if os.path.lexists(add_path) and os.path.samefile(del_path, add_path):
                        out.append(p)
                        break
                except OSError:
                    pass
    return out


def _is_git_apply_check_phase_error(err_text):
    err_l = (err_text or "").lower()
    if any(tok in err_l for tok in _APPLY_WRITE_PHASE_TOKENS):
        return False
    return any(tok in err_l for tok in _APPLY_CHECK_PHASE_TOKENS)


def _run_temp_index_apply(top, from_sha, to_tree, delta_raw):
    """Apply tree delta using a throwaway GIT_INDEX_FILE seeded from from_sha so real .git/index is never touched.
    Returns (ok, err_text, phase1_deletes_applied)."""
    case_deletes = _case_colliding_deletes(top, delta_raw)
    with tempfile.TemporaryDirectory(prefix="t3-apply-") as tmp:
        apply_env = {"GIT_INDEX_FILE": str(Path(tmp) / "apply.idx")}
        # Seed temp index under the EXACT same user Git config as capture_tree_commit (honors autocrlf, filters, filemode).
        _git(top, "read-tree", from_sha, extra_env=apply_env)
        _git(top, "-c", "core.ignoreStat=false", "update-index", "-q", "--refresh", extra_env=apply_env, check=False)

        if case_deletes:
            mid_env = {"GIT_INDEX_FILE": str(Path(tmp) / "mid.idx")}
            _git(top, "-c", "core.ignorecase=false", "read-tree", from_sha, extra_env=mid_env, isolate_config=True)
            _git_bytes(
                top, "-c", "core.ignorecase=false", "update-index", "--force-remove", "-z", "--stdin",
                extra_env=mid_env, input_bytes=b"\x00".join(case_deletes) + b"\x00", isolate_config=True,
            )
            mid_tree = _git(top, "-c", "core.ignorecase=false", "write-tree", extra_env=mid_env, isolate_config=True).stdout.strip()
            p1 = _diff_patch(top, from_sha, mid_tree)
            p2 = _diff_patch(top, mid_tree, to_tree)
            proc1 = _git_bytes(
                top, "-c", "core.ignoreStat=false", "-c", "apply.ignoreWhitespace=no",
                "apply", "--index", "-p1", "--whitespace=nowarn", "-",
                check=False, input_bytes=p1, extra_env=apply_env, timeout=None,
            )
            if proc1.returncode != 0:
                err = (proc1.stderr or proc1.stdout).decode("utf-8", errors="replace").strip()
                return False, err, []
            proc2 = _git_bytes(
                top, "-c", "core.ignoreStat=false", "-c", "apply.ignoreWhitespace=no",
                "apply", "--index", "-p1", "--whitespace=nowarn", "-",
                check=False, input_bytes=p2, extra_env=apply_env, timeout=None,
            )
            if proc2.returncode != 0:
                err = (proc2.stderr or proc2.stdout).decode("utf-8", errors="replace").strip()
                return False, err, case_deletes
            return True, "", case_deletes

        patch = _diff_patch(top, from_sha, to_tree)
        proc = _git_bytes(
            top, "-c", "core.ignoreStat=false", "-c", "apply.ignoreWhitespace=no",
            "apply", "--index", "-p1", "--whitespace=nowarn", "-",
            check=False, input_bytes=patch, extra_env=apply_env, timeout=None,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
            return False, err, []
        return True, "", []


def _capture_disk_entry(full):
    """Capture exact on-disk kind, raw bytes/symlink target, and POSIX mode for faithful mid-write rollback."""
    try:
        st = os.lstat(full)
    except (FileNotFoundError, NotADirectoryError):
        return ("missing", None, None)
    if stat.S_ISLNK(st.st_mode):
        return ("symlink", os.readlink(full), None)
    if stat.S_ISREG(st.st_mode):
        return ("file", full.read_bytes(), stat.S_IMODE(st.st_mode))
    if stat.S_ISDIR(st.st_mode):
        return ("dir", None, stat.S_IMODE(st.st_mode))
    return ("other", None, stat.S_IMODE(st.st_mode))


def _restore_disk_entry(top, rel, entry):
    """Restore a single path to its exact captured on-disk pre-state (raw bytes, symlink, or removal)."""
    full = top / rel
    kind, data, mode = entry
    if kind == "missing":
        if os.path.lexists(full):
            if os.path.isdir(full) and not os.path.islink(full):
                shutil.rmtree(full)
            else:
                full.unlink()
        # Prune newly created empty parent directories up to top.
        parent = full.parent
        while parent != top and top in parent.parents:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
        return
    if kind == "symlink":
        full.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(full):
            if os.path.isdir(full) and not os.path.islink(full):
                shutil.rmtree(full)
            else:
                full.unlink()
        os.symlink(data, full)
        return
    if kind == "file":
        full.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(full):
            if os.path.isdir(full) and not os.path.islink(full):
                shutil.rmtree(full)
            elif os.path.islink(full):
                full.unlink()
        full.write_bytes(data)
        if mode is not None:
            os.chmod(full, mode)


def _disk_entry_matches_target(top, rel, cur, target_mode, target_oid):
    """Return True iff on-disk entry matches git apply's planned target blob/symlink (accounting for clean filters/autocrlf)."""
    kind, data, _mode = cur
    if target_mode == "000000":
        return kind == "missing"
    if target_mode == "120000":
        if kind != "symlink":
            return False
        oid = _git_bytes(top, "hash-object", "--stdin", input_bytes=os.fsencode(data),
                         isolate_config=True).stdout.decode("ascii", errors="replace").strip()
        return oid == target_oid
    if kind != "file":
        return False
    # Check both filtered hash (--path, honors clean filters/autocrlf) and raw blob hash (exact bytes written by git apply).
    oid = _git_bytes(top, "hash-object", "--stdin", "--path", rel, input_bytes=data).stdout.decode("ascii", errors="replace").strip()
    if oid == target_oid:
        return True
    raw_oid = _git_bytes(top, "hash-object", "--stdin", input_bytes=data, isolate_config=True).stdout.decode("ascii", errors="replace").strip()
    return raw_oid == target_oid


def _gitlink_changes(top, wt_target, base_sha, *, captured_tree_sha=""):
    """Unified gitlink change detector across HEAD, ALL index stages (incl. conflicts), captured tree, and working tree."""
    if not base_sha:
        return []
    if not commit_exists(top, base_sha):
        return ["<unverified-base>"]
    base_gl = _gitlinks_in_tree(top, base_sha)
    changed = set()
    # 1. HEAD tree gitlinks
    head_proc = _git(wt_target, "--no-optional-locks", "rev-parse", "--verify", "HEAD", check=False, isolate_config=True)
    if head_proc.returncode == 0 and head_proc.stdout.strip():
        head_gl = _gitlinks_in_tree(wt_target, head_proc.stdout.strip())
        for p in set(base_gl) | set(head_gl):
            if base_gl.get(p) != head_gl.get(p):
                changed.add(p)
    # 2. ALL index stages (preserve multi-stage conflict entries instead of overwriting last stage)
    idx_proc = _git_bytes(wt_target, "--no-optional-locks", "ls-files", "--stage", "-z", check=False, isolate_config=True)
    if idx_proc.returncode != 0:
        return ["<unreadable-index>"]
    stages_by_path = {}
    for rec in idx_proc.stdout.split(b"\x00"):
        if b"\t" not in rec:
            continue
        meta, path_b = rec.split(b"\t", 1)
        parts = meta.decode("ascii", errors="replace").split()
        if len(parts) >= 3:
            p_str = path_b.decode("utf-8", errors="replace")
            stages_by_path.setdefault(p_str, []).append((parts[0], parts[1], parts[2]))
    for p, entries in stages_by_path.items():
        has_gl = any(m == "160000" for m, _o, _s in entries)
        if has_gl or p in base_gl:
            if len(entries) != 1 or entries[0][2] != "0" or entries[0][0] != "160000" or entries[0][1] != base_gl.get(p):
                changed.add(p)
    for p in base_gl:
        if p not in stages_by_path:
            changed.add(p)
    # 3. Captured tree gitlinks (when called from capture_tree_commit) OR working-tree type checks on base_gl paths
    if captured_tree_sha:
        cap_gl = _gitlinks_in_tree(top, captured_tree_sha)
        for p in set(base_gl) | set(cap_gl):
            if base_gl.get(p) != cap_gl.get(p):
                changed.add(p)
    else:
        for p in base_gl:
            full = Path(wt_target) / p
            # Unstaged replacement of a gitlink directory with a regular file or symlink
            if os.path.lexists(full) and (os.path.islink(full) or not os.path.isdir(full)):
                changed.add(p)
    return sorted(changed)


def pending_adoption_state(repo, result_sha, base_sha, orig_backup_ref="", *, write_started=None, lock_held=False):
    """Classify an unfinished adoption as 'unwritten', 'landed', or 'uncertain' without mutating checkout.
    write_started is tri-state: False (explicitly pre-write), True (entered write phase), None (legacy unknown).
    lock_held: the caller holds the checkout lock. A second descriptor in this process would wait for it forever."""
    try:
        if write_started is False:
            return "unwritten"
        top, common = repo_paths(repo)
        if not orig_backup_ref or not commit_exists(top, orig_backup_ref):
            return "uncertain" if write_started is True else "unwritten"
        if not commit_exists(top, result_sha) or not commit_exists(top, base_sha):
            return "uncertain"
        with nullcontext() if lock_held else _checkout_adopt_lock(common, top):
            live_sha = capture_tree_commit(top, message="t3-retry pending state check")["snapshotSha"]
            if _trees_equal(top, live_sha, orig_backup_ref):
                # When write_started is True or unknown (legacy record with existing backup), tree == backup
                # cannot distinguish 'never wrote' from 'wrote then user reverted all'; pause as uncertain.
                return "uncertain"
            if _trees_equal(top, base_sha, result_sha):
                return "landed"
            patch_bytes = _diff_patch(top, base_sha, result_sha)
            try:
                merged_tree, _ = _object_db_three_way_delta(top, base_sha, live_sha, result_sha, patch_bytes)
            except (RuntimeError, OSError, subprocess.TimeoutExpired):
                return "uncertain"
            return "landed" if _trees_equal(top, live_sha, merged_tree) else "uncertain"
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
        return "uncertain"


def adopt_worktree(repo, result_sha, base_sha, backup_id, *, on_before_apply=None, lock_held=False):
    """Atomically apply a pinned result commit onto repo without touching the staging index (serialized per checkout).
    lock_held: as in pending_adoption_state."""
    _check_id(backup_id, "backup_id")
    applying = False
    created_backup_ref = ""
    top = None
    try:
        top, common = repo_paths(repo)
        if not commit_exists(top, result_sha):
            raise AdoptPreMutationError(f"pinned candidate commit {result_sha} is missing")

        with nullcontext() if lock_held else _checkout_adopt_lock(common, top):
            existed_before = commit_exists(top, REF_PREFIX + backup_id)
            backup = create_snapshot(top, backup_id, message="t3-retry pre-adopt backup")
            if not existed_before:
                created_backup_ref = backup["gitRef"]
            live_sha = backup["snapshotSha"]

            changed_files, stat_text = _diff_tree_summary(top, base_sha, result_sha)
            if _trees_equal(top, base_sha, result_sha):
                return dict(applied=True, empty=True, preAdoptRef=backup["gitRef"],
                            preAdoptSha=live_sha, preAdoptIndexTreeSha=backup["indexTreeSha"],
                            preAdoptIndexCommitSha=backup["indexCommitSha"], changedCount=0)

            cand_raw = _diff_tree_raw(top, base_sha, result_sha)
            if any("160000" in (m1, m2) for (m1, m2, *_rest) in cand_raw.values()):
                raise AdoptPreMutationError(
                    f"cannot adopt submodule (gitlink) pointer changes without mutating Git index "
                    f"(checkout and index untouched; backup at {backup['gitRef']})"
                )

            patch_bytes = _diff_patch(top, base_sha, result_sha)
            live_raw = _diff_tree_raw(top, base_sha, live_sha)
            final_tree = None
            if not (cand_raw.keys() & live_raw.keys()):
                if not patch_bytes.strip():
                    raise AdoptPreMutationError(
                        f"diff generated empty patch for non-empty tree delta (backup at {backup['gitRef']})"
                    )
                final_tree = _compose_direct_tree(top, live_sha, patch_bytes)

            if final_tree is None:
                try:
                    final_tree, _ = _object_db_three_way_delta(top, base_sha, live_sha, result_sha, patch_bytes)
                except RuntimeError as exc:
                    raise AdoptPreMutationError(
                        f"failed to merge candidate cleanly (checkout and index untouched; backup at {backup['gitRef']}): {exc}"
                    ) from exc

            if _trees_equal(top, live_sha, final_tree):
                return dict(applied=True, empty=True, preAdoptRef=backup["gitRef"],
                            preAdoptSha=live_sha, preAdoptIndexTreeSha=backup["indexTreeSha"],
                            preAdoptIndexCommitSha=backup["indexCommitSha"], changedCount=0)

            final_raw = _diff_tree_raw(top, live_sha, final_tree)
            if any("160000" in (m1, m2) for (m1, m2, *_rest) in final_raw.values()):
                raise AdoptPreMutationError(
                    f"cannot adopt submodule (gitlink) pointer changes without mutating Git index "
                    f"(checkout and index untouched; backup at {backup['gitRef']})"
                )

            # Capture exact raw disk bytes/modes/symlinks of target paths so mid-write rollback is byte- & mode-exact
            # even for force-staged ignored files, core.filemode=false, core.autocrlf=input, and 0o600 files.
            pre_disk = {
                p: _capture_disk_entry(top / p.decode("utf-8", errors="surrogateescape"))
                for p in final_raw
            }

            if on_before_apply is not None:
                on_before_apply()
            applying = True
            ok, err, phase1_deletes = _run_temp_index_apply(top, live_sha, final_tree, final_raw)
            if not ok:
                if not phase1_deletes and _is_git_apply_check_phase_error(err):
                    raise AdoptPreMutationError(
                        f"working tree changed externally before apply (checkout and index untouched): {err}"
                    )
                # Inspect actual on-disk state of every target path (raw bytes + POSIX mode); ignore unrelated files.
                changed_targets = {}
                for p, pre in pre_disk.items():
                    rel = p.decode("utf-8", errors="surrogateescape")
                    cur = _capture_disk_entry(top / rel)
                    if cur != pre:
                        changed_targets[p] = (rel, pre, cur)
                if not changed_targets:
                    raise AdoptPreMutationError(
                        f"adoption aborted before modifying checkout (checkout and index untouched): {err}"
                    )
                owned_paths = []
                foreign_targets = []
                for p, (rel, _pre, cur) in changed_targets.items():
                    _fm1, fm2, _fs1, fs2, _fst = final_raw[p]
                    is_owned = (
                        cur[0] == "missing"
                        or _disk_entry_matches_target(top, rel, cur, fm2, fs2)
                    )
                    if is_owned:
                        owned_paths.append(p)
                    else:
                        foreign_targets.append(p)
                if owned_paths and not foreign_targets:
                    restore_ok = True
                    for p in owned_paths:
                        rel = p.decode("utf-8", errors="surrogateescape")
                        try:
                            _restore_disk_entry(top, rel, pre_disk[p])
                            if _capture_disk_entry(top / rel) != pre_disk[p]:
                                restore_ok = False
                        except OSError:
                            restore_ok = False
                    if restore_ok and all(
                        _capture_disk_entry(top / p.decode("utf-8", errors="surrogateescape")) == pre_disk[p]
                        for p in final_raw
                    ):
                        raise AdoptPreMutationError(
                            f"adoption failed mid-write and rolled back cleanly (checkout and index untouched): {err}"
                        )
                raise RuntimeError(f"git apply failed mid-write (backup at {backup['gitRef']}): {err}")
    except AdoptPreMutationError:
        if top and created_backup_ref:
            try:
                delete_snapshot(top, created_backup_ref)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                pass
        raise
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        if not applying:
            if top and created_backup_ref:
                try:
                    delete_snapshot(top, created_backup_ref)
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    pass
            raise AdoptPreMutationError(str(exc)) from exc
        raise
    return dict(
        applied=True,
        empty=False,
        preAdoptRef=backup["gitRef"],
        preAdoptSha=live_sha,
        preAdoptIndexTreeSha=backup["indexTreeSha"],
        preAdoptIndexCommitSha=backup["indexCommitSha"],
        changedCount=len(changed_files),
        stat=stat_text,
    )


def _registration(top, target):
    """The attributes of a registered worktree, such as `locked`, or None when Git does not know the path."""
    for entry in _git(top, "worktree", "list", "--porcelain", "-z").stdout.split("\0\0"):
        names = dict(line.partition(" ")[::2] for line in entry.split("\0") if line)
        if names.get("worktree") and os.path.realpath(names["worktree"]) == str(target):
            return names
    return None


def remove_worktree(repo, wt_path, *, allow_nested_git=False, base_sha="", prune=True):
    """Safely remove ONLY worktrees located inside <git-common-dir>/t3-retry-worktrees/.
    Refuses to delete worktrees containing initialized nested Git repos or gitlink changes unless allow_nested_git=True.
    prune=False leaves stale registrations of other worktrees alone, and fails while its own one remains."""
    if not wt_path:
        return False
    top, common = repo_paths(repo)
    base = worktree_base(common)
    target = Path(wt_path).expanduser().resolve()
    if base not in target.parents:
        raise ValueError(f"refusing to remove non-retry worktree: {target}")
    if target.exists():
        if not allow_nested_git:
            nested = _find_nested_git_repos(target)
            changed_gl = _gitlink_changes(top, target, base_sha)
            protected = sorted(set(nested) | set(changed_gl))
            if protected:
                raise NestedGitRetainedError(
                    f"refusing to delete worktree containing nested git repo / gitlink changes ({', '.join(protected)}): {target}",
                    worktree_path=str(target),
                    nested_repos=protected,
                )
        proc = _git(top, "worktree", "remove", "--force", str(target), check=False)
        if proc.returncode != 0 and not prune and "locked" in (_registration(top, target) or ()):
            raise OSError(f"the worktree is locked: {target}")
        if proc.returncode != 0 and target.exists():
            shutil.rmtree(target)
        if target.exists():
            raise OSError(f"failed to remove worktree directory: {target}")
    if prune:
        _git(top, "worktree", "prune", check=False)
    else:
        # Drops only the registration that an interrupted removal of this directory may have left.
        _git(top, "worktree", "remove", "--force", str(target), check=False)
        if _registration(top, target) is not None:
            raise OSError(f"the worktree is still registered: {target}")
    parent = target.parent
    if parent != base and base in parent.parents and parent.is_dir():
        try:
            parent.rmdir()
        except OSError:
            pass
    return True
