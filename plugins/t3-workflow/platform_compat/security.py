"""Cross-platform private path, anchor-to-leaf verification, reparse-point checks, and NTFS ACL evaluation."""
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path

# Pure value types for testable Win32 security descriptor evaluation on every OS.
Win32AceInfo = namedtuple(
    "Win32AceInfo",
    "ace_type sid mask inherited",
    defaults=(False,),
)
Win32SecurityInfo = namedtuple(
    "Win32SecurityInfo",
    "owner_sid current_user_sid dacl_present dacl_protected aces is_local_ntfs",
    defaults=(True,),
)


def is_symlink_or_reparse_point(path):
    """True if `path` is a symlink or (on Windows) any NTFS reparse point/junction.

    Returns False on FileNotFoundError; fails closed (True) on unexpected lookup errors.
    """
    return False


def evaluate_win32_security(info, *, require_strict_private=True):
    """Pure Win32 owner + DACL policy evaluator (returns `(ok: bool, reason: str)`).

    Policy (I-102):
    - Requires local NTFS and owner SID == `current_user_sid` (even under elevation) for strict private stores.
    - Requires DACL present, `SE_DACL_PROTECTED`, required owner access, and zero unknown ACE types.
    - Accepts `OWNER RIGHTS` (`S-1-3-4`) only when paired with `SE_DACL_PROTECTED` and zero untrusted allow ACEs.
    - Rejects unexpected inheritance on strict private objects and any untrusted allow ACE (`Everyone`,
      `Authenticated Users`, `BUILTIN\\Users`, `INTERACTIVE`, or any non-owner non-SYSTEM non-Administrators SID)
      granting read/write/delete/control rights (or write/modify/delete/control when `require_strict_private=False`).
    - Deny ACEs never excuse unsafe allow ACEs.
    """
    return False, "platform_compat contract stub"


def ensure_anchor_dir(anchor_path, *, parent_must_not_be_reparse=True):
    """Verify parent is a non-reparse directory, create `anchor_path` non-destructively if missing, and verify it is not a reparse point."""
    raise NotImplementedError("platform_compat contract stub")


def verify_ordinary_parent(path):
    """Ensure parent directory exists with ordinary permissions (POSIX 0o755; Windows non-reparse-point)."""
    raise NotImplementedError("platform_compat contract stub")


def ensure_private_dir(path, *, create=False, anchor=None):
    """Create (when `create=True`) and verify a private directory (POSIX uid + 0o700; Windows protected NTFS DACL + pinned walk)."""
    raise NotImplementedError("platform_compat contract stub")


def verify_private_file(path, *, anchor=None):
    """Verify an existing regular private file (POSIX uid + mode & 0o077 == 0 + no symlink; Windows protected NTFS DACL + no reparse point)."""
    raise NotImplementedError("platform_compat contract stub")


def read_private_bytes(path, *, anchor=None, allow_missing=False):
    """Verify private path (and anchor chain on Windows) and read full bytes, closing the Win32 handle immediately."""
    raise NotImplementedError("platform_compat contract stub")


def read_checked_bytes(
    path,
    *,
    anchor=None,
    allowed_relative_paths=None,
    private_leaf=False,
    allow_missing=False,
    reject_untrusted_write=False,
):
    """Read bytes through a verified non-reparse-point chain anchored at `anchor` (closes Win32 handle before returning)."""
    raise NotImplementedError("platform_compat contract stub")


@contextmanager
def open_checked_lock_file(path, *, write=True, anchor=None, private_dir=True, create_dir=False):
    """Open a lock file safely rejecting symlinks/reparse points with O_CLOEXEC/non-inheritable handle and private ACL/0o600."""
    raise NotImplementedError("platform_compat contract stub")
    yield None
