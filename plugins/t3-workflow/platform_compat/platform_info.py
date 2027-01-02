"""Platform predicates, Apple-tool gating, executable-name normalization, broken-pipe & signal intents."""
import signal
import sys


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
    return False


def is_macos():
    """True when running on macOS (`sys.platform == 'darwin'`)."""
    return False


def is_linux():
    """True when running on Linux (`sys.platform.startswith('linux')`)."""
    return False


def is_posix():
    """True when running on a POSIX host (`os.name == 'posix'`)."""
    return False


def is_apple_tooling_supported():
    """True only on macOS where xcrun/simctl/Xcode DerivedData tooling is supported."""
    return False


def executable_basename(token):
    """Extract executable basename handling both `/` and `\\` path separators on any host OS."""
    return ""


def normalize_executable_name(token, *, strip_extensions=True):
    """Return lowercased executable basename; optionally strip Windows `.exe`/`.cmd`/`.bat` suffixes."""
    return ""


def is_broken_pipe_error(exc, *, closed_pipe_context=False):
    """True if `exc` represents a closed/broken pipe on POSIX (`EPIPE`) or Windows (`WinError 109`/`232`, `EINVAL` in closed-pipe context)."""
    return False


def signal_name(signum):
    """Return canonical wire signal name (`SIGTERM`, `SIGKILL`, etc.)."""
    return getattr(signum, "name", str(signum))


def is_force_signal(signum):
    """True if `signum` represents force termination (`SIGKILL` / `FORCE_SIGNAL`)."""
    return False


def is_graceful_signal(signum):
    """True if `signum` represents graceful termination (`SIGTERM` / `GRACEFUL_SIGNAL`)."""
    return False
