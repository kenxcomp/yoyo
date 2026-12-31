"""Read-only facts of one worktree and its branch. A fact that cannot be read raises, so nobody takes it for a good one."""
from dataclasses import dataclass, field
import os
from pathlib import Path
import stat

from communication.contracts import digest
from inquiry import probe, wire
from inquiry.journal import OWNED, Journal
from retirement import gitfacts

INVENTORY_ENTRIES, INVENTORY_BYTES = 100, 64 * 1024 * 1024
HEADS = "refs/heads/"
# What Git leaves in the private directory of a worktree while an operation is paused.
OPERATIONS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "rebase-merge", "rebase-apply", "sequencer")
_CHUNK = 1024 * 1024
PROBE_SECONDS = 20
# How much of a task checkout is left.
PRESENT, PARTIAL, GONE = "present", "partial", "gone"


class Unreadable(ValueError):
    """A fact that this machine does not show."""


class TooLarge(ValueError):
    """More ignored files than a report can disclose."""


@dataclass
class Repository:
    """The registered worktrees of one repository, read once for each check."""
    common: Path
    registered: dict                # resolved path -> registration, the main checkout first

    @property
    def main(self):
        return next(iter(self.registered))

    @classmethod
    def load(cls, cwd):
        common = (Path(cwd) / gitfacts.git_line(cwd, "rev-parse", "--git-common-dir")).resolve(strict=True)
        return cls(common, gitfacts.registrations(cwd))


@dataclass
class Inventory:
    copies: list = field(default_factory=list)
    unknown: list = field(default_factory=list)

    def shown(self):
        return {"copies": self.copies, "unknown": self.unknown}


