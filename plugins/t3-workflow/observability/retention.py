"""Explicit project-scoped expiry. A task and its audit flags stay together."""
from collections import Counter
import fcntl
import os
import stat
import time

from .insights import DAY, folders
from .store import _records, check_directory, check_locked, key


def prune(project, days, *, apply=False, now=None):
    if not project or type(days) is not int or days < 1:
        raise ValueError("project and positive retention required")
    cutoff = (now if now is not None else time.time_ns() // 1_000_000) - DAY * days
    health = Counter(eligible=0, cleared=0)
    for folder in folders(project, health):
        try:
            check_directory(folder)
            handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                # A replaced directory counts as busy, like any other lock failure.
                check_locked(folder, handle)
                rows, status = _records(folder)
                if status["malformed"] or status["interrupted"]:
                    health["needs_inspection"] += 1
                    continue
                if not rows or max(r["timestamp_ms"] for r in rows) >= cutoff:
                    continue
                names = {key(row) for row in rows}
                files = {path: path.lstat() for path in folder.iterdir()}
                if any(path.stem not in names or path.suffix not in {".json", ".replay", ".conflict"}
                       or not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                       for path, info in files.items()):
                    health["needs_inspection"] += 1
                    continue
                # Re-importing an old provider snapshot still counts as recent activity.
                if any(info.st_mtime_ns // 1_000_000 >= cutoff for info in files.values()):
                    continue
                health["eligible"] += 1
                if apply:
                    for path in files:
                        path.unlink()
                    health["cleared"] += 1
            finally:
                os.close(handle)
        except OSError:
            health["unreadable_or_busy_tasks"] += 1
    return dict(keep_days=days, cutoff_ms=cutoff, applied=apply, scan=health)
