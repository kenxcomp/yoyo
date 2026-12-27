"""Observations of one resource and its holder. Everything that cannot be observed completely raises `Unverifiable`."""
from dataclasses import dataclass, field
import calendar
import errno
import fcntl
import hashlib
import os
import re
import socket
import stat
import subprocess
import time
import unicodedata

from communication.contracts import decode, require

from . import wire

FREE, BUSY, UNKNOWN = "free", "busy", "unknown"
LOCKFILE_LIMIT = 4096


class Unverifiable(ValueError):
    pass


class OutOfTime(ValueError):
    pass


class Budget:
    """One monotonic limit for everything that starts under it."""

    def __init__(self, seconds):
        self.end = time.monotonic() + seconds

    def left(self):
        left = self.end - time.monotonic()
        if left <= 0:
            raise OutOfTime("the time budget is used up")
        return left

    def run(self, *argv, cwd="/", ok=(0,)):
        """The output of a complete run. Any text on stderr means that something was not shown."""
        limit = self.left()
        env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        try:
            proc = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=limit,
                                  env={**env, "LC_ALL": "C", "TZ": "UTC0", "GIT_OPTIONAL_LOCKS": "0"})
        except subprocess.TimeoutExpired:
            raise OutOfTime(f"{argv[0]} used up the time budget") from None
        except OSError as exc:
            raise Unverifiable(f"{argv[0]} failed: {type(exc).__name__}") from None
        if proc.returncode not in ok or proc.stderr.strip():
            raise Unverifiable(f"{argv[0]} did not show everything")
        return os.fsdecode(proc.stdout)


@dataclass
class Seen:
    """What is visible of a resource now."""
    state: str
    holder: "Process" = None        # the only listener of this user, or the process that the lockfile names
    directory: str = None           # where a listener works
    several: bool = False           # more than one process listens
    clients: bool = False           # a connection to the port, or an open handle on the lockfile
    ports: frozenset = frozenset()
    file: dict = None               # the identity of a readable lockfile
    locked: bool = False            # a process holds a `flock` on it
    table: dict = field(default_factory=dict)       # the processes at that time


# ---- processes ----
@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    group: int
    user: int
    terminal: bool
    start: int
    program: str

    def shown(self):
        return {"pid": self.pid, "startedAt": wire.iso(self.start), "program": self.program}


def processes(budget):
    """Every process that is not a zombie, by PID."""
    found = {}
    for line in budget.run("ps", "-axo", "pid=,ppid=,pgid=,uid=,tty=,stat=,lstart=,ucomm=").splitlines():
        fields = line.split(None, 11)
        try:
            pid, parent, group, user = map(int, fields[:4])
            start = calendar.timegm(time.strptime(" ".join(fields[6:11]), "%a %b %d %H:%M:%S %Y"))
            if not fields[5].startswith("Z"):
                terminal = fields[4] not in ("?", "??", "-")
                found[pid] = Process(pid, parent, group, user, terminal, start, fields[11].strip())
        except (ValueError, IndexError):
            raise Unverifiable("ps shows an unknown form") from None
    return found


def _family(pid, table):
    """A process with its ancestors and descendants."""
    found, parent = {pid}, table[pid].parent
    while parent in table and parent not in found:
        found.add(parent)
        parent = table[parent].parent
    below = {pid}
    while below:
        below = {item.pid for item in table.values() if item.parent in below and item.pid not in found}
        found |= below
    return found


def is_inside(path, root):
    """Two spellings of one path count as the same, because a volume can ignore case and Unicode form."""
    path, root = (unicodedata.normalize("NFC", os.path.realpath(item)).casefold() for item in (path, root))
    return path == root or path.startswith(root.rstrip("/") + "/")


def is_same(path, other):
    return bool(path and other) and is_inside(path, other) and is_inside(other, path)


def is_one(path, other):
    """Whether both are one path or lead to one existing folder. Only this check may give a resource to a task."""
    try:
        return path == other or os.path.samefile(path, other)
    except (OSError, TypeError):
        return False


def _unescaped(name):
    """A file name as it is. In the C locale lsof shows other bytes as `\\xNN` and a backslash as two."""
    raw = re.sub(rb"\\(x[0-9a-f]{2}|\\)", lambda m: bytes.fromhex(m[1][1:].decode()) if m[1] != b"\\" else b"\\",
                 os.fsencode(name))
    return os.fsdecode(raw)


def _lsof(budget, *args):
    """The rows of `lsof -F` as (PID, {field: value}), one for each open file."""
    rows, pid = [], None
    for line in budget.run("lsof", *args, ok=(0, 1)).splitlines():
        if line[:1] == "p":
            pid = int(line[1:])
        elif line[:1] == "f":
            rows.append((pid, {}))
        elif line[:1] == "T":
            rows[-1][1][line[:4]] = line[4:]
        elif rows:
            rows[-1][1][line[:1]] = _unescaped(line[1:])
    return rows


def working_directories(budget, table):
    """{PID: working directory} of every process of this user. `table` was read before."""
    found = {pid: row.get("n") for pid, row in _lsof(budget, "-a", "-u", str(os.getuid()), "-d", "cwd", "-Fpn")}
    unseen = [pid for pid, item in table.items() if item.user == os.getuid() and not found.get(pid)]
    # A process that ended in between is no gap.
    if unseen and set(unseen) & processes(budget).keys():
        raise Unverifiable("lsof does not show every working directory")
    return {pid: path for pid, path in found.items() if path}


def others_inside(roots, seen, budget):
    """Processes of this user that work in one of the folders and do not belong to the holder's family."""
    table = seen.table
    exempt = _family(seen.holder.pid, table) if seen.holder else set()
    return [pid for pid, path in working_directories(budget, table).items()
            if pid not in exempt and any(is_inside(path, root) for root in roots)]


