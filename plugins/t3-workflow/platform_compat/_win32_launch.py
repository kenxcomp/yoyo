"""Native Win32 ctypes atomic Job Object + STARTUPINFOEX managed launcher (`WindowsLaunch`)."""
import ctypes
from ctypes import wintypes
import os
import secrets
import threading
from types import SimpleNamespace

from .platform_info import is_force_signal, is_graceful_signal
from .process import (
    build_windows_command_line,
    format_win32_group_identity,
    normalize_windows_env,
    resolve_windows_executable,
)

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
STD_INPUT_HANDLE = wintypes.DWORD(-10).value
DUPLICATE_SAME_ACCESS, HANDLE_FLAG_INHERIT = 0x00000002, 0x00000001
GENERIC_READ, FILE_SHARE_READ, FILE_SHARE_WRITE, OPEN_EXISTING = 0x80000000, 0x1, 0x2, 3
CREATE_SUSPENDED, CREATE_NEW_PROCESS_GROUP = 0x00000004, 0x00000200
CREATE_UNICODE_ENVIRONMENT, EXTENDED_STARTUPINFO_PRESENT, STARTF_USESTDHANDLES = 0x00000400, 0x00080000, 0x00000100
PROC_THREAD_ATTRIBUTE_HANDLE_LIST, PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x00020002, 0x0002000D
JOB_OBJECT_EXTENDED_LIMIT_INFO, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 9, 0x00002000
WAIT_OBJECT_0, INFINITE, ERROR_ALREADY_EXISTS, CTRL_BREAK_EVENT = 0, 0xFFFFFFFF, 183, 1

_HELD_LOCK = threading.Lock()
_HELD_JOBS = {}


def lookup_held_child_group_identity(pgid):
    """Return recorded `groupStart` for a still-held direct child managed by this process, else None."""
    with _HELD_LOCK:
        entry = _HELD_JOBS.get(int(pgid))
        return entry["group_start"] if entry else None


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", _STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_K32 = None


def _k32():
    global _K32
    if _K32 is not None:
        return _K32
    vp, dw, bl, hd, sz = ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL, wintypes.HANDLE, ctypes.c_size_t
    p_hd, p_dw, p_bl, p_sz = ctypes.POINTER(hd), ctypes.POINTER(dw), ctypes.POINTER(bl), ctypes.POINTER(sz)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, args, res in [
        ("GetCurrentProcess", [], hd),
        ("GetStdHandle", [dw], hd),
        ("DuplicateHandle", [hd, hd, hd, p_hd, dw, bl, dw], bl),
        ("CreateFileW", [wintypes.LPCWSTR, dw, dw, vp, dw, dw, hd], hd),
        ("CreatePipe", [p_hd, p_hd, vp, dw], bl),
        ("SetHandleInformation", [hd, dw, dw], bl),
        ("CreateJobObjectW", [vp, wintypes.LPCWSTR], hd),
        ("SetInformationJobObject", [hd, dw, vp, dw], bl),
        ("IsProcessInJob", [hd, hd, p_bl], bl),
        ("TerminateJobObject", [hd, wintypes.UINT], bl),
        ("InitializeProcThreadAttributeList", [vp, dw, dw, p_sz], bl),
        ("UpdateProcThreadAttribute", [vp, dw, sz, vp, sz, vp, vp], bl),
        ("DeleteProcThreadAttributeList", [vp], None),
        ("CreateProcessW", [wintypes.LPCWSTR, wintypes.LPWSTR, vp, vp, bl, dw, vp, wintypes.LPCWSTR, vp, ctypes.POINTER(_PROCESS_INFORMATION)], bl),
        ("ResumeThread", [hd], dw),
        ("WaitForSingleObject", [hd, dw], dw),
        ("GetExitCodeProcess", [hd, p_dw], bl),
        ("TerminateProcess", [hd, wintypes.UINT], bl),
        ("GenerateConsoleCtrlEvent", [dw, dw], bl),
        ("CloseHandle", [hd], bl),
    ]:
        fn = getattr(k32, name)
        fn.argtypes, fn.restype = args, res
    _K32 = k32
    return _K32


