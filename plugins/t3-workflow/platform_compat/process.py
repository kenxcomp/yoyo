"""Cross-platform process identity helpers, 8-row Windows observe() total function, PF-1 resolver, and bounded execution."""
from collections import namedtuple
import errno
import ntpath
import os
from pathlib import Path
import re
import signal
import subprocess
import threading

from .platform_info import is_windows

WIN32_PROC = "win32-proc:"

_GROUP_ID_RE = re.compile(r"^win32-proc:([0-9]+):s([0-9]+):job:([0-9a-fA-F]{8,64})$")
_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/]")
_EXT_UNC_ROOT_RE = re.compile(r"^(?:\\\\|//)\?[\\/]UNC[\\/]([^\\/]+)[\\/]([^\\/]+)(?:[\\/]|$)", re.IGNORECASE)
_EXT_DRIVE_ROOT_RE = re.compile(r"^(?:\\\\|//)\?[\\/]([A-Za-z]:)(?:[\\/]|$)")
_UNC_ROOT_RE = re.compile(r"^(?:\\\\|//)(?![?.](?:[\\/]|$))([^\\/]+)[\\/]([^\\/]+)(?:[\\/]|$)")
_BATCH_EXTENSIONS = (".cmd", ".bat")
_DEFAULT_PATHEXT = (".COM", ".EXE", ".BAT", ".CMD")

# Pure input struct for the 8-row deterministic Windows observe() table (I-104).
# `job_lookup`: "open" | "not_found" | "access_denied" | "invalid"
# `job_non_empty`: bool (only meaningful when job_lookup == "open")
# `job_owner_ok`: bool
# `caller_overlap`: bool (caller or ancestor in job or snapshot incomplete)
# `same_session`: bool (recorded session matches current session)
# `runner_state`: "gone" | "reused" | "living" | "unknown"
# `leader_state`: "gone" | "reused" | "living" | "unknown"
# `is_pre_attachment`: bool (pgid <= 0 and empty groupStart)
WindowsObserveFacts = namedtuple(
    "WindowsObserveFacts",
    "is_pre_attachment job_lookup job_non_empty job_owner_ok caller_overlap same_session runner_state leader_state",
    defaults=(False, "invalid", False, False, False, False, "unknown", "unknown"),
)


def format_win32_proc_identity(filetime):
    """Format a Windows process start identity (`win32-proc:<filetime>`)."""
    return f"{WIN32_PROC}{int(filetime)}"


def format_win32_group_identity(filetime, session_id, job_hex):
    """Format a Windows job-backed group identity (`win32-proc:<filetime>:s<session_id>:job:<job_hex>`)."""
    return f"{WIN32_PROC}{int(filetime)}:s{int(session_id)}:job:{str(job_hex).lower()}"


def parse_win32_group_identity(group_start):
    """Parse `win32-proc:<filetime>:s<session_id>:job:<job_hex>` -> dict or None if malformed."""
    if not isinstance(group_start, str):
        return None
    m = _GROUP_ID_RE.fullmatch(group_start.strip())
    if not m:
        return None
    filetime = int(m.group(1))
    session_id = int(m.group(2))
    job_hex = m.group(3).lower()
    return {
        "filetime": filetime,
        "session_id": session_id,
        "job_hex": job_hex,
        "job_name": f"Local\\yoyo-run-{job_hex}",
        "leader_identity": f"{WIN32_PROC}{filetime}",
    }


