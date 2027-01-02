"""Native Win32 ctypes NTFS ACL, SID, reparse-point, and pinned handle-walk helpers (Windows backend)."""
from contextlib import contextmanager, nullcontext
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import secrets

from .security import (
    ACCESS_ALLOWED_ACE_TYPE,
    ACCESS_DENIED_ACE_TYPE,
    SID_ADMINISTRATORS,
    SID_SYSTEM,
    Win32AceInfo,
    Win32SecurityInfo,
    _match_allowed_relative,
    _relative_parts_under_anchor,
    evaluate_win32_security,
)

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
FILE_ATTRIBUTE_DIRECTORY = 0x00000010
FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400

FILE_SHARE_READ, FILE_SHARE_WRITE, FILE_SHARE_DELETE = 0x1, 0x2, 0x4
GENERIC_READ, GENERIC_WRITE, DELETE, READ_CONTROL = 0x80000000, 0x40000000, 0x00010000, 0x00020000
FILE_LIST_DIRECTORY, FILE_READ_ATTRIBUTES, FILE_ALL_ACCESS = 0x0001, 0x00000080, 0x001F01FF
CREATE_NEW, OPEN_EXISTING, OPEN_ALWAYS = 1, 3, 4
FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT = 0x02000000, 0x00200000

ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND, ERROR_FILE_EXISTS, ERROR_ALREADY_EXISTS = 2, 3, 80, 183
TOKEN_QUERY, TOKEN_USER_CLASS, SE_FILE_OBJECT = 0x0008, 1, 1
OWNER_SECURITY_INFORMATION, DACL_SECURITY_INFORMATION = 0x00000001, 0x00000004
SE_DACL_PRESENT, SE_DACL_PROTECTED = 0x0004, 0x1000
ACL_REVISION, ACL_SIZE_INFORMATION_CLASS, INHERITED_ACE = 2, 2, 0x10
SECURITY_DESCRIPTOR_REVISION, SECURITY_DESCRIPTOR_MIN_LENGTH, DRIVE_REMOTE = 1, 40, 4


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD), ("ftCreationTime", wintypes.FILETIME),
        ("ftLastAccessTime", wintypes.FILETIME), ("ftLastWriteTime", wintypes.FILETIME),
        ("dwVolumeSerialNumber", wintypes.DWORD), ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD), ("nNumberOfLinks", wintypes.DWORD),
        ("nFileIndexHigh", wintypes.DWORD), ("nFileIndexLow", wintypes.DWORD),
    ]


class _ACL_SIZE_INFORMATION(ctypes.Structure):
    _fields_ = [("AceCount", wintypes.DWORD), ("AclBytesInUse", wintypes.DWORD), ("AclBytesFree", wintypes.DWORD)]


class _ACE_HEADER(ctypes.Structure):
    _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", wintypes.WORD)]


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


_DLLS = None


def _bind(dll, specs):
    for name, argtypes, restype in specs:
        fn = getattr(dll, name)
        fn.argtypes = argtypes
        fn.restype = restype


