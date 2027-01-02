"""Cross-platform file locking (`flock`/`LockFileEx`), closed-handle atomic replace, and immutable publication."""
from contextlib import nullcontext
import ctypes
import errno
import os
from pathlib import Path
import random
import tempfile
import time

from .platform_info import is_windows
from .security import is_symlink_or_reparse_point

_WIN_TRANSIENT_REPLACE_ERRORS = frozenset({5, 32})
_WIN_UNSUPPORTED_LINK_ERRNOS = frozenset({errno.EPERM, errno.EXDEV, getattr(errno, "EOPNOTSUPP", -1), getattr(errno, "ENOTSUP", -1)})
_WIN_UNSUPPORTED_LINK_WINERRORS = frozenset({1, 50})
_WIN_EXISTS_WINERRORS = frozenset({80, 183})


class LockBusyError(OSError):
    """Raised when a non-blocking or timed file lock cannot be acquired before deadline."""


def _lock_once(handle, *, exclusive, non_blocking):
    if is_windows():
        from . import _win32_locks
        _win32_locks.win32_lock_file(handle, exclusive=exclusive, non_blocking=non_blocking)
        return
    # Dynamic attribute lookup on `fcntl` preserves test seams patching `fcntl.flock`.
    import fcntl
    op = (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (fcntl.LOCK_NB if non_blocking else 0)
    fcntl.flock(handle, op)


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
    if blocking and timeout is None:
        _lock_once(handle, exclusive=exclusive, non_blocking=False)
        return
    if not blocking:
        try:
            _lock_once(handle, exclusive=exclusive, non_blocking=True)
            return
        except BlockingIOError:
            raise LockBusyError("file lock busy") from None

    _monotonic = monotonic or time.monotonic
    _sleep = sleep or time.sleep
    deadline = _monotonic() + timeout
    while True:
        try:
            _lock_once(handle, exclusive=exclusive, non_blocking=True)
            return
        except BlockingIOError:
            if _monotonic() >= deadline:
                raise LockBusyError("file lock busy") from None
            _sleep(poll_interval)


def release_file_lock(handle):
    """Release an acquired file lock on an open file object or fd."""
    if is_windows():
        from . import _win32_locks
        _win32_locks.win32_unlock_file(handle)
        return
    import fcntl
    fcntl.flock(handle, fcntl.LOCK_UN)


def _is_transient_windows_replace_error(exc):
    return isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in _WIN_TRANSIENT_REPLACE_ERRORS


def _atomic_replace_with_retry(
    src,
    dst,
    *,
    verify_dir=None,
    pin_dir=None,
    timeout=1.0,
    monotonic=None,
    sleep=None,
    replace_fn=None,
    jitter_fn=None,
):
    """Windows retry loop for transient sharing/permission errors with bounded jittered exponential backoff."""
    _replace = replace_fn or os.replace
    _monotonic = monotonic or time.monotonic
    _sleep = sleep or time.sleep
    _jitter = jitter_fn or (lambda: random.uniform(0.5, 1.0))
    cap = max(0.0, min(1.0, 1.0 if timeout is None else float(timeout)))
    deadline = _monotonic() + cap
    delay = 0.01
    dst_path = Path(dst)

    with (pin_dir() if pin_dir is not None else nullcontext()):
        while True:
            if verify_dir is not None:
                verify_dir()
            if is_symlink_or_reparse_point(dst_path):
                raise ValueError(f"unsafe replace target: {dst_path.name}")
            try:
                _replace(src, dst)
                return
            except OSError as exc:
                if not _is_transient_windows_replace_error(exc):
                    raise
                remaining = deadline - _monotonic()
                if remaining <= 0:
                    raise
                wait = min(delay * max(0.1, float(_jitter())), remaining)
            _sleep(wait)
            delay = min(delay * 2.0, 0.2)


def atomic_replace(
    src,
    dst,
    *,
    anchor=None,
    verify_dir=None,
    private=None,
    timeout=1.0,
    monotonic=None,
    sleep=None,
    replace_fn=None,
    _already_pinned=False,
):
    """Atomically replace `dst` with `src` (closed before calling).

    POSIX executes one `os.replace` (or `replace_fn`). Windows pins `dst.parent` continuously
    across all retry attempts and backoff intervals, retrying transient `PermissionError` /
    `WinError 5` / `WinError 32` with jittered exponential backoff capped at `min(1.0, timeout)`.
    """
    _replace = replace_fn or os.replace
    if not is_windows():
        _replace(src, dst)
        return
    pin_dir = None
    if not _already_pinned and verify_dir is None and (hasattr(ctypes, "WinDLL") or replace_fn in (None, os.replace)):
        from . import _win32_security
        dst_parent = Path(dst).parent
        req_priv = (anchor is not None) if private is None else bool(private)
        pin_dir = lambda: _win32_security.win32_pin_directory(
            dst_parent, anchor=anchor, require_leaf_private=req_priv
        )
    _atomic_replace_with_retry(
        src,
        dst,
        verify_dir=verify_dir,
        pin_dir=pin_dir,
        timeout=timeout,
        monotonic=monotonic,
        sleep=sleep,
        replace_fn=_replace,
    )


def _write_sibling_temp(directory, data, *, mode=0o600, private=True, anchor=None, _already_pinned=False):
    """Write `data` to a closed, fsynced sibling temp file and return its `Path`."""
    if is_windows() and private:
        from . import _win32_security
        tmp_path, handle = _win32_security.win32_create_private_temp_file(
            directory, anchor=anchor, _already_pinned=_already_pinned
        )
        try:
            with handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        return tmp_path

    fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=".tmp-")
    tmp_path = Path(tmp_name)
    try:
        if not is_windows():
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        if fd is not None:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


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
    dst = Path(path)
    if is_symlink_or_reparse_point(dst):
        raise ValueError(f"unsafe target: {dst.name}")
    payload = bytes(data)
    should_pin = is_windows() and (hasattr(ctypes, "WinDLL") or replace_fn in (None, os.replace))
    if should_pin:
        from . import _win32_security
        pin_ctx = _win32_security.win32_pin_directory(
            dst.parent, anchor=anchor if private else None, require_leaf_private=bool(private)
        )
    else:
        pin_ctx = nullcontext()
    with pin_ctx:
        tmp_path = _write_sibling_temp(
            dst.parent, payload, mode=mode, private=private, anchor=anchor, _already_pinned=should_pin
        )
        try:
            atomic_replace(
                tmp_path,
                dst,
                anchor=anchor if private else None,
                private=private,
                timeout=timeout,
                monotonic=monotonic,
                sleep=sleep,
                replace_fn=replace_fn,
                _already_pinned=should_pin,
            )
        finally:
            tmp_path.unlink(missing_ok=True)


