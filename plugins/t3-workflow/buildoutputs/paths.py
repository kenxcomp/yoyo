"""Managed build root and its marker, canonical paths, protected folders and the key of an output."""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

from communication.contracts import decode, encode, require

BASE = (".t3", "scratch", "build", "v1")
MARKER = ".t3-build-root.json"
STATE_NAME = "t3-workflow-state.json"
NONE, ABSENT, UNPROVEN, PROVEN = "none", "absent", "unproven", "proven"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
_ROOT_ID = re.compile(r"[0-9a-f]{32}")
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_MARKER_LIMIT = 65536
# A second process can see the marker between its creation and its only write.
_ATTEMPTS = 5
_PLATFORMS = {"macosx": "macos", "iphoneos": "ios", "iphonesimulator": "ios-simulator"}


# ---- paths ----
def home():
    return os.path.realpath(Path.home())


def base():
    """The folder of all managed roots. Only the home folder may be behind a symlink."""
    return os.path.join(home(), *BASE)


def canonical(path, folder="/"):
    """Resolve the part that exists and normalize the rest."""
    return os.path.realpath(os.path.join(folder, path))


def absolute(path, folder):
    """The spelling of a registered path without a look at the disk. `..` stays, because it can follow a symlink."""
    joined = os.path.join(folder, path)
    return joined if ".." in joined.split("/") else os.path.normpath(joined)


def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def repository_folder(common):
    name = os.path.basename(os.path.dirname(common)) if os.path.basename(common) == ".git" else os.path.basename(common)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip(".-")[:40] or "repo"
    return f"{slug}-{hashlib.sha256(common.encode()).hexdigest()[:12]}"


def managed_root(state):
    """The root of this generation of the state, or None without an ID."""
    if "buildRootId" not in state:
        return None
    require(isinstance(state["buildRootId"], str) and _ROOT_ID.fullmatch(state["buildRootId"]), "invalid buildRootId")
    return os.path.join(base(), repository_folder(state["gitCommonDir"]), state["buildRootId"])


def rows_of(state):
    """The registered rows of a state that nobody has validated yet."""
    rows = (state.get("ownership") or {}).get("buildOutputs")
    require(isinstance(rows, list) and all(
        isinstance(row, dict) and all(isinstance(row.get(name), str) and row[name]
                                      for name in ("path", "kind", "disposition"))
        for row in rows), "damaged build output rows")
    return rows


def row_at(state, path):
    """The registered row of a canonical path, or None."""
    return next((row for row in rows_of(state) if canonical(row["path"], state["worktreeRoot"]) == path), None)


def is_foreign(path, root):
    """Whether a canonical path lies below the folder of all roots, but not in `root`."""
    shared = os.path.realpath(base())
    return inside(path, shared) and not (root and inside(path, os.path.realpath(root)))


# ---- marker ----
def _marker(state, git_dir):
    return {"version": 1, "buildRootId": state["buildRootId"], "gitDir": str(git_dir),
            "worktreeRoot": state["worktreeRoot"], "taskBranch": state["taskBranch"]}


def _open_root(root, create=False):
    """A descriptor of the root. No component below the home folder may be a symlink."""
    fd = os.open(home(), _DIRECTORY)
    for name in os.path.relpath(root, home()).split(os.sep):
        try:
            if create:
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(name, _DIRECTORY, dir_fd=fd)
        finally:
            os.close(fd)
        fd = child
    return fd


def _in_checkout(root):
    return any(os.path.lexists(item / ".git") for item in (Path(root), *Path(root).parents))


