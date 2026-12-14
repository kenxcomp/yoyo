"""Lightweight hidden-ref Git snapshots and isolated retry worktrees."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

REF_PREFIX = "refs/t3-snapshots/"
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def _env(extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if extra:
        env.update(extra)
    return env


def _git(cwd, *args, extra_env=None, check=True, input_text=None):
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        env=_env(extra_env),
        text=True,
        errors="replace",
        input=input_text,
        capture_output=True,
        timeout=30,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"git {' '.join(args)} failed")
    return proc


def _git_bytes(cwd, *args, extra_env=None, check=True, input_bytes=None):
    """Run git preserving exact raw bytes (CRLF and non-UTF-8 safe)."""
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        env=_env(extra_env),
        input=input_bytes,
        capture_output=True,
        timeout=30,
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


def capture_tree_commit(repo, message="t3-retry snapshot"):
    """Capture working tree seeded from the real index (reusing stat cache & force-staged entries)."""
    top, _ = repo_paths(repo)
    head_sha = _git(top, "rev-parse", "HEAD").stdout.strip() if _has_head(top) else ""
    status_lines = [line for line in _git(top, "status", "--porcelain").stdout.splitlines() if line]
    idx_raw = _git(top, "rev-parse", "--git-path", "index").stdout.strip()
    real_idx = Path(idx_raw) if os.path.isabs(idx_raw) else (top / idx_raw)

    with tempfile.TemporaryDirectory(prefix="t3-snap-idx-") as tmp:
        idx = Path(tmp) / "index"
        env = {"GIT_INDEX_FILE": str(idx)}
        if real_idx.is_file():
            shutil.copy2(real_idx, idx)
        elif head_sha:
            _git(top, "read-tree", head_sha, extra_env=env)
        index_tree_sha = _git(top, "write-tree", extra_env=env).stdout.strip()
        _git(top, "add", "-A", extra_env=env)
        tree_sha = _git(top, "write-tree", extra_env=env).stdout.strip()
    commit_env = {
        "GIT_AUTHOR_NAME": "T3 Retry",
        "GIT_AUTHOR_EMAIL": "t3-retry@local.invalid",
        "GIT_COMMITTER_NAME": "T3 Retry",
        "GIT_COMMITTER_EMAIL": "t3-retry@local.invalid",
    }
    # Commit the staged index tree as a parent (like `git stash create`) so pinning
    # snapshotSha via a ref keeps both the working tree and staged index reachable across git gc.
    idx_args = ["commit-tree", index_tree_sha, "-m", f"{message} (index)"]
    if head_sha:
        idx_args.extend(["-p", head_sha])
    index_commit_sha = _git(top, *idx_args, extra_env=commit_env).stdout.strip()

    args = ["commit-tree", tree_sha, "-m", message]
    if head_sha:
        args.extend(["-p", head_sha])
    args.extend(["-p", index_commit_sha])
    snap_sha = _git(top, *args, extra_env=commit_env).stdout.strip()
    return dict(
        repoRoot=str(top),
        headSha=head_sha,
        snapshotSha=snap_sha,
        treeSha=tree_sha,
        indexTreeSha=index_tree_sha,
        indexCommitSha=index_commit_sha,
        dirtyCount=len(status_lines),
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


def create_candidate_worktree(repo, snapshot_sha, session_id, candidate_id):
    _check_id(session_id, "session_id")
    _check_id(candidate_id, "candidate_id")
    top, common = repo_paths(repo)
    base = worktree_base(common)
    dest = (base / session_id / candidate_id).resolve()
    if base not in dest.parents:
        raise ValueError("unsafe worktree target")
    if dest.exists():
        raise ValueError(f"worktree already exists: {dest}")
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _git(top, "worktree", "add", "--detach", str(dest), snapshot_sha)
    return str(dest)


def candidate_diff_bytes(wt_path, base_sha):
    """Capture raw-byte unified patch and display metadata from base_sha."""
    wt = Path(wt_path).expanduser().resolve()
    if not wt.is_dir():
        return dict(exists=False, files=[], stat="", patchBytes=b"", changedCount=0)
    current = capture_tree_commit(wt, message="t3-retry candidate capture")
    snap_sha = current["snapshotSha"]
    name_status = _git(wt, "diff", "--name-status", base_sha, snap_sha).stdout.splitlines()
    stat_text = _git(wt, "diff", "--stat", base_sha, snap_sha).stdout.strip()
    patch_bytes = _git_bytes(wt, "diff", "--binary", base_sha, snap_sha).stdout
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
        _git(top, "worktree", "add", "--detach", str(wt), live_sha)
        try:
            proc = _git_bytes(wt, "apply", "--3way", "--whitespace=nowarn", "-",
                              check=False, input_bytes=patch_bytes)
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
                raise RuntimeError(err or "3-way merge conflict")
            merged = capture_tree_commit(wt, message="t3-retry 3way merged")
            return _git_bytes(wt, "diff", "--binary", live_sha, merged["snapshotSha"]).stdout
        finally:
            _git(top, "worktree", "remove", "--force", str(wt), check=False)
            _git(top, "worktree", "prune", check=False)


def _two_commit_merge_tree(top, base_sha, live_sha, result_sha):
    """Git 2.38/2.39 fallback: anchor two synthetic commits to base_sha so 2-arg `merge-tree --write-tree` uses base_sha."""
    live_tree = _git(top, "rev-parse", f"{live_sha}^{{tree}}").stdout.strip()
    res_tree = _git(top, "rev-parse", f"{result_sha}^{{tree}}").stdout.strip()
    c_live = _git(top, "commit-tree", live_tree, "-p", base_sha, "-m", "t3-retry live").stdout.strip()
    c_res = _git(top, "commit-tree", res_tree, "-p", base_sha, "-m", "t3-retry result").stdout.strip()
    return _git_bytes(top, "merge-tree", "--write-tree", c_live, c_res, check=False)


def _object_db_three_way_delta(top, base_sha, live_sha, result_sha, patch_bytes):
    """Compute a base-anchored 3-way merge in Git's object DB (handles identical deletions/edits & duplicate blocks)."""
    proc = _git_bytes(
        top, "merge-tree", "--write-tree", f"--merge-base={base_sha}", live_sha, result_sha,
        check=False,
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
    return _git_bytes(top, "diff", "--binary", live_sha, merged_tree).stdout


def adopt_worktree(repo, result_sha, base_sha, backup_id):
    """Atomically apply a pinned result commit onto repo without touching the staging index."""
    _check_id(backup_id, "backup_id")
    top, _ = repo_paths(repo)
    if not commit_exists(top, result_sha):
        raise RuntimeError(f"pinned candidate commit {result_sha} is missing")
    backup = create_snapshot(top, backup_id, message="t3-retry pre-adopt backup")
    live_sha = backup["snapshotSha"]

    stat_text = _git(top, "diff", "--stat", base_sha, result_sha).stdout.strip()
    changed_files = [line for line in _git(top, "diff", "--name-status", base_sha, result_sha).stdout.splitlines() if line]
    if not changed_files:
        return dict(applied=True, empty=True, preAdoptRef=backup["gitRef"],
                    preAdoptSha=live_sha, preAdoptIndexTreeSha=backup["indexTreeSha"],
                    preAdoptIndexCommitSha=backup["indexCommitSha"], changedCount=0)

    patch_bytes = _git_bytes(top, "diff", "--binary", base_sha, result_sha).stdout
    # Allow direct atomic `git apply` ONLY when every path touched by the candidate is byte- and mode-identical
    # between base_sha and live_sha; otherwise always run base-anchored 3-way merge so hunks never shift into duplicate blocks.
    touched_raw = _git_bytes(top, "diff", "--no-renames", "--name-only", "-z", base_sha, result_sha).stdout
    touched_paths = [p.decode("utf-8", errors="surrogateescape") for p in touched_raw.split(b"\x00") if p]
    diverged = bool(touched_paths) and bool(
        _git_bytes(top, "diff", "--quiet", base_sha, live_sha, "--", *touched_paths, check=False).returncode
    )
    if not diverged:
        direct_check = _git_bytes(top, "apply", "--check", "--whitespace=nowarn", "-",
                                  check=False, input_bytes=patch_bytes)
        if direct_check.returncode == 0:
            to_apply = patch_bytes
        else:
            diverged = True
    if diverged:
        try:
            to_apply = _object_db_three_way_delta(top, base_sha, live_sha, result_sha, patch_bytes)
        except RuntimeError as exc:
            raise RuntimeError(
                f"failed to merge candidate cleanly (checkout and index untouched; backup at {backup['gitRef']}): {exc}"
            ) from exc
        if not to_apply.strip():
            return dict(applied=True, empty=True, preAdoptRef=backup["gitRef"],
                        preAdoptSha=live_sha, preAdoptIndexTreeSha=backup["indexTreeSha"],
                        preAdoptIndexCommitSha=backup["indexCommitSha"], changedCount=0)
        delta_check = _git_bytes(top, "apply", "--check", "--whitespace=nowarn", "-",
                                 check=False, input_bytes=to_apply)
        if delta_check.returncode != 0:
            err = (delta_check.stderr or delta_check.stdout).decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"failed to verify merged delta cleanly (checkout and index untouched; backup at {backup['gitRef']}): {err}"
            )

    _git_bytes(top, "apply", "--whitespace=nowarn", "-", input_bytes=to_apply)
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
            shutil.rmtree(target, ignore_errors=True)
    _git(top, "worktree", "prune", check=False)
    parent = target.parent
    if parent != base and base in parent.parents and parent.is_dir():
        try:
            parent.rmdir()
        except OSError:
            pass
    return True
