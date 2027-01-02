"""Cross-platform private path, anchor-to-leaf verification, reparse-point checks, and NTFS ACL evaluation."""
from collections import namedtuple
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import stat

from .platform_info import is_windows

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

# Standard Win32 well-known SIDs and access mask constants.
SID_SYSTEM = "S-1-5-18"
SID_ADMINISTRATORS = "S-1-5-32-544"
SID_OWNER_RIGHTS = "S-1-3-4"
TRUSTED_PRIVILEGED_SIDS = frozenset({SID_SYSTEM, SID_ADMINISTRATORS})

ACCESS_ALLOWED_ACE_TYPE = 0
ACCESS_DENIED_ACE_TYPE = 1

GENERIC_ALL = 0x10000000
GENERIC_EXECUTE = 0x20000000
GENERIC_WRITE = 0x40000000
GENERIC_READ = 0x80000000
DELETE = 0x00010000
READ_CONTROL = 0x00020000
WRITE_DAC = 0x00040000
WRITE_OWNER = 0x00080000
SYNCHRONIZE = 0x00100000

FILE_READ_DATA = 0x00000001
FILE_WRITE_DATA = 0x00000002
FILE_APPEND_DATA = 0x00000004
FILE_READ_EA = 0x00000008
FILE_WRITE_EA = 0x00000010
FILE_DELETE_CHILD = 0x00000040
FILE_READ_ATTRIBUTES = 0x00000080
FILE_WRITE_ATTRIBUTES = 0x00000100

OWNER_READ_MASK = GENERIC_ALL | GENERIC_READ | FILE_READ_DATA
OWNER_WRITE_MASK = GENERIC_ALL | GENERIC_WRITE | FILE_WRITE_DATA
UNTRUSTED_WRITE_CONTROL_MASK = (
    GENERIC_ALL
    | GENERIC_WRITE
    | DELETE
    | WRITE_DAC
    | WRITE_OWNER
    | FILE_WRITE_DATA
    | FILE_APPEND_DATA
    | FILE_WRITE_EA
    | FILE_DELETE_CHILD
    | FILE_WRITE_ATTRIBUTES
)
UNTRUSTED_READ_MASK = (
    GENERIC_ALL
    | GENERIC_READ
    | FILE_READ_DATA
    | FILE_READ_EA
    | FILE_READ_ATTRIBUTES
    | READ_CONTROL
)
UNTRUSTED_STRICT_MASK = UNTRUSTED_WRITE_CONTROL_MASK | UNTRUSTED_READ_MASK


def _normalize_ace_type(ace_type):
    if ace_type in (ACCESS_ALLOWED_ACE_TYPE, "allow", "ACCESS_ALLOWED_ACE_TYPE"):
        return ACCESS_ALLOWED_ACE_TYPE
    if ace_type in (ACCESS_DENIED_ACE_TYPE, "deny", "ACCESS_DENIED_ACE_TYPE"):
        return ACCESS_DENIED_ACE_TYPE
    return None


def _match_allowed_relative(rel_parts, allowed_relative_paths):
    """Validate that `rel_parts` matches at least one allowed pattern without traversal."""
    if not rel_parts or any(part in ("", ".", "..") for part in rel_parts):
        return False
    for pattern in allowed_relative_paths:
        pat_parts = tuple(p for p in str(pattern).replace("\\", "/").split("/") if p)
        if len(pat_parts) != len(rel_parts):
            continue
        if all(pp == "*" or pp == rp for pp, rp in zip(pat_parts, rel_parts)):
            return True
    return False


def _relative_parts_under_anchor(path, anchor):
    """Compute raw (un-resolved) relative path parts from `anchor` to `path`, rejecting traversal."""
    raw_path = Path(path)
    raw_anchor = Path(anchor)
    path_parts = raw_path.parts
    anchor_parts = raw_anchor.parts
    if is_windows():
        p_cmp = tuple(p.lower() for p in path_parts)
        a_cmp = tuple(p.lower() for p in anchor_parts)
    else:
        p_cmp = path_parts
        a_cmp = anchor_parts
    if len(p_cmp) < len(a_cmp) or p_cmp[: len(a_cmp)] != a_cmp:
        raise ValueError(f"path escapes anchor: {raw_path}")
    rel = path_parts[len(anchor_parts) :]
    if any(part in ("", ".", "..") for part in rel):
        raise ValueError(f"unsafe relative path component: {raw_path}")
    return rel


