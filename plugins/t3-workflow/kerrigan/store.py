"""The one state file of the hub: lock, strict load, atomic write, end states, pruning and recovery."""
from contextlib import contextmanager
import copy
import os
from pathlib import Path
import re
import tempfile
import time

from communication.contracts import digest, require
from communication.group_store import atomic_write_json, ensure_private_dir, read_private_json, wait_flock

STATE, LOCK, COPY = "state.json", "state.lock", "state.json.damaged-"
LOCK_TIMEOUT = 5
KEPT = 200
ACTIVE, RETIRED = "active", "retired"
OPEN, CLAIMED, CLOSED, INFO = "open", "claimed", "closed", "info"
PENDING, ACCEPTED, CHOOSING, SENT = "pending", "accepted", "choosing", "sent"
ITEMS, REPLIES, REQUESTS = "items", "replies", "requests"
STATES = {ITEMS: (OPEN, CLAIMED, CLOSED, INFO), REPLIES: (PENDING, ACCEPTED, CLOSED),
          REQUESTS: (CHOOSING, SENT, CLAIMED, CLOSED)}
# Reasons of an end. The normal ones need no report. The others are also the refusal that a late receiver gets.
APPLIED, RESOLVED, DISMISSED, FAILED = "applied", "resolved", "dismissed", "failed"
STALE_EPOCH, STALE_VERSION, ANSWERED = "stale_epoch", "stale_version", "already_answered"
SUPERSEDED, DECISION_CLOSED, GROUP_CLOSED = "superseded", "decision_closed", "group_closed"
_END = {"state", "reason", "detail", "unconfirmed", "reported", "createdAt", "endedAt"}
FIELDS = {
    ITEMS: {"number", "rev", "digest", "identity", "source", "sourceId", "envelope", "strict", "claimId",
            "answer", "listed", *_END},
    REPLIES: {"id", "statement", "number", "rev", "epoch", "hub", "run", "quotes", "option", "optionText", "source",
              "call", *_END},
    REQUESTS: {"number", "rev", "id", "epoch", "hub", "run", "statements", "quotes", "context", "selection", "chosen",
               "offers", "prompt", "outcome", "shownGroups", "target", "link", "call", "claimedBy", *_END},
}
TOP = {"version", "seal", "generation", "nextNumber", "batch", "registry", "candidate", "identities", *FIELDS}
_LABEL = re.compile(r"#?(?:(\d{1,9})-)?(\d{1,9})(?:(?:\s+r|:)(\d{1,9}))?")


class Damaged(ValueError):
    """The state exists and cannot be trusted. Only `start --recover` replaces it."""


class Busy(ValueError):
    """Another process kept the state lock. Nothing was read or changed."""


class Stop(Exception):
    """A determined outcome that ends the command. A change in progress is not written."""

    def __init__(self, outcome, **fields):
        super().__init__(outcome)
        self.result = {"outcome": outcome, **fields}


# ---- files ----
def root():
    return Path(os.environ.get("T3_KERRIGAN_STATE_DIR") or Path.home() / ".config/t3-workflow/kerrigan")


def exists():
    return os.path.lexists(root())


def _copies(folder):
    names = os.listdir(folder) if folder.is_dir() else []
    return [int(name[len(COPY):]) for name in names if name.startswith(COPY) and name[len(COPY):].isdigit()]


def _seal(state):
    return digest({name: value for name, value in state.items() if name != "seal"})


def _check(state):
    require(isinstance(state, dict) and set(state) == TOP and type(state["version"]) is int and state["version"] == 1,
            "unknown shape or version")
    # The seal finds any other edit. It is no protection against the owner of the account.
    require(state["seal"] == _seal(state), "changed by hand")
    require(all(set(row) == fields and row["state"] in STATES[name]
                for name, fields in FIELDS.items() for row in state[name]), "unknown record")


