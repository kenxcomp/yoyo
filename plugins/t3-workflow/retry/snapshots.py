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
# Keeps Git from clearing skip-worktree bits by itself, so the bits in a private index alone decide what it sees.
_PRIVATE_INDEX_CONFIG = (
    "-c", "core.sparseCheckout=false",
    "-c", "index.sparse=false",
    "-c", "core.ignoreStat=false",
    "-c", "core.fsmonitor=false",
    "-c", "core.untrackedCache=false",
)
_STAGE_ENTRY = re.compile(rb"([A-Za-z?]) ([0-7]{6}) ([0-9a-f]{40,64}) [0-3]\t(.+)", re.DOTALL)
# What an index entry looks like on disk (see _classify_entry).
CONTENT, GITLINK, MISSING, OBSTRUCTED = "content", "gitlink", "missing", "obstructed"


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


class WorktreeRetainedError(RuntimeError):
    """Raised when a candidate worktree is retained because removing it could lose local content."""

    def __init__(self, message, *, worktree_path=""):
        super().__init__(message)
        self.worktree_path = worktree_path


class NestedGitRetainedError(WorktreeRetainedError):
    """Raised when a candidate worktree is retained because it contains initialized nested Git repo(s)."""

    def __init__(self, message, *, worktree_path="", nested_repos=()):
        super().__init__(message, worktree_path=worktree_path)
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


def _nul_records(raw, command):
    """Split NUL-terminated output; an unterminated or empty record means that it cannot be trusted."""
    records = raw.split(b"\x00")
    if records.pop() or b"" in records:
        raise RuntimeError(f"git {command} returned malformed output")
    return records


def _path_list(paths, limit=5):
    """Bounded, printable list of raw paths for error messages."""
    paths = sorted(paths)
    names = [p[:120].decode("utf-8", errors="replace") for p in paths[:limit]]
    return ", ".join(names) + (f" and {len(paths) - limit} more" if len(paths) > limit else "")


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


def read_snapshot_ref(repo, ref):
    """Return the SHA of a snapshot ref, or '' if it does not exist. Any other state raises."""
    if not isinstance(ref, str) or not ref.startswith(REF_PREFIX):
        return ""
    top, _ = repo_paths(repo)
    proc = _git(top, "--no-optional-locks", "for-each-ref", "--format=%(refname) %(objectname)", ref, isolate_config=True)
    for line in proc.stdout.splitlines():
        name, _sep, sha = line.partition(" ")
        if name == ref:
            return sha
    # Git exits with 0 and only warns about a ref that it cannot read.
    if ref in proc.stderr:
        raise RuntimeError(proc.stderr.strip())
    return ""


def pin_rescue_ref(repo, ref_id, info, message):
    """Pin a capture under ref_id and keep every earlier capture of this ref reachable; returns (ref, sha)."""
    _check_id(ref_id, "ref_id")
    top, _ = repo_paths(repo)
    ref, sha = REF_PREFIX + ref_id, info["snapshotSha"]
    previous = read_snapshot_ref(top, ref)
    if previous:
        if (tree_sha_of(top, previous), index_tree_sha_of(top, previous)) == (info["treeSha"], info["indexTreeSha"]):
            return ref, previous
        sha, _index = _commit_capture(top, info["headSha"], info["treeSha"], info["indexTreeSha"], message,
                                      previous_sha=previous)
    # Compare-and-swap; an empty old value means that the ref must not exist yet.
    _git(top, "update-ref", ref, sha, previous)
    return ref, sha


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
    tokens = _nul_records(raw, "diff-tree")
    entries = {}
    for meta, path in zip(tokens[::2], tokens[1::2]):
        parts = meta[1:].decode("ascii", errors="replace").split()
        if not meta.startswith(b":") or len(parts) != 5:
            raise RuntimeError("git diff-tree returned malformed output")
        entries[path] = tuple(parts)
    if len(entries) * 2 != len(tokens):
        raise RuntimeError("git diff-tree returned malformed output")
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


