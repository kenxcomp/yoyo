"""Native Win32 ctypes process inspection, Toolhelp snapshot, Job Object queries, and verified group signaling."""


def win32_own_session_id():
    """Return current process Windows session ID."""
    raise NotImplementedError("platform_compat contract stub")


def win32_process_snapshot():
    """Return Toolhelp process snapshot `{pid: (ppid, exe_name)}` or None."""
    raise NotImplementedError("platform_compat contract stub")


def win32_process_start_identity(pid):
    """Return `win32-proc:<filetime>` for `pid` if readable, else None."""
    raise NotImplementedError("platform_compat contract stub")


def win32_process_owner_sid(pid):
    """Return process token owner SID string for `pid` if readable, else None."""
    raise NotImplementedError("platform_compat contract stub")


def win32_query_job(job_name):
    """Open job object briefly, verify owner, query accounting & PID list, close handle, and return facts dict."""
    raise NotImplementedError("platform_compat contract stub")


def win32_signal_verified_job(run, signum, *, members=(), timeout=None):
    """Hold one verified job handle across proof and signal; return `(observation_facts, delivery_status)`.

    `delivery_status` is `"delivered" | "unavailable" | "not_attempted"`.
    Graceful `CTRL_BREAK_EVENT` requires live leader in job AND shared-console proof; otherwise `"unavailable"`.
    Force termination executes `TerminateJobObject` on the verified handle (with verified direct-child `taskkill` fallback).
    """
    raise NotImplementedError("platform_compat contract stub")


def win32_group_rows(run, timeout=None):
    """Return list of member process dicts for a Windows job-backed run, or None."""
    raise NotImplementedError("platform_compat contract stub")
