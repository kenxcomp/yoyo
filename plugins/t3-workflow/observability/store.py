"""One immutable, private record per observation. No workflow state access."""
from contextlib import contextmanager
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


@contextmanager
def directory(project, coordinator, task, *, exclusive=False):
    root = Path.home() / ".t3-workflow-observations"
    folder = root / digest(project) / digest(coordinator) / digest(task)
    for path in (root, folder.parents[1], folder.parent, folder):
        path.mkdir(mode=0o700, exist_ok=True)
        check_directory(path)
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Readers and cleanup need a consistent snapshot. Never wait on the dispatch path.
        lock = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH | fcntl.LOCK_NB
        fcntl.flock(handle, lock)
        yield folder
    finally:
        os.close(handle)


def _read(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_size > 8192):
        raise ValueError("unsafe metrics record")
    return decode(path.read_bytes())


def record(**kwargs):
    """Best effort. A replay succeeds only if its counters match the saved observation."""
    if os.getenv("T3_WORKFLOW_METRICS") != "1":
        return False
    try:
        row = observation(**kwargs)
        with directory(kwargs["project"], kwargs["coordinator"], kwargs["task"]) as folder:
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
                        pass
                    return same
        return True
    except Exception:
        # This boundary is intentionally fail-open, including invalid payload/encoding.
        return False


def _records(folder, *, clear=False):
    rows = []
    status = dict(interrupted=0, malformed=0, replayed_events=0, conflicts=0)
    flags = {".pending": "interrupted", ".replay": "replayed_events", ".conflict": "conflicts"}
    for path in folder.iterdir():
        if path.suffix not in {*flags, ".json"}:
            continue
        if clear:
            path.unlink()
            continue
        if path.suffix in flags:
            status[flags[path.suffix]] += 1
            continue
        try:
            row = _read(path)
            # Reconstruct the allowlist before any stored fields can reach a report.
            if (row["project"] != folder.parents[1].name or row["coordinator"] != folder.parent.name
                    or row["task"] != folder.name):
                raise ValueError("wrong scope")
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
            if (dict(checked, bytes=length) != row or key(row) != path.stem
                    or (row["source"] != "bytes" and length is not None)):
                raise ValueError("invalid record")
            rows.append(row)
        except (TypeError, ValueError, KeyError, OSError, AttributeError, RecursionError):
            status["malformed"] += 1
    return rows, status


def load(project, coordinator, task, *, clear=False):
    with directory(project, coordinator, task, exclusive=True) as folder:
        return _records(folder, clear=clear)


def read_existing(folder):
    """Read already-hashed scopes without mkdir or contending with event writers."""
    check_directory(folder)
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Records are immutable. A concurrent append can appear on the next scan.
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return _records(folder)
    finally:
        os.close(handle)
