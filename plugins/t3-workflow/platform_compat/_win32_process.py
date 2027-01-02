"""Native Win32 ctypes process inspection, Toolhelp snapshot, Job Object queries, and verified group signaling."""
import ctypes
from ctypes import wintypes
import os
import subprocess

from .platform_info import is_force_signal, is_graceful_signal
from .process import (
    WindowsObserveFacts,
    evaluate_windows_observation,
    format_win32_proc_identity,
    parse_win32_group_identity,
)

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
TH32CS_SNAPPROCESS, PROCESS_QUERY_LIMITED_INFORMATION = 0x00000002, 0x1000
TOKEN_QUERY, TOKEN_USER_CLASS = 0x0008, 1
JOB_OBJECT_QUERY, JOB_OBJECT_TERMINATE, READ_CONTROL = 0x0004, 0x0008, 0x00020000
SE_KERNEL_OBJECT, OWNER_SECURITY_INFORMATION = 6, 0x00000001
JOB_OBJECT_BASIC_ACCOUNTING_INFO, JOB_OBJECT_BASIC_PROCESS_ID_LIST = 1, 3
ERROR_FILE_NOT_FOUND, ERROR_ACCESS_DENIED, ERROR_MORE_DATA = 2, 5, 234
CTRL_BREAK_EVENT, MEMBER_LIMIT = 1, 64


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


_DLLS = None


def _bind(dll, specs):
    for name, argtypes, restype in specs:
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = argtypes, restype


def _dlls():
    global _DLLS
    if _DLLS is not None:
        return _DLLS
    vp, dw, bl, hd, ft = ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL, wintypes.HANDLE, wintypes.FILETIME
    p_vp, p_dw, p_hd, p_ft = ctypes.POINTER(vp), ctypes.POINTER(dw), ctypes.POINTER(hd), ctypes.POINTER(ft)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    a32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _bind(k32, [
        ("GetCurrentProcessId", [], dw),
        ("ProcessIdToSessionId", [dw, p_dw], bl),
        ("CreateToolhelp32Snapshot", [dw, dw], hd),
        ("Process32FirstW", [hd, ctypes.POINTER(_PROCESSENTRY32W)], bl),
        ("Process32NextW", [hd, ctypes.POINTER(_PROCESSENTRY32W)], bl),
        ("OpenProcess", [dw, bl, dw], hd),
        ("GetProcessTimes", [hd, p_ft, p_ft, p_ft, p_ft], bl),
        ("OpenJobObjectW", [dw, bl, wintypes.LPCWSTR], hd),
        ("QueryInformationJobObject", [hd, dw, vp, dw, p_dw], bl),
        ("TerminateJobObject", [hd, wintypes.UINT], bl),
        ("GenerateConsoleCtrlEvent", [dw, dw], bl),
        ("GetConsoleProcessList", [p_dw, dw], dw),
        ("CloseHandle", [hd], bl),
        ("LocalFree", [vp], vp),
    ])
    _bind(a32, [
        ("OpenProcessToken", [hd, dw, p_hd], bl),
        ("GetTokenInformation", [hd, dw, vp, dw, p_dw], bl),
        ("ConvertSidToStringSidW", [vp, p_vp], bl),
        ("GetSecurityInfo", [hd, dw, dw, p_vp, p_vp, p_vp, p_vp, p_vp], dw),
    ])
    _DLLS = (k32, a32)
    return _DLLS


def _sid_to_string(sid_ptr):
    k32, a32 = _dlls()
    if not sid_ptr:
        return None
    out = ctypes.c_void_p()
    if not a32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(out)):
        return None
    try:
        return ctypes.wstring_at(out.value)
    finally:
        k32.LocalFree(out)


def win32_own_session_id():
    """Return current process Windows session ID."""
    k32, _ = _dlls()
    sid = wintypes.DWORD(0)
    if not k32.ProcessIdToSessionId(k32.GetCurrentProcessId(), ctypes.byref(sid)):
        raise ctypes.WinError(ctypes.get_last_error())
    return int(sid.value)


def win32_process_snapshot():
    """Return Toolhelp process snapshot `{pid: (ppid, exe_name)}` or None."""
    k32, _ = _dlls()
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE:
        return None
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        found = {}
        if not k32.Process32FirstW(snap, ctypes.byref(entry)):
            return None
        while True:
            found[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), str(entry.szExeFile))
            if not k32.Process32NextW(snap, ctypes.byref(entry)):
                break
        return found or None
    finally:
        k32.CloseHandle(snap)


def win32_process_start_identity(pid):
    """Return `win32-proc:<filetime>` for `pid` if readable, else None."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    k32, _ = _dlls()
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        creation, exit_t, kernel_t, user_t = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        if not k32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exit_t), ctypes.byref(kernel_t), ctypes.byref(user_t)
        ):
            return None
        ft = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
        return format_win32_proc_identity(ft) if ft else None
    finally:
        k32.CloseHandle(handle)


def win32_process_owner_sid(pid):
    """Return process token owner SID string for `pid` if readable, else None."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    k32, a32 = _dlls()
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        token = wintypes.HANDLE()
        if not a32.OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            needed = wintypes.DWORD(0)
            a32.GetTokenInformation(token, TOKEN_USER_CLASS, None, 0, ctypes.byref(needed))
            if not needed.value:
                return None
            buf = ctypes.create_string_buffer(needed.value)
            if not a32.GetTokenInformation(token, TOKEN_USER_CLASS, buf, needed.value, ctypes.byref(needed)):
                return None
            return _sid_to_string(_SID_AND_ATTRIBUTES.from_buffer(buf).Sid)
        finally:
            k32.CloseHandle(token)
    finally:
        k32.CloseHandle(handle)