def _inspect_status(top, extra_env=None, config=()):
    """Return (dirty_count, dirty_submodules) via status --porcelain=v2 -z --ignore-submodules=none."""
    raw = _git_bytes(
        top, "--no-optional-locks", *config, *_DIFF_CONFIG, "-c", "status.showUntrackedFiles=normal",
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


def _find_nested_git_repos(top, *, onerror=None):
    """Find any nested .git file/directory inside top (excluding top/.git itself)."""
    top_str = str(top)
    found = []
    for root, dirnames, filenames in os.walk(top_str, topdown=True, onerror=onerror, followlinks=False):
        if root == top_str:
            if ".git" in dirnames:
                dirnames.remove(".git")
            continue
        if ".git" in dirnames or ".git" in filenames:
            found.append(os.path.relpath(root, top_str).replace(os.sep, "/"))
            dirnames[:] = []
    return found


def _git_path(top, name):
    raw = _git(top, "--no-optional-locks", "rev-parse", "--git-path", name).stdout.strip()
    return Path(raw) if os.path.isabs(raw) else (Path(top) / raw)


def private_index(top, head_sha, directory, *, config=()):
    """Copy the index into directory and return the environment that selects the copy. The real index stays as it is.

    Clears assume-unchanged (e.g. core.ignoreStat=true) in the copy while preserving sparse-checkout (S). The preview of
    the Native UI Bridge reads through this copy too, so that it shows what capture_tree_commit records.
    config: more `-c` options for Git."""
    idx = Path(directory) / "index"
    env = {"GIT_INDEX_FILE": str(idx)}
    try:
        shutil.copy2(_git_path(top, "index"), idx)
    except FileNotFoundError:
        if head_sha:
            _git(top, *config, "read-tree", head_sha, extra_env=env)
    ls_raw = _git_bytes(top, "--no-optional-locks", *config, "ls-files", "-v", "-z", extra_env=env).stdout
    assume_unchanged = [rec[2:] for rec in ls_raw.split(b"\x00") if rec.startswith(b"h ") and len(rec) > 2]
    if assume_unchanged:
        _git_bytes(
            top, *config, "-c", "core.ignoreStat=false", "update-index", "--no-assume-unchanged", "-z", "--stdin",
            extra_env=env, input_bytes=b"\x00".join(assume_unchanged) + b"\x00",
        )
    return env


def _sparse_state(top):
    """Return (configured, active): core.sparseCheckout is true, and there is also a pattern file that excludes paths."""
    proc = _git(top, "config", "--type=bool", "--get", "core.sparseCheckout", check=False)
    if proc.returncode not in (0, 1):
        raise RuntimeError(proc.stderr.strip() or "cannot read core.sparseCheckout")
    if proc.stdout.strip() != "true":
        return False, False
    try:
        with open(_git_path(top, "info/sparse-checkout"), "rb"):
            return True, True
    except (FileNotFoundError, NotADirectoryError):
        return True, False


def _skip_worktree_paths(ls_raw):
    """Paths with a skip-worktree bit in `ls-files -v -z` output (`s` also has assume-unchanged)."""
    return {rec[2:] for rec in _nul_records(ls_raw, "ls-files") if rec[:2] in (b"S ", b"s ")}


def _sparse_view(top):
    """Return (active, paths with a skip-worktree bit) of the real index. Both empty: captures need no sparse handling."""
    configured, active = _sparse_state(top)
    ls_raw = _git_bytes(top, "--no-optional-locks", *(_PRIVATE_INDEX_CONFIG if configured else ()),
                        "ls-files", "-v", "-z").stdout
    return active, _skip_worktree_paths(ls_raw)


def _parse_stage_entries(raw):
    """Parse `ls-files -v --stage -z` into {path: (tag, mode, oid)}, all as bytes."""
    entries = {}
    for rec in _nul_records(raw, "ls-files"):
        match = _STAGE_ENTRY.fullmatch(rec)
        if not match or match[4] in entries:
            raise RuntimeError("git ls-files returned malformed output")
        entries[match[4]] = match.group(1, 2, 3)
    return entries


def _classify_entry(root, path, mode, parents):
    """Class of one index entry on disk. root and path are bytes; parents caches {directory: is a real directory}."""
    def probe(rel):
        try:
            return os.lstat(root + b"/" + rel).st_mode
        except (FileNotFoundError, NotADirectoryError):
            return 0

    try:
        # Look at one component at a time, because lstat follows a symlink in a parent.
        cut = path.find(b"/")
        while cut != -1:
            parent = path[:cut]
            if parent not in parents:
                parents[parent] = stat.S_ISDIR(probe(parent))
            if not parents[parent]:
                return MISSING
            cut = path.find(b"/", cut + 1)
        kind = probe(path)
        if not kind:
            return MISSING
        if stat.S_ISREG(kind) or stat.S_ISLNK(kind):
            return CONTENT
        if stat.S_ISDIR(kind):
            with os.scandir(root + b"/" + path) as children:
                empty = next(children, None) is None
            if mode == b"160000":
                return GITLINK if empty or probe(path + b"/.git") else OBSTRUCTED
            return MISSING if empty else OBSTRUCTED
    except OSError as exc:
        raise RuntimeError(f"cannot inspect {_path_list([path])}: {exc.strerror or exc}") from exc
    # Git cannot stage a socket, FIFO or device in any checkout, and it skips one without a message.
    raise RuntimeError(f"unsupported file type at tracked path {_path_list([path])}")


def _select_excluded(top, entries, active):
    """Select from {path: (has_bit, class)}; returns (excluded, reread), where reread is a superset of excluded.
    If check-rules fails, reread covers all entries, but only the bits still exclude (and protect) an entry."""
    flagged = {p for p, (has_bit, _cls) in entries.items() if has_bit}
    ask = entries.keys() - flagged
    if not active or not ask:
        return flagged, flagged
    proc = _git_bytes(top, "--no-optional-locks", "sparse-checkout", "check-rules", "-z",
                      check=False, input_bytes=b"\x00".join(ask) + b"\x00")
    included = proc.stdout.split(b"\x00")
    if proc.returncode == 0 and not included.pop() and ask.issuperset(included):
        excluded = flagged | ask.difference(included)
        return excluded, excluded
    undecided = [p for p in ask if entries[p][1] in (MISSING, OBSTRUCTED)]
    if undecided:
        raise RuntimeError(
            f"git sparse-checkout check-rules failed (it needs Git 2.41), so a deletion cannot be told from "
            f"a path outside the sparse checkout: {_path_list(undecided)}"
        )
    return flagged, set(entries)


def _collect_sparse_tree(top, env, index_tree_sha, active):
    """Stage the working tree in the private index, including paths outside the sparse rules.
    Returns (tree_sha, dirty_submodules), or raises if content could be missing from the tree."""
    def git_index(*args, paths=None):
        data = None if paths is None else b"".join(p + b"\x00" for p in paths)
        return _git_bytes(top, *_PRIVATE_INDEX_CONFIG, *args, extra_env=env, input_bytes=data)

    def set_flag(flag, paths):
        if paths:
            git_index("update-index", flag, "-z", "--stdin", paths=paths)

    index = _parse_stage_entries(git_index("ls-files", "-v", "--stage", "-z").stdout)
    root, parents, entries = os.fsencode(top), {}, {}
    for path, (tag, mode, _oid) in index.items():
        has_bit = tag in (b"S", b"s")
        if has_bit or active:
            entries[path] = (has_bit, _classify_entry(root, path, mode, parents))
    excluded, reread = _select_excluded(top, entries, active)

    protected = [p for p in excluded if entries[p][1] in (MISSING, OBSTRUCTED)]
    # Git skips the files of such a directory without a message. Files at the path of a file are left to the checks below.
    hidden = [p for p in protected if entries[p][1] == OBSTRUCTED and index[p][1] == b"160000"]
    if hidden:
        raise RuntimeError(f"files in a submodule directory without a repository cannot be captured: {_path_list(hidden)}")
    links = [p for p in excluded if entries[p][1] == GITLINK]
    # Registering an entry again drops its flags and its cached stat data, so Git has to read the content.
    content = [index[p][1] + b" " + index[p][2] + b"\t" + p for p in reread if entries[p][1] == CONTENT]
    if content:
        git_index("update-index", "-z", "--index-info", paths=content)
    set_flag("--skip-worktree", [p for p in protected if not entries[p][0]])
    set_flag("--no-skip-worktree", links)
    set_flag("--no-assume-unchanged", links)

    _count, dirty_submodules = _inspect_status(top, extra_env=env, config=_PRIVATE_INDEX_CONFIG)
    added = git_index("add", "-A").stderr.decode("utf-8", errors="replace")
    if "could not open directory" in added:
        raise RuntimeError(f"incomplete capture: {added.strip()}")
    tree_sha = git_index("write-tree").stdout.decode("ascii").strip()
    delta = _diff_tree_raw(top, index_tree_sha, tree_sha)
    # An old mode of 000000 is not in the staged tree, for example an intent-to-add placeholder.
    replaced = [p for p in protected if p in delta and delta[p][0] != "000000"]
    if replaced:
        raise RuntimeError(f"local files take the place of paths outside the sparse checkout: {_path_list(replaced)}")
    remaining = _nul_records(git_index("ls-files", "-m", "-o", "--exclude-standard", "-z").stdout, "ls-files")
    if remaining:
        raise RuntimeError(f"incomplete capture, Git did not stage: {_path_list(set(remaining))}")
    return tree_sha, dirty_submodules


def _raise_walk_error(exc):
    raise exc


def _commit_capture(top, head_sha, tree_sha, index_tree_sha, message, *, previous_sha=""):
    """Commit both trees of a capture; returns (snapshot_sha, index_commit_sha).
    previous_sha becomes the last parent of the index commit, which keeps an earlier capture reachable
    while HEAD and the staged index stay at their positions in the snapshot."""
    head = ["-p", head_sha] if head_sha else []
    previous = ["-p", previous_sha] if previous_sha else []

    def commit(tree, text, parents):
        return _git(top, "commit-tree", tree, "-m", text, *parents, extra_env=_COMMIT_ENV, isolate_config=True).stdout.strip()

    # Commit the staged index tree as a parent (like `git stash create`) so pinning
    # snapshotSha via a ref keeps both the working tree and staged index reachable across git gc.
    index_commit_sha = commit(index_tree_sha, f"{message} (index)", [*head, *previous])
    return commit(tree_sha, message, [*head, "-p", index_commit_sha]), index_commit_sha


def capture_tree_commit(repo, message="t3-retry snapshot", *, base_sha="", check_nested_git=False):
    """Capture working tree seeded from the real index without mutating or refreshing the real index."""
    top, _ = repo_paths(repo)
    head_sha = _git(top, "--no-optional-locks", "rev-parse", "HEAD").stdout.strip() if _has_head(top) else ""
    configured, active = _sparse_state(top)
    config = _PRIVATE_INDEX_CONFIG if configured else ()

    with tempfile.TemporaryDirectory(prefix="t3-snap-idx-") as tmp:
        env = private_index(top, head_sha, tmp, config=config)
        index_tree_sha = _git(top, *config, "write-tree", extra_env=env).stdout.strip()
        ls_raw = _git_bytes(top, "--no-optional-locks", *config, "ls-files", "-v", "-z", extra_env=env).stdout
        sparse = active or bool(_skip_worktree_paths(ls_raw))
        if sparse:
            tree_sha, dirty_submodules = _collect_sparse_tree(top, env, index_tree_sha, active)
            # Status cannot count paths that only the captured tree shows, so count the difference itself.
            head_tree = head_sha or _git(top, "hash-object", "-t", "tree", "--stdin", input_text="").stdout.strip()
            dirty_count = len(_diff_tree_raw(top, head_tree, tree_sha))
        else:
            # Inspect status on the cleared temp index so assume-unchanged submodules cannot hide dirty state.
            dirty_count, dirty_submodules = _inspect_status(top, extra_env=env)
            _git(top, "-c", "core.ignoreStat=false", "add", "-A", extra_env=env)
            tree_sha = _git(top, "write-tree", extra_env=env).stdout.strip()

    # Fail-safe boundary for candidate worktrees: parent snapshots record only 160000 gitlink SHAs,
    # never child .git objects or working-tree edits. Main-repo breakpoints/backups skip the full os.walk.
    dirty_set = set(dirty_submodules)
    if check_nested_git:
        dirty_set.update(_find_nested_git_repos(top, onerror=_raise_walk_error if sparse else None))
    if base_sha:
        dirty_set.update(_gitlink_changes(top, top, base_sha, captured_tree_sha=tree_sha))
    dirty_submodules = sorted(dirty_set)

    snap_sha, index_commit_sha = _commit_capture(top, head_sha, tree_sha, index_tree_sha, message)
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
            check_unpublished_worktree(top, str(dest), snapshot_sha)
            remove_worktree(top, str(dest), base_sha=snapshot_sha)
        except WorktreeRetainedError as rexc:
            retained_msg = f"; {rexc}"
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            pass
        if retained_msg:
            raise RuntimeError(f"{orig_exc}{retained_msg}") from orig_exc
        raise
    return str(dest)


def check_unpublished_worktree(repo, wt_path, base_sha):
    """Raise WorktreeRetainedError if the rollback of a candidate without a pinned result could lose local content.
    Checkouts without sparse state keep the plain rollback. An interrupted `worktree add` shows only deletions.
    The sparse state of a directory that Git cannot identify is unknown, so any content in it is retained."""
    target = Path(wt_path)
    try:
        top, _ = repo_paths(repo)
        try:
            names = os.listdir(target)
        except (FileNotFoundError, NotADirectoryError):
            return
        if not set(names) - {".git"}:
            return
        proc = _git(target, "rev-parse", "--show-toplevel", check=False)
        if proc.returncode != 0 or Path(proc.stdout.strip()).resolve() != target.resolve():
            detail = proc.stderr.strip()
            raise RuntimeError("Git does not identify the directory as a worktree of its own" + (detail and f": {detail}"))
        if not any(_sparse_view(top)) and not any(_sparse_view(target)):
            return
        info = capture_tree_commit(target, message="t3-retry rollback check", check_nested_git=True)
        local = {p for tree in (info["treeSha"], info["indexTreeSha"])
                 for p, entry in _diff_tree_raw(top, base_sha, tree).items() if entry[4] != "D"}
        if local:
            raise RuntimeError(f"it holds local changes: {_path_list(local)}")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise WorktreeRetainedError(f"retained worktree {target}: {exc}", worktree_path=str(target)) from exc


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


def _unrepresentable_deletions(top, deletions, index_tree_sha):
    """Deletions that a later capture reads as absent, protected entries (whether the files exist now or not)."""
    if not deletions:
        return []
    active, flagged = _sparse_view(top)
    if not active and not flagged:
        return []
    staged = _git_bytes(top, "--no-optional-locks", "ls-tree", "-r", "-z", "--name-only", index_tree_sha).stdout
    staged = deletions.intersection(_nul_records(staged, "ls-tree"))
    return sorted(_select_excluded(top, {p: (p in flagged, MISSING) for p in staged}, active)[0])


def _tree_without(top, tree_sha, paths):
    """Write the tree without paths, using a throwaway index."""
    with tempfile.TemporaryDirectory(prefix="t3-base-") as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "base.idx")}
        config = ("-c", "core.ignorecase=false")
        _git(top, *config, "read-tree", tree_sha, extra_env=env, isolate_config=True)
        _git_bytes(top, *config, "update-index", "--force-remove", "-z", "--stdin",
                   extra_env=env, input_bytes=b"\x00".join(paths) + b"\x00", isolate_config=True)
        return _git(top, *config, "write-tree", extra_env=env, isolate_config=True).stdout.strip()


