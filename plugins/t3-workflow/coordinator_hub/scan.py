"""The parent of a scan: one child process for each root, hard limits, and one scan at a time.

Python cannot stop a thread that waits for a dead network folder or for Git. A child process can be killed together
with everything that it started, because it leads its own session.
"""
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import threading
import time

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/t3-coordinator-hub.py"
CHILDREN = 6
CHILD_SECONDS = 8
SCAN_SECONDS = 12
KILL_SECONDS = 1
OUTPUT_BYTES = 4 * 1024 * 1024
# The child kills itself a little later than its parent would, in case the parent is gone.
ALARM_SECONDS = CHILD_SECONDS + 1


def child_environment():
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return {**env, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}


def run_child(stdin, stdout):
    """The `scan` command: read one root from stdin and write its facts as JSON lines."""
    from . import repository

    signal.signal(signal.SIGALRM, lambda *_args: os.killpg(os.getpgrp(), signal.SIGKILL))
    signal.alarm(ALARM_SECONDS)

    def write(record):
        stdout.write(json.dumps(record) + "\n")
        stdout.flush()

    root = json.loads(stdin.read())
    if not isinstance(root, str):
        raise ValueError("the root must be a text")
    repository.scan(root, write)


def assemble(name, lines):
    """The result of one root from the complete lines of its child. `name` is used if the child named nothing."""
    first = lines[0] if lines else {}
    result = {"name": first.get("name") or name, "key": first.get("key") or "", "coverage": "failed",
              "unknown": False, "groups": []}
    if first.get("state") == "none" or any(line["type"] == "none" for line in lines):
        return {**result, "coverage": "none"}
    groups = {line["groupId"]: line for line in lines if line["type"] == "group"}
    for line in lines:
        if line["type"] == "health":
            groups[line["groupId"]]["health"] = line
    done = next((line for line in lines if line["type"] == "done"), None)
    if done:
        coverage = "partial" if done["unreadable"] else "ok"
        return {**result, "coverage": coverage, "unknown": done["unknown"], "groups": list(groups.values())}
    # Cut off, or refused by the child. Without a group there is no usable record.
    return {**result, "coverage": "partial" if groups else "failed", "groups": list(groups.values())}


class _Child:
    def __init__(self, root, deadline):
        self.root, self.deadline = root, deadline
        self.lines, self.buffer, self.size = [], b"", 0
        self.is_open = True
        self.pending_input = json.dumps(root, ensure_ascii=False).encode("utf-8", "surrogatepass")
        self.process = subprocess.Popen(
            [sys.executable, "-I", "-B", str(SCRIPT), "scan"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, start_new_session=True, env=child_environment())
        for stream in (self.process.stdin, self.process.stdout):
            os.set_blocking(stream.fileno(), False)

    def send(self):
        """Write a part of the root. Return True when nothing is left to write."""
        try:
            self.pending_input = self.pending_input[os.write(self.process.stdin.fileno(), self.pending_input):]
        except BlockingIOError:
            return False
        except OSError:
            self.pending_input = b""
        return not self.pending_input

    def receive(self):
        """Read what is available. Return False at the end or at the output limit."""
        try:
            data = os.read(self.process.stdout.fileno(), 65536)
        except BlockingIOError:
            return True
        self.size += len(data)
        *complete, self.buffer = (self.buffer + data).split(b"\n")
        try:
            self.lines += [json.loads(line) for line in complete]
        except ValueError:
            return False
        return bool(data) and self.size <= OUTPUT_BYTES


class Scanner:
    """Scans the fixed roots of one launch. Requests that arrive during a scan share its result."""

    def __init__(self, roots):
        self.roots = list(roots)
        self.lock = threading.RLock()
        self.finished = threading.Condition(self.lock)
        self.active = None
        self.children = set()
        self.is_closed = False

    def scan(self):
        with self.lock:
            if self.is_closed:
                raise RuntimeError("the scanner is closed")
            running = self.active
            if running is None:
                own = self.active = {}
            else:
                while "result" not in running and "error" not in running:
                    self.finished.wait()
        if running is not None:
            if "error" in running:
                raise RuntimeError("the shared scan failed")
            return running["result"]
        try:
            own["result"] = self._run()
            return own["result"]
        finally:
            with self.lock:
                if "result" not in own:
                    own["error"] = True
                self.active = None
                self.finished.notify_all()

    def close(self):
        """Refuse new scans and end every child. Safe to call again and from a signal handler."""
        with self.lock:
            self.is_closed = True
            for child in list(self.children):
                self._kill(child)

    def _start(self, root, deadline):
        # Under the lock, so that close() either prevents a child or finds it.
        with self.lock:
            if self.is_closed:
                return None
            child = _Child(root, deadline)
            self.children.add(child)
            return child

    def _kill(self, child):
        """Kill the whole process group of a child and reap the child."""
        with self.lock:
            if child not in self.children:
                return
            try:
                os.killpg(child.process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                child.process.wait(timeout=KILL_SECONDS)
            except subprocess.TimeoutExpired:
                pass  # The system cannot end it yet, for example during a read from a dead network folder.
            self.children.discard(child)

    def _run(self):
        end = time.monotonic() + SCAN_SECONDS
        waiting, running, finished = list(enumerate(self.roots)), {}, {}
        # Common directory key -> the index of the child that reads it.
        owners = {}
        with selectors.DefaultSelector() as selector:

            def finish(index):
                child = running.pop(index)
                for stream in (child.process.stdin, child.process.stdout):
                    if not stream.closed:
                        if stream.fileno() in selector.get_map():
                            selector.unregister(stream)
                        stream.close()
                self._kill(child)
                finished[index] = child.lines

            try:
                while (waiting or running) and time.monotonic() < end:
                    while waiting and len(running) < CHILDREN:
                        index, root = waiting[0]
                        child = self._start(root, min(end, time.monotonic() + CHILD_SECONDS))
                        if child is None:
                            waiting.clear()
                            break
                        waiting.pop(0)
                        running[index] = child
                        selector.register(child.process.stdin, selectors.EVENT_WRITE, index)
                        selector.register(child.process.stdout, selectors.EVENT_READ, index)
                    if not running:
                        break  # close() refused the next child, so there is nothing to wait for.
                    limit = min([end, *(child.deadline for child in running.values())])
                    for ready, _events in selector.select(max(0, limit - time.monotonic())):
                        index = ready.data
                        child = running.get(index)
                        if child is None:
                            continue
                        if ready.fileobj is child.process.stdin:
                            if child.send():
                                selector.unregister(child.process.stdin)
                                child.process.stdin.close()
                            continue
                        is_open = child.receive()
                        key = child.lines[0].get("key") if child.lines else None
                        if key and owners.setdefault(key, index) != index:
                            # Another root names the same repository and is already read.
                            child.lines = [{"type": "root", "state": "none"}]
                            is_open = False
                        if not is_open:
                            finish(index)
                    for index in [i for i, child in running.items() if time.monotonic() >= child.deadline]:
                        finish(index)
            finally:
                for index in list(running):
                    finish(index)
        return {"finishedAt": time.time(),
                "repositories": [assemble(_folder_name(root), finished.get(index, []))
                                 for index, root in enumerate(self.roots)]}


def _folder_name(root):
    return os.path.basename(root.rstrip("/")) or "未命名项目"