# ---- a TCP port ----
def _can_bind(port):
    """Whether every local address of the port can be taken. None when the system does not say."""
    for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET, "127.0.0.1"),
                            (socket.AF_INET6, "::"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == socket.AF_INET6:
                    probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                probe.bind((address, port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return False
            if exc.errno not in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
                return None
    return True


def _is_local(address):
    """Whether an address of `lsof` belongs to this machine. One that cannot be judged counts as local."""
    try:
        family, kind, _protocol, _name, end = socket.getaddrinfo(
            address.strip("[]"), 0, type=socket.SOCK_STREAM, flags=socket.AI_NUMERICHOST)[0]
        with socket.socket(family, kind) as probe:
            probe.bind(end)
    except OSError as exc:
        return exc.errno != errno.EADDRNOTAVAIL
    return True


def _listener(port, budget):
    table = processes(budget)
    listening, connected = {}, set()
    for pid, row in _lsof(budget, "-nP", "-a", "-u", str(os.getuid()), "-iTCP", "-FpnT"):
        (_, _, local), (other, _, remote) = (end.rpartition(":") for end in row.get("n", "").partition("->")[::2])
        if row.get("TST=") == "LISTEN":
            listening.setdefault(pid, set()).add(local)
        else:
            connected.add((pid, local))
            # A busy server has not accepted this client of the same machine yet, so only the client's end is visible.
            connected.update({(None, remote)} if remote == port and _is_local(other) else ())
    holders = [pid for pid, ports in listening.items() if port in ports]
    if not holders:
        free = _can_bind(int(port))
        return Seen(UNKNOWN if free is None else FREE if free else BUSY, table=table)
    if len(holders) > 1 or holders[0] not in table:
        return Seen(BUSY, several=True, table=table)
    pid = holders[0]
    folder = next((row.get("n") for _pid, row in _lsof(budget, "-a", "-p", str(pid), "-d", "cwd", "-Fpn")), None)
    return Seen(BUSY, table[pid], folder, clients=bool({(pid, port), (None, port)} & connected),
                ports=frozenset(listening[pid]), table=table)


# ---- a lockfile ----
def identity(handle):
    """What identifies the content and the inode of an open lockfile."""
    info = os.fstat(handle.fileno())
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
            and info.st_size <= LOCKFILE_LIMIT, "not a small regular file of this user with one link")
    raw = os.pread(handle.fileno(), LOCKFILE_LIMIT + 1, 0)
    return {"device": info.st_dev, "inode": info.st_ino, "size": info.st_size, "changed": info.st_ctime_ns,
            "digest": hashlib.sha256(raw).hexdigest()}


def open_lockfile(path):
    """A handle on the file itself. A symlink raises ValueError."""
    try:
        return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC), "rb")
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ValueError(f"cannot open the lockfile: {type(exc).__name__}") from None


def try_flock(handle):
    """Take the `flock` of an open lockfile, unless another process holds it."""
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _recorded_pid(handle):
    """The process ID that the content names: a decimal number, or `pid` of a JSON object."""
    try:
        value = decode(os.pread(handle.fileno(), LOCKFILE_LIMIT, 0))
    except (ValueError, RecursionError):
        value = None
    pid = value.get("pid") if isinstance(value, dict) else value
    require(type(pid) is int and pid > 1, "the lockfile names no process ID")
    return pid


def _lockfile(path, budget, lock):
    try:
        with open_lockfile(path) as handle:
            found, pid = identity(handle), _recorded_pid(handle)
            locked = lock and not try_flock(handle)
    except FileNotFoundError:
        return Seen(FREE)
    except ValueError:
        return Seen(BUSY)       # no lockfile that anybody can register
    table = processes(budget)
    users = {user for user, _row in _lsof(budget, "-Fpf", "--", path)} - {os.getpid()}
    return Seen(BUSY, table.get(pid), file=found, locked=locked, clients=bool(users), table=table)


def tracked(paths, root, budget):
    """Whether the worktree `root` tracks one of these files. Paths that differ only in case count too."""
    # A repository can have appeared around the file since its registration. The index is always the one of `root`.
    top, prefix = budget.run("git", "rev-parse", "--show-toplevel", "--show-prefix",
                             cwd=os.path.dirname(paths[0])).split("\n", 1)
    require(is_one(top, root), "another repository holds the file")
    names = [f":(icase,literal){prefix[:-1]}{os.path.basename(path)}" for path in paths]
    return bool(budget.run("git", "-c", "core.fsmonitor=false", "ls-files", "-z", "--", *names, cwd=root))


# ---- both kinds ----
def look(resource, budget, *, lock=True):
    """What is visible of a port or lockfile, or None for another kind. `lock` tests a lockfile for a held `flock`."""
    if resource["kind"] == wire.LOCKFILE:
        return _lockfile(resource["id"], budget, lock)
    return _listener(resource["id"], budget) if resource["kind"] == wire.PORT else None


def fits(registration, seen):
    """Whether the registered holder is exactly the visible one. A kind without a check has only its registration."""
    if registration["file"]:
        return seen is not None and seen.file == registration["file"]
    if registration["holder"]:
        return seen is not None and seen.holder is not None and seen.holder.shown() == registration["holder"]
    return True


def state(resource, budget):
    """`free`, `busy` or `unknown`, without a word about the holder."""
    if resource["kind"] == wire.LOCKFILE:
        return BUSY if os.path.lexists(resource["id"]) else FREE
    try:
        seen = look(resource, budget)
    except (Unverifiable, OutOfTime):
        seen = None
    return seen.state if seen else UNKNOWN