def _run_temp_index_apply(top, from_sha, to_tree, delta_raw):
    """Apply tree delta using a throwaway GIT_INDEX_FILE seeded from from_sha so real .git/index is never touched.
    Returns (ok, err_text, phase1_deletes_applied)."""
    if not delta_raw:
        return True, "", []
    case_deletes = _case_colliding_deletes(top, delta_raw)
    with tempfile.TemporaryDirectory(prefix="t3-apply-") as tmp:
        apply_env = {"GIT_INDEX_FILE": str(Path(tmp) / "apply.idx")}
        # Seed temp index under the EXACT same user Git config as capture_tree_commit (honors autocrlf, filters, filemode).
        _git(top, "read-tree", from_sha, extra_env=apply_env)
        _git(top, "-c", "core.ignoreStat=false", "update-index", "-q", "--refresh", extra_env=apply_env, check=False)

        if case_deletes:
            mid_tree = _tree_without(top, from_sha, case_deletes)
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


def _parent_dirs(paths):
    """Return every parent directory of paths, without the top directory."""
    return {p[:i] for p in paths for i, char in enumerate(p) if char == ord("/")}


def _parent_entries(top, paths):
    """Return {parent directory: disk entry} for every parent of paths below top."""
    return {d: _capture_disk_entry(top / os.fsdecode(d)) for d in _parent_dirs(paths)}


