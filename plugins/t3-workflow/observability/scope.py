"""Read-only proof that one task was launched in one scope of this repository. It never opens a writer."""
from communication import group_store, store as flow_store
from communication.state import project_key
from .report import summarize
from .store import _records, directory

GROUP_PREFIX = "group-"


class Refusal(ValueError):
    """An expected refusal. `code` is stable, and the text names no scope, task or path."""

    def __init__(self, code, text):
        super().__init__(f"{code}: {text}")
        self.code = code


def _named(value):
    return isinstance(value, str) and bool(value.strip())


def _flow_record(repo, scope, task):
    try:
        record = flow_store.read(repo, scope, task)
        if record and (record["project"] != project_key(repo) or
                       record["version"] == 2 and GROUP_PREFIX + record["groupId"] != scope):
            raise ValueError("wrong flow scope")
        return record
    except flow_store.Busy as exc:
        raise Refusal("storage-unavailable", "the flow record is busy, repeat the command") from exc
    except Exception as exc:
        raise Refusal("contradictory-record", "the flow record is unreadable or belongs to another scope") from exc


def _group_task(repo, scope, task):
    """The entry of this task in the validated group record of this scope, or None."""
    try:
        for group in group_store.scan_groups(repo, strict=True):
            tasks = group.get("tasks") or {}
            if group["groupScopeId"] == scope and task in tasks:
                entry = tasks[task]
                # A copied repository keeps the group records of the original one.
                if group.get("projectKey") != project_key(repo):
                    raise ValueError("wrong group project")
                if not isinstance(entry, dict) or entry.get("taskId", task) != task:
                    raise ValueError("wrong group task")
                return entry
        return None
    except Exception as exc:
        raise Refusal("contradictory-record", "a project group record is damaged or belongs to another repository") from exc


def _observed_rows(project, scope, task):
    """Valid rows of this exact task. Each directory from the store root down is checked, and none is created."""
    try:
        with directory(project, scope, task, create=False) as folder:
            return _records(folder)[0]
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise Refusal("storage-unavailable", "the observation store is unsafe or busy") from exc


def verify(repo, project, scope, task, *, grouped=False):
    """Return (evidence, final_gate_observed), or refuse. `grouped` states that the caller named a group."""
    if not _named(scope) or not _named(task):
        raise Refusal("unverified-scope", "name one scope and one task")
    record = _flow_record(repo, scope, task)
    entry = _group_task(repo, scope, task)
    if record and record["version"] != 2 and (grouped or entry is not None):
        raise Refusal("contradictory-record", "a version 1 flow record cannot belong to a project group")
    rows = _observed_rows(project, scope, task)
    observed = summarize(rows)["final_gate"] == "ok"
    if record and _named(record.get("thread")):
        return "flow-record", observed
    if entry is not None and (_named(entry.get("workerThreadId")) or _named(entry.get("remoteThreadId"))):
        return "group-task", observed
    # Only a bound Worker leads to a result or a gate. An unbound flow record says more than such a row.
    if not record and any(row["kind"] in ("result", "gate") for row in rows):
        return "observed-task", observed
    if record or entry is not None or rows:
        raise Refusal("task-without-launch", "no bound Worker is recorded for this task. The `feedback` command "
                      "can record an unverified operator statement")
    raise Refusal("unverified-scope", "no record of this repository names this task in this scope")
