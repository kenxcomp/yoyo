"""The control socket, the leases of the renderers, and the start check that orders a lease against an owner write."""
from contextlib import contextmanager
import hmac
import json
import os
import re
import secrets
import socket
import threading
import time

from communication.contracts import decode

from . import CONTRACT, Refused

LEASE_SECONDS = HELLO_SECONDS = 45
MAX_LEASES, MAX_CONNECTIONS = 8, 8
MESSAGE_LIMIT, MESSAGE_SECONDS = 1024 * 1024, 5
CONSUMER, HEX = re.compile(r"[A-Za-z0-9_-]{8,64}"), re.compile(r"[0-9a-f]{64}")
# op: (required fields, optional fields)
OPERATIONS = {
    "status": ((), ()), "stop": (("instanceId",), ()),
    "context.register": ((), ("projectPages", "threads")),
    "settle.preview": (("repository", "groupId", "taskId"), ()),
    "lease.issue": (("instanceId", "consumerId", "contractVersion", "frontendDigest"), ()),
    "lease.renew": (("instanceId", "lease"), ()), "lease.revoke": (("instanceId", "lease"), ()),
}


class Lease:
    def __init__(self, consumer, contract, frontend):
        self.consumer, self.contract, self.frontend = consumer, contract, frontend
        self.secret, self.expires = secrets.token_urlsafe(32), time.monotonic() + LEASE_SECONDS
        self.hello = None           # end of the last hello, or None before the first one
        self.confirmations = {}     # they end with the lease


class Gate:
    """Leases, the drain flag and the running owner writes. One mutex decides which of them comes first."""

    def __init__(self):
        self.mutex, self.leases = threading.Lock(), []
        self.draining, self.ended, self.writes, self.last_write = False, False, 0, 0.0

    def _sweep(self):
        now = time.monotonic()
        live = [lease for lease in self.leases if lease.expires > now]
        self.ended |= len(live) < len(self.leases)
        self.leases = live

    def _live(self, secret):
        self._sweep()
        # Every lease is compared, so the time tells nothing about a match.
        found = [lease for lease in self.leases if hmac.compare_digest(lease.secret.encode(), secret.encode())]
        if not found:
            raise Refused("lease_required")
        return found[0]

    def find(self, secret):
        with self.mutex:
            return self._live(secret)

    def any_live(self):
        with self.mutex:
            self._sweep()
            return bool(self.leases)

    def issue(self, consumer, contract, frontend):
        with self.mutex:
            self._sweep()
            others = [lease for lease in self.leases if lease.consumer != consumer]
            if len(others) >= MAX_LEASES:
                raise Refused("capacity", "Too many windows are connected.")
            self.ended |= len(others) < len(self.leases)
            lease = Lease(consumer, contract, frontend)
            self.leases = [*others, lease]
            return lease.secret

    def renew(self, secret):
        with self.mutex:
            self._live(secret).expires = time.monotonic() + LEASE_SECONDS

    def revoke(self, secret):
        with self.mutex:
            # `_live` replaces the list, so it must come first.
            lease = self._live(secret)
            self.leases.remove(lease)
            self.ended = True

    def greet(self, lease):
        with self.mutex:
            lease.hello = time.monotonic() + HELLO_SECONDS

    def begin(self, lease):
        """The start of one owner write. After it nothing interrupts the write, and `done` must follow."""
        with self.mutex:
            self._sweep()
            if lease not in self.leases:
                raise Refused("lease_revoked", "The connection ended before the change began. Nothing was changed.")
            if self.draining:
                raise Refused("draining", "The service is ending. Nothing was changed.")
            self.writes += 1

    def done(self):
        with self.mutex:
            self.writes -= 1
            self.last_write = time.monotonic()

    def drain(self):
        with self.mutex:
            self.draining = True

    def connection(self, frontend):
        """{lease, hello, connected, mismatch, expired} for the frontend that is configured now."""
        with self.mutex:
            self._sweep()
            now = time.monotonic()
            current = [lease for lease in self.leases if lease.frontend == frontend]
            hello = [lease for lease in current if lease.hello and lease.hello > now]
            silent = any(lease.hello and lease.hello <= now for lease in self.leases)
            return {"lease": bool(current), "hello": bool(hello),
                    "connected": any(lease.contract == CONTRACT for lease in hello),
                    "mismatch": any(lease.contract != CONTRACT for lease in current),
                    "expired": silent or self.ended and not self.leases}