def _dlls():
    global _DLLS
    if _DLLS is not None:
        return _DLLS
    vp, dw, wd, bl, hd = ctypes.c_void_p, wintypes.DWORD, wintypes.WORD, wintypes.BOOL, wintypes.HANDLE
    p_vp, p_dw, p_wd, p_hd = ctypes.POINTER(vp), ctypes.POINTER(dw), ctypes.POINTER(wd), ctypes.POINTER(hd)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    a32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _bind(k32, [
        ("GetFileAttributesW", [wintypes.LPCWSTR], dw),
        ("GetCurrentProcess", [], hd),
        ("CreateFileW", [wintypes.LPCWSTR, dw, dw, vp, dw, dw, hd], hd),
        ("CreateDirectoryW", [wintypes.LPCWSTR, vp], bl),
        ("ReadFile", [hd, vp, dw, p_dw, vp], bl),
        ("CloseHandle", [hd], bl),
        ("GetFileInformationByHandle", [hd, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION)], bl),
        ("GetVolumeInformationByHandleW", [hd, wintypes.LPWSTR, dw, p_dw, p_dw, p_dw, wintypes.LPWSTR, dw], bl),
        ("GetFinalPathNameByHandleW", [hd, wintypes.LPWSTR, dw, dw], dw),
        ("GetDriveTypeW", [wintypes.LPCWSTR], wintypes.UINT),
        ("LocalFree", [vp], vp),
    ])
    _bind(a32, [
        ("OpenProcessToken", [hd, dw, p_hd], bl),
        ("GetTokenInformation", [hd, dw, vp, dw, p_dw], bl),
        ("ConvertSidToStringSidW", [vp, p_vp], bl),
        ("ConvertStringSidToSidW", [wintypes.LPCWSTR, p_vp], bl),
        ("GetLengthSid", [vp], dw),
        ("GetSecurityInfo", [hd, dw, dw, p_vp, p_vp, p_vp, p_vp, p_vp], dw),
        ("GetSecurityDescriptorControl", [vp, p_wd, p_dw], bl),
        ("GetAclInformation", [vp, vp, dw, dw], bl),
        ("GetAce", [vp, dw, p_vp], bl),
        ("InitializeSecurityDescriptor", [vp, dw], bl),
        ("SetSecurityDescriptorOwner", [vp, vp, bl], bl),
        ("SetSecurityDescriptorDacl", [vp, bl, vp, bl], bl),
        ("SetSecurityDescriptorControl", [vp, wd, wd], bl),
        ("InitializeAcl", [vp, dw, dw], bl),
        ("AddAccessAllowedAce", [vp, dw, dw, vp], bl),
    ])
    _DLLS = (k32, a32)
    return _DLLS


def _sid_to_string(sid_ptr):
    k32, a32 = _dlls()
    if not sid_ptr:
        return None
    str_ptr = ctypes.c_void_p()
    if not a32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(str_ptr)):
        return None
    try:
        return ctypes.wstring_at(str_ptr.value)
    finally:
        k32.LocalFree(str_ptr)


def win32_is_reparse_point(path):
    """Check `FILE_ATTRIBUTE_REPARSE_POINT` via `GetFileAttributesW`."""
    k32, _ = _dlls()
    attrs = k32.GetFileAttributesW(os.fspath(path))
    if attrs == INVALID_FILE_ATTRIBUTES:
        return ctypes.get_last_error() not in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND)
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def win32_current_user_sid():
    """Return current process `TokenUser` SID string via `GetTokenInformation`."""
    k32, a32 = _dlls()
    token = wintypes.HANDLE()
    if not a32.OpenProcessToken(k32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        needed = wintypes.DWORD(0)
        a32.GetTokenInformation(token, TOKEN_USER_CLASS, None, 0, ctypes.byref(needed))
        buf = ctypes.create_string_buffer(needed.value)
        if not a32.GetTokenInformation(token, TOKEN_USER_CLASS, buf, needed.value, ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = _sid_to_string(_SID_AND_ATTRIBUTES.from_buffer(buf).Sid)
        if not sid:
            raise OSError("failed to convert TokenUser SID")
        return sid
    finally:
        k32.CloseHandle(token)


@contextmanager
def build_private_security_attributes(*, inherit=False):
    """Construct `_SECURITY_ATTRIBUTES` with explicit `TokenUser` owner and protected binary-SID DACL."""
    k32, a32 = _dlls()
    user_sid_str = win32_current_user_sid()
    sid_ptrs = []
    try:
        for s in (user_sid_str, SID_SYSTEM, SID_ADMINISTRATORS):
            ptr = ctypes.c_void_p()
            if not a32.ConvertStringSidToSidW(s, ctypes.byref(ptr)):
                raise ctypes.WinError(ctypes.get_last_error())
            sid_ptrs.append(ptr)
        acl_size = 8 + sum(8 + a32.GetLengthSid(ptr) for ptr in sid_ptrs) + 64
        acl_buf = ctypes.create_string_buffer(acl_size)
        sd_buf = ctypes.create_string_buffer(SECURITY_DESCRIPTOR_MIN_LENGTH + 32)
        if not a32.InitializeAcl(acl_buf, acl_size, ACL_REVISION):
            raise ctypes.WinError(ctypes.get_last_error())
        for ptr in sid_ptrs:
            if not a32.AddAccessAllowedAce(acl_buf, ACL_REVISION, FILE_ALL_ACCESS, ptr):
                raise ctypes.WinError(ctypes.get_last_error())
        if (not a32.InitializeSecurityDescriptor(sd_buf, SECURITY_DESCRIPTOR_REVISION)
                or not a32.SetSecurityDescriptorOwner(sd_buf, sid_ptrs[0], False)
                or not a32.SetSecurityDescriptorDacl(sd_buf, True, acl_buf, False)
                or not a32.SetSecurityDescriptorControl(sd_buf, SE_DACL_PROTECTED, SE_DACL_PROTECTED)):
            raise ctypes.WinError(ctypes.get_last_error())
        sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), ctypes.addressof(sd_buf), bool(inherit))
        yield sa, sd_buf, acl_buf
    finally:
        for ptr in sid_ptrs:
            k32.LocalFree(ptr)