def _make_pipe(k32):
    sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), None, True)
    r_h, w_h = wintypes.HANDLE(), wintypes.HANDLE()
    if not k32.CreatePipe(ctypes.byref(r_h), ctypes.byref(w_h), ctypes.byref(sa), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    if not k32.SetHandleInformation(r_h, HANDLE_FLAG_INHERIT, 0):
        err = ctypes.get_last_error()
        k32.CloseHandle(r_h)
        k32.CloseHandle(w_h)
        raise ctypes.WinError(err)
    return r_h, w_h


def _prepare_child_stdin(k32):
    """Duplicate valid parent STD_INPUT_HANDLE without mutating parent inheritability, or open inheritable NUL."""
    parent_in = k32.GetStdHandle(STD_INPUT_HANDLE)
    if parent_in and parent_in != INVALID_HANDLE_VALUE:
        dup, cur = wintypes.HANDLE(), k32.GetCurrentProcess()
        if k32.DuplicateHandle(cur, parent_in, cur, ctypes.byref(dup), 0, True, DUPLICATE_SAME_ACCESS):
            return dup
    sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), None, True)
    nul = k32.CreateFileW("NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, ctypes.byref(sa), OPEN_EXISTING, 0, None)
    if not nul or nul == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    return nul


def _build_env_block(env):
    if env is None:
        return None
    normalized = normalize_windows_env(env)
    items = sorted(((str(k), str(v)) for k, v in normalized.items()), key=lambda kv: kv[0].upper())
    return ctypes.create_unicode_buffer(("".join(f"{k}={v}\0" for k, v in items) + "\0") if items else "\0\0")


def _close_handle_safe(k32, handle):
    if handle and handle != INVALID_HANDLE_VALUE:
        k32.CloseHandle(handle)


def _init_attr_list(k32, handle_arr, job_arr):
    """Build PROC_THREAD_ATTRIBUTE list requiring both HANDLE_LIST and JOB_LIST."""
    attr_size = ctypes.c_size_t(0)
    k32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(attr_size))
    buf = ctypes.create_string_buffer(attr_size.value)
    if not k32.InitializeProcThreadAttributeList(buf, 2, 0, ctypes.byref(attr_size)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not k32.UpdateProcThreadAttribute(
        buf, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, handle_arr, ctypes.sizeof(handle_arr), None, None
    ):
        err = ctypes.get_last_error()
        k32.DeleteProcThreadAttributeList(buf)
        raise ctypes.WinError(err)
    if not k32.UpdateProcThreadAttribute(
        buf, 0, PROC_THREAD_ATTRIBUTE_JOB_LIST, job_arr, ctypes.sizeof(job_arr), None, None
    ):
        err = ctypes.get_last_error()
        k32.DeleteProcThreadAttributeList(buf)
        raise ctypes.WinError(err)
    return buf


def _adopt_pipe_reader(k32, handle):
    """Transfer Win32 pipe read handle -> CRT fd -> unbuffered binary stream without handle/fd leaks."""
    import msvcrt

    raw_handle = handle
    fd = None
    try:
        hval = raw_handle.value if hasattr(raw_handle, "value") else raw_handle
        fd = msvcrt.open_osfhandle(hval, os.O_RDONLY | getattr(os, "O_NOINHERIT", 0))
        raw_handle = None
        stream = os.fdopen(fd, "rb", buffering=0)
        fd = None
        return stream
    finally:
        if raw_handle is not None:
            _close_handle_safe(k32, raw_handle)
        if fd is not None:
            os.close(fd)


class WindowsLaunch:
    """Managed Windows child launched `CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP` inside a uniquely named Job Object.

    Uses `STARTUPINFOEX` with `PROC_THREAD_ATTRIBUTE_JOB_LIST` + deduplicated `PROC_THREAD_ATTRIBUTE_HANDLE_LIST`
    (`hStdInput` duplicated without mutating parent inheritability or fresh inheritable `NUL` fallback).
    """

    def __init__(self, exec_argv, *, cwd, env, start_new_session=True):
        from . import _win32_process, _win32_security

        k32 = _k32()
        self._k32 = k32
        self._hJob = self._hProcess = self._hThread = None
        self._is_reaped = False
        self._pid = self.group_start = self._leader_identity = None
        self.proc = SimpleNamespace(pid=0, stdout=None, stderr=None, returncode=None)

        app_path = resolve_windows_executable(exec_argv, cwd=cwd, env=env)
        cmd_buf = ctypes.create_unicode_buffer(build_windows_command_line(exec_argv))
        env_buf = _build_env_block(env)

        job_hex = secrets.token_hex(16)
        job_name = f"Local\\yoyo-run-{job_hex}"
        with _win32_security.build_private_security_attributes(inherit=False) as (sa_job, _sd, _acl):
            h_job = k32.CreateJobObjectW(ctypes.byref(sa_job), job_name)
            err = ctypes.get_last_error()
            if not h_job:
                raise ctypes.WinError(err)
            if err == ERROR_ALREADY_EXISTS:
                k32.CloseHandle(h_job)
                raise OSError(f"Job Object name collision: {job_name}")
        self._hJob = h_job

        limits = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(h_job, JOB_OBJECT_EXTENDED_LIMIT_INFO, ctypes.byref(limits), ctypes.sizeof(limits)):
            err = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(err)

        out_r = out_w = err_r = err_w = child_in = attr_buf = None
        try:
            out_r, out_w = _make_pipe(k32)
            err_r, err_w = _make_pipe(k32)
            child_in = _prepare_child_stdin(k32)

            dedup_handles = list(dict.fromkeys(
                int(h.value if hasattr(h, "value") else h) for h in (child_in, out_w, err_w)
            ))
            handle_arr = (wintypes.HANDLE * len(dedup_handles))(*dedup_handles)
            job_arr = (wintypes.HANDLE * 1)(h_job)
            attr_buf = _init_attr_list(k32, handle_arr, job_arr)

            si = _STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            si.StartupInfo.hStdInput, si.StartupInfo.hStdOutput, si.StartupInfo.hStdError = child_in, out_w, err_w
            si.lpAttributeList = ctypes.addressof(attr_buf)

            pi = _PROCESS_INFORMATION()
            flags = CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
            if not k32.CreateProcessW(
                app_path, cmd_buf, None, None, True, flags,
                ctypes.byref(env_buf) if env_buf is not None else None,
                os.fspath(cwd) if cwd is not None else None, ctypes.byref(si), ctypes.byref(pi),
            ):
                raise ctypes.WinError(ctypes.get_last_error())

            self._hProcess, self._hThread, self._pid = pi.hProcess, pi.hThread, int(pi.dwProcessId)
            in_job = wintypes.BOOL(False)
            if not k32.IsProcessInJob(self._hProcess, h_job, ctypes.byref(in_job)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not in_job.value:
                raise OSError("failed to verify child containment in Windows Job Object")

            self.proc.pid = self._pid
            out_h, out_r = out_r, None
            self.proc.stdout = _adopt_pipe_reader(k32, out_h)
            err_h, err_r = err_r, None
            self.proc.stderr = _adopt_pipe_reader(k32, err_h)

            self._leader_identity = _win32_process.win32_process_start_identity(self._pid)
            session_id = _win32_process.win32_own_session_id()
            if self._leader_identity:
                ft = int(self._leader_identity.split(":", 1)[1])
                self.group_start = format_win32_group_identity(ft, session_id, job_hex)
                with _HELD_LOCK:
                    _HELD_JOBS[self._pid] = {"group_start": self.group_start, "leader_identity": self._leader_identity}
        except BaseException:
            _close_handle_safe(k32, out_r)
            _close_handle_safe(k32, err_r)
            self.discard()
            raise
        finally:
            if attr_buf is not None:
                k32.DeleteProcThreadAttributeList(attr_buf)
            _close_handle_safe(k32, child_in)
            _close_handle_safe(k32, out_w)
            _close_handle_safe(k32, err_w)

    def start(self, orders=None, watch=None):
        """Resume suspended primary thread after `on_started` registration."""
        if self._hThread:
            res = self._k32.ResumeThread(self._hThread)
            _close_handle_safe(self._k32, self._hThread)
            self._hThread = None
            if res == 0xFFFFFFFF:
                raise ctypes.WinError(ctypes.get_last_error())
        return None

    def forward(self, signum, _frame=None):
        """Forward signal to held job. Returns `True` if delivered, `False` if unauthorized/unavailable."""
        from . import _win32_process

        if is_force_signal(signum):
            return bool(self._hJob and self._k32.TerminateJobObject(self._hJob, 1))
        if not self._hJob or not self._pid or self.has_ended(0.0):
            return False
        _, pids = _win32_process.query_open_job_handle(self._hJob)
        if not pids or self._pid not in pids:
            return False
        console_pids = _win32_process.win32_console_process_ids()
        if os.getpid() not in console_pids or self._pid not in console_pids:
            return False
        return bool(self._k32.GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, int(self._pid)))

    def has_ended(self, seconds=0.0):
        """Non-reaping leader liveness wait via `WaitForSingleObject`."""
        if self._is_reaped or self.proc.returncode is not None or not self._hProcess:
            return True
        return self._k32.WaitForSingleObject(self._hProcess, max(0, int(float(seconds) * 1000))) == WAIT_OBJECT_0

    def is_job_empty(self):
        """Check whether the held Job Object has `ActiveProcesses == 0` and an empty PID list."""
        from . import _win32_process

        if not self._hJob:
            return True
        active, pids = _win32_process.query_open_job_handle(self._hJob)
        return active == 0 and pids == []

    def wait(self):
        """Reap leader process handle only (keeping exit code 259 distinct from STILL_ACTIVE); keep job handle open."""
        if self.proc.returncode is None and self._hProcess:
            self._k32.WaitForSingleObject(self._hProcess, INFINITE)
            code = wintypes.DWORD(0)
            rc = int(code.value) if self._k32.GetExitCodeProcess(self._hProcess, ctypes.byref(code)) else 1
            _close_handle_safe(self._k32, self._hProcess)
            self._hProcess = None
            self._is_reaped = True
            self.proc.returncode = rc
        return self.proc.returncode if self.proc.returncode is not None else 0

    def cleanup_after_exit(self):
        """Terminate remaining contained processes via `TerminateJobObject` and close job handle before pipe joins."""
        if self._pid is not None:
            with _HELD_LOCK:
                _HELD_JOBS.pop(self._pid, None)
        if self._hJob:
            self._k32.TerminateJobObject(self._hJob, 1)
            _close_handle_safe(self._k32, self._hJob)
            self._hJob = None

    def discard(self):
        """Terminate suspended child before user code runs and close all handles."""
        self.cleanup_after_exit()
        if self._hProcess:
            self._k32.TerminateProcess(self._hProcess, 1)
        self.close()

    def close(self):
        """Idempotent cleanup of all Win32/pipe handles."""
        self.cleanup_after_exit()
        for name in ("_hThread", "_hProcess"):
            h = getattr(self, name)
            if h:
                _close_handle_safe(self._k32, h)
                setattr(self, name, None)
        for attr in ("stdout", "stderr"):
            stream = getattr(self.proc, attr, None)
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
                setattr(self.proc, attr, None)
