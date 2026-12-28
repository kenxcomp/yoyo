"""One service for each account and T3 home: start, status, stop, and the drain that never cuts an owner write."""
from contextlib import contextmanager
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time

from communication.contracts import decode
from communication.group_store import now_iso, wait_flock
from standing.location import UnsafeLocation

from . import (
    CONTRACT, PLUGIN_ROOT, Refused, capability, contexts, control, operations, paths, project_groups, router, server,
)

IDLE_SECONDS, DRAIN_SECONDS, CLI_SECONDS, ANSWER_SECONDS = 30 * 60, 10, 30, 3
INPUT_LIMIT = control.MESSAGE_LIMIT - 1000
SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
PUBLIC = ("instanceId", "contractVersion", "source", "pid", "address", "port", "startedAt")


@contextmanager
def _lock(directory, name, timeout, create=True):
    """Raises ValueError when another process keeps the lock."""
    fd = directory._open_file(name, os.O_RDWR | (os.O_CREAT if create else 0))
    try:
        wait_flock(fd, name, timeout=timeout)
        yield fd
    finally:
        os.close(fd)


# ---- the service ----
class Service:
    def __init__(self, directory, dev_origins):
        # The caller holds the lifetime lock, so everything that a crash left here is ours to remove.
        for name in directory.names():
            if name.startswith(".tmp-") or name == paths.DISCOVERY:
                paths.remove(directory, name)
        self.directory, self.gate, self.stopping = directory, control.Gate(), threading.Event()
        self.instance, self.bearer = secrets.token_hex(16), secrets.token_urlsafe(32)
        self.secret, self.last = secrets.token_bytes(32), time.monotonic()
        self.heavy = threading.BoundedSemaphore(2)
        self.contexts = contexts.Contexts(directory, self.secret)
        self.operations = operations.Journal(directory, self.instance, router.MODULES)
        self.server = server.Server(self, dev_origins)
        self.control = control.Server(paths.socket_path(directory), self._control)
        self.info = dict(zip(PUBLIC, (self.instance, CONTRACT, paths.source_digest(), os.getpid(), "127.0.0.1",
                                      self.server.port, now_iso())))

    def touch(self):
        self.last = time.monotonic()

    @contextmanager
    def work(self, heavy=True):
        """A slot for much Git work. Without a free one the request ends at once."""
        if heavy and not self.heavy.acquire(blocking=False):
            raise Refused("capacity", "Other work is still running. Try again.")
        try:
            yield
        finally:
            if heavy:
                self.heavy.release()

    def _control(self, request):
        name = request["op"]
        if name == "status":
            return {"service": self.info, "draining": self.gate.draining}
        if request.get("instanceId", self.instance) != self.instance:
            raise Refused("instance_changed")
        if name == "stop":
            self.gate.drain()
            self.stopping.set()
            return {"draining": True}
        if name == "lease.revoke":
            self.gate.revoke(request["lease"])
            return {}
        if self.gate.draining:
            raise Refused("draining")
        self.touch()
        if name == "lease.issue":
            return self._issue(request)
        if name == "lease.renew":
            self.gate.renew(request["lease"])
            return {"expiresInSeconds": control.LEASE_SECONDS}
        if name == "context.register":
            return self.contexts.register(request)
        return project_groups.settle_preview(request["repository"], request["groupId"], request["taskId"])

    def _issue(self, request):
        if type(request["contractVersion"]) is not int or not control.CONSUMER.fullmatch(request["consumerId"]) \
                or not control.HEX.fullmatch(request["frontendDigest"]):
            raise Refused("invalid_request")
        try:
            kind, value = capability.frontend(paths.t3_home())
        except (OSError, ValueError):
            raise Refused("frontend_changed") from None
        if kind is None:
            raise Refused("frontend_not_configured")
        if capability.frontend_digest(value) != request["frontendDigest"]:
            raise Refused("frontend_changed")
        secret = self.gate.issue(request["consumerId"], request["contractVersion"], request["frontendDigest"])
        return {"lease": secret, "expiresInSeconds": control.LEASE_SECONDS}

    def run(self):
        # Threads and the Git processes that they start inherit a blocked mask. A signal to the whole process group
        # therefore reaches only this loop, and never a running `git apply`.
        signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        for target in (self.server.serve, self.control.serve):
            threading.Thread(target=target, daemon=True).start()
        for number in SIGNALS:
            signal.signal(number, lambda *_: self.stopping.set())
        signal.pthread_sigmask(signal.SIG_UNBLOCK, SIGNALS)
        identity = paths.started(os.getpid())
        record = {"schema": 1, **self.info, "startIdentity": identity[0] if identity else "",
                  "controlSocket": str(self.control.path), "bearer": self.bearer}
        paths.write_json(self.directory, paths.DISCOVERY, record)
        while not self.stopping.wait(0.25):
            if self.gate.any_live() or self.server.admitted:
                self.touch()
            elif time.monotonic() - self.last > IDLE_SECONDS:
                break
        self.gate.drain()
        self._drain()

    def _drain(self):
        deadline = time.monotonic() + DRAIN_SECONDS
        while self.server.active or self.control.active:
            now = time.monotonic()
            # A finished write gets a moment more for its reply.
            if now > deadline and not self.gate.writes and now > self.gate.last_write + 1:
                break
            time.sleep(0.02)
        # Only our own entries: the lifetime lock is still held, so no successor has written yet.
        paths.remove(self.directory, paths.DISCOVERY)
        try:
            os.unlink(self.control.path)
        except FileNotFoundError:
            pass
        if self.server.active and os.getpgrp() == os.getpid():
            # What is left only reads or waits. Its Git processes must not outlive the service.
            os.killpg(0, signal.SIGKILL)
        os._exit(0)