def win32_console_process_ids():
    """Return set of PIDs attached to the current console, or empty set if detached/unreadable."""
    k32, _ = _dlls()
    count = 64
    for _ in range(4):
        arr = (wintypes.DWORD * count)()
        got = int(k32.GetConsoleProcessList(arr, count))
        if got == 0:
            return set()
        if got <= count:
            return {int(arr[i]) for i in range(got)}
        count = got + 16
    return set()


def _job_owner_matches_current_user(h_job):
    from . import _win32_security
    k32, a32 = _dlls()
    owner_ptr, sd_ptr = ctypes.c_void_p(), ctypes.c_void_p()
    rc = a32.GetSecurityInfo(
        h_job, SE_KERNEL_OBJECT, OWNER_SECURITY_INFORMATION,
        ctypes.byref(owner_ptr), None, None, None, ctypes.byref(sd_ptr),
    )
    if rc != 0:
        return False
    try:
        owner_sid = _sid_to_string(owner_ptr.value)
        return bool(owner_sid and owner_sid == _win32_security.win32_current_user_sid())
    finally:
        k32.LocalFree(sd_ptr)


def query_open_job_handle(h_job):
    """Query `(active_processes, pids)` on an already-open Job Object handle."""
    k32, _ = _dlls()
    acct, ret = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(), wintypes.DWORD(0)
    if not k32.QueryInformationJobObject(
        h_job, JOB_OBJECT_BASIC_ACCOUNTING_INFO, ctypes.byref(acct), ctypes.sizeof(acct), ctypes.byref(ret)
    ):
        return None, None
    cap, ptr_size = 64, ctypes.sizeof(ctypes.c_size_t)
    for _ in range(6):
        buf = ctypes.create_string_buffer(8 + cap * ptr_size)
        if k32.QueryInformationJobObject(h_job, JOB_OBJECT_BASIC_PROCESS_ID_LIST, buf, len(buf), ctypes.byref(ret)):
            in_list = wintypes.DWORD.from_buffer(buf, 4).value
            pids = [int(ctypes.c_size_t.from_buffer(buf, 8 + i * ptr_size).value) for i in range(in_list)]
            return int(acct.ActiveProcesses), pids
        if ctypes.get_last_error() == ERROR_MORE_DATA:
            cap = max(cap * 2, wintypes.DWORD.from_buffer(buf, 0).value + 16)
            continue
        return None, None
    return None, None


def win32_query_job(job_name):
    """Open job object briefly, verify owner, query accounting & PID list, close handle, and return facts dict."""
    k32, _ = _dlls()
    h_job = k32.OpenJobObjectW(JOB_OBJECT_QUERY | READ_CONTROL, False, str(job_name))
    if not h_job:
        err = ctypes.get_last_error()
        lookup = "not_found" if err == ERROR_FILE_NOT_FOUND else ("access_denied" if err == ERROR_ACCESS_DENIED else "invalid")
        return {"lookup": lookup, "owner_ok": False, "active_processes": 0, "pids": [], "non_empty": False}
    try:
        owner_ok = _job_owner_matches_current_user(h_job)
        active, pids = query_open_job_handle(h_job)
        if active is None or pids is None:
            return {"lookup": "invalid", "owner_ok": owner_ok, "active_processes": 0, "pids": [], "non_empty": False}
        return {"lookup": "open", "owner_ok": owner_ok, "active_processes": active, "pids": pids, "non_empty": bool(active > 0 or pids)}
    finally:
        k32.CloseHandle(h_job)


def _own_lineage_from_snapshot(snap):
    own = os.getpid()
    if not snap or own not in snap:
        return None
    lineage, pid = [], own
    while pid > 0 and pid not in lineage and pid in snap:
        lineage.append(pid)
        pid = snap[pid][0]
    return set(lineage)


def _proc_state_for_pid(pid, expected_identity, snap, current_sid):
    if not isinstance(pid, int) or pid <= 0:
        return "gone"
    if not snap or os.getpid() not in snap:
        return "unknown"
    if pid not in snap:
        return "gone"
    owner = win32_process_owner_sid(pid)
    if owner is not None and current_sid and owner != current_sid:
        return "reused"
    ident = win32_process_start_identity(pid)
    if ident is None:
        return "unknown"
    return ("living" if ident == expected_identity else "reused") if expected_identity else "unknown"


