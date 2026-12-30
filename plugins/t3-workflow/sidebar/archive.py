"""The one Worker archive predicate, shared by `archive-worker` and tidy, and the check after an archive."""
import re
from typing import NamedTuple

from communication import settlement
from communication.group_store import normalize_worktree_path

from . import layout, observations, records

IDLE_STATUSES = ("idle", "completed", "interrupted", "failed", "cancelled", "rolled_back")
_ORDINAL = re.compile(r"ordinal:(\d+)$")
_MISSING = object()
READ_FIELDS = frozenset((
    "archived", "settled", "status", "latestRunId", "activeRunId", "pendingRequestCount", "runCount"))


def _add(reasons, code, failed=True):
    if failed and code not in reasons:
        reasons.append(code)


def cleanup_failures(use):
    """Why this task does not prove a finished cleanup of its Worker."""
    reasons, intent = [], use.intent
    _add(reasons, "task_open", use.task.get("status") != "settled" or use.is_open or bool(use.leftovers()))
    _add(reasons, "cleanup_unconfirmed", intent.get("settled") is not True or not intent.get("cleanupRunId"))
    if intent:
        # No binding is a mismatch too: a cleanup can name a Worker that no current record binds.
        _add(reasons, "binding_mismatch", intent.get("taskId") != use.task_id or use.bindings != {use.cleaned})
    return reasons


def _names(value, thread):
    if isinstance(value, dict):
        return any(_names(item, thread) for item in value.values())
    if isinstance(value, list):
        return any(_names(item, thread) for item in value)
    return value == thread


def _command_targets(repository, group, command, frozen, environment):
    """Whether a command that names the Worker's thread ID can mean this environment. Doubt counts as yes."""
    payload = frozen.get("payload")
    value = payload.get("environmentId") if isinstance(payload, dict) else None
    if value:
        return value == environment or (
            environment == layout.LOCAL and records.environment_of(value, repository.machine_names) == layout.LOCAL)
    homes = {key[0] for use in repository.uses if use.group is group and use.task_id == command.get("taskId")
             for key in use.bindings or use.threads}
    return not homes or environment in homes


class Reach(NamedTuple):
    """One open item that names a Worker. `own` says that its own task is one of the Worker's tasks. Without it only the
    frozen envelope names the Worker, or two tasks claim the item."""
    code: str
    group_id: str
    item_id: str
    task_id: str
    own: bool


def reaching(repository, key, exempt=None):
    """Every open command and decision that reaches this Worker. `exempt` is one (group ID, command ID)."""
    (environment, thread), tasks, found = key, _tasks(_uses(repository, key)), []
    for group in repository.groups:
        group_id = group["groupId"]
        for command_id, command in records.open_commands(group):
            scope, task = (group_id, command_id), command.get("taskId")
            if scope == exempt:
                continue
            own, frozen = (group_id, task) in tasks, repository.envelopes.get(scope)
            if own or (frozen and _names(frozen, thread)
                       and _command_targets(repository, group, command, frozen, environment)):
                found.append(Reach("open_command", group_id, command_id, task, own))
        for decision_id, decision in records.open_decisions(group):
            command = (group.get("commands") or {}).get(decision.get("commandId")) or {}
            if any((group_id, task) in tasks for task in (decision.get("taskId"), command.get("taskId"))):
                task = settlement.owner(group, decision)
                found.append(Reach("open_decision", group_id, decision_id, task, (group_id, task) in tasks))
    return found


def _uses(repository, key):
    return [use for use in repository.uses if key in use.threads]


def _tasks(uses):
    return {(use.group["groupId"], use.task_id) for use in uses}


def _finished(use):
    return not use.is_open and not use.leftovers() and (
        use.intent.get("settled") is True or use.task.get("status") in ("settled", "closed", "rejected"))


def _foreign_reference(repository, key):
    """A readable claim on the Worker in another repository. Damage there is reported and proves nothing."""
    kinds, uses = repository.index.kinds(key), _uses(repository, key)
    return bool(kinds & (records.COORDINATORS | records.DISPATCHERS | {records.ORPHAN})
                or not all(_finished(use) for use in uses) or reaching(repository, key))