def read():
    """The checked state, or None before the first use. The file is only ever replaced as a whole."""
    folder = root()
    path = folder / STATE
    try:
        if not os.path.lexists(path):
            require(not _copies(folder), "it is missing beside a damaged copy")
            return None
        ensure_private_dir(folder)
        state = read_private_json(path)
        _check(state)
        return state
    except (ValueError, OSError, KeyError, TypeError, RecursionError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        raise Damaged(f"the hub state {path} is damaged ({reason}). "
                      "It is kept as it is. When the user agrees, run start --recover") from exc


@contextmanager
def _locked(create=False):
    folder = ensure_private_dir(root(), create=create)
    descriptor = os.open(folder / LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "r+") as handle:
        try:
            wait_flock(handle, "hub state", timeout=LOCK_TIMEOUT)
        except ValueError as exc:
            raise Busy(str(exc)) from None
        yield folder


def _write(folder, state):
    from inquiry.journal import _sync
    state["seal"] = _seal(state)
    _check(state)
    atomic_write_json(folder / STATE, state)
    _sync(folder)


@contextmanager
def change(create=False):
    """The state under its lock, written back when it changed, or None before the first use.

    The lock is a leaf: nothing inside it calls Git, reads a host file or takes another lock.
    """
    if not create and read() is None:
        yield None
        return
    with _locked(create) as folder:
        state = read()
        if state is None and create:
            state = _new(0)
        before = copy.deepcopy(state)
        yield state
        if state != before:
            _close_dead(state)
            _prune(state)
            _write(folder, state)


def snapshot():
    """The state read under its lock, or None before the first use."""
    with change() as state:
        return state


def _new(generation):
    return {"version": 1, "seal": "", "generation": generation, "nextNumber": 1, "registry": None, "candidate": None,
            "batch": {"number": 0, "items": [], "closed": []}, "identities": {}, **{name: [] for name in FIELDS}}


def recover():
    """(generation, backup path) after a damaged state was copied and replaced, or None for a healthy one."""
    from inquiry.journal import _sync
    with _locked() as folder:
        try:
            read()
            return None
        except Damaged:
            path, generation = folder / STATE, max(_copies(folder), default=0) + 1
        require(not path.is_symlink(), f"{path} is a symlink; remove it by hand")
        backup = folder / f"{COPY}{generation}"
        with tempfile.NamedTemporaryFile(dir=folder) as copied:
            # Without a state file an empty copy still uses up its generation.
            copied.write(path.read_bytes() if path.exists() else b"")
            copied.flush()
            os.fsync(copied.fileno())
            os.link(copied.name, backup)
        _sync(folder)
        _write(folder, _new(generation))
        return generation, str(backup)


# ---- names ----
def epoch(state):
    return f"{state['generation']}-{state['registry']['epoch'] if state['registry'] else 0}"


def label(state, row):
    """`#N`, or `#G-N` after a recovery, with ` rR` from the second revision on."""
    generation = f"{state['generation']}-" if state["generation"] else ""
    return f"#{generation}{row['number']}" + (f" r{row['rev']}" if row["rev"] > 1 else "")


def version(state, row):
    """The `N:R` form that names one revision."""
    return label(state, {**row, "rev": 1})[1:] + f":{row['rev']}"


def parse_label(text, *, exact=False):
    """(generation, number, revision or None). `exact` needs the `N:R` form."""
    found = _LABEL.fullmatch(text.strip()) if isinstance(text, str) else None
    wanted = "N:R" if exact else "a label such as #12"
    require(found and (not exact or ":" in text), f"{wanted} is needed, not {text!r}")
    generation, number, revision = found.groups()
    return int(generation or 0), int(number), int(revision) if revision else None


def find(state, name, *, exact=False, missing="unknown_item"):
    """The (kind, record) of a label. Stops for an unknown, pruned or outdated one."""
    generation, number, revision = parse_label(name, exact=exact)
    kind, row = next(((kind, row) for kind in (ITEMS, REQUESTS) for row in (state[kind] if state else ())
                      if (state["generation"], row["number"]) == (generation, number)), (None, None))
    if row is None:
        raise Stop(missing)
    if revision not in (None, row["rev"]):
        raise Stop(STALE_VERSION, label=label(state, row), rev=row["rev"])
    return kind, row


def by_id(state, kind, name):
    return next((row for row in (state[kind] if state else ()) if row["id"] == name), None)


# ---- records ----
def add(state, kind, state_name, **fields):
    """A new record. Items and requests share one sequence, so a number names one thing."""
    if kind != REPLIES:
        fields = {"number": state["nextNumber"], "rev": 1, **fields}
        state["nextNumber"] += 1
    now = time.time()
    row = {**dict.fromkeys(FIELDS[kind]), "state": state_name, "unconfirmed": False, "reported": False,
           "createdAt": now, "endedAt": now if state_name == INFO else None, **fields}
    state[kind].append(row)
    return row


def end(state, row, reason, *, detail=None, unconfirmed=False, reported=False):
    """Close a record. The accepted reply of an item ends with it and is not reported again."""
    row.update(state=CLOSED, reason=reason, detail=detail, unconfirmed=unconfirmed, reported=reported,
               endedAt=time.time())
    if "envelope" in row:
        for reply in state[REPLIES]:
            if reply["number"] == row["number"] and reply["state"] != CLOSED:
                accepted = reply["state"] == ACCEPTED
                end(state, reply, APPLIED if accepted and reason in (APPLIED, RESOLVED) else refusal(row),
                    unconfirmed=unconfirmed, reported=accepted or reason == DISMISSED)


def refusal(row):
    """Why a finished or claimed record takes no answer."""
    return row["reason"] if row["reason"] in (DISMISSED, DECISION_CLOSED, GROUP_CLOSED) else ANSWERED


def _close_dead(state):
    """End every pending reply that no receiver would accept any more, and each sent request of an older epoch."""
    items, now = {row["number"]: row for row in state[ITEMS]}, epoch(state)
    for reply in [row for row in state[REPLIES] if row["state"] == PENDING]:
        item = items.get(reply["number"])
        reason = (STALE_EPOCH if reply["epoch"] != now else ANSWERED if item is None else
                  STALE_VERSION if item["rev"] != reply["rev"] else None if item["state"] == OPEN else refusal(item))
        if reason:
            end(state, reply, reason)
    for request in state[REQUESTS]:
        if request["state"] == SENT and request["epoch"] != now:
            end(state, request, STALE_EPOCH)


def is_revoked(request):
    """A claimed launch that the user dismissed. Its thread must never take the slot, so the record always stays."""
    return request["reason"] == DISMISSED and request["target"] is not None and (
        request["target"]["groupId"] is None and request["claimedBy"] is not None)


def _prune(state):
    """Keep the newest ended records. One that the user has not been told about is never dropped."""
    for kind in FIELDS:
        ended = [row for row in state[kind] if row["endedAt"] and row["listed" if row["state"] == INFO else "reported"]
                 and not (kind == REQUESTS and is_revoked(row))]
        ended.sort(key=lambda row: row["endedAt"])
        old = {id(row) for row in ended[:-KEPT]}
        for row in state[kind] if kind == ITEMS and old else ():
            if id(row) in old:
                # The line keeps the number, so a replay never becomes a second entry.
                group = state["identities"].setdefault(group_key(row["source"]), {
                    **{name: row["source"][name] for name in ("repository", "groupId", "targetRef", "stream")},
                    "numbers": {}})
                group["numbers"][row["identity"]] = row["number"]
        state[kind] = [row for row in state[kind] if id(row) not in old]


def group_key(source):
    return digest([source["repository"], source["groupId"]])[:32]