def _is_handle_local_ntfs(handle):
    k32, _ = _dlls()
    fs_buf = ctypes.create_unicode_buffer(64)
    if not k32.GetVolumeInformationByHandleW(handle, None, 0, None, None, None, fs_buf, len(fs_buf)):
        return False
    if fs_buf.value.upper() != "NTFS":
        return False
    path_buf = ctypes.create_unicode_buffer(1024)
    length = k32.GetFinalPathNameByHandleW(handle, path_buf, len(path_buf), 0)
    if length == 0 or length >= len(path_buf):
        return False
    final_path = path_buf.value
    if final_path.upper().startswith("\\\\?\\UNC\\"):
        return False
    root = final_path[4:7] if final_path.startswith("\\\\?\\") and len(final_path) >= 7 else final_path[:3]
    return not (root and k32.GetDriveTypeW(root) == DRIVE_REMOTE)


def inspect_handle_security(handle, *, object_type=SE_FILE_OBJECT, check_ntfs=True):
    """Read owner SID, DACL protection, and ACEs directly from an opened Win32 handle."""
    k32, a32 = _dlls()
    owner_ptr, dacl_ptr, sd_ptr = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    rc = a32.GetSecurityInfo(
        handle, object_type, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
        ctypes.byref(owner_ptr), None, ctypes.byref(dacl_ptr), None, ctypes.byref(sd_ptr),
    )
    if rc != 0:
        raise ctypes.WinError(rc)
    try:
        owner_sid = _sid_to_string(owner_ptr.value)
        current_sid = win32_current_user_sid()
        control, rev = wintypes.WORD(0), wintypes.DWORD(0)
        if not a32.GetSecurityDescriptorControl(sd_ptr.value, ctypes.byref(control), ctypes.byref(rev)):
            raise ctypes.WinError(ctypes.get_last_error())
        dacl_present = bool(control.value & SE_DACL_PRESENT) and bool(dacl_ptr.value)
        dacl_protected = bool(control.value & SE_DACL_PROTECTED)
        aces = []
        if dacl_present:
            acl_info = _ACL_SIZE_INFORMATION()
            if not a32.GetAclInformation(
                dacl_ptr.value, ctypes.byref(acl_info), ctypes.sizeof(acl_info), ACL_SIZE_INFORMATION_CLASS
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            for idx in range(acl_info.AceCount):
                ace_ptr = ctypes.c_void_p()
                if not a32.GetAce(dacl_ptr.value, idx, ctypes.byref(ace_ptr)):
                    raise ctypes.WinError(ctypes.get_last_error())
                hdr = _ACE_HEADER.from_address(ace_ptr.value)
                inherited = bool(hdr.AceFlags & INHERITED_ACE)
                if hdr.AceType in (ACCESS_ALLOWED_ACE_TYPE, ACCESS_DENIED_ACE_TYPE):
                    mask = wintypes.DWORD.from_address(ace_ptr.value + 4).value
                    aces.append(Win32AceInfo(hdr.AceType, _sid_to_string(ace_ptr.value + 8), int(mask), inherited))
                else:
                    aces.append(Win32AceInfo(int(hdr.AceType), "", 0, inherited))
        return Win32SecurityInfo(
            owner_sid, current_sid, dacl_present, dacl_protected, tuple(aces),
            _is_handle_local_ntfs(handle) if check_ntfs else True,
        )
    finally:
        k32.LocalFree(sd_ptr)


def _open_pinned_dir(path, *, allow_missing=False):
    k32, _ = _dlls()
    handle = k32.CreateFileW(
        os.fspath(path), FILE_LIST_DIRECTORY | READ_CONTROL | FILE_READ_ATTRIBUTES,
        FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    if handle == INVALID_HANDLE_VALUE:
        if allow_missing and ctypes.get_last_error() in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND):
            return None
        raise ValueError(f"missing or unsafe directory: {Path(path).name}")
    info = _BY_HANDLE_FILE_INFORMATION()
    if not k32.GetFileInformationByHandle(handle, ctypes.byref(info)):
        k32.CloseHandle(handle)
        raise ValueError(f"unreadable directory metadata: {Path(path).name}")
    if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT:
        k32.CloseHandle(handle)
        raise ValueError(f"unsafe reparse point directory: {Path(path).name}")
    if not (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY):
        k32.CloseHandle(handle)
        raise ValueError(f"not a directory: {Path(path).name}")
    return handle


def _resolve_walk_bounds(target, anchor, *, create=False):
    p = Path(target)
    if anchor is not None:
        return Path(anchor), _relative_parts_under_anchor(p, anchor)
    if not create:
        return p.parent, (p.name,)
    if p.parent == p:
        return p, ()
    base, rel = p.parent, [p.name]
    while not base.exists() and base.parent != base:
        rel.append(base.name)
        base = base.parent
    return base, tuple(reversed(rel))


@contextmanager
def _pin_directory_chain(dir_path, *, anchor=None, create=False, require_leaf_private=False, allow_missing=False):
    """Pin anchor and every intermediate directory handle open, rejecting reparse points on every component."""
    k32, _ = _dlls()
    base, rel = _resolve_walk_bounds(dir_path, anchor, create=create)
    handles = []
    try:
        root_h = _open_pinned_dir(base, allow_missing=allow_missing)
        if root_h is None:
            yield None
            return
        handles.append(root_h)
        cur = base
        for part in rel:
            cur = cur / part
            if create and not cur.exists():
                if win32_is_reparse_point(cur):
                    raise ValueError(f"unsafe reparse point directory: {cur.name}")
                with build_private_security_attributes(inherit=False) as (sa, _sd, _acl):
                    if not k32.CreateDirectoryW(os.fspath(cur), ctypes.byref(sa)) and ctypes.get_last_error() != ERROR_ALREADY_EXISTS:
                        raise ctypes.WinError(ctypes.get_last_error())
            h = _open_pinned_dir(cur, allow_missing=(allow_missing and not create))
            if h is None:
                yield None
                return
            handles.append(h)
        if require_leaf_private:
            ok, reason = evaluate_win32_security(inspect_handle_security(handles[-1]), require_strict_private=True)
            if not ok:
                raise ValueError(f"unsafe directory permissions: {Path(dir_path).name} ({reason})")
        yield handles[-1]
    finally:
        for h in reversed(handles):
            k32.CloseHandle(h)


@contextmanager
def win32_pin_directory(dir_path, *, anchor=None, require_leaf_private=False):
    """Pin `dir_path` (and its anchor chain) open without delete sharing across atomic updates."""
    with _pin_directory_chain(dir_path, anchor=anchor, create=False, require_leaf_private=require_leaf_private) as handle:
        yield handle


def win32_ensure_private_dir(path, *, create=False, anchor=None):
    """Pinned anchor-to-leaf walk creating/verifying protected NTFS DACL private directory."""
    p = Path(path)
    with _pin_directory_chain(p, anchor=anchor, create=create, require_leaf_private=True):
        return p


def win32_verify_private_file(path, *, anchor=None):
    """Pinned anchor-to-leaf check verifying regular NTFS file with strict private owner & DACL."""
    k32, _ = _dlls()
    p = Path(path)
    with _pin_directory_chain(p.parent, anchor=anchor, create=False, require_leaf_private=False):
        handle = k32.CreateFileW(
            os.fspath(p), READ_CONTROL | FILE_READ_ATTRIBUTES,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, None, OPEN_EXISTING,
            FILE_FLAG_OPEN_REPARSE_POINT, None,
        )
        if handle == INVALID_HANDLE_VALUE:
            raise ValueError(f"missing or unsafe file: {p.name}")
        try:
            info = _BY_HANDLE_FILE_INFORMATION()
            if not k32.GetFileInformationByHandle(handle, ctypes.byref(info)):
                raise ValueError(f"unreadable file metadata: {p.name}")
            if info.dwFileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY):
                raise ValueError(f"unsafe file: {p.name}")
            ok, reason = evaluate_win32_security(inspect_handle_security(handle), require_strict_private=True)
            if not ok:
                raise ValueError(f"unsafe file permissions: {p.name} ({reason})")
        finally:
            k32.CloseHandle(handle)
    return p


