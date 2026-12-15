"""Lightweight hidden-ref Git snapshots and isolated retry worktrees."""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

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
# Full-file context for machine-applied patches so `git apply` verifies the entire preimage atomically (zero hunk shift).
_APPLY_PATCH_FLAGS = ("-p", "--binary", "--full-index", "--unified=1000000", "--src-prefix=a/", "--dst-prefix=b/", *_SAFE_DIFF_FLAGS)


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
    """Raised when adopt_worktree aborts strictly before mutating the target checkout."""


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


def _diff_apply_patch(cwd, a, b):
    """Generate a full-context binary patch so `git apply` checks the complete file preimage without hunk shifting."""
    return _git_bytes(cwd, "--no-optional-locks", *_DIFF_CONFIG, "diff-tree", "-r", *_APPLY_PATCH_FLAGS, a, b,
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


@contextmanager
def _checkout_adopt_lock(common_dir, top):
    lock_name = f"t3-retry-adopt-{hashlib.sha256(str(top).encode()).hexdigest()[:16]}.lock"
    lock_path = Path(common_dir) / lock_name
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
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


def capture_tree_commit(repo, message="t3-retry snapshot", *, base_sha="", check_nested_git=False):
    """Capture working tree seeded from the real index without mutating or refreshing the real index."""
    top, _ = repo_paths(repo)
    head_sha = _git(top, "--no-optional-locks", "rev-parse", "HEAD").stdout.strip() if _has_head(top) else ""
    idx_raw = _git(top, "--no-optional-locks", "rev-parse", "--git-path", "index").stdout.strip()
    real_idx = Path(idx_raw) if os.path.isabs(idx_raw) else (top / idx_raw)

    with tempfile.TemporaryDirectory(prefix="t3-snap-idx-") as tmp:
        idx = Path(tmp) / "index"
        env = {"GIT_INDEX_FILE": str(idx)}
        if real_idx.is_file():
            shutil.copy2(real_idx, idx)
        elif head_sha:
            _git(top, "read-tree", head_sha, extra_env=env)
        index_tree_sha = _git(top, "write-tree", extra_env=env).stdout.strip()
        # Clear assume-unchanged (e.g. core.ignoreStat=true) in the temp index only while preserving sparse-checkout (S).
        ls_raw = _git_bytes(top, "--no-optional-locks", "ls-files", "-v", "-z", extra_env=env).stdout
        assume_unchanged = [rec[2:] for rec in ls_raw.split(b"\x00") if rec.startswith(b"h ") and len(rec) > 2]
        if assume_unchanged:
            _git_bytes(
                top, "-c", "core.ignoreStat=false", "update-index", "--no-assume-unchanged", "-z", "--stdin",
                extra_env=env, input_bytes=b"\x00".join(assume_unchanged) + b"\x00",
            )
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
        base_gitlinks = _gitlinks_in_tree(top, base_sha)
        captured_gitlinks = _gitlinks_in_tree(top, tree_sha)
        for path in set(base_gitlinks) | set(captured_gitlinks):
            if base_gitlinks.get(path) != captured_gitlinks.get(path):
                dirty_set.add(path)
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
    except Exception:
        try:
            remove_worktree(top, str(dest))
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            pass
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
            proc = _git_bytes(wt, "apply", "--3way", "-p1", "--whitespace=nowarn", "-",
                              check=False, input_bytes=patch_bytes)
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
                raise RuntimeError(err or "3-way merge conflict")
            merged = capture_tree_commit(wt, message="t3-retry 3way merged")
            return merged["treeSha"], _diff_apply_patch(wt, live_sha, merged["snapshotSha"])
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
    return merged_tree, _diff_apply_patch(top, live_sha, merged_tree)


def _ls_tree_blobs(top, rev):
    """Return {path_bytes: (mode_str, oid_str)} for all tree entries in rev."""
    raw = _git_bytes(top, "--no-optional-locks", "ls-tree", "-r", "-z", rev, isolate_config=True).stdout
    out = {}
    for rec in raw.split(b"\x00"):
        if not rec or b"\t" not in rec:
            continue
        meta, path_b = rec.split(b"\t", 1)
        parts = meta.decode("ascii", errors="replace").split()
        if len(parts) >= 3:
            out[path_b] = (parts[0], parts[2])
    return out


def _verify_live_paths_unchanged(top, live_sha, target_paths, backup_ref):
    """Verify every path about to be patched still matches live_sha byte- and mode-for-mode before git apply."""
    if not target_paths:
        return
    live_blobs = _ls_tree_blobs(top, live_sha)
    target_set = set(target_paths)
    for path_b in target_paths:
        rel = path_b.decode("utf-8", errors="surrogateescape")
        full = top / rel
        expected = live_blobs.get(path_b)
        if expected is None:
            if os.path.lexists(full):
                # Allow directory-to-file replacement when `full` is a known directory whose tracked children are being removed.
                prefix = path_b + b"/"
                live_children = [p for p in live_blobs if p.startswith(prefix)]
                if os.path.isdir(full) and not os.path.islink(full) and live_children and all(p in target_set for p in live_children):
                    continue
                raise AdoptPreMutationError(
                    f"working tree changed externally before apply ({rel} appeared); retry adoption "
                    f"(checkout and index untouched; backup at {backup_ref})"
                )
            continue
        exp_mode, exp_sha = expected
        if not os.path.lexists(full):
            raise AdoptPreMutationError(
                f"working tree changed externally before apply ({rel} disappeared); retry adoption "
                f"(checkout and index untouched; backup at {backup_ref})"
            )
        if exp_mode == "120000":
            if not os.path.islink(full):
                raise AdoptPreMutationError(
                    f"working tree changed externally before apply ({rel} mode changed); retry adoption "
                    f"(checkout and index untouched; backup at {backup_ref})"
                )
            cur_sha = _git_bytes(
                top, "hash-object", "--stdin",
                input_bytes=os.fsencode(os.readlink(full)), isolate_config=True,
            ).stdout.decode("ascii", errors="replace").strip()
        else:
            if os.path.islink(full) or not os.path.isfile(full):
                raise AdoptPreMutationError(
                    f"working tree changed externally before apply ({rel} type changed); retry adoption "
                    f"(checkout and index untouched; backup at {backup_ref})"
                )
            # Git tracks only owner-execute (S_IXUSR / 0o100) for 100755 vs 100644.
            is_exec = bool(os.stat(full).st_mode & 0o100)
            if is_exec != (exp_mode == "100755"):
                raise AdoptPreMutationError(
                    f"working tree changed externally before apply ({rel} mode changed); retry adoption "
                    f"(checkout and index untouched; backup at {backup_ref})"
                )
            cur_sha = _git(top, "hash-object", "--", str(full), isolate_config=True).stdout.strip()
        if cur_sha != exp_sha:
            raise AdoptPreMutationError(
                f"working tree changed externally before apply ({rel} modified); retry adoption "
                f"(checkout and index untouched; backup at {backup_ref})"
            )


def pending_adoption_state(repo, result_sha, base_sha, orig_backup_ref=""):
    """Classify an unfinished adoption as 'unwritten', 'landed', or 'uncertain' without mutating checkout."""
    try:
        top, common = repo_paths(repo)
        if not orig_backup_ref or not commit_exists(top, orig_backup_ref):
            return "unwritten"
        if not commit_exists(top, result_sha) or not commit_exists(top, base_sha):
            return "uncertain"
        with _checkout_adopt_lock(common, top):
            live_sha = capture_tree_commit(top, message="t3-retry pending state check")["snapshotSha"]
            if _trees_equal(top, live_sha, orig_backup_ref):
                return "unwritten"
            if _trees_equal(top, base_sha, result_sha):
                return "landed"
            patch_bytes = _diff_apply_patch(top, base_sha, result_sha)
            try:
                merged_tree, _ = _object_db_three_way_delta(top, base_sha, live_sha, result_sha, patch_bytes)
            except (RuntimeError, OSError, subprocess.TimeoutExpired):
                return "uncertain"
            return "landed" if _trees_equal(top, live_sha, merged_tree) else "uncertain"
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
        return "uncertain"


def adopt_worktree(repo, result_sha, base_sha, backup_id):
    """Atomically apply a pinned result commit onto repo without touching the staging index (serialized per checkout)."""
    _check_id(backup_id, "backup_id")
    applying = False
    try:
        top, common = repo_paths(repo)
        if not commit_exists(top, result_sha):
            raise AdoptPreMutationError(f"pinned candidate commit {result_sha} is missing")

        with _checkout_adopt_lock(common, top):
            backup = create_snapshot(top, backup_id, message="t3-retry pre-adopt backup")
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

            patch_bytes = _diff_apply_patch(top, base_sha, result_sha)
            # Allow direct atomic `git apply` ONLY when every path touched by the candidate is byte- and mode-identical
            # between base_sha and live_sha; otherwise always run base-anchored 3-way merge so hunks never shift into duplicate blocks.
            live_raw = _diff_tree_raw(top, base_sha, live_sha)
            diverged = bool(cand_raw.keys() & live_raw.keys())
            affected_paths = set(cand_raw.keys())
            if not diverged:
                if not patch_bytes.strip():
                    raise AdoptPreMutationError(
                        f"diff generated empty patch for non-empty tree delta (backup at {backup['gitRef']})"
                    )
                direct_check = _git_bytes(top, "apply", "--check", "-p1", "--whitespace=nowarn", "-",
                                          check=False, input_bytes=patch_bytes)
                if direct_check.returncode == 0:
                    to_apply = patch_bytes
                else:
                    diverged = True
            if diverged:
                try:
                    merged_tree, to_apply = _object_db_three_way_delta(top, base_sha, live_sha, result_sha, patch_bytes)
                except RuntimeError as exc:
                    raise AdoptPreMutationError(
                        f"failed to merge candidate cleanly (checkout and index untouched; backup at {backup['gitRef']}): {exc}"
                    ) from exc
                if _trees_equal(top, live_sha, merged_tree):
                    return dict(applied=True, empty=True, preAdoptRef=backup["gitRef"],
                                preAdoptSha=live_sha, preAdoptIndexTreeSha=backup["indexTreeSha"],
                                preAdoptIndexCommitSha=backup["indexCommitSha"], changedCount=0)
                merged_raw = _diff_tree_raw(top, live_sha, merged_tree)
                if any("160000" in (m1, m2) for (m1, m2, *_rest) in merged_raw.values()):
                    raise AdoptPreMutationError(
                        f"cannot adopt submodule (gitlink) pointer changes without mutating Git index "
                        f"(checkout and index untouched; backup at {backup['gitRef']})"
                    )
                if not to_apply.strip():
                    raise AdoptPreMutationError(
                        f"merged delta patch was unexpectedly empty (backup at {backup['gitRef']})"
                    )
                delta_check = _git_bytes(top, "apply", "--check", "-p1", "--whitespace=nowarn", "-",
                                         check=False, input_bytes=to_apply)
                if delta_check.returncode != 0:
                    err = (delta_check.stderr or delta_check.stdout).decode("utf-8", errors="replace").strip()
                    raise AdoptPreMutationError(
                        f"failed to verify merged delta cleanly (checkout and index untouched; backup at {backup['gitRef']}): {err}"
                    )
                affected_paths = set(merged_raw.keys())

            # Precondition check right before writing + full-file preimage patch in git apply.
            _verify_live_paths_unchanged(top, live_sha, affected_paths, backup["gitRef"])
            applying = True
            # Without --reject, `git apply` validates every file's full preimage before writing any file.
            proc = _git_bytes(top, "apply", "-p1", "--whitespace=nowarn", "-",
                              check=False, input_bytes=to_apply, timeout=None)
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
                err_l = err.lower()
                if any(tok in err_l for tok in (
                    "patch failed:", "patch does not apply", "already exists in working directory",
                    "no such file or directory", "does not match", "wrong type",
                )):
                    raise AdoptPreMutationError(
                        f"working tree changed externally during apply (checkout and index untouched; backup at {backup['gitRef']}): {err}"
                    )
                raise RuntimeError(f"git apply failed during write (backup at {backup['gitRef']}): {err}")
    except AdoptPreMutationError:
        raise
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        if not applying:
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


def remove_worktree(repo, wt_path):
    """Safely remove ONLY worktrees located inside <git-common-dir>/t3-retry-worktrees/."""
    if not wt_path:
        return False
    top, common = repo_paths(repo)
    base = worktree_base(common)
    target = Path(wt_path).expanduser().resolve()
    if base not in target.parents:
        raise ValueError(f"refusing to remove non-retry worktree: {target}")
    if target.exists():
        proc = _git(top, "worktree", "remove", "--force", str(target), check=False)
        if proc.returncode != 0 and target.exists():
            shutil.rmtree(target)
        if target.exists():
            raise OSError(f"failed to remove worktree directory: {target}")
    _git(top, "worktree", "prune", check=False)
    parent = target.parent
    if parent != base and base in parent.parents and parent.is_dir():
        try:
            parent.rmdir()
        except OSError:
            pass
    return True