def record_failures(repository, others, key, use):
    """Failures of the Worker's own records and of readable records elsewhere. `use` is the named task."""
    reasons, uses, kinds = [], _uses(repository, key), repository.index.kinds(key)
    _add(reasons, "records_unreadable", bool(repository.unreadable))
    for item in uses:
        for code in cleanup_failures(item):
            _add(reasons, code)
    exempt = (use.group["groupId"], use.intent.get("commandId")) if use else None
    reached = {row.code for row in reaching(repository, key, exempt)}
    _add(reasons, "open_decision", "open_decision" in reached)
    _add(reasons, "open_command", "open_command" in reached)
    _add(reasons, "role_conflict", bool(kinds & (records.COORDINATORS | records.DISPATCHERS)))
    _add(reasons, "orphan_record", records.ORPHAN in kinds)
    _add(reasons, "foreign_reference", any(_foreign_reference(other, key) for other in others))
    return reasons


def _state_failures(state, required, run_id):
    """Check one observed host state. A field that is absent and required is incomplete evidence."""
    reasons = []

    def value(name, ok):
        found = state.get(name, _MISSING)
        if found is _MISSING or not ok(found):
            _add(reasons, "incomplete_evidence", name in required or found not in (_MISSING, None))
            return _MISSING
        return found

    def flag(name):
        return value(name, lambda x: isinstance(x, bool))

    def text(name, null=False):
        return value(name, lambda x: isinstance(x, str) or null and x is None)

    _add(reasons, "already_archived", flag("archived") is True)
    _add(reasons, "not_settled", flag("settled") is False)
    status, active = text("status"), text("activeRunId", null=True)
    pending = value("pendingRequestCount", lambda x: type(x) is int)
    tasks = value("pendingBackgroundTasks", lambda x: isinstance(x, list))
    _add(reasons, "busy", status is not _MISSING and status not in IDLE_STATUSES
         or active is not _MISSING and active is not None
         or pending is not _MISSING and pending != 0
         or flag("waitingForInput") is True or tasks is not _MISSING and bool(tasks))
    latest = text("latestRunId", null="runCount" in required)
    _add(reasons, "newer_run", bool(run_id) and latest is not _MISSING and latest != run_id)
    count = value("runCount", lambda x: type(x) is int)
    ordinal = _ORDINAL.search(run_id or "")
    # Archive cancels a queued message and restores latestRunId. Only the count keeps the trace.
    _add(reasons, "newer_run", "already_archived" in reasons and ordinal is not None
         and count is not _MISSING and count > int(ordinal.group(1)))
    return reasons


def row_failures(row, run_id, *, alone):
    """Check a listing row. Without a read beside it (`alone`), the row must also show the run state."""
    is_unproven = alone and row["latestRunId"] is None
    required = {"waitingForInput", "pendingBackgroundTasks"} | ({"settled", "status"} if alone else set())
    # A row field that the host did not send is null here, and null is never a value of these fields.
    reasons = _state_failures({name: row[name] for name in observations.ROW_FIELDS if row[name] is not None},
                              required, run_id)
    _add(reasons, "in_other_group", observations.group_id(row) not in (None, layout.BACKGROUND_GROUP["id"]))
    # The row can hide a newer run, so it never proves the archive by itself.
    _add(reasons, "latest_run_unproven", is_unproven)
    return reasons


def _same_path(actual, expected):
    try:
        return normalize_worktree_path(actual) == normalize_worktree_path(expected)
    except ValueError:
        return False


def state_failures(thread, key, run_id, worktree, required=READ_FIELDS):
    """Check one thread read without any task record. `worktree` None leaves out the comparison of its folder."""
    if thread is None:
        return ["incomplete_evidence"]
    reasons = []
    _add(reasons, "thread_mismatch" if thread.get("threadId") else "incomplete_evidence",
         thread.get("threadId") != key[1])
    for code in _state_failures(thread, required, run_id):
        _add(reasons, code)
    if "worktreePath" not in thread:
        _add(reasons, "incomplete_evidence")
    elif worktree is not None:
        _add(reasons, "worktree_mismatch", not _same_path(thread["worktreePath"], worktree))
    return reasons


