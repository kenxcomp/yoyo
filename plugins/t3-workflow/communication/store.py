"""Small, crash-safe per-task transport record. No message bodies or provider credentials."""
import stat
from contextlib import contextmanager
import time

from platform_compat import (
    LockBusyError,
    acquire_file_lock,
    atomic_write_bytes,
    ensure_private_dir,
    is_symlink_or_reparse_point,
    is_windows,
    open_checked_lock_file,
    read_checked_bytes,
)
from .contracts import decode, digest, encode, require
from .group_store import refuse_hub
from .groups import lock_rank_guard
from .state import common


class Busy(ValueError):
    """Another process kept the lock of this record. Nothing was read or changed, so the call can be repeated."""


def _record_path(directory, coordinator, task):
    return directory / (digest([coordinator, task]) + ".json")


def _load(path, coordinator, task, *, anchor=None):
    """The checked record, or {} without one."""
    require(not is_symlink_or_reparse_point(path.parent), "unsafe dispatch directory")
    require(not is_symlink_or_reparse_point(path), "unsafe dispatch file")
    try:
        raw = read_checked_bytes(path, anchor=anchor, private_leaf=is_windows(), allow_missing=True)
    except ValueError as exc:
        msg = str(exc).lower()
        if "directory" in msg or "anchor" in msg:
            raise ValueError("unsafe dispatch directory") from exc
        raise ValueError("unsafe dispatch file") from exc
    if raw is None:
        return {}
    record = decode(raw)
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
    if is_symlink_or_reparse_point(directory):
        return False
    try:
        if not stat.S_ISDIR(directory.lstat().st_mode):
            return False
        target = _record_path(directory, coordinator, task)
        if is_symlink_or_reparse_point(target):
            return False
        target.lstat()
    except FileNotFoundError:
        return True
    return False


def peek(repo, coordinator, task):
    """The checked record without its lock, for a caller that can already hold it. {} is a proven absence."""
    if is_absent(repo, coordinator, task):
        return {}
    anchor = common(repo)
    record = _load(_record_path(anchor / "t3-flow-v1", coordinator, task), coordinator, task, anchor=anchor)
    require(record, "unsafe dispatch directory")
    return record


def read(repo, coordinator, task):
    """The record under its lock, or {} without one. It creates no directory and no lock file."""
    if is_absent(repo, coordinator, task):
        return {}
    anchor = common(repo)
    try:
        with transaction(repo, coordinator, task, write=False) as record:
            return record
    except FileNotFoundError:
        # Without a lock file nobody holds the lock.
        return _load(_record_path(anchor / "t3-flow-v1", coordinator, task), coordinator, task, anchor=anchor)


@contextmanager
def transaction(repo, coordinator, task, *, write=True):
    require(coordinator and task, "missing coordinator or task")
    anchor = common(repo)
    directory = anchor / "t3-flow-v1"
    try:
        ensure_private_dir(directory, create=write, anchor=anchor)
    except ValueError as exc:
        raise ValueError("missing or unsafe dispatch directory") from exc
    path = _record_path(directory, coordinator, task)
    with lock_rank_guard("task"):
        with open_checked_lock_file(
            path.with_suffix(".lock"), write=write, anchor=anchor, private_dir=True, create_dir=False
        ) as lock:
            # A freshly dispatched worker may read context while the coordinator binds its run.
            try:
                acquire_file_lock(
                    lock, exclusive=write, blocking=True, timeout=5, poll_interval=0.05,
                    monotonic=time.monotonic, sleep=time.sleep,
                )
            except LockBusyError:
                raise Busy("dispatch busy, reconcile after the active operation") from None
            record = _load(path, coordinator, task, anchor=anchor)
            before, roles = digest(record), _role_threads(record)
            yield record
            if not write or before == digest(record):
                return
            refuse_hub(_role_threads(record) - roles)
            atomic_write_bytes(path, encode(record).encode(), mode=0o600, private=True, anchor=anchor)
