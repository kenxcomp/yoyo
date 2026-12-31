"""The durable record of one deletion of targets: what is bound, how far each target is, and who works on it now.

A record is written before and after each change, so a run that ends anywhere leaves enough to continue.
"""
import os

from communication.contracts import digest
from inquiry import probe
from policy import process_identity
from policy.cleanup_preferences import TARGETS
from retirement import evidence

from .reasons import WORKTREE, status_of
from .store import OPERATIONS, Damaged

SETTLEMENT, STANDALONE, RETIREMENT = "settlement", "standalone", "retirement"
OPEN, FINISHED = "open", "finished"
PENDING, ATTEMPTING, DELETED = "pending", "attempting", "deleted"
TERMINAL = (DELETED, "skipped", "retained")
EXECUTOR, UNKNOWN = "executor", "unknown"
LIVE, ENDED, UNCLEAR = "live", "ended", "unclear"
HEADS = "refs/heads/"


class Busy(ValueError):
    """Another run has a claim that is not proven to have ended."""

    def __init__(self, reason, operation):
        super().__init__(reason)
        self.reason, self.operation = reason, operation


def operation_id(*key):
    return "ct-" + digest(list(key))[:32]


def new(name, entry, binding, choice, subject, *, main, registration, ignored, origin):
    """A record that nothing has attempted yet. `subject` is an `eligibility.Subject`."""
    ref = HEADS + subject.branch if subject.branch else None
    now = evidence.iso(evidence.now())
    return {
        "version": 1, "operationId": name, "entry": entry, "state": OPEN, "binding": binding, "choice": choice,
        "identity": {"mainRoot": main, "worktreePath": subject.path, "registration": registration,
                     "taskBranch": subject.branch, "expectedHeadSha": subject.expected, "targetBranch": subject.target},
        "ignored": ignored, "origin": origin, "owner": None, "child": None, "collections": [],
        "targets": [{"target": target, **({"path": subject.path} if target == WORKTREE else {"ref": ref}),
                     "expectedSha": subject.expected, "observedSha": None, "status": PENDING, "reason": None,
                     "detail": "", "attribution": None} for target in TARGETS],
        "createdAt": now, "auditedAt": None, "updatedAt": now}


def shown(record):
    """The rows of an answer. An open attempt is still pending for the caller."""
    return [{**{name: value for name, value in row.items() if name != "acknowledged"},
             "status": PENDING if row["status"] == ATTEMPTING else row["status"]} for row in record["targets"]]


def has_attempt(record):
    """Whether this operation may have changed something."""
    # A row keeps `acknowledged` of its attempt for good, also one that ends as retained.
    return any(row["status"] in (ATTEMPTING, DELETED) or row["attribution"] or "acknowledged" in row
               for row in record["targets"])


# ---- processes ----
def own_identity():
    return identity_of(os.getpid())


def identity_of(pid):
    return {"pid": pid, "start": process_identity.SYSTEM.start_identity(pid), "at": evidence.iso(evidence.now())}


def _owner_state(owner):
    system = process_identity.SYSTEM
    if owner is None or system.is_absent(owner["pid"]):
        return ENDED
    start = system.start_identity(owner["pid"])
    if start and owner["start"]:
        return LIVE if start == owner["start"] else ENDED
    # A zombie has no start identity, and it has ended.
    processes = system.snapshot()
    if processes is None or os.getpid() not in processes:
        return UNCLEAR
    return UNCLEAR if process_identity.is_living(processes.get(owner["pid"])) else ENDED


def _child_state(child):
    """The state of a Git process with everything that it has started. Each one runs in its own process group."""
    if child is None:
        return ENDED
    found = process_identity.observe({"pid": 0, "pgid": child["pid"], "groupStart": child["start"],
                                      "startedAt": child["at"][:19] + "Z"})
    return {process_identity.OWNED_LIVE: LIVE, process_identity.PROVEN_GONE: ENDED}.get(found.status, UNCLEAR)


def liveness(record):
    """Whether a run or its Git process still works on this operation. A timeout proves nothing."""
    states = _owner_state(record["owner"]), _child_state(record["child"])
    return LIVE if LIVE in states else UNCLEAR if UNCLEAR in states else ENDED


# ---- claims ----
def _overlaps(record, other):
    ours, theirs = record["identity"], other["identity"]
    return (probe.is_same(ours["worktreePath"], theirs["worktreePath"])
            or ours["taskBranch"] is not None and ours["taskBranch"] == theirs["taskBranch"])


def _workers(record):
    return digest([record["owner"], record["child"]])