# ---- messages ----
def receive(connection, seconds, limit, is_complete, data=b""):
    """The bytes until `is_complete(data)`. ValueError when they are too many, too slow or end early."""
    deadline = time.monotonic() + seconds
    while not is_complete(data):
        left = deadline - time.monotonic()
        if left <= 0 or len(data) > limit:
            raise ValueError("The message is too long or too slow.")
        connection.settimeout(left)
        try:
            part = connection.recv(65536)
        except socket.timeout:
            continue
        if not part:
            raise ValueError("The message is incomplete.")
        data += part
    return data


class Listener:
    """Gives each connection a thread. When all slots are taken, the next connection waits in the backlog."""

    def __init__(self, listener, limit):
        self.socket, self.slots = listener, threading.BoundedSemaphore(limit)
        self.lock, self.active = threading.Lock(), 0

    @contextmanager
    def counted(self, name):
        with self.lock:
            setattr(self, name, getattr(self, name) + 1)
        try:
            yield
        finally:
            with self.lock:
                setattr(self, name, getattr(self, name) - 1)

    def serve(self):
        while True:
            self.slots.acquire()
            try:
                connection, _ = self.socket.accept()
            except OSError:
                self.slots.release()
                time.sleep(0.05)
                continue
            threading.Thread(target=self._run, args=(connection,), daemon=True).start()

    def _run(self, connection):
        try:
            with self.counted("active"), connection:
                self.answer(connection)
        except OSError:
            pass
        finally:
            self.slots.release()


def _line(connection, seconds):
    data = receive(connection, seconds, MESSAGE_LIMIT + 1, lambda data: b"\n" in data)
    if data.index(b"\n") != len(data) - 1 or len(data) > MESSAGE_LIMIT + 1:
        raise ValueError("More than one message, or a message that is too long.")
    return data


def call(path, request, timeout=MESSAGE_SECONDS):
    """The reply of a service, or None when nothing answers."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(str(path))
            connection.sendall(json.dumps(request).encode() + b"\n")
            reply = json.loads(_line(connection, timeout))
            return reply if isinstance(reply, dict) and isinstance(reply.get("ok"), bool) else None
    except (OSError, ValueError):
        return None


def parse(raw):
    try:
        data = decode(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        data = None
    name = data.get("op") if isinstance(data, dict) else None
    if not isinstance(name, str) or name not in OPERATIONS or type(data.get("version")) is not int:
        raise Refused("invalid_request", "One JSON object with a known op and a version is needed.")
    if data["version"] != CONTRACT:
        raise Refused("contract_unsupported")
    required, optional = map(set, OPERATIONS[name])
    if not required <= set(data) - {"op", "version"} <= required | optional or any(
            not isinstance(data[field], str) for field in required - {"contractVersion"}):
        raise Refused("invalid_request", "A field is unknown, missing or of the wrong type.")
    return data


class Server(Listener):
    """One request for each connection. `handle` maps a checked request to the fields of its reply."""

    def __init__(self, path, handle):
        self.path, self.handle = path, handle
        try:
            # The caller holds the lifetime lock, so no live service owns this one.
            os.unlink(path)
        except FileNotFoundError:
            pass
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        os.chmod(path, 0o600)
        listener.listen(16)
        super().__init__(listener, MAX_CONNECTIONS)

    def answer(self, connection):
        try:
            reply = {"ok": True, **self.handle(parse(_line(connection, MESSAGE_SECONDS)))}
        except Exception as exc:
            if not isinstance(exc, Refused):
                exc = Refused("invalid_request" if isinstance(exc, ValueError) else "internal")
            reply = {"ok": False, "error": exc.error}
        connection.settimeout(MESSAGE_SECONDS)
        connection.sendall(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
