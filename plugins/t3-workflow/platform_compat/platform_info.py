"""Platform predicates, Apple-tool gating, executable-name normalization, broken-pipe & signal intents."""
import errno
import os
import signal
import sys

_WIN_EXECUTABLE_EXTENSIONS = (".exe", ".cmd", ".bat")
_WIN_BROKEN_PIPE_ERRORS = frozenset({109, 232})


class PortableSignal:
    """Portable termination signal descriptor with `.name` matching POSIX wire labels (`SIGTERM`/`SIGKILL`)."""

    def __init__(self, name, value=None):
        self.name = name
        self.value = value

    def __repr__(self):
        return f"PortableSignal({self.name!r})"

    def __eq__(self, other):
        if isinstance(other, PortableSignal):
            return self.name == other.name
        return getattr(other, "name", None) == self.name

    def __hash__(self):
        return hash(self.name)


GRACEFUL_SIGNAL = signal.SIGTERM
FORCE_SIGNAL = getattr(signal, "SIGKILL", PortableSignal("SIGKILL", 9))


def is_windows():
    """True when running on native Windows (`sys.platform == 'win32'`)."""
    return sys.platform == "win32"


def is_macos():
    """True when running on macOS (`sys.platform == 'darwin'`)."""
    return sys.platform == "darwin"


def is_linux():
    """True when running on Linux (`sys.platform.startswith('linux')`)."""
    return sys.platform.startswith("linux")


def is_posix():
    """True when running on a POSIX host (`os.name == 'posix'`)."""
    return os.name == "posix"


def is_apple_tooling_supported():
    """True only on macOS where xcrun/simctl/Xcode DerivedData tooling is supported."""
    return is_macos()


def executable_basename(token):
    """Extract executable basename handling both `/` and `\\` path separators on any host OS."""
    if not isinstance(token, str) or not token:
        return ""
    cleaned = token.rstrip("/\\")
    if not cleaned:
        return ""
    sep = max(cleaned.rfind("/"), cleaned.rfind("\\"))
    if sep >= 0:
        return cleaned[sep + 1 :]
    if len(cleaned) >= 2 and cleaned[1] == ":" and cleaned[0].isalpha():
        return cleaned[2:]
    return cleaned


def normalize_executable_name(token, *, strip_extensions=True):
    """Return lowercased executable basename; optionally strip Windows `.exe`/`.cmd`/`.bat` suffixes."""
    base = executable_basename(token).lower()
    if not base or not strip_extensions:
        return base
    for ext in _WIN_EXECUTABLE_EXTENSIONS:
        if base.endswith(ext) and len(base) > len(ext):
            return base[: -len(ext)]
    return base


def is_broken_pipe_error(exc, *, closed_pipe_context=False):
    """True if `exc` represents a closed/broken pipe on POSIX (`EPIPE`) or Windows (`WinError 109`/`232`, `EINVAL` in closed-pipe context)."""
    if isinstance(exc, BrokenPipeError):
        return True
    if not isinstance(exc, OSError):
        return False
    if getattr(exc, "errno", None) == errno.EPIPE:
        return True
    if getattr(exc, "winerror", None) in _WIN_BROKEN_PIPE_ERRORS:
        return True
    if closed_pipe_context and getattr(exc, "errno", None) == errno.EINVAL:
        return True
    return False


def signal_name(signum):
    """Return canonical wire signal name (`SIGTERM`, `SIGKILL`, etc.)."""
    return getattr(signum, "name", str(signum))


def is_force_signal(signum):
    """True if `signum` represents force termination (`SIGKILL` / `FORCE_SIGNAL`)."""
    if signum == FORCE_SIGNAL or getattr(signum, "name", None) == "SIGKILL":
        return True
    posix_kill = getattr(signal, "SIGKILL", None)
    return posix_kill is not None and signum == posix_kill


def is_graceful_signal(signum):
    """True if `signum` represents graceful termination (`SIGTERM` / `GRACEFUL_SIGNAL`)."""
    return signum == GRACEFUL_SIGNAL or getattr(signum, "name", None) == "SIGTERM"