# ---- private Git directories ----
def _exists(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise Unreadable(f"{path.name} is not readable: {type(exc).__name__}") from None
    return True


def is_missing(path):
    """Whether nothing is there for certain. An error is no proof of that."""
    try:
        return not _exists(Path(path))
    except Unreadable:
        return False


def _lines(path):
    """The lines of a small file of Git, or none without the file."""
    if not _exists(path):
        return []
    try:
        return os.fsdecode(path.read_bytes()).splitlines()
    except OSError as exc:
        raise Unreadable(f"{path.name} is not readable: {type(exc).__name__}") from None


def _held_branches(directory):
    """Every branch that a checkout has or gets back when its paused operation ends."""
    head = [line.removeprefix("ref: ") for line in _lines(directory / "HEAD") if line.startswith("ref: ")]
    paused = [line for name in ("rebase-merge", "rebase-apply") for line in _lines(directory / name / "head-name")]
    bisected = [HEADS + line.removeprefix(HEADS) for line in _lines(directory / "BISECT_START")]
    # Three lines for each ref: its name, the commit before and the commit after.
    updated = _lines(directory / "rebase-merge" / "update-refs")[::3]
    return {name.removeprefix(HEADS) for name in (*head, *paused, *bisected, *updated) if name.startswith(HEADS)}


def _registrations(common):
    """The private directory of every linked worktree, also of one that Git does not list."""
    folder = common / "worktrees"
    try:
        return [folder / name for name in sorted(os.listdir(folder))] if _exists(folder) else []
    except OSError as exc:
        raise Unreadable(f"the worktree registrations are not readable: {type(exc).__name__}") from None


def _registered_path(directory):
    """The worktree of a registration, or None when its `gitdir` names none."""
    pointer = _lines(directory / "gitdir")
    return os.path.realpath(os.path.dirname(directory / pointer[0])) if pointer and pointer[0] else None


def _private_directories(common):
    """(private directory, path of its worktree) of every checkout, also of one whose folder is gone. A registration that
    names no worktree stands for itself, because it can still hold a branch."""
    yield common, None
    for directory in _registrations(common):
        yield directory, _registered_path(directory) or str(directory)


def holders(repository, branch, path):
    """The checkouts that have or reserve this branch, except the one at `path`."""
    return [place or repository.main for directory, place in _private_directories(repository.common)
            if (place is None or place != path) and branch in _held_branches(directory)]


def own_branch(directory):
    """The branch that a worktree with a detached HEAD gets back after its paused operation, or None."""
    found = _held_branches(directory)
    return next(iter(found)) if len(found) == 1 else None


def registration(directory):
    """What identifies this registration. A worktree that was added again at the same path has another one."""
    try:
        # Git writes this file once, when it adds the worktree.
        info = (directory / "commondir").stat()
    except OSError as exc:
        raise Unreadable(f"the registration is not readable: {type(exc).__name__}") from None
    return digest([directory.name, info.st_ino, info.st_mtime_ns])


def registration_of(repository, path):
    """The identity of the registration at a path, or None for a worktree that shows none."""
    try:
        directory = gitfacts.git_directory(path, repository.common) if path in repository.registered else None
        return registration(directory) if directory else None
    except Unreadable:
        return None


def _is_bound(directory, path, bound):
    """Whether this can be the registration with the identity `bound`. Without one its path decides."""
    try:
        return registration(directory) == bound if bound else _registered_path(directory) in (path, None)
    except Unreadable:
        # One that another process has just removed is no damaged one.
        return not is_missing(directory)


def is_registered(common, path, bound):
    """Whether the bound registration is left, listed by Git or not. An error counts as a yes."""
    try:
        return any(_is_bound(directory, path, bound) for directory in _registrations(common))
    except Unreadable:
        return True


def _leads_nowhere(path, common):
    """Whether the pointer at `path` names a registration of this repository that is gone for certain."""
    try:
        lines = _lines(Path(path) / ".git")
    except Unreadable:
        return False
    if len(lines) != 1 or not lines[0].startswith("gitdir: "):
        return False
    directory = Path(os.path.realpath(Path(path) / lines[0].removeprefix("gitdir: ")))
    return directory.parent == common / "worktrees" and is_missing(directory)


def tree_left(repository, path, bound):
    """How much is left of the checkout at `path` with the registration `bound`. The one place that decides it.

    Only what is proven to be missing counts as removed. Another checkout at the same path and every damage are PRESENT, so
    that the complete checks decide about them."""
    # Git does not list a registration that it cannot read, and that one still holds its branch.
    is_left = path in repository.registered or is_registered(repository.common, path, bound)
    if is_missing(path):
        return PARTIAL if is_left else GONE
    # Git ends the registration also when it could not delete the folder, and then the pointer can be left.
    if is_missing(Path(path) / ".git") or not is_left and _leads_nowhere(path, repository.common):
        return PARTIAL
    return PRESENT


def unfinished_operation(directory):
    """The marker of a paused Git operation, or None."""
    if not os.access(directory, os.R_OK | os.X_OK):
        raise Unreadable("the private Git directory is not readable")
    return next((name for name in OPERATIONS if _exists(directory / name)), None)


# ---- refs ----
def is_safe_branch(cwd, branch):
    return (isinstance(branch, str) and not branch.startswith("-")
            and gitfacts.git(cwd, "check-ref-format", HEADS + branch, ok=(0, 1))[0] == 0)


def is_symbolic(cwd, branch):
    return gitfacts.git(cwd, "symbolic-ref", "-q", HEADS + branch, ok=(0, 1))[0] == 0


def tip(cwd, branch):
    """The commit of a local branch, or None without the branch."""
    text = gitfacts.git_line(cwd, "for-each-ref", "--format=%(refname) %(objectname)", HEADS + branch)
    return next((line.rpartition(" ")[2] for line in text.split("\n") if line.rpartition(" ")[0] == HEADS + branch), None)


def has_ref(cwd, branch):
    """Whether the branch exists. A symbolic ref that leads nowhere counts too."""
    return tip(cwd, branch) is not None or is_symbolic(cwd, branch)


# ---- files ----
def hidden_from_status(path):
    """Why the index does not show every change, or None."""
    for entry in gitfacts.git(path, "ls-files", "-v", "-z")[1].split("\0"):
        if entry and (entry[0].islower() or entry[0] == "S"):
            return f"{entry[2:]} is marked in the index"
    code, value = gitfacts.git(path, "config", "--type=bool", "--get", "core.sparseCheckout", ok=(0, 1))
    return "the checkout is sparse" if code == 0 and value.strip() == "true" else None


def _open_regular(root, name):
    """(descriptor, size) of a regular file without a symlink in its path, or None."""
    parts, folder = name.split("/"), None
    if any(part in ("", ".", "..") for part in parts):
        return None
    try:
        folder = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        for part in parts[:-1]:
            below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder)
            os.close(folder)
            folder = below
        # A FIFO would block an ordinary open.
        found = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=folder)
        info = os.fstat(found)
        if stat.S_ISREG(info.st_mode):
            return found, info.st_size
        os.close(found)
    except OSError:
        pass
    finally:
        if folder is not None:
            os.close(folder)
    return None