def win32_read_checked_bytes(
    path, *, anchor=None, allowed_relative_paths=None, private_leaf=False, allow_missing=False, reject_untrusted_write=False
):
    """Open with `FILE_SHARE_READ|WRITE|DELETE`, verify security on handle, read bytes, and close handle before returning."""
    k32, _ = _dlls()
    p = Path(path)
    if anchor is not None:
        rel = _relative_parts_under_anchor(p, anchor)
        if allowed_relative_paths is not None and not _match_allowed_relative(rel, allowed_relative_paths):
            raise ValueError(f"disallowed relative path under anchor: {'/'.join(rel)}")
    with _pin_directory_chain(p.parent, anchor=anchor, create=False, allow_missing=allow_missing) as dir_h:
        if dir_h is None:
            return None
        handle = k32.CreateFileW(
            os.fspath(p), GENERIC_READ | READ_CONTROL,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, None, OPEN_EXISTING,
            FILE_FLAG_OPEN_REPARSE_POINT, None,
        )
        if handle == INVALID_HANDLE_VALUE:
            if allow_missing and ctypes.get_last_error() in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND):
                return None
            raise ValueError(f"missing or unsafe file: {p.name}")
        try:
            info = _BY_HANDLE_FILE_INFORMATION()
            if not k32.GetFileInformationByHandle(handle, ctypes.byref(info)):
                raise ValueError(f"unreadable file metadata: {p.name}")
            if info.dwFileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY):
                raise ValueError(f"unsafe file: {p.name}")
            if private_leaf or reject_untrusted_write:
                ok, reason = evaluate_win32_security(inspect_handle_security(handle), require_strict_private=private_leaf)
                if not ok:
                    raise ValueError(f"unsafe file permissions: {p.name} ({reason})")
            chunks, buf, read_count = [], ctypes.create_string_buffer(65536), wintypes.DWORD(0)
            while True:
                if not k32.ReadFile(handle, buf, len(buf), ctypes.byref(read_count), None):
                    raise ctypes.WinError(ctypes.get_last_error())
                if read_count.value == 0:
                    break
                chunks.append(buf.raw[: read_count.value])
            return b"".join(chunks)
        finally:
            k32.CloseHandle(handle)


