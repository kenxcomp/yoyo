"""Find the workflow states of this machine without a lock, a Git process or a write. It runs in the scan child."""
import os
from pathlib import Path
import stat

from communication.contracts import decode, require

from . import paths

_SIZE_LIMIT = 64 * 1024 * 1024
ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError)


def read(path):
    """The content of a regular file that is no symlink."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_size <= _SIZE_LIMIT, "not a regular file of normal size")
        return handle.read()


def git_dir_of(worktree):
    pointer = Path(worktree) / ".git"
    if stat.S_ISDIR(os.lstat(pointer).st_mode):
        return pointer.resolve()
    text = read(pointer).decode().strip()
    require(text.startswith("gitdir: "), "invalid Git pointer")
    return (Path(worktree) / text[len("gitdir: "):]).resolve()


def common_of(git_dir):
    try:
        text = read(Path(git_dir) / "commondir").decode().strip()
    except FileNotFoundError:
        return Path(git_dir)
    return (Path(git_dir) / text).resolve()


def folders(path, depth):
    """The folders exactly `depth` levels below a path. A missing path has none."""
    found = [Path(path)]
    for _ in range(depth):
        found = [Path(entry.path) for folder in found if os.path.isdir(folder)
                 for entry in sorted(os.scandir(folder), key=lambda entry: entry.name)
                 if entry.is_dir(follow_symlinks=False)]
    return found


def markers():
    """(folder, marker or None) of every folder that has the place of a managed root."""
    found = []
    for folder in folders(paths.base(), 2):
        try:
            marker = decode(read(folder / paths.MARKER))
            require(isinstance(marker, dict), "invalid marker")
        except ERRORS:
            marker = None
        found.append((folder, marker))
    return found


def repositories(common=None):
    """(common Git directories, notes) from the given one, the T3 worktrees and the managed roots."""
    found, notes = {Path(common): None} if common else {}, []
    for worktree in folders(os.path.join(paths.home(), ".t3/worktrees"), 2):
        try:
            found.setdefault(common_of(git_dir_of(worktree)))
        except FileNotFoundError:
            continue
        except ERRORS:
            notes.append(f"{worktree}: the Git pointer cannot be read")
    for _folder, marker in markers():
        try:
            git_dir = Path(marker["gitDir"])
            if git_dir.is_dir():
                found.setdefault(common_of(git_dir))
        except ERRORS:
            continue
    return list(found), notes


def git_dirs(common):
    """The Git directories of a repository that have a workflow state."""
    return [folder for folder in (Path(common), *folders(Path(common) / "worktrees", 1))
            if os.path.lexists(folder / paths.STATE_NAME)]


def other_rows(common, state_file):
    """The resolved output paths of all tasks but one, with a note for each unreadable state."""
    commons, notes = repositories(common)
    found = set()
    for shared in commons:
        for folder in git_dirs(shared):
            path = folder / paths.STATE_NAME
            if str(path) == state_file:
                continue
            try:
                state = decode(read(path))
                found.update(paths.canonical(row["path"], state["worktreeRoot"]) for row in paths.rows_of(state))
            except ERRORS:
                notes.append(f"{path}: the workflow state cannot be read")
    return {"paths": sorted(found), "notes": notes}
