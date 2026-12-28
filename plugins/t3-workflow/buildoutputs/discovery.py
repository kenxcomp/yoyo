"""Find the workflow states of this machine without a lock, a Git process or a write. It runs in the scan child.

Functions with the parameter `unread` add a note to it for each folder that exists but cannot be read.
"""
import os
from pathlib import Path
import stat

from communication.contracts import decode, require

from . import paths

_SIZE_LIMIT = 64 * 1024 * 1024
ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError)
MISSING = (FileNotFoundError, NotADirectoryError)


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


def unreadable(folder):
    return f"{folder}: this folder cannot be read"


def _children(folder, unread):
    try:
        with os.scandir(folder) as found:
            return [Path(entry.path) for entry in sorted(found, key=lambda entry: entry.name)
                    if entry.is_dir(follow_symlinks=False)]
    except MISSING:
        return []
    except OSError:
        unread.append(unreadable(folder))
        return []


def folders(path, depth, unread):
    """The folders exactly `depth` levels below a path. A missing path has none."""
    found = [Path(path)]
    for _ in range(depth):
        found = [child for folder in found for child in _children(folder, unread)]
    return found


def markers(unread):
    """(folder, marker or None) of every folder that has the place of a managed root."""
    found = []
    for folder in folders(paths.base(), 2, unread):
        try:
            marker = decode(read(folder / paths.MARKER))
            require(isinstance(marker, dict), "invalid marker")
        except ERRORS:
            marker = None
        found.append((folder, marker))
    return found


def repositories(common, unread):
    """(common Git directories, notes) from the given one, the T3 worktrees and the managed roots."""
    found, notes = {Path(common): None} if common else {}, []
    for worktree in folders(os.path.join(paths.home(), ".t3/worktrees"), 2, unread):
        try:
            found.setdefault(common_of(git_dir_of(worktree)))
        except FileNotFoundError:
            continue
        except ERRORS:
            notes.append(f"{worktree}: the Git pointer cannot be read")
    for _folder, marker in markers(unread):
        try:
            git_dir = Path(marker["gitDir"])
            if git_dir.is_dir():
                found.setdefault(common_of(git_dir))
        except ERRORS:
            continue
    return list(found), notes


def git_dirs(common, unread):
    """The Git directories of a repository that have a workflow state."""
    found = []
    for folder in (Path(common), *folders(Path(common) / "worktrees", 1, unread)):
        try:
            os.lstat(folder / paths.STATE_NAME)
            found.append(folder)
        except MISSING:
            pass
        except OSError:
            unread.append(unreadable(folder))
    return found


def other_rows(common, state_file):
    """The resolved output paths of all tasks but one, with a note for each unreadable state or folder."""
    unread = []
    commons, notes = repositories(common, unread)
    found = set()
    for shared in commons:
        for folder in git_dirs(shared, unread):
            path = folder / paths.STATE_NAME
            if str(path) == state_file:
                continue
            try:
                state = decode(read(path))
                found.update(paths.canonical(row["path"], state["worktreeRoot"]) for row in paths.rows_of(state))
            except ERRORS:
                notes.append(f"{path}: the workflow state cannot be read")
    # An unread folder can hold a row for every path.
    return {"paths": sorted(found), "complete": not unread, "notes": [*notes, *unread]}