def _handle_to_file_obj(handle, *, osf_flags, mode):
    import msvcrt

    k32, _ = _dlls()
    fd = None
    try:
        fd = msvcrt.open_osfhandle(handle, osf_flags)
        handle = None  # Ownership transferred to CRT fd.
        fobj = os.fdopen(fd, mode)
        fd = None
        return fobj
    finally:
        if handle is not None:
            k32.CloseHandle(handle)
        if fd is not None:
            os.close(fd)


@contextmanager
def win32_open_checked_lock_file(path, *, write=True, anchor=None, private_dir=True, create_dir=False):
    """Open non-inheritable Win32 lock file denying delete sharing with protected private ACL."""
    k32, _ = _dlls()
    p = Path(path)
    with _pin_directory_chain(
        p.parent, anchor=anchor, create=(create_dir and private_dir), require_leaf_private=private_dir
    ):
        desired = (GENERIC_READ | GENERIC_WRITE | READ_CONTROL) if write else (GENERIC_READ | READ_CONTROL)
        share = FILE_SHARE_READ | FILE_SHARE_WRITE  # Deny FILE_SHARE_DELETE.
        disposition = OPEN_ALWAYS if write else OPEN_EXISTING
        if write:
            with build_private_security_attributes(inherit=False) as (sa, _sd, _acl):
                handle = k32.CreateFileW(
                    os.fspath(p), desired, share, ctypes.byref(sa), disposition,
                    FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, None,
                )
        else:
            handle = k32.CreateFileW(
                os.fspath(p), desired, share, None, disposition,
                FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, None,
            )
        if handle == INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            info = _BY_HANDLE_FILE_INFORMATION()
            if not k32.GetFileInformationByHandle(handle, ctypes.byref(info)):
                raise ValueError(f"unreadable lock metadata: {p.name}")
            if info.dwFileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY):
                raise OSError(f"unsafe lock reparse point: {p.name}")
            if private_dir:
                ok, reason = evaluate_win32_security(inspect_handle_security(handle), require_strict_private=True)
                if not ok:
                    raise ValueError(f"unsafe lock permissions: {p.name} ({reason})")
        except BaseException:
            k32.CloseHandle(handle)
            raise
        osf_flags = getattr(os, "O_NOINHERIT", 0) | (os.O_RDWR if write else os.O_RDONLY)
        with _handle_to_file_obj(handle, osf_flags=osf_flags, mode="r+" if write else "r") as fobj:
            yield fobj