def is_symlink_or_reparse_point(path):
    """True if `path` is a symlink or (on Windows) any NTFS reparse point/junction.

    Returns False on FileNotFoundError; fails closed (True) on unexpected lookup errors.
    """
    if is_windows():
        from . import _win32_security
        return _win32_security.win32_is_reparse_point(path)
    try:
        return stat.S_ISLNK(os.lstat(path).st_mode)
    except FileNotFoundError:
        return False
    except OSError:
        return True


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
    if info is None:
        return False, "missing security descriptor info"
    if not getattr(info, "is_local_ntfs", False):
        return False, "filesystem is not local NTFS"
    current_sid = getattr(info, "current_user_sid", None)
    owner_sid = getattr(info, "owner_sid", None)
    if not isinstance(current_sid, str) or not current_sid.strip():
        return False, "unreadable current user SID"
    if not isinstance(owner_sid, str) or not owner_sid.strip():
        return False, "unreadable owner SID"
    if require_strict_private:
        if owner_sid != current_sid:
            return False, f"owner SID {owner_sid} does not match current user {current_sid}"
    else:
        if owner_sid != current_sid and owner_sid not in TRUSTED_PRIVILEGED_SIDS:
            return False, f"untrusted owner SID {owner_sid}"
    if not getattr(info, "dacl_present", False):
        return False, "missing DACL"
    dacl_protected = bool(getattr(info, "dacl_protected", False))
    if require_strict_private and not dacl_protected:
        return False, "DACL is not protected (SE_DACL_PROTECTED required)"
    aces = getattr(info, "aces", None)
    if aces is None:
        return False, "unreadable DACL entries"

    owner_allow_mask = 0
    owner_rights_mask = 0
    saw_owner_rights = False
    saw_untrusted_allow = False

    for ace in aces:
        norm_type = _normalize_ace_type(getattr(ace, "ace_type", None))
        if norm_type is None:
            return False, f"unknown ACE type: {getattr(ace, 'ace_type', None)!r}"
        sid = getattr(ace, "sid", None)
        mask = getattr(ace, "mask", None)
        inherited = bool(getattr(ace, "inherited", False))
        if not isinstance(sid, str) or not sid.strip() or not isinstance(mask, int) or isinstance(mask, bool):
            return False, "malformed ACE entry"
        if require_strict_private and inherited:
            return False, f"unexpected inherited ACE for {sid}"
        if norm_type == ACCESS_DENIED_ACE_TYPE:
            # Deny ACEs never excuse unsafe allow ACEs.
            continue
        if sid == current_sid:
            owner_allow_mask |= mask
        elif sid in TRUSTED_PRIVILEGED_SIDS:
            continue
        elif sid == SID_OWNER_RIGHTS:
            if not dacl_protected:
                return False, "OWNER RIGHTS ACE without SE_DACL_PROTECTED"
            saw_owner_rights = True
            owner_rights_mask |= mask
        else:
            saw_untrusted_allow = True
            if require_strict_private:
                if mask & UNTRUSTED_STRICT_MASK or mask != 0:
                    return False, f"untrusted allow ACE for {sid} (mask=0x{mask:x})"
            else:
                if mask & UNTRUSTED_WRITE_CONTROL_MASK:
                    return False, f"untrusted write/modify/delete/control allow ACE for {sid} (mask=0x{mask:x})"

    if saw_owner_rights and (not dacl_protected or saw_untrusted_allow):
        return False, "OWNER RIGHTS ACE requires SE_DACL_PROTECTED and zero untrusted allow ACEs"

    if require_strict_private:
        effective_owner = owner_allow_mask | (owner_rights_mask if owner_sid == current_sid else 0)
        if not (effective_owner & OWNER_READ_MASK) or not (effective_owner & OWNER_WRITE_MASK):
            return False, "DACL does not grant required owner read/write access"

    return True, "ok"


def ensure_anchor_dir(anchor_path, *, parent_must_not_be_reparse=True):
    """Verify parent is a non-reparse directory, create `anchor_path` non-destructively if missing, and verify it is not a reparse point."""
    anchor = Path(anchor_path)
    parent = anchor.parent
    if parent_must_not_be_reparse:
        if is_symlink_or_reparse_point(parent) or not parent.is_dir():
            raise ValueError(f"unsafe anchor parent: {parent}")
    if is_symlink_or_reparse_point(anchor):
        raise ValueError(f"unsafe anchor directory: {anchor}")
    anchor.mkdir(exist_ok=True)
    if is_symlink_or_reparse_point(anchor) or not anchor.is_dir():
        raise ValueError(f"unsafe anchor directory: {anchor}")
    return anchor


def verify_ordinary_parent(path):
    """Ensure parent directory exists with ordinary permissions (POSIX 0o755; Windows non-reparse-point)."""
    parent = Path(path).parent
    if is_windows():
        if is_symlink_or_reparse_point(parent):
            raise ValueError(f"unsafe parent directory: {parent}")
        parent.mkdir(parents=True, exist_ok=True)
        if is_symlink_or_reparse_point(parent) or not parent.is_dir():
            raise ValueError(f"unsafe parent directory: {parent}")
        return parent
    parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    if not parent.is_dir():
        raise ValueError(f"unsafe parent directory: {parent}")
    return parent


