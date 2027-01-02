"""Native Win32 ctypes NTFS ACL, SID, reparse-point, and pinned handle-walk helpers (Windows backend)."""


def win32_is_reparse_point(path):
    """Check `FILE_ATTRIBUTE_REPARSE_POINT` via `GetFileAttributesW`."""
    raise NotImplementedError("platform_compat contract stub")


def win32_current_user_sid():
    """Return current process `TokenUser` SID string via `GetTokenInformation`."""
    raise NotImplementedError("platform_compat contract stub")


def win32_ensure_private_dir(path, *, create=False, anchor=None):
    """Pinned anchor-to-leaf walk creating/verifying protected NTFS DACL private directory."""
    raise NotImplementedError("platform_compat contract stub")


def win32_verify_private_file(path, *, anchor=None):
    """Pinned anchor-to-leaf check verifying regular NTFS file with strict private owner & DACL."""
    raise NotImplementedError("platform_compat contract stub")


def win32_read_checked_bytes(
    path,
    *,
    anchor=None,
    allowed_relative_paths=None,
    private_leaf=False,
    allow_missing=False,
    reject_untrusted_write=False,
):
    """Open with `FILE_SHARE_READ|WRITE|DELETE`, verify security on handle, read bytes, and close handle before returning."""
    raise NotImplementedError("platform_compat contract stub")


def win32_open_checked_lock_file(path, *, write=True, anchor=None, private_dir=True, create_dir=False):
    """Open non-inheritable Win32 lock file denying delete sharing with protected private ACL."""
    raise NotImplementedError("platform_compat contract stub")
