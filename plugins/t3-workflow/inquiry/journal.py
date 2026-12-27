"""Private records of sent and received inquiries and of registered resources. A damaged one is never replaced."""
from contextlib import contextmanager
import os

from communication.contracts import digest, require
from communication.group_store import atomic_write_json, ensure_private_dir, read_private_json, wait_flock
from communication.state import common

from . import probe, wire

DIRECTORY = "t3-peer-inquiry-v1"
SENT, RECEIVED, OWNED = "sent", "received", "owned"
RESERVED, ORDERED, FINAL = "reserved", "ordered", "final"
ADMITTING, ADMITTED, RELEASING, ABORTED, ANSWERED = "admitting", "admitted", "releasing", "aborted", "answered"
STATES = {SENT: (RESERVED, ORDERED, FINAL), RECEIVED: (ADMITTING, ADMITTED, RELEASING, ABORTED, ANSWERED)}
FIELDS = {
    SENT: {"version", "state", "inquiryId", "eventId", "kind", "subject", "source", "target", "pause", "audit",
           "createdAt", "deadline", "runId", "final", "resume"},
    RECEIVED: {"version", "state", "inquiryId", "envelope", "audit", "commit", "attempt", "reply"},
    OWNED: {"version", "resource", "lifetime", "reason", "holder", "file", "worktree", "groupId", "taskId",
            "registeredAt"},
}
# An answer can hold its lock for one evaluation, one release and the observation after it.
LOCK_TIMEOUT = 30
CONTINUATION_SECONDS = 3


def sent_name(group_id, event):
    return digest([group_id, event])


def leftover(record):
    """The renamed file of an interrupted release that is still there, or None."""
    renamed = (record["attempt"] or {}).get("renamed")
    return renamed if renamed and os.path.lexists(renamed) else None


def _sync(directory):
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _check(folder, name, data):
    require(isinstance(data, dict) and set(data) == FIELDS[folder] and type(data["version"]) is int
            and data["version"] == 1, "unknown shape")
    require(folder == OWNED or data["state"] in STATES[folder], "unknown state")
    scope = {SENT: lambda: sent_name(data["source"]["groupId"], data["eventId"]), RECEIVED: lambda: data["inquiryId"],
             OWNED: lambda: wire.key(data["resource"])}[folder]()
    require(scope == name, "wrong scope")


class Journal:
    def __init__(self, git_directory):
        self.root = git_directory / DIRECTORY

    @contextmanager
    def lock(self, folder):
        """The exclusive lock of `sent`, or the one of `received` and `owned`."""
        for path in (self.root, *(self.root / name for name in FIELDS)):
            missing = not path.exists()
            ensure_private_dir(path, create=missing)
            if missing:
                _sync(path.parent)
        descriptor = os.open(self.root / f"{folder}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "r+") as handle:
            wait_flock(handle, "peer inquiry", timeout=LOCK_TIMEOUT)
            yield

    def write(self, folder, name, data):
        """Replace one record durably. The caller holds the lock."""
        atomic_write_json(self.root / folder / f"{name}.json", data)
        _sync(self.root / folder)

    def read(self, folder, name):
        """The record, or None when there is none."""
        path = self.root / folder / f"{name}.json"
        if not os.path.lexists(path):
            return None
        try:
            ensure_private_dir(path.parent)
            data = read_private_json(path)
            _check(folder, name, data)
        except (ValueError, OSError, KeyError, TypeError, RecursionError) as exc:
            raise ValueError(f"damaged journal record {folder}/{name}.json") from exc
        return data

    def names(self, folder):
        directory = self.root / folder
        names = sorted(os.listdir(directory)) if os.path.lexists(directory) else []
        return [name[:-5] for name in names if name.endswith(".json")]

    def rows(self, folder):
        return [self.read(folder, name) for name in self.names(folder)]

    def owned(self, resource, seen=None):
        """The registration of a resource. A visible lockfile has the newest one of this file under any spelling."""
        if resource["kind"] == wire.LOCKFILE and seen and seen.file:
            # On some volumes several paths name one file, so its identity counts and not the path.
            rows = [row for row in self.rows(OWNED) if row["file"] == seen.file]
            return max(rows, key=lambda row: row["registeredAt"], default=None)
        return self.read(OWNED, wire.key(resource))


def check_continuation(repo, command):
    """Refuse a command that continues a Worker with a peer result that no stored inquiry gave to its decision.

    The user can confirm a release late, so its resource must still be free. The caller holds a group lock.
    """
    text = command.get({"task.resolve": "choice", "task.steer": "summary"}.get(command["op"]))
    if not wire.reserved(text):
        return
    wanted = command["op"], command["groupId"], command.get("decisionId"), text
    row = next((row for row in Journal(common(repo)).rows(SENT) if row["resume"] and wanted == tuple(
        row["resume"]["command"][name] for name in ("op", "groupId", "decisionId", "choice"))), None)
    require(row is not None, "this text claims a peer result that no inquiry has for this decision")
    require(row["final"]["outcome"] != "released"
            or probe.state(row["subject"], probe.Budget(CONTINUATION_SECONDS)) == probe.FREE,
            "the released resource is not free any more, so run collect again")