def evaluate_windows_observation(facts):
    """Total 8-row priority function for Windows observe() (I-104).

    Returns `(status, reused, group_ended, is_pending, reason)` where `status` is one of
    `"owned-live" | "proven-gone" | "unknown"`.
    """
    runner = facts.runner_state
    leader = facts.leader_state

    # Priority 1: Pre-attachment claim + runner gone/reused
    if facts.is_pre_attachment and runner in ("gone", "reused"):
        return ("proven-gone", runner == "reused", True, False, "no recorded process is alive")

    # Priority 2: Pre-attachment claim + runner living/unknown
    if facts.is_pre_attachment:
        return ("unknown", False, True, True, "the runner is alive and its command has not attached yet")

    # Priorities 3, 4, 5: Open job with verified owner and caller/ancestors excluded
    if facts.job_lookup == "open" and facts.job_owner_ok and not facts.caller_overlap:
        if facts.job_non_empty:
            # Priority 3
            return ("owned-live", False, False, False, "the Windows job object is verified and active")
        if runner in ("gone", "reused"):
            # Priority 4
            return (
                "proven-gone",
                runner == "reused",
                True,
                False,
                "the Windows job object is empty and the runner has ended",
            )
        # Priority 5
        return ("unknown", False, True, True, "the runner is alive and its Windows job object is empty")

    # Priorities 6, 7: Same-session ERROR_FILE_NOT_FOUND (caller/ancestors excluded)
    if facts.same_session and facts.job_lookup == "not_found" and not facts.caller_overlap:
        reused = "reused" in (runner, leader)
        if runner in ("gone", "reused") and leader in ("gone", "reused"):
            # Priority 6
            return ("proven-gone", reused, True, False, "no recorded process is alive")
        # Priority 7
        return (
            "unknown",
            reused,
            leader in ("gone", "reused"),
            True,
            "the Windows job object is gone while runner or leader teardown is pending",
        )

    # Priority 8: Total fail-closed default
    if facts.job_lookup == "access_denied":
        reason = "access denied opening the Windows job object"
    elif facts.job_lookup == "open" and not facts.job_owner_ok:
        reason = "the Windows job object owner could not be verified"
    elif facts.caller_overlap:
        reason = "the Windows job object overlaps this process or its ancestors"
    elif not facts.same_session and facts.job_lookup == "not_found":
        reason = "the Windows job object belongs to another Windows session and cannot be verified"
    else:
        reason = "the Windows run identity or job object could not be verified"
    return ("unknown", False, False, False, reason)


def normalize_windows_env(env):
    """Return a deduplicated env dict preserving key order with case-insensitive last-wins semantics."""
    if not env:
        return {}
    out = {}
    seen = {}
    for k, v in env.items():
        ks = str(k)
        kl = ks.lower()
        prev = seen.get(kl)
        if prev is not None:
            del out[prev]
        seen[kl] = ks
        out[ks] = v
    return out


def _env_ci(env, key):
    if not env:
        return None
    target = key.lower()
    found = None
    for k, v in env.items():
        if isinstance(k, str) and k.lower() == target:
            found = v
    return found


def _parse_pathext(env):
    raw = _env_ci(env, "PATHEXT")
    if not raw:
        return _DEFAULT_PATHEXT
    exts = []
    for item in str(raw).split(";"):
        e = item.strip()
        if not e:
            continue
        if not e.startswith("."):
            e = "." + e
        exts.append(e)
    return tuple(exts) if exts else _DEFAULT_PATHEXT


def _reject_batch_target(target):
    if str(target).lower().endswith(_BATCH_EXTENSIONS):
        raise OSError(
            errno.EINVAL,
            f"PF-1: direct Windows batch targets (.cmd/.bat) are not supported for managed runs ({target}); "
            "invoke a native executable directly (for example: python.exe -m pytest)",
        )


def _is_explicit_path(prog):
    return "/" in prog or "\\" in prog or (len(prog) >= 2 and prog[1] == ":" and prog[0].isalpha())


def _extract_volume_root(path_str):
    """Extract Windows volume root (`\\\\?\\UNC\\srv\\share`, `\\\\?\\C:`, `\\\\srv\\share`, or `C:`)."""
    m = _EXT_UNC_ROOT_RE.match(path_str)
    if m:
        return f"\\\\?\\UNC\\{m.group(1)}\\{m.group(2)}"
    m = _EXT_DRIVE_ROOT_RE.match(path_str)
    if m:
        return f"\\\\?\\{m.group(1)}"
    m = _UNC_ROOT_RE.match(path_str)
    if m:
        return f"\\\\{m.group(1)}\\{m.group(2)}"
    if len(path_str) >= 2 and path_str[1] == ":" and path_str[0].isalpha():
        return path_str[:2]
    return ""


def _drive_letter(root_str):
    if len(root_str) == 2 and root_str[1] == ":" and root_str[0].isalpha():
        return root_str
    if len(root_str) == 6 and root_str.startswith("\\\\?\\") and root_str[5] == ":" and root_str[4].isalpha():
        return root_str[4:]
    return ""


def _join_path_str(base_str, part):
    root = _extract_volume_root(base_str)
    if root:
        rem = base_str[len(root):]
        if len(root) > 2 or rem.startswith(("\\", "/")):
            rel = ntpath.normpath(ntpath.join("\\", rem.lstrip("\\/"), part))
            return f"{root}{rel}"
        return ntpath.normpath(ntpath.join(base_str, part))
    if base_str.startswith(("\\\\", "//")):
        return ntpath.normpath(ntpath.join(base_str, part))
    return str(Path(base_str) / part)


