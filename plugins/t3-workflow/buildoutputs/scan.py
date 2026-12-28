"""Read the disk in a child process, so that a blocked system call can never hold a command.

The parent sends batches of requests, one JSON line each, and gets one line per finished item. It never opens a
requested path itself. An item without an answer has the result None, which always means "not examined".
"""
import errno
import fcntl
import json
import os
from pathlib import Path
import selectors
import signal
import stat
import subprocess
import sys
import time

TOTAL_SECONDS = 10
ROOT_SECONDS = 2
MAX_ENTRIES = 250_000
# An item ends by itself within ROOT_SECONDS. A child that stays silent for longer is blocked and gets replaced.
_SILENCE = ROOT_SECONDS + 1
_MARGIN = 0.1
_CLOCK_STEP = 64
_ABSENT = (errno.ENOENT, errno.ENOTDIR)


# ---- parent ----
class Scanner:
    def __init__(self, seconds=None):
        self.deadline = time.monotonic() + (TOTAL_SECONDS if seconds is None else seconds)
        self._proc = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._stop()

    def extend(self, seconds):
        """Allow one more short question after the limit."""
        self.deadline = max(self.deadline, time.monotonic() + seconds)

    def _start(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self._proc = subprocess.Popen([sys.executable, "-B", os.path.abspath(__file__)], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                                      start_new_session=True, bufsize=0)
        os.set_blocking(self._proc.stdin.fileno(), False)
        os.set_blocking(self._proc.stdout.fileno(), False)

    def _stop(self):
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        for pipe in (proc.stdin, proc.stdout):
            pipe.close()
        try:
            proc.wait(0.2)
        except subprocess.TimeoutExpired:
            proc.returncode = -signal.SIGKILL  # Nobody waits for a process that the system cannot end.

    def ask(self, requests, until=None):
        """The results of all requests in their order. `until` can only shorten the time."""
        requests = list(requests)
        results = [None] * len(requests)
        deadline = self.deadline if until is None else min(until, self.deadline)
        waiting = list(range(len(requests)))
        while waiting and time.monotonic() < deadline:
            if self._proc is None:
                self._start()
            started, done = self._exchange([requests[index] for index in waiting], deadline)
            for index, result in zip(waiting, done):
                results[index] = result
            waiting = waiting[len(done):]
            if waiting:
                # The child is blocked or dead. Its current item stays without a result.
                self._stop()
                waiting = waiting[1:] if started else []
        return results

    def one(self, op, **values):
        return self.ask([{"op": op, **values}])[0]

    def _exchange(self, requests, deadline):
        """(whether the child has read the batch, results in their order) until the end, a silent child or the deadline."""
        # The child ends a little earlier, so that its last partial result still arrives.
        seconds = deadline - time.monotonic() - _MARGIN
        out = memoryview(json.dumps({"seconds": seconds, "items": requests}).encode() + b"\n")
        done, buffer, answered = [], b"", None
        with selectors.DefaultSelector() as selector:
            selector.register(self._proc.stdout, selectors.EVENT_READ)
            selector.register(self._proc.stdin, selectors.EVENT_WRITE)
            while len(done) < len(requests):
                end = deadline if answered is None else min(deadline, answered + _SILENCE)
                events = selector.select(max(0, end - time.monotonic()))
                if not events:
                    if time.monotonic() >= end:
                        break
                    continue
                try:
                    for key, _mask in events:
                        if key.fileobj is self._proc.stdin:
                            out = out[os.write(key.fd, out[:65536]):]
                            if not out:
                                selector.unregister(key.fileobj)
                            continue
                        data = os.read(key.fd, 1 << 16)
                        if not data:
                            return answered is not None, done
                        *lines, buffer = (buffer + data).split(b"\n")
                        if lines:
                            answered = time.monotonic()
                        # The first line says only that the child has read the batch.
                        done += [json.loads(line)["result"] for line in lines if line != b"ready"]
                except BlockingIOError:
                    continue
                except (OSError, ValueError):
                    break
        return answered is not None, done


# ---- child ----
def _is_there(path):
    try:
        os.lstat(path)
    except OSError as exc:
        if exc.errno not in _ABSENT:
            raise
        return False
    return True


class Reader:
    """The operations of the child. Every method is one kind of request."""

    def __init__(self):
        self.deadline = 0
        self.seen = set()
        self.budgets = {}
        self.folders = None

    @staticmethod
    def probe(path):
        """The resolved path, whether something is at this place, also a link that leads nowhere, and whether something
        is where it leads."""
        real = os.path.realpath(path)
        return {"path": real, "exists": _is_there(Reader.resolve(path)), "target": _is_there(real),
                "link": real != os.path.normpath(path)}

    @staticmethod
    def resolve(path):
        """The path with a resolved parent. Nothing is read at the path itself."""
        folder, name = os.path.split(path.rstrip("/"))
        return os.path.realpath(path) if name in ("", ".", "..") else os.path.join(os.path.realpath(folder), name)

    @staticmethod
    def children(path):
        with os.scandir(path) as found:
            return sorted(entry.path for entry in found)

    @staticmethod
    def locked(path):
        """Whether a runner holds its lock in this output folder. The lock file is never created."""
        try:
            fd = os.open(os.path.join(path, ".kenotex-runner.lock"),
                         os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError as exc:
            if exc.errno in _ABSENT:
                return False
            raise
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True
        finally:
            os.close(fd)

    def entries(self, path):
        """The number and the age of the direct children."""
        try:
            mode = os.lstat(path).st_mode
            if not stat.S_ISDIR(mode):
                return {"exists": False, "link": stat.S_ISLNK(mode)}
        except FileNotFoundError:
            return {"exists": False}
        count, oldest, newest = 0, None, None
        with os.scandir(path) as found:
            for entry in found:
                count += 1
                if count % _CLOCK_STEP == 0 and time.monotonic() >= self.deadline:
                    raise OSError(errno.ETIMEDOUT, "too many entries")
                try:
                    changed = entry.stat(follow_symlinks=False).st_mtime
                except FileNotFoundError:
                    continue
                oldest, newest = min(oldest or changed, changed), max(newest or changed, changed)
        return {"exists": True, "count": count, "oldest": oldest, "newest": newest}

    def measure(self, path, exclude=(), budget=None, shared=False):
        """Allocated bytes without the excluded trees. Items with one `budget` have one limit together, and all
        `shared` items count each file once."""
        spent = self.budgets.setdefault(budget, {"seconds": 0, "entries": 0}) if budget else {"seconds": 0, "entries": 0}
        started = time.monotonic()
        end = min(self.deadline, started + ROOT_SECONDS - spent["seconds"])
        seen = self.seen if shared else set()
        skipped_paths, skipped_folders = set(exclude), set()
        for item in skipped_paths:
            try:
                info = os.lstat(item)
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode):
                skipped_folders.add((info.st_dev, info.st_ino))
        total, complete, folders = 0, True, []

        def count(item, device=None):
            nonlocal total, complete
            if item in skipped_paths:
                return None
            try:
                info = os.lstat(item)
            except OSError as exc:
                complete = complete and exc.errno in _ABSENT
                return None
            identity = (info.st_dev, info.st_ino)
            is_folder = stat.S_ISDIR(info.st_mode)
            if is_folder and identity in skipped_folders or device is not None and info.st_dev != device:
                return None
            if is_folder or info.st_nlink > 1:
                if identity in seen:
                    return None
                seen.add(identity)
            total += info.st_blocks * 512
            if is_folder:
                folders.append(item)
            return info.st_dev

        device = count(path)
        # `complete` is None after a limit has ended the walk.
        while folders and complete is not None:
            folder = folders.pop()
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        spent["entries"] += 1
                        if spent["entries"] > MAX_ENTRIES or (
                                spent["entries"] % _CLOCK_STEP == 0 and time.monotonic() >= end):
                            complete = None
                            break
                        count(entry.path, device)
            except OSError as exc:
                if exc.errno not in _ABSENT:
                    complete = False
            if folders and time.monotonic() >= end:
                complete = None
        spent["seconds"] += time.monotonic() - started
        return {"allocatedBytes": total, "complete": bool(complete)}

    @staticmethod
    def root(state, git_dir):
        return _package("paths").root_status(state, git_dir)[1]

    def guard(self, path, state):
        """Why the content of a path is not the property of one task, or an empty text."""
        paths = _package("paths")
        self.folders = self.folders or paths.protected_folders(state)
        return "protected" if paths.is_protected(path, state, self.folders) else "git" if paths.has_tracked_files(path) else ""

    @staticmethod
    def other_rows(common, state_file):
        return _package("discovery").other_rows(common, state_file)

    @staticmethod
    def survey(cwd):
        return _package("audit").survey(cwd)


def _package(name):
    from importlib import import_module
    folder = str(Path(__file__).resolve().parents[1])
    if folder not in sys.path:
        sys.path.insert(0, folder)
    return import_module(f"buildoutputs.{name}")


def _serve():
    reader = Reader()
    for line in sys.stdin.buffer:
        batch = json.loads(line)
        reader.deadline = time.monotonic() + batch["seconds"]
        sys.stdout.buffer.write(b"ready\n")
        sys.stdout.buffer.flush()
        for item in batch["items"]:
            try:
                result = getattr(reader, item.pop("op"))(**item)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                result = None
            sys.stdout.buffer.write(json.dumps({"result": result}).encode() + b"\n")
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    _serve()