def _read_marker(fd):
    """The marker, or None without a complete private one."""
    try:
        file = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
    except OSError:
        return None
    with os.fdopen(file, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return None
        try:
            return decode(handle.read(_MARKER_LIMIT))
        except (ValueError, RecursionError):
            return None


def _proves(fd, root, state, git_dir):
    return (os.fstat(fd).st_uid == os.getuid() and _read_marker(fd) == _marker(state, git_dir)
            and not _in_checkout(root))


def _may_exist(path):
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        pass
    return True


def root_status(state, git_dir):
    """(path, status) of the managed root. A marker allows a scan and never a deletion."""
    root = managed_root(state)
    if root is None:
        return None, NONE
    try:
        fd = _open_root(root)
    except OSError:
        return root, UNPROVEN if _may_exist(root) else ABSENT
    try:
        return root, PROVEN if _proves(fd, root, state, git_dir) else UNPROVEN
    finally:
        os.close(fd)


def create_root(state, git_dir):
    """Create what is missing and return the path of a proven root. Content without a marker is never adopted."""
    root = managed_root(state)
    require(not _in_checkout(root), f"the managed build root {root} is inside a Git working tree")
    try:
        fd = _open_root(root, create=True)
    except OSError as exc:
        raise ValueError(f"cannot open the managed build root {root}: {exc.strerror}. No folder below the home folder may "
                         "be a symlink. If only the root itself is one, run build-root with --renew") from exc
    try:
        for attempt in range(_ATTEMPTS):
            if attempt:
                time.sleep(0.02)
            if not os.listdir(fd):
                try:
                    file = os.open(MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                                   dir_fd=fd)
                except FileExistsError:
                    continue
                with os.fdopen(file, "wb") as handle:
                    handle.write(encode(_marker(state, git_dir)).encode())
            if _proves(fd, root, state, git_dir):
                return root
    finally:
        os.close(fd)
    raise ValueError(f"the managed build root {root} has content without a valid marker; "
                     "run build-root with --renew to start a new root")


# ---- protected folders ----
def checkouts(state):
    """Known roots of the repository: the main checkout and every worktree that Git lists."""
    common = state["gitCommonDir"]
    found = [state["worktreeRoot"], common]
    if os.path.basename(common) == ".git":
        found.append(os.path.dirname(common))
    for pointer in Path(common).glob("worktrees/*/gitdir"):
        try:
            found.append(os.path.dirname(pointer.read_text().strip()))
        except (OSError, ValueError):
            pass
    return [os.path.realpath(item) for item in found if item]


def has_tracked_files(path, seconds=1):
    """Whether Git tracks a file at or below the path. A repository that cannot answer within the given time, at most one
    second, counts as one that does."""
    top = next((item for item in (Path(path), *Path(path).parents) if os.path.lexists(item / ".git")), None)
    if top is None:
        return False
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        proc = subprocess.run(["git", "-c", "core.fsmonitor=false", "--literal-pathspecs", "ls-files", "-z", "--", path],
                              cwd=top, env={**env, "GIT_OPTIONAL_LOCKS": "0"}, capture_output=True,
                              timeout=max(0.01, min(1, seconds)))
    except (OSError, subprocess.TimeoutExpired):
        return True
    return proc.returncode != 0 or bool(proc.stdout)


def protected_folders(state):
    """(folders that no output may be or contain, folders that are closed as a whole), all resolved."""
    top = home()
    library = os.path.join(top, "Library")
    closed = [state["gitCommonDir"], *(os.path.join(top, name) for name in (".claude", ".codex", ".t3/userdata"))]
    exact = [*closed, "/", top, *checkouts(state), "/tmp", "/var/tmp", os.environ.get("TMPDIR") or "/tmp", "/Volumes",
             os.path.join(library, "Developer/Xcode/DerivedData"), os.path.join(library, "Caches"),
             os.path.join(top, ".t3/scratch"), base(), os.path.join(top, ".cache")]
    return [os.path.realpath(item) for item in exact], [os.path.realpath(item) for item in closed]


def is_shared(path, folders):
    """Whether a canonical path is or contains one of the `protected_folders`, or is a checkout."""
    exact, closed = folders
    return (any(inside(item, path) for item in exact) or any(inside(path, item) for item in closed)
            or os.path.lexists(os.path.join(path, ".git")))


def is_protected(path, state, folders=None):
    """Whether a canonical path is a folder that no task may own. Tracked files are checked separately."""
    return is_shared(path, folders or protected_folders(state)) or is_foreign(path, managed_root(state))


# ---- key ----
def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48].strip("-") or None


def xcode_platform(destinations, sdks):
    """The one platform of an `xcodebuild` command, or None. An unknown value is given as None in the lists."""
    def of_destination(value):
        found = re.search(r"(?:^|[,/])\s*platform\s*=\s*([^,]+)", value or "")
        return found and slug(found[1])

    def of_sdk(value):
        return slug(re.sub(r"[\d.]+$", "", value)) if value and "/" not in value else None

    names = [of_destination(value) for value in destinations]
    if not any(names) and None not in destinations:
        names = [of_sdk(value) for value in sdks]
    names = {_PLATFORMS.get(name, name) for name in names}
    return names.pop() if len(names) == 1 else None


def swift_platform():
    return "macos" if sys.platform == "darwin" else "linux"


def output_key(platform, role, delegate=None):
    """(platform, role), or None for an unknown platform. A delegate never shares a folder with a parallel build."""
    if not platform:
        return None
    if delegate:
        role = f"{role[:39]}-{hashlib.sha256(str(delegate).encode()).hexdigest()[:8]}"
    return platform, role


def key_folder(root, key):
    return os.path.join(root, "__".join(key))


def registered_folder(state, key):
    """The earliest active folder of the key that is no evidence. It is advice for reuse and allows no deletion."""
    for row in rows_of(state):
        if (row["disposition"] == "active" and row.get("class") != "evidence"
                and (row.get("platform"), row.get("role")) == key):
            path = canonical(row["path"], state["worktreeRoot"])
            if not is_foreign(path, managed_root(state)):
                return os.path.join(state["worktreeRoot"], row["path"])
    return None