def _copy_size(path, main, name):
    """The size of a regular file that the main checkout has byte by byte at the same place, or None."""
    ours = _open_regular(path, name)
    if ours is None:
        return None
    with os.fdopen(ours[0], "rb") as left:
        theirs = _open_regular(main, name)
        if theirs is None:
            return None
        with os.fdopen(theirs[0], "rb") as right:
            if ours[1] != theirs[1] or ours[1] > INVENTORY_BYTES:
                return None
            while True:
                chunk = left.read(_CHUNK)
                if chunk != right.read(_CHUNK):
                    return None
                if not chunk:
                    return ours[1]


def _files(path, folder):
    """Every file below a listed folder, or None when something in it is no plain file."""
    found, waiting = [], [folder.rstrip("/")]
    while waiting:
        current = waiting.pop()
        try:
            with os.scandir(os.path.join(path, current)) as entries:
                for entry in entries:
                    name = f"{current}/{entry.name}"
                    if entry.name == ".git" or entry.is_symlink():
                        return None
                    if entry.is_dir(follow_symlinks=False):
                        waiting.append(name)
                    elif entry.is_file(follow_symlinks=False):
                        found.append(name)
                    else:
                        return None
        except OSError:
            return None
        if len(found) > INVENTORY_ENTRIES:
            break       # Already too many, unless one of these files is no copy.
    return sorted(found)


def _ignored(path):
    """The ignored entries as Git lists them. A folder without a file that Git tracks or shows is one entry."""
    fields = gitfacts.git(path, "status", "--porcelain=v1", "-z", "--untracked-files=normal", "--ignored=traditional",
                          "--ignore-submodules=none")[1].split("\0")
    found = []
    while fields:
        row = fields.pop(0)
        if row[:2] == "!!":
            found.append(row[3:])
        elif "R" in row[:2] or "C" in row[:2]:
            fields.pop(0)
    return sorted(found)


def _is_text(name):
    """Whether a report and a record can hold this name. A file name need not be valid UTF-8."""
    try:
        name.encode()
    except UnicodeEncodeError:
        return False
    return True


def inventory(path, main):
    """Every ignored entry: copies as files, and the rest as Git lists it. Raises `TooLarge`."""
    result, size = Inventory(), 0
    for name in _ignored(path):
        files = _files(path, name) if name.endswith("/") else [name]
        if not all(map(_is_text, (name, *(files or ())))):
            raise Unreadable("an ignored file has a name that no report can show")
        sizes = []
        for item in files or ():
            sizes.append(_copy_size(path, main, item))
            if sizes[-1] is None:
                break
        if files is None or None in sizes:
            result.unknown.append(name)
        else:
            result.copies += files
            size += sum(sizes)
        if len(result.copies) + len(result.unknown) > INVENTORY_ENTRIES:
            raise TooLarge(f"more than {INVENTORY_ENTRIES} ignored entries")
        if size > INVENTORY_BYTES:
            raise TooLarge("the copies are too large to compare")
    return result


# ---- resources ----
def _is_open(row, budget):
    if row["resource"]["kind"] == wire.LOCKFILE:
        return not is_missing(row["resource"]["id"])
    if row["resource"]["kind"] != wire.PORT:
        # No check exists for this kind. The settled cleanup ends one that lasts as long as the task.
        return row["lifetime"] != "task"
    try:
        return probe.fits(row, probe.look(row["resource"], budget))
    except (probe.Unverifiable, probe.OutOfTime) as exc:
        raise Unreadable(str(exc)) from None


def registered_resources(common, path):
    """The exclusive resources that this worktree has registered and that are still there."""
    budget, journal = probe.Budget(PROBE_SECONDS), Journal(common)
    return [f"{row['resource']['kind']} {row['resource']['id']}" for row in journal.rows(OWNED)
            if probe.is_same(row["worktree"], path) and _is_open(row, budget)]
