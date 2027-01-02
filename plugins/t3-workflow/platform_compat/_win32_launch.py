"""Native Win32 ctypes atomic Job Object + STARTUPINFOEX managed launcher (`WindowsLaunch`)."""


def lookup_held_child_group_identity(pgid):
    """Return recorded `groupStart` for a still-held direct child managed by this process, else None."""
    return None


class WindowsLaunch:
    """Managed Windows child launched `CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP` inside a uniquely named Job Object.

    Uses `STARTUPINFOEX` with `PROC_THREAD_ATTRIBUTE_JOB_LIST` + deduplicated `PROC_THREAD_ATTRIBUTE_HANDLE_LIST`
    (`hStdInput` duplicated without mutating parent inheritability or fresh inheritable `NUL` fallback).
    """

    def __init__(self, exec_argv, *, cwd, env, start_new_session=True):
        raise NotImplementedError("platform_compat contract stub")

    def start(self, orders=None, watch=None):
        """Resume suspended primary thread after `on_started` registration."""
        raise NotImplementedError("platform_compat contract stub")

    def forward(self, signum, _frame=None):
        """Forward signal to held job. Returns `True` if delivered, `False` if unauthorized/unavailable."""
        raise NotImplementedError("platform_compat contract stub")

    def has_ended(self, seconds=0.0):
        """Non-reaping leader liveness wait via `WaitForSingleObject`."""
        raise NotImplementedError("platform_compat contract stub")

    def is_job_empty(self):
        """Check whether the held Job Object has `ActiveProcesses == 0` and an empty PID list."""
        raise NotImplementedError("platform_compat contract stub")

    def wait(self):
        """Reap leader process handle only (keeping exit code 259 distinct from STILL_ACTIVE); keep job handle open."""
        raise NotImplementedError("platform_compat contract stub")

    def cleanup_after_exit(self):
        """Terminate remaining contained processes via `TerminateJobObject` and close job handle before pipe joins."""
        raise NotImplementedError("platform_compat contract stub")

    def discard(self):
        """Terminate suspended child before user code runs and close all handles."""
        raise NotImplementedError("platform_compat contract stub")

    def close(self):
        """Idempotent cleanup of all Win32/pipe handles."""
        raise NotImplementedError("platform_compat contract stub")
