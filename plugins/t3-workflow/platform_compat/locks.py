"""Cross-platform file locking (`flock`/`LockFileEx`), closed-handle atomic replace, and immutable publication."""


class LockBusyError(OSError):
    """Raised when a non-blocking or timed file lock cannot be acquired before deadline."""


def acquire_file_lock(
    handle,
    *,
    exclusive=True,
    blocking=True,
    timeout=None,
    poll_interval=0.05,
    monotonic=None,
    sleep=None,
):
    """Acquire a shared or exclusive file lock on an open file object or fd.

    POSIX uses dynamic `fcntl.flock` lookup. Windows uses synchronous `LockFileEx` on 1 byte at offset 0.
    Raises `LockBusyError` when `blocking=False` or `timeout` expires under contention.
    """
    raise NotImplementedError("platform_compat contract stub")


def release_file_lock(handle):
    """Release an acquired file lock on an open file object or fd."""
    raise NotImplementedError("platform_compat contract stub")


def atomic_replace(
    src,
    dst,
    *,
    anchor=None,
    verify_dir=None,
    timeout=1.0,
    monotonic=None,
    sleep=None,
    replace_fn=None,
):
    """Atomically replace `dst` with `src` (closed before calling).

    POSIX executes one `os.replace` (or `replace_fn`). Windows retries transient `PermissionError` /
    `WinError 5` / `WinError 32` with jittered exponential backoff capped at `min(1.0, timeout)`,
    revalidating `verify_dir` and `dst` before each retry.
    """
    raise NotImplementedError("platform_compat contract stub")


def atomic_write_bytes(
    path,
    data,
    *,
    mode=0o600,
    private=True,
    anchor=None,
    timeout=1.0,
    monotonic=None,
    sleep=None,
    replace_fn=None,
):
    """Write `data` to a sibling temp file, fsync, close BEFORE replace, and atomically replace `path`."""
    raise NotImplementedError("platform_compat contract stub")


def publish_immutable_bytes(path, data, *, anchor=None):
    """Create-only immutable publication (`os.link` or non-replace fallback).

    Returns True if created, False if destination already existed (caller must verify full-envelope digest).
    """
    raise NotImplementedError("platform_compat contract stub")
