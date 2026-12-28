"""Small, crash-safe per-task transport record. No message bodies or provider credentials."""
import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path
import tempfile
import time

from .contracts import decode, digest, encode, require
from .group_store import refuse_hub
from .groups import lock_rank_guard
from .state import common


class Busy(ValueError):
    """Another process kept the lock of this record. Nothing was read or changed, so the call can be repeated."""


def _record_path(directory, coordinator, task):
    return directory / (digest([coordinator, task]) + ".json")


def _load(path, coordinator, task):
    """The checked record, or {} without one."""
    require(not path.is_symlink(), "unsafe dispatch file")
    if not path.exists():
        return {}
    record = decode(path.read_bytes())
    ver = record.get("version")
    require(ver in (1, 2) and record["task"] == task and
            record["coordinator"] == coordinator, "wrong dispatch scope")
    if ver == 2:
        require(isinstance(record.get("groupId"), str) and record["groupId"].strip()
                and record.get("groupScopeId") == coordinator
                and record.get("writerRole") == "dispatcher",
                "invalid grouped v2 dispatch scope")
    return record


def _role_threads(record):
    """The Worker of a flow record, and its coordinator when it belongs to no group."""
    return {record.get("thread"), record.get("coordinator") if record.get("version") == 1 else None} - {None}


def is_absent(repo, coordinator, task):
    """True only when the task positively has no flow record yet; other lookup errors propagate."""
    directory = common(repo) / "t3-flow-v1"
    try:
        if not stat.S_ISDIR(directory.lstat().st_mode):
            return False
        _record_path(directory, coordinator, task).lstat()
    except FileNotFoundError:
        return True
    return False


def peek(repo, coordinator, task):
    """The checked record without its lock, for a caller that can already hold it. {} is a proven absence."""
    if is_absent(repo, coordinator, task):
        return {}
    record = _load(_record_path(common(repo) / "t3-flow-v1", coordinator, task), coordinator, task)
    require(record, "unsafe dispatch directory")
    return record


def read(repo, coordinator, task):
    """The record under its lock, or {} without one. It creates no directory and no lock file."""
    if is_absent(repo, coordinator, task):
        return {}
    try:
        with transaction(repo, coordinator, task, write=False) as record:
            return record
    except FileNotFoundError:
        # Without a lock file nobody holds the lock.
        return _load(_record_path(common(repo) / "t3-flow-v1", coordinator, task), coordinator, task)


@contextmanager
def transaction(repo, coordinator, task, *, write=True):
    require(coordinator and task, "missing coordinator or task")
    directory = common(repo) / "t3-flow-v1"
    if write:
        directory.mkdir(mode=0o700, exist_ok=True)
    require(not directory.is_symlink() and directory.is_dir() and
            directory.stat().st_uid == os.getuid() and directory.stat().st_mode & 0o077 == 0,
            "missing or unsafe dispatch directory")
    path = _record_path(directory, coordinator, task)
    flags = (os.O_CREAT | os.O_RDWR) if write else os.O_RDONLY
    with lock_rank_guard("task"):
        with os.fdopen(os.open(path.with_suffix(".lock"), flags | os.O_NOFOLLOW, 0o600)) as lock:
            # A freshly dispatched worker may read context while the coordinator binds its run.
            deadline = time.monotonic() + 5
            while True:
                try:
                    fcntl.flock(lock, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise Busy("dispatch busy, reconcile after the active operation") from None
                    time.sleep(0.05)
            record = _load(path, coordinator, task)
            before, roles = digest(record), _role_threads(record)
            yield record
            if not write or before == digest(record):
                return
            refuse_hub(_role_threads(record) - roles)
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
                try:
                    tmp.write(encode(record).encode())
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    os.replace(tmp.name, path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
