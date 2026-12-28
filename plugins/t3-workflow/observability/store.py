"""One immutable, private record per observation. No workflow state access."""
from contextlib import contextmanager
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import time


ROLES = {"coordinator", "host", "red", "blue", "designer", "judge", "reviewer", "shared"}
KINDS = {"command", "result", "schema", "tool", "script", "read", "recovery", "gate",
         "usage", "receipt", "prompt", "retry", "start"}
RESULTS = {"ok", "failed", "blocked", "invalid", "duplicate", "unknown", "cancelled", "timeout"}
# Optional normalized labels from a trusted usage export. Never store arbitrary free text.
EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
PROBLEMS = {"routine", "design", "implementation", "debugging", "concurrency", "testing", "review"}
TOKENS = {"input", "cache_read", "cache_write", "output", "reasoning", "total"}
STORE = ".t3-workflow-observations"
RETRY_SECONDS = 2.0
MAX_ROW = 8192
_waited = 0.0  # Seconds that this process has already spent on retries.


def decode(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate field")
        return obj
    return json.loads(raw, object_pairs_hook=unique)


def digest(value):
    if not isinstance(value, str) or not value:
        raise ValueError("missing identifier")
    return hashlib.sha256(value.encode()).hexdigest()


def integer(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError("invalid counter")
    return value


def choice(value, options):
    if type(value) is not str or value not in options:
        raise ValueError("unsupported label")
    return value


def size(payload):
    if payload is None:
        return None
    if isinstance(payload, bytes):
        return len(payload)
    if not isinstance(payload, str):
        payload = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return len(payload.encode("utf-8"))


def observation(*, project, coordinator, task, event_id, stage, kind, direction, role="coordinator",
                payload=None, result="ok", batch=None, run=None, attempt=1, elapsed_ms=None,
                model=None, provider=None, source="bytes", counters=None, mode="delta",
                cache_in_input="unknown", reasoning_in_output="unknown", tokenizer=None,
                timestamp_ms=None, effort=None, problem=None):
    """Construct an allowlisted row. A usage export must identify its provider, model and run."""
    row = dict(project=digest(project), coordinator=digest(coordinator),
               task=digest(task), event_id=digest(event_id),
               kind=choice(kind, KINDS), stage=integer(stage), role=choice(role, ROLES),
               direction=choice(direction, {"in", "out"}), result=choice(result, RESULTS),
               attempt=integer(attempt), source=choice(source, {"bytes", "actual", "estimate"}),
               timestamp_ms=integer(timestamp_ms if timestamp_ms is not None else time.time_ns() // 10**6),
               elapsed_ms=None if elapsed_ms is None else integer(elapsed_ms), bytes=size(payload))
    if stage > 3 or attempt < 1:
        raise ValueError("invalid stage or attempt")
    if source != "estimate" and tokenizer is not None:
        raise ValueError("tokenizer only applies to estimates")
    for key, value in dict(model=model, provider=provider, run=run, batch=batch).items():
        row[key] = None if value is None else digest(value)
    if source == "bytes":
        if counters is not None or kind == "usage" or effort is not None or problem is not None:
            raise ValueError("unexpected token data")
    else:
        if kind != "usage" or payload is not None or not (run and provider and model):
            raise ValueError("usage must be a separate, attributable observation")
        if not isinstance(counters, dict) or not counters or counters.keys() - TOKENS:
            raise ValueError("invalid usage")
        if effort is not None:
            row["effort"] = choice(effort, EFFORTS)
        if problem is not None:
            row["problem"] = choice(problem, PROBLEMS)
        included = {"yes", "no", "unknown"}
        row.update(counters={key: integer(value) for key, value in counters.items()},
                   mode=choice(mode, {"cumulative", "delta"}),
                   cache_in_input=choice(cache_in_input, included),
                   reasoning_in_output=choice(reasoning_in_output, included),
                   tokenizer=digest(tokenizer) if source == "estimate" else None)
    return row


def key(row):
    # Event identity is independent of collection time, payload size and process.
    if row["kind"] == "contribution":
        return digest("contribution/" + row["event_id"])
    if row["kind"] == "quality":
        return digest("quality/" + row["event_id"])
    if row["kind"] == "usage":
        # A retry can re-export the same provider delta with different dispatch
        # metadata. Treat changed labels as conflicts, never as new usage.
        fields = ("event_id", "source", "run", "tokenizer")
    else:
        fields = ("event_id", "stage", "kind", "direction", "role", "attempt", "source")
    return digest(json.dumps([row[field] for field in fields]))


def check_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("unsafe metrics directory")


def lock(folder, operation):
    """Return the open handle that locks this checked directory. Every lock of a task by its path comes from here.

    Cleanup renames a task under its exclusive lock, so a waiting lock can end up on a removed directory.
    """
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(handle, operation)
        held, named = os.fstat(handle), folder.lstat()
        if (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino):
            raise BlockingIOError(errno.EAGAIN, "task directory was replaced")
        return handle
    except BaseException:
        os.close(handle)
        raise


def _lock_from_root(folder, operation, create):
    """One attempt from the store root down. Return the open handle that holds the lock."""
    for path in (folder.parents[2], folder.parents[1], folder.parent, folder):
        if create:
            try:
                os.mkdir(path, 0o700)
            except FileExistsError:
                pass
            except OSError as exc:
                # macOS reports EINVAL for a parent that is being removed at this moment.
                if exc.errno != errno.EINVAL:
                    raise
                raise FileNotFoundError(errno.ENOENT, "parent directory was removed") from exc
        check_directory(path)
    return lock(folder, operation)


@contextmanager
def directory(project, coordinator, task, *, exclusive=False, create=True, wait=False):
    """Hold the lock of the task directory that its path names. That path is stable until the lock is released.

    A busy or just removed directory is tried again. All waits of a process share one budget, so a batch of
    events stays inside the deadline of its caller. After that an event gets one attempt. `wait` has no limit.
    """
    global _waited
    root = Path.home() / STORE
    folder = root / digest(project) / digest(coordinator) / digest(task)
    operation = (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if wait else fcntl.LOCK_NB)
    while True:
        started = time.monotonic()
        try:
            handle = _lock_from_root(folder, operation, create)
            break
        except (BlockingIOError, FileNotFoundError) as exc:
            # Without `create` a missing directory is final. So is a missing home directory.
            if isinstance(exc, FileNotFoundError) and not (create and root.parent.is_dir()):
                raise
            if not wait and _waited >= RETRY_SECONDS:
                raise
            time.sleep(0.02)
            if not wait:
                _waited += time.monotonic() - started
    try:
        yield folder
    finally:
        os.close(handle)


def _read(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_size > MAX_ROW):
        raise ValueError("unsafe metrics record")
    return decode(path.read_bytes())


def collection_enabled():
    override = os.getenv("T3_WORKFLOW_METRICS")
    if override is not None:
        return override == "1"
    try:
        from policy.preferences import metrics_enabled
        return metrics_enabled() is True
    except Exception:
        # Standalone collectors and unreadable preferences default to off.
        return False


def publish(project, coordinator, task, row):
    with directory(project, coordinator, task) as folder:
        return publish_locked(folder, row)


def publish_locked(folder, row):
    """False only for a conflict with the saved body of this event."""
    return publish_outcome(folder, row) != "conflict"


def publish_outcome(folder, row):
    """Return created, replayed or conflict. Caller holds the task directory lock through publication."""
    name = key(row)
    dest = folder / (name + ".json")
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, suffix=".pending") as tmp:
        json.dump(row, tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, dest)
        except FileExistsError:
            saved = _read(dest)
            same = dict(saved, timestamp_ms=row["timestamp_ms"]) == row
            flag = ".replay" if same else ".conflict"
            try:
                os.link(tmp.name, folder / (name + flag))
            except FileExistsError:
                # A third or later import is still recent activity. Keep the
                # original immutable row and refresh only our own audit flag.
                path = folder / (name + flag)
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                try:
                    info = os.fstat(fd)
                    if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                            and info.st_nlink == 1 and not info.st_mode & 0o077
                            and checked_row(path, folder)):
                        os.utime(fd)
                finally:
                    os.close(fd)
            return "replayed" if same else "conflict"
    return "created"


def record(**kwargs):
    """Best effort. A replay succeeds only if its counters match the saved observation."""
    try:
        if not collection_enabled():
            return False
        return publish(kwargs["project"], kwargs["coordinator"], kwargs["task"], observation(**kwargs))
    except Exception:
        # This boundary is intentionally fail-open, including invalid payload/encoding.
        return False


def checked_row(path, folder):
    """Validate originals and audit flags with the same scope and schema rules."""
    return check_row(_read(path), (folder.parents[1].name, folder.parent.name, folder.name), path.stem)


def check_row(row, scope, stem):
    """Validate a decoded row against its three directory names and its file name."""
    if (row["project"], row["coordinator"], row["task"]) != tuple(scope) or key(row) != stem:
        raise ValueError("wrong scope or event identity")
    if row["kind"] == "contribution":
        from .contribution import check_saved
        check_saved(row)
        return row
    if row["kind"] == "quality":
        from .quality import check_saved
        check_saved(row)
        return row
    args = row.copy()
    length = args.pop("bytes")
    if length is not None:
        integer(length)
    ids = ("project", "coordinator", "task", "event_id", "batch", "run", "provider", "model", "tokenizer")
    checked = observation(**args)
    for field in ids:
        if args.get(field) is not None:
            if len(args[field]) != 64 or bytes.fromhex(args[field]).hex() != args[field]:
                raise ValueError("bad digest")
            checked[field] = args[field]
    if dict(checked, bytes=length) != row or (row["source"] != "bytes" and length is not None):
        raise ValueError("invalid record")
    return row


def _records(folder, *, clear=False):
    rows = []
    status = dict(interrupted=0, malformed=0, replayed_events=0, conflicts=0)
    flags = {".replay": "replayed_events", ".conflict": "conflicts"}
    paths = []
    audits = set()
    for path in folder.iterdir():
        if path.suffix == ".pending":
            status["interrupted"] += 1
            continue
        if path.suffix not in {*flags, ".json"}:
            continue
        try:
            row = checked_row(path, folder)
            paths.append(path)
            if path.suffix in flags:
                audits.add(path.stem)
                status[flags[path.suffix]] += 1
            else:
                rows.append(row)
        except (TypeError, ValueError, KeyError, OSError, AttributeError, RecursionError, ImportError):
            status["malformed"] += 1
    status["malformed"] += len(audits - {key(row) for row in rows})
    if clear:
        if status["malformed"] or status["interrupted"]:
            raise ValueError("inspect malformed or interrupted task before clearing")
        for path in paths:
            path.unlink()
        rows.clear()
    return rows, status


def load(project, coordinator, task, *, clear=False):
    with directory(project, coordinator, task, exclusive=True, wait=True) as folder:
        return _records(folder, clear=clear)


def read_existing(folder):
    """Read already-hashed scopes without mkdir or contending with event writers."""
    check_directory(folder)
    handle = lock(folder, fcntl.LOCK_SH | fcntl.LOCK_NB)
    try:
        # Records are immutable. A concurrent append can appear on the next scan.
        return _records(folder)
    finally:
        os.close(handle)