def _split_parent_name(path_str):
    idx = max(path_str.rfind("\\"), path_str.rfind("/"))
    if idx < 0:
        return "", path_str
    parent = path_str[:idx]
    root = _extract_volume_root(parent)
    if root and len(parent) == len(root):
        parent += path_str[idx]
    elif not parent:
        parent = path_str[idx]
    return parent, path_str[idx + 1 :]


def _resolve_windows_path(raw_path, cwd_path):
    """Resolve explicit executables and PATH entries against `cwd_path`, binding root-relative paths to `cwd`'s volume root."""
    cwd_str = os.fspath(cwd_path)
    cwd_root = _extract_volume_root(cwd_str)
    if not raw_path:
        return cwd_str
    if raw_path.startswith(("\\\\", "//")):
        return raw_path
    raw_drive = _extract_volume_root(raw_path)
    if raw_drive:
        if len(raw_path) >= 3 and raw_path[2] in ("\\", "/"):
            return raw_path
        cwd_drive = _drive_letter(cwd_root)
        if cwd_drive and raw_drive.lower() == cwd_drive.lower():
            remainder = raw_path[2:]
            return _join_path_str(cwd_str, remainder) if remainder else cwd_str
        return raw_path
    if raw_path[0] in ("\\", "/"):
        if cwd_root:
            tail = raw_path.replace("/", "\\") if ("\\" in cwd_root or "\\" in cwd_str) else raw_path
            return f"{cwd_root}{tail}"
        return raw_path
    return _join_path_str(cwd_str, raw_path)


def _split_path_entries(path_str):
    if not path_str:
        return []
    sep = ";" if (";" in path_str or is_windows() or _DRIVE_PATH_RE.search(path_str)) else os.pathsep
    return [entry.strip().strip('"') for entry in path_str.split(sep)]


def _check_candidate_file(candidate_str):
    if os.path.isdir(candidate_str):
        return "dir"
    if os.path.isfile(candidate_str):
        return "file"
    return "missing"


def _actual_entry_path(parent_dir, filename):
    """Return `parent_dir / actual_name` preserving on-disk casing on case-insensitive filesystems."""
    parent_str = str(parent_dir)
    try:
        entries = os.listdir(parent_str)
    except OSError:
        return _join_path_str(parent_str, filename)
    if filename in entries:
        return _join_path_str(parent_str, filename)
    target_lower = filename.lower()
    for entry in entries:
        if entry.lower() == target_lower:
            return _join_path_str(parent_str, entry)
    return _join_path_str(parent_str, filename)


def resolve_windows_executable(exec_argv, *, cwd, env):
    """Resolve a native Windows executable path enforcing PF-1 (reject `.cmd`/`.bat` explicit or PATHEXT-resolved).

    Explicit paths resolve against `cwd`; bare names resolve against `env["PATH"]` + `PATHEXT`
    (relative and root-relative PATH entries resolved against `cwd`, no implicit CWD search).
    Raises `FileNotFoundError` (`exec-not-found`), `PermissionError` (`exec-permission`), or
    `OSError` (`exec-os-error`, including `.cmd`/`.bat` rejection directing to a native executable).
    """
    if not exec_argv or not exec_argv[0]:
        raise FileNotFoundError(errno.ENOENT, "empty executable", "")
    prog = str(exec_argv[0])
    _reject_batch_target(prog)
    search_env = normalize_windows_env(os.environ if env is None else env)
    pathext = _parse_pathext(search_env)
    pathext_lower = {e.lower() for e in pathext}
    pathext_variants = []
    for e in pathext:
        for suffix in dict.fromkeys((e, e.lower())):
            if suffix not in pathext_variants:
                pathext_variants.append(suffix)
    cwd_path = os.fspath(cwd) if cwd is not None else os.getcwd()
    _, ext = ntpath.splitext(prog)
    ext_lower = ext.lower()

    if _is_explicit_path(prog):
        cand = _resolve_windows_path(prog, cwd_path)
        if ext and ext_lower in pathext_lower:
            probes = (cand,)
        elif ext:
            probes = (cand, *(cand + suffix for suffix in pathext_variants))
        else:
            probes = (*(cand + suffix for suffix in pathext_variants), cand)
        saw_dir = False
        for probe in probes:
            kind = _check_candidate_file(probe)
            if kind == "file":
                _reject_batch_target(probe)
                parent, name = _split_parent_name(probe)
                return _actual_entry_path(parent, name) if parent else probe
            if kind == "dir":
                saw_dir = True
        if saw_dir:
            raise PermissionError(errno.EACCES, "executable target is a directory", cand)
        raise FileNotFoundError(errno.ENOENT, f"executable not found: {prog}", cand)

    path_val = _env_ci(search_env, "PATH") or ""
    if ext and ext_lower in pathext_lower:
        names = (prog,)
    elif ext:
        names = (prog, *(prog + e for e in pathext_variants))
    else:
        names = (*(prog + e for e in pathext_variants), prog)

    saw_dir = False
    for entry in _split_path_entries(path_val):
        # No implicit CWD search for empty PATH entries.
        if not entry:
            continue
        base_dir_str = _resolve_windows_path(entry, cwd_path)
        for name in names:
            probe = _join_path_str(base_dir_str, name)
            kind = _check_candidate_file(probe)
            if kind == "file":
                _reject_batch_target(probe)
                return _actual_entry_path(base_dir_str, name)
            if kind == "dir":
                saw_dir = True

    if saw_dir:
        raise PermissionError(errno.EACCES, f"executable target is a directory: {prog}", prog)
    raise FileNotFoundError(errno.ENOENT, f"executable not found on PATH: {prog}", prog)


