"""The private runtime folder, the discovery record, the socket path and the identity of a process."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import time

from standing.location import Directory, MissingLocation, UnsafeLocation, _open_base, _open_child

from . import CONTRACT, PLUGIN_ROOT

DISCOVERY, STARTUP, LIFETIME, SOCKET = "discovery.json", "startup.lock", "lifetime.lock", "c.sock"
SOCKET_LIMIT = 100
RECORD = {"schema", "contractVersion", "source", "instanceId", "pid", "startIdentity", "address", "port",
          "controlSocket", "bearer", "startedAt"}


def t3_home():
    return Path(os.path.realpath(Path(os.environ.get("T3CODE_HOME") or Path.home() / ".t3").expanduser()))


def home_key():
    return hashlib.sha256(os.fsencode(t3_home())).hexdigest()[:16]


def open_runtime(create=False):
    """The open private folder. Raises MissingLocation, or UnsafeLocation for a place that others could reach."""
    base = Path.home() / ".config/t3-workflow"
    path = base / "native-bridge" / home_key()
    for item in {*path.parents, *Path(os.path.realpath(path)).parents}:
        if os.path.lexists(item / ".git"):
            raise UnsafeLocation("the runtime folder is inside a Git checkout")
    fd = _open_base(base, create)
    for name in ("native-bridge", home_key()):
        try:
            child = _open_child(fd, name, create=create, tighten=False)
        finally:
            os.close(fd)
        fd = child
    return Directory(fd, path)


def open_folder(directory, name, create=False):
    """A private folder inside an open one, or None when it does not exist."""
    try:
        return Directory(_open_child(directory.fd, name, create=create, tighten=False), directory.path / name)
    except MissingLocation:
        return None


def close(directory):
    os.close(directory.fd)


def remove(directory, name):
    try:
        os.unlink(name, dir_fd=directory.fd)
    except FileNotFoundError:
        pass


def read_json(directory, name, limit=1024 * 1024):
    """The object in a private file, or None when it is missing or damaged."""
    try:
        raw = directory.read(name, limit)
        data = None if raw is None else json.loads(raw)
    except (ValueError, OSError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def write_json(directory, name, data):
    directory.replace(name, (json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
    os.fsync(directory.fd)


def discovery(directory):
    data = read_json(directory, DISCOVERY)
    texts = ("instanceId", "controlSocket", "bearer", "address", "source")
    valid = data and RECORD <= set(data) and all(isinstance(data[name], str) for name in texts)
    return data if valid and type(data["pid"]) is int and type(data["port"]) is int else None


def socket_path(directory):
    """`c.sock` in the private folder, or a short place when macOS could not bind a path of that length."""
    path = directory.path / SOCKET
    if len(os.fsencode(path)) <= SOCKET_LIMIT:
        return path
    folder = Path(f"/tmp/yoyo-nb-{os.getuid()}")
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise UnsafeLocation("the socket folder is a symlink, foreign or accessible to other users")
    return folder / f"{home_key()}.sock"


def source_digest():
    """Digest of the installed Python files, so that an updated plugin replaces a running older service."""
    found = hashlib.sha256(str(CONTRACT).encode())
    files = []
    for folder, names, items in os.walk(PLUGIN_ROOT):
        if Path(folder) == PLUGIN_ROOT and "tests" in names:
            names.remove("tests")
        files += [Path(folder, name) for name in items if name.endswith(".py") and not name.startswith("test_")]
    for path in sorted(files):
        found.update(os.fsencode(path.relative_to(PLUGIN_ROOT)) + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return found.hexdigest()


def started(pid, timeout=2):
    """(text that identifies this process, start time in seconds), or None when no such process lives."""
    try:
        proc = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "LC_ALL": "C"})
        text = " ".join(proc.stdout.split())
        return (text, time.mktime(time.strptime(text, "%a %b %d %H:%M:%S %Y"))) if text else None
    except (OSError, ValueError, subprocess.SubprocessError, OverflowError):
        return None
