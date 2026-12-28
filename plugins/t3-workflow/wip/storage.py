"""The private registry: two copies, one lock and the durable `initialized` mark (I-5, I-11).

Every change is one revision. It goes to the mirror first, so the mirror is never behind the registry and at most one
revision ahead that nobody has acknowledged.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import time
from types import SimpleNamespace

from communication.contracts import decode, digest, encode, require
from standing.location import MissingLocation, UnsafeLocation, open_directory

from . import failure

REGISTRY, MIRROR, LOCK = "registry.json", "registry.mirror.json", "registry.lock"
VERSION = 1
LIMIT = 16 * 1024 * 1024
LOCK_SECONDS = 5.0
MARK = b"initialized "
FRESH, READY, DAMAGED, UNSUPPORTED = "fresh", "ready", "damaged", "unsupported"
STATES = ("reserved", "active")


def now():
    return int(time.time())


def empty(generation=1, override=None):
    return {"version": VERSION, "generation": generation, "revision": 1, "sequence": 0, "override": override,
            "recovery": {"armId": None, "createdAt": None, "confirmedAt": None, "tickAt": None, "unavailable": False},
            "tickets": [], "leases": [], "wakes": [], "ended": []}


# ---- validation ----
def _number(value, least=0):
    return type(value) is int and value >= least


def _text(value, *, null=False):
    return null and value is None or isinstance(value, str) and bool(value)


def _row(value, fields, what):
    """Every written field must be there, also one that can be null. Further fields are allowed."""
    require(isinstance(value, dict) and value.keys() >= set(fields.split()), f"invalid {what}")


def _origin(value):
    _row(value, "common scope taskId environment groupId slot", "origin")
    require(all(_text(value[name]) for name in ("common", "scope", "taskId", "environment"))
            and _text(value["groupId"], null=True) and _text(value["slot"], null=True)
            and (value["groupId"] is None) == (value["slot"] is None), "invalid origin")


def _work(row):
    _row(row, "origin project mode operation stage ref sequence", "work")
    _origin(row["origin"])
    _row(row["ref"], "commandId request receipt", "ref")
    require(_number(row["sequence"], 1) and _text(row["mode"]) and _text(row["operation"]) and _text(row["project"])
            and (row["stage"] is None or _number(row["stage"], 1)), "invalid work")
    require(all(_text(row["ref"][name], null=True) for name in ("commandId", "request", "receipt")), "invalid ref")


def _ticket(row, last):
    _work(row)
    _row(row, "ticketId offer createdAt deferUntil deferrals unanswered escalate unreachable", "ticket")
    require(_text(row["ticketId"]) and row["sequence"] <= last, "invalid ticket")
    require(all(_number(row[name]) for name in ("deferUntil", "deferrals", "unanswered"))
            and _text(row["escalate"], null=True) and type(row["unreachable"]) is bool, "invalid deferral")
    if row["offer"] is not None:
        _row(row["offer"], "offerId at", "offer")
        require(_text(row["offer"]["offerId"]) and _number(row["offer"]["at"]), "invalid offer")


def _lease(row, registry):
    _work(row)
    _row(row, "admissionId revision generation state request threadId runId commands suspect orphan excess reservedAt "
              "attentionAt ticket", "lease")
    require(_text(row["admissionId"]) and row["state"] in STATES and _number(row["revision"], 1)
            and row["generation"] == registry["generation"] and row["sequence"] <= registry["sequence"], "invalid lease")
    require(all(_text(row[name], null=True) for name in ("request", "threadId", "runId"))
            and all(type(row[name]) is bool for name in ("suspect", "orphan", "excess"))
            and _number(row["attentionAt"]), "invalid lease facts")
    require(isinstance(row["commands"], list), "invalid lease commands")
    for item in row["commands"]:
        _row(item, "commandId operation marker sender pending", "lease command")
        require(_text(item["commandId"]) and _text(item["operation"]) and _text(item["marker"], null=True)
                and _text(item["sender"], null=True) and type(item["pending"]) is bool, "invalid lease command")
    require(row["request"] is not None or row["commands"], "a lease without a request")
    require((row["state"] == "reserved") == (row["ticket"] is not None), "invalid reservation")
    if row["ticket"] is not None:
        _row(row["ticket"], "waited", "reservation")
        _ticket(row["ticket"], registry["sequence"])


def _unique(rows, name):
    names = [row[name] for row in rows]
    require(len(set(names)) == len(names), f"repeated {name}")
    return set(names)


def task_of(row):
    return tuple(row["origin"][name] for name in ("common", "scope", "taskId"))


def check(registry):
    """Validate a decoded registry and its references. Raises ValueError."""
    require(isinstance(registry, dict) and set(registry) == set(empty()), "invalid registry")
    require(_number(registry["generation"], 1) and _number(registry["revision"], 1) and _number(registry["sequence"]),
            "invalid registry counters")
    override, recovery = registry["override"], registry["recovery"]
    require(override is None or isinstance(override, dict) and _text(override.get("at"))
            and _number(override.get("generation"), 1), "invalid override")
    require(isinstance(recovery, dict) and set(recovery) == set(empty()["recovery"])
            and _text(recovery["armId"], null=True) and type(recovery["unavailable"]) is bool
            and all(recovery[name] is None or _number(recovery[name]) for name in ("createdAt", "confirmedAt", "tickAt")),
            "invalid recovery")
    require(all(isinstance(registry[name], list) and all(isinstance(row, dict) for row in registry[name])
                for name in ("tickets", "leases", "wakes", "ended")), "invalid registry rows")
    for row in registry["tickets"]:
        _ticket(row, registry["sequence"])
    for row in registry["leases"]:
        _lease(row, registry)
    tickets, leases = _unique(registry["tickets"], "ticketId"), _unique(registry["leases"], "admissionId")
    require(len({task_of(row) for row in registry["tickets"]}) == len(tickets)
            and len({task_of(row) for row in registry["leases"]}) == len(leases), "a task holds two places")
    offers = {row["offer"]["offerId"]: row["ticketId"] for row in registry["tickets"] if row["offer"]}
    for row in registry["wakes"]:
        _row(row, "wakeId kind reason offerId ticketId admissionId origin ackedBy", "wake")
        _origin(row["origin"])
        require(_text(row["wakeId"]) and row["kind"] in ("offer", "attention")
                and _text(row["ackedBy"], null=True) and _text(row["reason"], null=True), "invalid wake")
        if row["offerId"] is not None:
            require(offers.get(row["offerId"]) == row["ticketId"], "a wake without its offer")
        else:
            require(row["admissionId"] in leases, "a wake without its lease")
    _unique(registry["wakes"], "wakeId")
    for row in registry["ended"]:
        _row(row, "admissionId origin request commands", "end")
        _origin(row["origin"])
        require(_text(row["admissionId"]) and _text(row["request"], null=True)
                and isinstance(row["commands"], list) and all(_text(item) for item in row["commands"]), "invalid end")
    return registry


# ---- reading ----
@dataclass
class Reading:
    state: str
    registry: dict | None = None
    mirror: dict | None = None
    marked: int | None = None      # the generation in the mark, or None without a mark
    diagnostics: list = field(default_factory=list)


def _parse(raw):
    """(registry or None, whether a newer version wrote it)"""
    if raw is None:
        return None, False
    try:
        data = decode(raw)
        if isinstance(data, dict) and type(data.get("version")) is int and data["version"] > VERSION:
            return None, True
        require(isinstance(data, dict) and data.get("version") == VERSION, "invalid registry version")
        return check(data), False
    except (ValueError, KeyError, TypeError, RecursionError):
        return None, False


def _mark(raw):
    if not (raw or b"").startswith(MARK):
        return None
    number = raw[len(MARK):].strip()
    return max(1, int(number)) if number.isdigit() else 1


def _is_first(registry):
    return registry == empty()


def _single(directory, name):
    """A second hard link would let another path change the file."""
    try:
        links = os.stat(name, dir_fd=directory.fd, follow_symlinks=False).st_nlink
    except FileNotFoundError:
        return
    if links > 1:  # A file that was replaced just now can show 0 on macOS.
        raise UnsafeLocation(f"{name} has another link")


def read(directory):
    """Classify the files. The mirror is read first, so a parallel write cannot make it look ahead."""
    for name in (LOCK, MIRROR, REGISTRY):
        _single(directory, name)
    marked = _mark(directory.read(LOCK, 4096))
    raw = {name: directory.read(name, LIMIT) for name in (MIRROR, REGISTRY)}
    mirror, newer_mirror = _parse(raw[MIRROR])
    registry, newer = _parse(raw[REGISTRY])
    found = Reading(DAMAGED, registry, mirror, marked)
    if newer or (registry is None and newer_mirror):
        found.state, found.registry = UNSUPPORTED, None
        found.diagnostics.append("wip_registry_unsupported")
    elif registry is not None:
        found.state = READY
        if mirror is None or mirror["revision"] > registry["revision"] or mirror["generation"] != registry["generation"]:
            found.diagnostics.append("mirror_stale")
    elif marked is None and raw[REGISTRY] is None and (raw[MIRROR] is None or mirror is not None and _is_first(mirror)):
        found.state = FRESH
    else:
        found.diagnostics.append("wip_registry_damaged")
    return found


def _location(create):
    # A plain context: the folder belongs to the account and to no project. The home folder or `.config` can be reached
    # through a link of the system or the user. No link is followed below them.
    context = SimpleNamespace(base=(Path.home() / ".config").resolve() / "t3-workflow", checkouts=(), project_key=None)
    return open_directory(context, "wip", create=create)


@contextmanager
def _refusals():
    try:
        yield
    except UnsafeLocation as exc:
        raise failure("wip_registry_unsafe", str(exc)) from None


def snapshot():
    """A reading without a lock. It creates nothing (I-6)."""
    with _refusals():
        try:
            with _location(False) as directory:
                return read(directory)
        except MissingLocation:
            return Reading(FRESH)


def require_usable(found):
    if found.state == UNSUPPORTED:
        raise failure("wip_registry_unsupported", "a newer version of the plugin wrote the registry")
    if found.state == DAMAGED:
        raise failure("wip_registry_damaged", "run t3-flow.py wip repair")


# ---- writing ----
@contextmanager
def locked(create):
    """Yield the directory under the registry lock, or None without a folder when `create` is not set."""
    with _refusals():
        try:
            context = _location(create)
            directory = context.__enter__()
        except MissingLocation:
            yield None
            return
        try:
            _single(directory, LOCK)
            lock = directory.lock(LOCK, "wip_registry", timeout=LOCK_SECONDS)
            try:
                lock.__enter__()
            except ValueError as exc:
                if getattr(exc, "is_lock_busy", False):
                    raise failure("wip_registry_busy", "repeat the command") from None
                raise
            try:
                yield directory
            finally:
                lock.__exit__(None, None, None)
        finally:
            context.__exit__(None, None, None)


def _publish(directory, name, data):
    directory.replace(name, data)
    os.fsync(directory.fd)


def _sweep_temporary(directory):
    """A killed writer leaves its temporary file. Under the lock nobody else has one."""
    for name in directory.names():
        if name.startswith(".tmp-"):
            os.unlink(name, dir_fd=directory.fd)


def write(directory, registry):
    data = encode(check(registry)).encode()
    require(len(data) <= LIMIT, "the wip registry is too large")
    _sweep_temporary(directory)
    _publish(directory, MIRROR, data)
    _publish(directory, REGISTRY, data)


def write_mark(directory, generation):
    """Written in place and always equally long: a replaced file would be another lock, a cut one no mark."""
    fd = os.open(LOCK, os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory.fd)
    try:
        os.pwrite(fd, MARK + b"%010d\n" % generation, 0)
        os.fsync(fd)
    finally:
        os.close(fd)


def initialize(directory, found):
    registry = empty()
    data = encode(registry).encode()
    if found.mirror is None:
        _publish(directory, MIRROR, data)
    _publish(directory, REGISTRY, data)
    directory.sync_to_root()
    write_mark(directory, registry["generation"])
    return registry


@contextmanager
def transaction(*, create=False):
    """Yield the registry under its lock and publish a changed one. Without `create` a fresh store yields None.

    A leaf: the caller does no Git, no host call, no read of an origin and takes no other lock inside (I-5).
    """
    with locked(create) as directory:
        found = read(directory) if directory else Reading(FRESH)
        require_usable(found)
        if found.state == FRESH and not create:
            yield None
            return
        registry = initialize(directory, found) if found.state == FRESH else found.registry
        before, revision = digest(registry), registry["revision"]
        yield registry
        if digest(registry) == before:
            return
        if found.state == READY and found.marked != registry["generation"]:
            write_mark(directory, registry["generation"])
        registry["revision"] = revision + 1
        write(directory, registry)