def lead_failures(thread, row):
    """Check a former lead from its read and its listing row. It need not be settled, as in the retirement."""
    found = state_failures(thread, (layout.LOCAL, row["threadId"]), None, None, READ_FIELDS - {"settled"})
    shown = {name: row[name] for name in observations.ROW_FIELDS if row[name] is not None}
    found += _state_failures(shown, {"waitingForInput", "pendingBackgroundTasks"}, None)
    return [code for code in dict.fromkeys(found) if code != "not_settled"]


def read_failures(thread, key, use):
    intent = use.intent if use else {}
    # An intent without a folder matches no thread, so it stays a mismatch.
    return state_failures(thread, key, intent.get("cleanupRunId"),
                          (intent.get("expectedWorktree") or "") if intent else None)


def named_use(repository, group_id, task_id, thread):
    """The named task and the Worker's key. The key keeps the environment of the cleaned Worker."""
    group = repository.find(group_id)
    if group is None:
        return None, (layout.LOCAL, thread), [] if repository.unreadable else ["unknown_group"]
    for use in repository.uses:
        if use.group is group and use.task_id == task_id:
            keys = [key for key in (use.cleaned, *sorted(use.bindings)) if key[1] == thread]
            if keys:
                return use, keys[0], []
    return None, (layout.LOCAL, thread), ["not_recorded"]


def worker_failures(repository, others, key, use, read, row, missing_row):
    """The complete predicate for one Worker. `missing_row` says why the listing has no usable row."""
    reasons = []
    found = [record_failures(repository, others, key, use), read_failures(read, key, use),
             [missing_row] if missing_row else []]
    if row:
        found.append(row_failures(row, use.intent.get("cleanupRunId") if use else None, alone=False))
    for reason in (reason for group in found for reason in group):
        _add(reasons, reason)
    return reasons


def is_deferred(repository, group_id, task_id):
    """Whether an open cleanup command of this task leaves the archive to the Coordinator."""
    for (group, _command_id), frozen in repository.envelopes.items():
        command, payload = frozen["command"], frozen.get("payload")
        if (group == group_id and command.get("op") == "task.settle" and command.get("taskId") == task_id
                and isinstance(payload, dict) and payload.get("archiveBy") == "lead"):
            return True
    return False


def archive_worker(repository, others, *, group_id, task_id, thread, read, listing_paths):
    use, key, reasons = named_use(repository, group_id, task_id, thread)
    if is_deferred(repository, group_id, task_id):
        reasons.insert(0, "archive_deferred")
    listings = observations.Listings()
    for path in listing_paths:
        listings.add(path, key[0])
    row, code = listings.lookup(key)
    for reason in worker_failures(repository, others, key, use, read, row, code):
        _add(reasons, reason)
    return {"calls": [] if reasons else [layout.organize("archive", thread, key[0])], "reasons": reasons}


def archive_check(thread, environment, before, after):
    """After a successful archive: undo it when a message arrived between the read and the call."""
    reasons = []
    for state in (before, after):
        if state is None or not observations.is_text(state.get("threadId")):
            _add(reasons, "incomplete_evidence")
        elif state["threadId"] != thread:
            _add(reasons, "thread_mismatch")
    if reasons:
        return {"calls": [], "reasons": reasons}
    _add(reasons, "not_archived", after.get("archived") is False)
    numbers = all(type(s.get(n)) is int for s in (before, after) for n in ("runCount", "pendingRequestCount"))
    runs = all(n in s and (s[n] is None or isinstance(s[n], str))
               for s in (before, after) for n in ("latestRunId", "activeRunId"))
    # A thread that was archived before the call was not archived by this turn, so it is never restored.
    _add(reasons, "incomplete_evidence", not numbers or not runs or before.get("archived") is not False
         or not isinstance(after.get("archived"), bool))
    if reasons:
        return {"calls": [], "reasons": reasons}
    if (after["runCount"] != before["runCount"] or after["latestRunId"] != before["latestRunId"]
            or after["activeRunId"] is not None or after["pendingRequestCount"] != 0):
        return {"calls": [layout.organize("unarchive", thread, environment)], "reasons": ["new_run"]}
    return {"calls": [], "reasons": []}
