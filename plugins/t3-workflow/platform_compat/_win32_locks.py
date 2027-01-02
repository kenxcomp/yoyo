"""Native Win32 ctypes `LockFileEx`/`UnlockFileEx` backend (Windows only)."""


def win32_lock_file(handle, *, exclusive=True, non_blocking=False):
    """Lock 1 byte at offset 0 via `LockFileEx`. Raises `BlockingIOError` on contention when `non_blocking=True`."""
    raise NotImplementedError("platform_compat contract stub")


def win32_unlock_file(handle):
    """Unlock 1 byte at offset 0 via `UnlockFileEx`."""
    raise NotImplementedError("platform_compat contract stub")