def win32_create_private_temp_file(directory, *, anchor=None, prefix=".tmp-", _already_pinned=False):
    """Create a sibling temp file with explicit protected NTFS DACL and return `(Path, open_binary_file)`."""
    k32, _ = _dlls()
    d = Path(directory)
    pin_ctx = nullcontext() if _already_pinned else _pin_directory_chain(d, anchor=anchor, create=False, require_leaf_private=False)
    with pin_ctx:
        with build_private_security_attributes(inherit=False) as (sa, _sd, _acl):
            for _ in range(32):
                cand = d / f"{prefix}{secrets.token_hex(8)}.tmp"
                handle = k32.CreateFileW(
                    os.fspath(cand), GENERIC_READ | GENERIC_WRITE | DELETE, 0, ctypes.byref(sa),
                    CREATE_NEW, FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT, None,
                )
                if handle == INVALID_HANDLE_VALUE:
                    err = ctypes.get_last_error()
                    if err in (ERROR_FILE_EXISTS, ERROR_ALREADY_EXISTS):
                        continue
                    raise ctypes.WinError(err)
                try:
                    return cand, _handle_to_file_obj(handle, osf_flags=os.O_RDWR | getattr(os, "O_NOINHERIT", 0), mode="wb")
                except BaseException:
                    try:
                        cand.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise
    raise OSError("failed to allocate unique private temp file")