def _verify_posix_chain(path, anchor):
    if anchor is None:
        return
    rel = _relative_parts_under_anchor(path, anchor)
    cur = Path(anchor)
    if is_symlink_or_reparse_point(cur):
        raise ValueError(f"unsafe anchor directory: {cur}")
    for part in rel:
        cur = cur / part
        if is_symlink_or_reparse_point(cur):
            raise ValueError(f"unsafe symlink component: {cur}")


def ensure_private_dir(path, *, create=False, anchor=None):
    """Create (when `create=True`) and verify a private directory (POSIX uid + 0o700; Windows protected NTFS DACL + pinned walk)."""
    if is_windows():
        from . import _win32_security
        return _win32_security.win32_ensure_private_dir(path, create=create, anchor=anchor)
    p = Path(path)
    if anchor is not None:
        _verify_posix_chain(p, anchor)
    if create:
        if is_symlink_or_reparse_point(p):
            raise ValueError(f"missing or unsafe directory: {p.name}")
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
    if is_symlink_or_reparse_point(p) or not p.is_dir():
        raise ValueError(f"missing or unsafe directory: {p.name}")
    st = p.stat()
    if st.st_uid != os.getuid() or (st.st_mode & 0o077) != 0:
        raise ValueError(f"unsafe directory permissions: {p.name}")
    return p


def verify_private_file(path, *, anchor=None):
    """Verify an existing regular private file (POSIX uid + mode & 0o077 == 0 + no symlink; Windows protected NTFS DACL + no reparse point)."""
    if is_windows():
        from . import _win32_security
        return _win32_security.win32_verify_private_file(path, anchor=anchor)
    p = Path(path)
    if anchor is not None:
        _verify_posix_chain(p, anchor)
    if is_symlink_or_reparse_point(p) or not p.is_file():
        raise ValueError(f"missing or unsafe file: {p.name}")
    st = p.stat()
    if st.st_uid != os.getuid() or (st.st_mode & 0o077) != 0:
        raise ValueError(f"unsafe file permissions: {p.name}")
    return p


def read_private_bytes(path, *, anchor=None, allow_missing=False):
    """Verify private path (and anchor chain on Windows) and read full bytes, closing the Win32 handle immediately."""
    return read_checked_bytes(path, anchor=anchor, private_leaf=True, allow_missing=allow_missing)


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
    p = Path(path)
    if anchor is not None:
        rel = _relative_parts_under_anchor(p, anchor)
        if allowed_relative_paths is not None and not _match_allowed_relative(rel, allowed_relative_paths):
            raise ValueError(f"disallowed relative path under anchor: {'/'.join(rel)}")
    elif allowed_relative_paths is not None:
        raise ValueError("allowed_relative_paths requires an explicit anchor")

    if is_windows():
        from . import _win32_security
        return _win32_security.win32_read_checked_bytes(
            p,
            anchor=anchor,
            allowed_relative_paths=allowed_relative_paths,
            private_leaf=private_leaf,
            allow_missing=allow_missing,
            reject_untrusted_write=reject_untrusted_write,
        )

    if anchor is not None:
        _verify_posix_chain(p, anchor)
    elif is_symlink_or_reparse_point(p):
        raise ValueError(f"missing or unsafe file: {p.name}")

    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(p, flags)
    except FileNotFoundError:
        if allow_missing:
            return None
        raise ValueError(f"missing or unsafe file: {p.name}") from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"unsafe symlink file: {p.name}") from None
        raise ValueError(f"missing or unsafe file: {p.name}") from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"missing or unsafe file: {p.name}")
        if private_leaf and (st.st_uid != os.getuid() or (st.st_mode & 0o077) != 0):
            raise ValueError(f"unsafe file permissions: {p.name}")
        with os.fdopen(fd, "rb") as handle:
            fd = None
            return handle.read()
    finally:
        if fd is not None:
            os.close(fd)


@contextmanager
def open_checked_lock_file(path, *, write=True, anchor=None, private_dir=True, create_dir=False):
    """Open a lock file safely rejecting symlinks/reparse points with O_CLOEXEC/non-inheritable handle and private ACL/0o600."""
    if is_windows():
        from . import _win32_security
        with _win32_security.win32_open_checked_lock_file(
            path, write=write, anchor=anchor, private_dir=private_dir, create_dir=create_dir
        ) as handle:
            yield handle
        return

    p = Path(path)
    if private_dir:
        ensure_private_dir(p.parent, create=create_dir, anchor=anchor)
    else:
        if anchor is not None:
            _verify_posix_chain(p.parent, anchor)
        elif is_symlink_or_reparse_point(p.parent):
            raise ValueError(f"unsafe lock directory: {p.parent.name}")
    flags = ((os.O_CREAT | os.O_RDWR) if write else os.O_RDONLY)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(p, flags, 0o600)
    try:
        handle = os.fdopen(fd, "r+" if write else "r")
        fd = None
    finally:
        if fd is not None:
            os.close(fd)
    with handle:
        yield handle