def build_windows_observe_facts(run, *, h_job=None, job_info=None):
    """Collect native Win32 facts for `evaluate_windows_observation`."""
    from . import _win32_security
    pgid, group_start = run.get("pgid") or 0, run.get("groupStart") or ""
    snap = win32_process_snapshot()
    try:
        current_sid = _win32_security.win32_current_user_sid()
    except OSError:
        current_sid = None
    runner_state = _proc_state_for_pid(run.get("pid") or 0, run.get("runnerStart") or "", snap, current_sid)
    if pgid <= 0 and not group_start:
        return WindowsObserveFacts(is_pre_attachment=True, runner_state=runner_state)
    parsed = parse_win32_group_identity(group_start)
    if parsed is None:
        return WindowsObserveFacts(is_pre_attachment=False, job_lookup="invalid", runner_state=runner_state)
    try:
        same_session = (win32_own_session_id() == parsed["session_id"])
    except OSError:
        same_session = False
    leader_state = _proc_state_for_pid(pgid, parsed["leader_identity"], snap, current_sid)
    if h_job is not None:
        owner_ok = _job_owner_matches_current_user(h_job)
        active, pids = query_open_job_handle(h_job)
        info = (
            {"lookup": "invalid", "owner_ok": owner_ok, "pids": [], "non_empty": False}
            if active is None or pids is None
            else {"lookup": "open", "owner_ok": owner_ok, "pids": pids, "non_empty": bool(active > 0 or pids)}
        )
    else:
        info = job_info if job_info is not None else win32_query_job(parsed["job_name"])
    lineage = _own_lineage_from_snapshot(snap)
    caller_overlap = (lineage is None) or bool(set(info.get("pids") or ()) & lineage)
    return WindowsObserveFacts(
        False, info["lookup"], info["non_empty"], info["owner_ok"], caller_overlap, same_session, runner_state, leader_state
    )


def win32_signal_verified_job(run, signum, *, members=(), timeout=None):
    """Hold one verified job handle across proof and signal; return `(observation_facts, delivery_status)`.

    `delivery_status` is `"delivered" | "unavailable" | "not_attempted"`.
    Graceful `CTRL_BREAK_EVENT` requires live leader in job AND shared-console proof; otherwise `"unavailable"`.
    Force termination executes `TerminateJobObject` on the verified handle (with verified direct-child `taskkill` fallback).
    """
    k32, _ = _dlls()
    parsed = parse_win32_group_identity(run.get("groupStart") or "")
    if parsed is None:
        return build_windows_observe_facts(run), "not_attempted"
    h_job = k32.OpenJobObjectW(JOB_OBJECT_QUERY | JOB_OBJECT_TERMINATE | READ_CONTROL, False, parsed["job_name"])
    if not h_job:
        err = ctypes.get_last_error()
        lookup = "not_found" if err == ERROR_FILE_NOT_FOUND else ("access_denied" if err == ERROR_ACCESS_DENIED else "invalid")
        info = {"lookup": lookup, "owner_ok": False, "pids": [], "non_empty": False}
        return build_windows_observe_facts(run, job_info=info), "not_attempted"
    try:
        facts = build_windows_observe_facts(run, h_job=h_job)
        if evaluate_windows_observation(facts)[0] != "owned-live":
            return facts, "not_attempted"
        pgid = run.get("pgid") or 0
        _, pids = query_open_job_handle(h_job)
        pid_set = set(pids or ())
        if is_graceful_signal(signum):
            live_leader = pgid > 0 and pgid in pid_set and win32_process_start_identity(pgid) == parsed["leader_identity"]
            console_pids = win32_console_process_ids()
            if live_leader and os.getpid() in console_pids and pgid in console_pids:
                if k32.GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, int(pgid)):
                    return facts, "delivered"
            return facts, "unavailable"
        if is_force_signal(signum):
            if k32.TerminateJobObject(h_job, 1):
                return facts, "delivered"
            from . import _win32_launch
            if _win32_launch.lookup_held_child_group_identity(pgid) == run.get("groupStart") and pgid in pid_set:
                taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
                try:
                    proc = subprocess.run(
                        [taskkill, "/F", "/T", "/PID", str(int(pgid))],
                        capture_output=True, timeout=min(2.0, float(timeout)) if timeout else 2.0,
                    )
                    if proc.returncode == 0:
                        return facts, "delivered"
                except (OSError, subprocess.TimeoutExpired):
                    pass
            return facts, "unavailable"
        return facts, "unavailable"
    finally:
        k32.CloseHandle(h_job)


def win32_group_rows(run, timeout=None):
    """Return list of member process dicts for a Windows job-backed run, or None."""
    parsed = parse_win32_group_identity((run or {}).get("groupStart") or "")
    if parsed is None:
        return None
    info = win32_query_job(parsed["job_name"])
    if info["lookup"] != "open" or not info["owner_ok"]:
        return None
    snap, pgid = win32_process_snapshot() or {}, int(run.get("pgid") or 0)
    return [
        {"pid": int(pid), "ppid": int(snap.get(pid, (0, ""))[0]), "pgid": pgid,
         "elapsed": "-", "cpu": "-", "state": "R", "comm": os.path.basename(snap.get(pid, (0, ""))[1])[:64]}
        for pid in sorted(info["pids"])[:MEMBER_LIMIT]
    ]