def serve(dev_origins):
    directory = paths.open_runtime(create=True)
    with _lock(directory, paths.LIFETIME, 5) as fd:
        # The discovery record has a closed shape, so the lock file tells `start` which other origins are accepted.
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps(sorted(dev_origins)).encode(), 0)
        for name in list(os.environ):
            # As in retry/snapshots.py, the choice of a Git configuration is kept, and a repository is not.
            if name.startswith("T3_WF_") or name.startswith("GIT_") and not name.startswith("GIT_CONFIG_"):
                del os.environ[name]
        os.environ.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1")
        Service(directory, dev_origins).run()


# ---- the commands ----
def _is_held(directory):
    try:
        with _lock(directory, paths.LIFETIME, 0, create=False):
            return False
    except FileNotFoundError:
        return False
    except ValueError:
        return True


def _observe(directory, patience=ANSWER_SECONDS):
    """(state, record): `free`, `running`, `draining`, or `silent` when the owner does not prove itself in time."""
    deadline = time.monotonic() + patience
    while directory and _is_held(directory):
        record = paths.discovery(directory)
        reply = control.call(record["controlSocket"], {"op": "status", "version": 1}, 2) if record else None
        service = reply.get("service") if reply and reply["ok"] else None
        if isinstance(service, dict) and all(service.get(name) == record[name] for name in ("instanceId", "pid")):
            return "draining" if reply.get("draining") else "running", record
        if time.monotonic() >= deadline:
            return "silent", record
        time.sleep(0.05)
    return "free", None


def _end(directory, record):
    """Ask a service to stop, and tell whether it has ended in time."""
    control.call(record["controlSocket"], {"op": "stop", "version": 1, "instanceId": record["instanceId"]})
    deadline = time.monotonic() + CLI_SECONDS
    while time.monotonic() < deadline:
        now = paths.discovery(directory)
        if not _is_held(directory) or now and now["instanceId"] != record["instanceId"]:
            return True
        time.sleep(0.05)
    return False


def _with_service(outcome, record):
    return {"outcome": outcome, "service": {name: record[name] for name in PUBLIC}}