class Journal:
    def __init__(self, store):
        self.store = store

    def read(self, name):
        """The record or None. A damaged one raises `store.Damaged`."""
        return self.store.read(OPERATIONS, name)

    def records(self):
        """Every record. None stands for a damaged one."""
        found = []
        for name in self.store.names(OPERATIONS):
            try:
                record = self.read(name)
            except Damaged:
                found.append((name, None))
                continue
            if record:
                found.append((name, record))
        return found

    def _claimed(self):
        return [(name, record) for name, record in self.records()
                if record is None or record["owner"] or record["child"]]

    def claim(self, record, admit):
        """Make this process the owner of the operation, and return its current record.

        `record` is the one to create when none exists. Only `prepare` creates a standalone one, so None says that a new
        preparation has replaced it. Other operations on the same worktree or branch must not run. `admit` gets the current
        record before anything is written, and raises when this operation may not run yet."""
        # `ps` can be slow, so the processes are observed before the lock is taken.
        seen = {_workers(other): liveness(other) for _name, other in self._claimed() if other}
        with self.store.lock(OPERATIONS):
            own = self.read(record["operationId"])
            if own and own["state"] == FINISHED:
                return own
            if own is None and record["entry"] == STANDALONE:
                return None
            own = own or record
            for name, other in self._claimed():
                is_own = name == own["operationId"]
                if not (other is None or is_own or _overlaps(own, other)):
                    continue
                # A claim that is newer than the observation belongs to a run that has just started.
                state = UNCLEAR if other is None else seen.get(_workers(other), LIVE)
                if state != ENDED:
                    raise Busy("liveness_unknown" if state == UNCLEAR else
                               "operation_running" if is_own else "overlapping_operation", own)
            admit(own)
            own = {**own, "owner": own_identity(), "child": None}
            self._write(own)
            return own

    def audit(self, name):
        """Record once that the task cleanup before this operation has ended. False without such an open operation."""
        seen = self.read(name)
        state = liveness(seen) if seen else ENDED
        with self.store.lock(OPERATIONS):
            own = self.read(name)
            if own is None or own["state"] != OPEN:
                return False
            if own.get("auditedAt"):
                return True
            if _workers(own) != _workers(seen):
                state = LIVE        # A run has started since the observation.
            if state != ENDED:
                # The owner of a claim writes without the lock, so one of the two records would be lost.
                raise Busy("liveness_unknown" if state == UNCLEAR else "operation_running", own)
            own["auditedAt"] = evidence.iso(evidence.now())
            self._write(own)
        return True

    def _write(self, record):
        record["updatedAt"] = evidence.iso(evidence.now())
        self.store.write(OPERATIONS, record["operationId"], record)

    def save(self, record):
        """Written by the owner of the claim, so no other run changes the record."""
        self._write(record)

    def release(self, record):
        record["owner"] = None
        self._write(record)

    def _open_at(self, path):
        """The unfinished operations on this worktree. A retirement guards its own with its ledger."""
        for name, record in self.records():
            if record is None:
                raise Damaged(f"damaged record {OPERATIONS}/{name}.json")
            if (record["entry"] != RETIREMENT and record["state"] == OPEN
                    and probe.is_same(record["identity"]["worktreePath"], path)):
                yield record

    def untouched(self, path):
        """The IDs of the standalone operations that `prepare` would replace."""
        return [record["operationId"] for record in self._open_at(path)
                if record["entry"] == STANDALONE and not has_attempt(record)]

    def blocking(self, path):
        """The unfinished operation that has to end before a new one for this worktree, or None."""
        return next((record for record in self._open_at(path) if has_attempt(record) or liveness(record) != ENDED), None)

    def prepare(self, record):
        """Store a new standalone operation in place of those for this worktree that have attempted nothing. Returns None,
        or the operation that has to be finished first."""
        path = record["identity"]["worktreePath"]
        seen = {_workers(other): liveness(other) for other in self._open_at(path)}
        with self.store.lock(OPERATIONS):
            replaced = []
            for other in self._open_at(path):
                if has_attempt(other) or seen.get(_workers(other), LIVE) != ENDED:
                    return other
                if other["entry"] == STANDALONE:
                    replaced.append(other["operationId"])
            for name in replaced:
                os.unlink(self.store.root / OPERATIONS / f"{name}.json")
            self._write(record)
        return None


# ---- rows ----
def finish_row(record, target, code, detail, *, status=None, observed=None, attribution=None):
    """Make the row of one target terminal. The operation is finished with its last one."""
    row = next(row for row in record["targets"] if row["target"] == target)
    row.update(status=status or status_of(code), reason=code, detail=detail, attribution=attribution)
    if observed is not None:
        row["observedSha"] = observed
    if all(row["status"] in TERMINAL for row in record["targets"]):
        record["state"] = FINISHED
    return row
