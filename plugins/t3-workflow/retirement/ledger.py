"""The private ledger: one confirmation, its outstanding step and the facts that exist nowhere else."""
from communication.contracts import digest, require
from communication.group_store import atomic_write_json, ensure_private_dir, read_private_json, wait_flock

import os

DIRECTORY = "t3-coordinator-cleanup-v1"
FIELDS = {"version", "revision", "thread", "repository", "confirmation", "plan", "outstanding", "proofs", "summary",
          "usedCollections", "usedMessage", "deletedSchedules", "archived", "retry", "halt", "completed", "seal"}


class Damaged(ValueError):
    """The ledger exists and cannot be trusted. It is never replaced."""


class Conflict(ValueError):
    """Another process stored a newer revision."""


def _path(common, thread):
    return common / DIRECTORY / f"{digest(thread)}.json"


def _seal(data):
    return digest({key: value for key, value in data.items() if key != "seal"})


def load(common, thread):
    """The stored ledger, or None. A lock is not needed: a ledger is only ever replaced as a whole."""
    path = _path(common, thread)
    try:
        if not os.path.lexists(path.parent):
            return None
        ensure_private_dir(path.parent)
        if not os.path.lexists(path):
            return None
        data = read_private_json(path)
        # The seal finds an edit by hand. It is no protection against the owner of the account.
        require(isinstance(data, dict) and set(data) == FIELDS and data["version"] == 1 and data["seal"] == _seal(data)
                and data["thread"] == thread and data["repository"] == digest(str(common)), "damaged ledger")
    except (ValueError, OSError, RecursionError) as exc:
        raise Damaged("the ledger is damaged") from exc
    return data


def new(common, thread, previous):
    """A ledger without a confirmation. Cleanup proofs and used evidence survive the earlier one."""
    kept = previous or {"revision": 0, "proofs": {}, "usedCollections": [], "usedMessage": None}
    return {"version": 1, "revision": kept["revision"], "thread": thread, "repository": digest(str(common)),
            "confirmation": None, "plan": None, "outstanding": None, "proofs": kept["proofs"], "summary": None,
            "usedCollections": kept["usedCollections"], "usedMessage": kept["usedMessage"],
            "deletedSchedules": [], "archived": [], "retry": None, "halt": None, "completed": False, "seal": ""}


def save(common, thread, data, *, expected):
    """Store the next revision if `expected` is still the stored one (0 without a ledger). Return the stored data."""
    path = _path(common, thread)
    ensure_private_dir(path.parent, create=True)
    descriptor = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "r+") as lock:
        wait_flock(lock, "retirement ledger")
        current = load(common, thread)
        if (current["revision"] if current else 0) != expected:
            raise Conflict("the ledger has a newer revision")
        stored = {**data, "revision": expected + 1}
        stored["seal"] = _seal(stored)
        atomic_write_json(path, stored)
    return stored


def is_active(data):
    """Whether a confirmed run is neither finished nor halted for good."""
    return bool(data and data["confirmation"] and not data["completed"] and not data["halt"])


def status(common, thread):
    empty = {"state": "none", "phase": None, "confirmationId": None, "outstanding": None, "halt": None}
    try:
        data = load(common, thread) if common else None
    except Damaged:
        return {**empty, "state": "damaged"}
    if data is None or not data["confirmation"]:
        return empty
    step = data["outstanding"]
    state = "completed" if data["completed"] else "halted" if data["halt"] else "active"
    return {"state": state, "phase": (step or data["halt"] or data["confirmation"])["phase"],
            "confirmationId": data["confirmation"]["id"],
            "outstanding": step and {name: step[name] for name in ("step", "subject", "issuedRunId")},
            "halt": data["halt"] and data["halt"]["reason"]}
