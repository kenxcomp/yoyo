"""Small, crash-safe per-task transport record. No message bodies or provider credentials."""
import fcntl
import os
from contextlib import contextmanager
from pathlib import Path
import tempfile
import time

from .contracts import decode, digest, encode, require
from .groups import lock_rank_guard
from .state import common


@contextmanager
def transaction(repo, coordinator, task, *, write=True):
    require(coordinator and task, "missing coordinator or task")
    directory = common(repo) / "t3-flow-v1"
    if write:
        directory.mkdir(mode=0o700, exist_ok=True)
    require(not directory.is_symlink() and directory.is_dir() and
            directory.stat().st_uid == os.getuid() and directory.stat().st_mode & 0o077 == 0,
            "missing or unsafe dispatch directory")
    key = digest([coordinator, task])
    path = directory / (key + ".json")
    flags = (os.O_CREAT | os.O_RDWR) if write else os.O_RDONLY
    with lock_rank_guard("task"):
        with os.fdopen(os.open(directory / (key + ".lock"), flags | os.O_NOFOLLOW, 0o600)) as lock:
            # A freshly dispatched worker may read context while the coordinator binds its run.
            deadline = time.monotonic() + 5
            while True:
                try:
                    fcntl.flock(lock, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise ValueError("dispatch busy, reconcile after the active operation") from None
                    time.sleep(0.05)
            require(not path.is_symlink(), "unsafe dispatch file")
            record = {}
            if path.exists():
                record = decode(path.read_bytes())
                ver = record.get("version")
                require(ver in (1, 2) and record["task"] == task and
                        record["coordinator"] == coordinator, "wrong dispatch scope")
                if ver == 2:
                    require(isinstance(record.get("groupId"), str) and record["groupId"].strip()
                            and record.get("groupScopeId") == coordinator
                            and record.get("writerRole") == "dispatcher",
                            "invalid grouped v2 dispatch scope")
            before = digest(record)
            yield record
            if not write or before == digest(record):
                return
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
                try:
                    tmp.write(encode(record).encode())
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    os.replace(tmp.name, path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
