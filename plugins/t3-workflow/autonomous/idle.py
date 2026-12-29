"""Local idle evidence of a Project Group: snapshot, counts and digest.

A record that cannot be read makes its dimension unknown. Unknown is never idle.
"""
import hashlib

from communication import groups, reconcile, store
from communication.contracts import decode, digest, require
from communication.group_store import (
    OPEN_COMMAND_STATUSES, TERMINAL_COMMAND_STATUSES, TERMINAL_DECISION_STATUSES, is_pending_outbox, receipts_dir,
)

from . import pr_evidence
from .session import DAMAGED, collection, reason

LOCAL = ("openTasks", "openDecisions", "openCommands", "pendingDeliveries")
DIMENSIONS = (*LOCAL, "openPullRequests")


class Scan:
    """One reading of the local records. `sources` is None while work or a damaged record already decides."""

    def __init__(self):
        self.items = {name: [] for name in LOCAL}
        self.reasons, self.flows, self.receipts = [], {}, []
        self.sources = self.digest = None

    @property
    def counts(self):
        """The local dimensions. The pull requests are unknown until the host was read."""
        unknown = {row["dimension"] for row in self.reasons}
        return {**{name: None if name in unknown else len(self.items[name]) for name in LOCAL}, "openPullRequests": None}

    @property
    def is_work(self):
        """Local work, or local evidence that cannot be read."""
        return bool(self.reasons) or any(self.items.values())


def has_open_records(group):
    """Whether the group record alone shows work. This reads no other file."""
    return (any(row.get("status") in OPEN_COMMAND_STATUSES for row in (group.get("commands") or {}).values())
            or any(row.get("status") == "open" for row in (group.get("decisions") or {}).values())
            or any(map(is_pending_outbox, group.get("outbox") or [])))


def _rows(scan, owner, name, dimension, kind=dict):
    try:
        return collection(owner, name, kind)
    except ValueError:
        scan.reasons.append(reason("record_unreadable", dimension))
        return kind()


def _tasks(scan, repo, group):
    for task_id, entry in sorted(_rows(scan, group, "tasks", "openTasks").items()):
        code = "record_unreadable"
        try:
            record = {}
            if entry.get("transportMode") == "local-v2":
                code = "flow_unreadable"
                record = store.read(repo, group["groupScopeId"], task_id)
                require(isinstance(record.get("command"), (dict, type(None))), "damaged command")
                scan.flows[task_id] = record
            if groups.task_is_open(groups.overlay_v2_task(entry, record)):
                scan.items["openTasks"].append(task_id)
            elif code == "flow_unreadable" and not record and entry.get("status") != "rejected":
                # Only a rejected launch ends without a flow record. Any other missing one proves nothing.
                scan.reasons.append(reason(code, "openTasks", task_id))
        except DAMAGED:
            scan.reasons.append(reason(code, "openTasks", task_id))


def _by_status(scan, rows, dimension, is_open, closed):
    for name, row in rows:
        status = row.get("status") if isinstance(row, dict) else None
        if status in closed:
            continue
        if is_open(status):
            scan.items[dimension].append(name)
        else:
            scan.reasons.append(reason("record_unreadable", dimension, name))


def _decisions(scan, group, session):
    _by_status(scan, sorted(_rows(scan, group, "decisions", "openDecisions").items()), "openDecisions",
               lambda status: status == "open", TERMINAL_DECISION_STATUSES)
    entries = _rows(scan, session, "pendingDecisions", "openDecisions", list)
    _by_status(scan, [(row.get("id") if isinstance(row, dict) else None, row) for row in entries], "openDecisions",
               lambda status: status in ("pending", None), ("resolved",))


def _deliveries(scan, repo, group):
    for item in _rows(scan, group, "outbox", "pendingDeliveries", list):
        if not isinstance(item, dict):
            scan.reasons.append(reason("record_unreadable", "pendingDeliveries"))
        elif is_pending_outbox(item):
            scan.items["pendingDeliveries"].append(item.get("outboxId"))
    subject = None
    try:
        # The files are read before they are classified. One that arrives in between is then seen as work.
        folder, prefixes = receipts_dir(repo), tuple(f"{kind}-{group['groupId']}-" for kind in ("cont", "pub", "result"))
        for path in sorted(folder.iterdir()) if folder.exists() else []:
            if path.name.startswith(prefixes) and path.suffix == ".json":
                subject = path.name
                raw = path.read_bytes()
                scan.receipts.append((path.name, hashlib.sha256(raw).hexdigest(), decode(raw)))
        subject = None
        found = reconcile.candidates_of(repo, group, flows=scan.flows)
    except DAMAGED:
        scan.reasons.append(reason("receipt_unreadable", "pendingDeliveries", subject))
        return
    scan.items["pendingDeliveries"] += [row["receiptId"] for row in found["candidates"]]
    scan.reasons += [reason("receipt_unreadable", "pendingDeliveries", row["file"])
                     for row in found["errors"] if "file" in row]


def _digest(scan, group, session):
    unresolved = session.get("pendingDecisions", [])
    if isinstance(unresolved, list):
        unresolved = [row for row in unresolved if not (isinstance(row, dict) and row.get("status") == "resolved")]
    try:
        content = groups.record_content_digest(group, scan.flows)
    except DAMAGED:
        # Such a record is never idle, so its digest only has to exist.
        content = digest(group)
    return digest([content, [row[:2] for row in scan.receipts],
                   [session["sessionId"], session["groupId"], session["targetRef"], session["schedule"]["scheduledTaskId"]],
                   unresolved, scan.reasons, scan.sources.fingerprint() if scan.sources else None])


def scan(repo, group, session, *, with_sources=True):
    """Read every local dimension once, and without local work also everything that selects a pull request."""
    found = Scan()
    _tasks(found, repo, group)
    _decisions(found, group, session)
    _by_status(found, sorted(_rows(found, group, "commands", "openCommands").items()), "openCommands",
               OPEN_COMMAND_STATUSES.__contains__, TERMINAL_COMMAND_STATUSES)
    _deliveries(found, repo, group)
    if with_sources and not found.is_work:
        sources = pr_evidence.collect(repo, group, found.flows, [row[2] for row in found.receipts])
        # No answer of the host can replace a damaged record, so it counts like every other unreadable one.
        found.reasons += sources.reasons
        found.sources = None if sources.reasons else sources
    if with_sources:
        found.digest = _digest(found, group, session)
    return found