def _capture_disk_entry(full):
    """Capture exact on-disk kind, raw bytes/symlink target/directory owner and group, and POSIX mode for faithful
    mid-write rollback. ACLs and extended attributes are not captured."""
    try:
        st = os.lstat(full)
    except (FileNotFoundError, NotADirectoryError):
        return ("missing", None, None)
    if stat.S_ISLNK(st.st_mode):
        return ("symlink", os.readlink(full), None)
    if stat.S_ISREG(st.st_mode):
        return ("file", full.read_bytes(), stat.S_IMODE(st.st_mode))
    if stat.S_ISDIR(st.st_mode):
        return ("dir", (st.st_uid, st.st_gid), stat.S_IMODE(st.st_mode))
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


def _emptied_dirs(top, delta_raw, pre_dirs):
    """Return the directories in pre_dirs that hold nothing except paths which the patch of delta_raw deletes.
    Git removes such a directory, and makes a new one if the patch also adds a path below it."""
    # A patch deletes and adds a path whose type changes (T).
    gone = {p for p, (_m1, m2, _s1, _s2, status) in delta_raw.items() if m2 == "000000" or status == "T"}
    emptied = set()
    for d in sorted((d for d, entry in pre_dirs.items() if entry[0] == "dir"), reverse=True):  # deepest first
        try:
            names = os.listdir(os.path.join(os.fsencode(top), d))
        except OSError:
            continue  # not known to be emptied, so the rollback does not touch it
        if names and all(d + b"/" + name in gone for name in names):
            gone.add(d)
            emptied.add(d)
    return emptied


