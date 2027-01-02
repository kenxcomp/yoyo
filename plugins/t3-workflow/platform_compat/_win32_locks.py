"""Native Win32 ctypes `LockFileEx`/`UnlockFileEx` backend (Windows only)."""
import ctypes
from ctypes import wintypes
import errno

LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
ERROR_LOCK_VIOLATION = 33
ERROR_NOT_LOCKED = 158


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


_K32 = None


def _k32():
    global _K32
    if _K32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.LockFileEx.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
            wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_OVERLAPPED),
        ]
        k32.LockFileEx.restype = wintypes.BOOL
        k32.UnlockFileEx.argtypes = [
            wintypes.HANDLE, wintypes.DWORD,
            wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_OVERLAPPED),
        ]
        k32.UnlockFileEx.restype = wintypes.BOOL
        _K32 = k32
    return _K32


def _osf_handle(handle):
    import msvcrt

    fd = handle if isinstance(handle, int) else handle.fileno()
    return msvcrt.get_osfhandle(fd)


def win32_lock_file(handle, *, exclusive=True, non_blocking=False):
    """Lock 1 byte at offset 0 via `LockFileEx`. Raises `BlockingIOError` on contention when `non_blocking=True`."""
    k32 = _k32()
    osf = _osf_handle(handle)
    flags = (LOCKFILE_EXCLUSIVE_LOCK if exclusive else 0) | (LOCKFILE_FAIL_IMMEDIATELY if non_blocking else 0)
    ov = _OVERLAPPED()
    if not k32.LockFileEx(osf, flags, 0, 1, 0, ctypes.byref(ov)):
        err = ctypes.get_last_error()
        if err == ERROR_LOCK_VIOLATION:
            raise BlockingIOError(errno.EAGAIN, "lock busy")
        raise ctypes.WinError(err)


def win32_unlock_file(handle):
    """Unlock 1 byte at offset 0 via `UnlockFileEx`."""
    k32 = _k32()
    osf = _osf_handle(handle)
    ov = _OVERLAPPED()
    if not k32.UnlockFileEx(osf, 0, 1, 0, ctypes.byref(ov)):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_LOCKED:
            return
        raise ctypes.WinError(err)