def _win32_move_no_replace(src, dst):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.MoveFileExW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    k32.MoveFileExW.restype = ctypes.c_int
    if k32.MoveFileExW(os.fspath(src), os.fspath(dst), 0):
        return True
    err = ctypes.get_last_error()
    if err in _WIN_EXISTS_WINERRORS:
        return False
    raise ctypes.WinError(err)


def publish_immutable_bytes(path, data, *, anchor=None):
    """Create-only immutable publication (`os.link`, or Win32 non-replace move on Windows when links are unsupported).

    Returns True if created, False if destination already existed (caller must verify full-envelope digest).
    """
    dst = Path(path)
    if is_symlink_or_reparse_point(dst):
        raise ValueError(f"unsafe symlink target: {dst.name}")
    payload = bytes(data)
    win = is_windows()
    if win:
        from . import _win32_security
        pin_ctx = _win32_security.win32_pin_directory(dst.parent, anchor=anchor, require_leaf_private=True)
    else:
        pin_ctx = nullcontext()
    with pin_ctx:
        if is_symlink_or_reparse_point(dst):
            raise ValueError(f"unsafe symlink target: {dst.name}")
        tmp_path = _write_sibling_temp(
            dst.parent, payload, mode=0o600, private=True, anchor=anchor, _already_pinned=win
        )
        try:
            try:
                os.link(tmp_path, dst)
                return True
            except FileExistsError:
                return False
            except OSError as exc:
                unsupported = (
                    getattr(exc, "errno", None) in _WIN_UNSUPPORTED_LINK_ERRNOS
                    or getattr(exc, "winerror", None) in _WIN_UNSUPPORTED_LINK_WINERRORS
                )
                if win and unsupported:
                    return _win32_move_no_replace(tmp_path, dst)
                raise
        finally:
            tmp_path.unlink(missing_ok=True)