def _roll_back_write(top, owned, pre_disk, pre_dirs, emptied):
    """Undo a partial `git apply` and return True iff all targets and their parents are as recorded before it.
    owned: the changed targets that hold nothing except what Git wrote. pre_disk, pre_dirs: the recorded entries of
    all targets and of their parents. emptied: from _emptied_dirs."""
    record, owned = {**pre_dirs, **pre_disk}, set(owned)

    def full(p):
        return top / os.fsdecode(p)

    def now(p):
        try:
            return _capture_disk_entry(full(p))
        except OSError:
            return ("unreadable", None, None)

    def attempt(p, action, *args):
        # Never act through a link, or below a directory that others can still enter. The comparisons report a failure.
        if all(now(d)[0] == "dir" and d not in exposed for d in _parent_dirs([p])):
            try:
                action(*args)
            except OSError:
                pass

    # 1. Directories that Git removed, replaced or made again, parents first. They are closed to others until all
    # below them is back. Any other difference of a directory is not ours, so it stays.
    kept = _parent_dirs(p for p, entry in pre_disk.items() if entry[0] != "missing" and p not in owned)
    lost, exposed = set(), set()
    for d in sorted(p for p, entry in record.items() if entry[0] == "dir"):
        entry = now(d)
        if entry[0] == "missing":
            attempt(d, os.mkdir, full(d), 0o700)
        elif entry[0] in ("file", "symlink") and d in owned:
            attempt(d, os.unlink, full(d))
            attempt(d, os.mkdir, full(d), 0o700)
        elif entry[0] == "dir" and entry != record[d] and d in emptied and d not in kept:
            attempt(d, os.chmod, full(d), 0o700)
        else:
            continue
        lost.add(d)
        kind, _owner, mode = now(d)
        if kind != "dir" or mode & 0o077:
            exposed.add(d)

    # 2. Leaves, then new parents, deepest first. A directory that existed before stays, even if it is empty.
    for p in owned:
        if record[p][0] != "dir":
            attempt(p, _restore_disk_entry, top, os.fsdecode(p), record[p])
    for d in sorted((d for d, entry in pre_dirs.items() if entry[0] == "missing"), reverse=True):
        attempt(d, os.rmdir, full(d))

    # 3. Owner, group and mode, deepest first, because an old mode can deny access to what is below. A directory stays
    # closed if anything below it is not as before, or if it does not have its old owner and group.
    wrong = {p for p, entry in record.items() if p not in lost and now(p) != entry}
    wrong |= _parent_dirs(wrong)
    for d in sorted(lost, reverse=True):
        _kind, owner, mode = record[d]
        if d not in wrong and now(d)[0] == "dir":
            if now(d)[1] != owner:
                attempt(d, os.chown, full(d), *owner)  # before chmod, because it can clear mode bits
            if now(d)[1] == owner:
                attempt(d, os.chmod, full(d), mode)
        if now(d) != record[d]:
            wrong |= _parent_dirs([d])
    return all(now(p) == entry for p, entry in record.items())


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

            lost = _unrepresentable_deletions(
                top, {p for p, (_m1, m2, *_rest) in final_raw.items() if m2 == "000000"}, backup["indexTreeSha"],
            )
            if lost:
                raise AdoptPreMutationError(
                    f"cannot adopt the deletion of paths outside the sparse checkout or with a skip-worktree bit, "
                    f"because Git would still report them as present (checkout and index untouched): {_path_list(lost)}"
                )

            # Capture exact raw disk bytes/modes/symlinks of target paths so mid-write rollback is byte- & mode-exact
            # even for force-staged ignored files, core.filemode=false, core.autocrlf=input, and 0o600 files.
            pre_disk = {
                p: _capture_disk_entry(top / p.decode("utf-8", errors="surrogateescape"))
                for p in final_raw
            }
            pre_dirs = _parent_entries(top, final_raw)

            # `git apply --index` writes an absent preimage to disk while it still checks the patch. Take these
            # targets out of the base, so that the patch adds them and the check phase writes nothing.
            root, parents = os.fsencode(top), {}
            absent = [p for p, (m1, *_rest) in final_raw.items()
                      if m1 != "000000" and _classify_entry(root, p, m1.encode(), parents) == MISSING]
            apply_base, apply_raw = live_sha, final_raw
            if absent:
                # Such an addition would be written through a symlink at a parent, out of the checkout.
                blocked = [d for d, (kind, _data, _mode) in _parent_entries(top, absent).items()
                           if kind not in ("missing", "dir")]
                if blocked:
                    raise AdoptPreMutationError(
                        f"a parent directory is replaced by another file type (checkout and index untouched): "
                        f"{_path_list(blocked)}"
                    )
                apply_base = _tree_without(top, live_sha, absent)
                apply_raw = _diff_tree_raw(top, apply_base, final_tree)

            emptied = _emptied_dirs(top, apply_raw, pre_dirs)
            if on_before_apply is not None:
                on_before_apply()
            applying = True
            ok, err, phase1_deletes = _run_temp_index_apply(top, apply_base, final_tree, apply_raw)
            if not ok:
                if not phase1_deletes and _is_git_apply_check_phase_error(err):
                    raise AdoptPreMutationError(
                        f"working tree changed externally before apply (checkout and index untouched): {err}"
                    )
                # Inspect actual on-disk state of every target path (raw bytes + POSIX mode); ignore unrelated files.
                changed_targets = {}
                replaced = {p for p, pre in pre_disk.items()
                            if pre[0] == "dir" and _capture_disk_entry(top / os.fsdecode(p))[0] != "dir"}
                for p, pre in pre_disk.items():
                    rel = p.decode("utf-8", errors="surrogateescape")
                    # Below a directory that is now a link, the path reads a file that is not this target.
                    cur = (("missing", None, None) if replaced & _parent_dirs([p])
                           else _capture_disk_entry(top / rel))
                    if cur != pre:
                        changed_targets[p] = (rel, pre, cur)
                if not changed_targets and _parent_entries(top, final_raw) == pre_dirs:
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
                if not foreign_targets and _roll_back_write(top, owned_paths, pre_disk, pre_dirs, emptied):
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