def _spawn(directory, dev_origins):
    """The record of a new service that answers. Raises OSError when it does not come up."""
    script = PLUGIN_ROOT / "scripts/t3-native-bridge.py"
    command = [sys.executable, "-B", str(script), "serve", *(f"--dev-origin={item}" for item in dev_origins)]
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True, cwd="/")
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and child.poll() is None:
        state, record = _observe(directory, patience=0)
        if state == "running" and record["pid"] == child.pid:
            return record
        time.sleep(0.05)
    if child.poll() is None:
        child.terminate()
    raise OSError("the service does not answer")


def _is_current(directory, record, origins):
    try:
        accepted = json.loads(directory.read(paths.LIFETIME, 65536) or b"[]")
    except ValueError:
        accepted = None
    return (record["source"], record["contractVersion"], accepted) == (paths.source_digest(), CONTRACT, origins)


def start(dev_origins):
    origins, directory = sorted(dev_origins), None
    try:
        directory = paths.open_runtime(create=True)
        paths.socket_path(directory)
        # A parallel start may first have to wait for the end of an older service.
        with _lock(directory, paths.STARTUP, CLI_SECONDS + 25):
            state, record = _observe(directory)
            if state == "silent":
                return {"outcome": "busy"}
            if state == "running" and _is_current(directory, record, origins):
                return _with_service("already_running", record)
            if state != "free" and not _end(directory, record):
                return {"outcome": "draining"}
            return _with_service("replaced" if state == "running" else "started", _spawn(directory, origins))
    except UnsafeLocation:
        return {"outcome": "failed", "reason": "runtime_directory_unsafe"}
    except OSError:
        return {"outcome": "failed", "reason": "start_failed"}
    except ValueError:
        return {"outcome": "busy"}
    finally:
        if directory:
            paths.close(directory)


@contextmanager
def _existing():
    """The open runtime folder, or None. A place where `start` would refuse to run a service holds none."""
    try:
        directory = paths.open_runtime()
    except (UnsafeLocation, OSError):
        directory = None
    try:
        yield directory
    finally:
        if directory:
            paths.close(directory)


def status():
    with _existing() as directory:
        state, record = _observe(directory)
        if state == "free":
            return {"outcome": "not_running", "staleRecord": bool(directory) and paths.DISCOVERY in directory.names()}
        if state == "running":
            return _with_service("running", record)
        return {"outcome": "draining" if state == "draining" else "busy"}


def stop():
    with _existing() as directory:
        if directory is None:
            return {"outcome": "not_running"}
        try:
            # A start in progress finishes first. Afterwards nothing keeps another start waiting.
            with _lock(directory, paths.STARTUP, CLI_SECONDS):
                state, record = _observe(directory)
        except (ValueError, OSError):
            state = "silent"
        if state in ("free", "silent"):
            return {"outcome": "not_running" if state == "free" else "busy"}
        return {"outcome": "stopped" if _end(directory, record) else "draining"}


def register(raw):
    """Hand the JSON object of the standard input to the running service. A wrong one raises ValueError."""
    data = decode(raw.decode("utf-8")) if len(raw) <= INPUT_LIMIT else None
    if not isinstance(data, dict) or "op" in data:
        raise ValueError("one JSON object of at most 1 MiB is needed on standard input")
    try:
        # A wrong input is an error with and without a service.
        contexts.Contexts.parse(control.parse(json.dumps({**data, "op": "context.register"}).encode()))
    except Refused as exc:
        raise ValueError(exc.message) from None
    except (KeyError, TypeError):
        raise ValueError("the project pages or threads are not valid") from None
    with _existing() as directory:
        state, record = _observe(directory)
        if state != "running":
            return {"outcome": {"free": "not_running", "silent": "busy"}.get(state, state)}
        reply = control.call(record["controlSocket"], {**data, "op": "context.register"}, 120)
    if reply is None or not reply["ok"] and reply["error"]["code"] in ("draining", "busy"):
        return {"outcome": reply["error"]["code"] if reply else "busy"}
    if not reply["ok"]:
        raise ValueError(reply["error"]["message"])
    return {"outcome": "registered", **{name: reply[name] for name in ("repositories", "skipped")}}