def build_windows_command_line(argv):
    """Quote Unicode argv for `CreateProcessW` according to Windows CRT command-line parsing rules."""
    parts = []
    for raw in argv:
        arg = str(raw)
        needs_quotes = (arg == "") or (" " in arg) or ("\t" in arg)
        buf = []
        bs = []
        if needs_quotes:
            buf.append('"')
        for ch in arg:
            if ch == "\\":
                bs.append(ch)
            elif ch == '"':
                buf.append("\\" * (len(bs) * 2))
                bs = []
                buf.append('\\"')
            else:
                if bs:
                    buf.extend(bs)
                    bs = []
                buf.append(ch)
        if bs:
            buf.extend(bs)
        if needs_quotes:
            if bs:
                buf.extend(bs)
            buf.append('"')
        parts.append("".join(buf))
    return " ".join(parts)


def run_limited_command(args, *, cwd, env, seconds):
    """Run `args` in an isolated process group (POSIX) or Job Object (Windows) with UTF-8 decoding and hard teardown at `seconds`."""
    if not is_windows():
        with subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        ) as proc:
            try:
                out, err = proc.communicate(timeout=seconds)
            except BaseException:
                if proc.returncode is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
                raise
        return subprocess.CompletedProcess(args, proc.returncode, out, err)

    from . import _win32_launch
    launch = _win32_launch.WindowsLaunch(args, cwd=cwd, env=env, start_new_session=True)
    out_buf, err_buf = bytearray(), bytearray()

    def _drain(pipe, dest):
        try:
            while True:
                chunk = pipe.read(4096)
                if not chunk:
                    break
                dest.extend(chunk)
        except OSError:
            pass
        finally:
            try:
                pipe.close()
            except OSError:
                pass

    t_out = threading.Thread(target=_drain, args=(launch.proc.stdout, out_buf), daemon=True)
    t_err = threading.Thread(target=_drain, args=(launch.proc.stderr, err_buf), daemon=True)
    try:
        t_out.start()
        t_err.start()
        launch.start()
        ended = launch.has_ended(max(0.0, float(seconds)))
        if not ended:
            launch.cleanup_after_exit()
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            raise subprocess.TimeoutExpired(
                args,
                seconds,
                output=out_buf.decode("utf-8", errors="replace"),
                stderr=err_buf.decode("utf-8", errors="replace"),
            )
        rc = launch.wait()
        launch.cleanup_after_exit()
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)
        return subprocess.CompletedProcess(
            args,
            rc,
            out_buf.decode("utf-8", errors="replace"),
            err_buf.decode("utf-8", errors="replace"),
        )
    except BaseException:
        launch.cleanup_after_exit()
        raise
    finally:
        launch.close()


def windows_unverified_run_guidance(pid, pgid):
    """PowerShell `Get-Process` / `tasklist` diagnostic guidance for Windows `UNKNOWN` aborts."""
    return (
        f"Get-Process -Id {pid},{pgid} -ErrorAction SilentlyContinue "
        f'(or: tasklist /FI "PID eq {pid}" /FI "PID eq {pgid}"). '
        "Cross-session aborts cannot verify Job Objects across Windows sessions and must run from the originating Windows session"
    )
