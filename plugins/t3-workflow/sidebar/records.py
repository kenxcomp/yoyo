"""Lock-free Project Group reading, thread roles and the Dispatcher idle check.

The existing readers either take a lock or hide a read error. Here a record is absent, readable or
unreadable, and every unreadable one is kept by file name so that callers can fail closed.
"""
from dataclasses import dataclass, field
from functools import cached_property
import os
from pathlib import Path
import subprocess

from communication import continuation, drift, run_diagnostics
from communication.contracts import digest, require
from communication.group_store import (
    GROUPS_DIR_NAME,
    TERMINAL_COMMAND_STATUSES,
    TERMINAL_DECISION_STATUSES,
    ensure_private_dir,
    load_verified_frozen_command,
    read_private_json,
    validate_group_record,
)
from communication.groups import overlay_v2_task, task_is_open

from . import layout

FLOW_DIR_NAME = "t3-flow-v1"
ADVISORY_DRIFT = ("worktree_probe_error", "stop_breaker_tripped", "stop_breaker_tripped_group",
                  "kenotex_completed_without_report", *run_diagnostics.CODES)

LEAD, CLOSED_LEAD, FORMER_LEAD, LEGACY = "lead", "closed_lead", "former_lead", "legacy_coordinator"
DISPATCHER, RETIRED = "dispatcher", "retired_dispatcher"
WORKER, HISTORICAL, ORPHAN = "worker", "historical_worker", "orphan_worker"
COORDINATORS = frozenset((LEAD, CLOSED_LEAD, FORMER_LEAD, LEGACY))
DISPATCHERS = frozenset((DISPATCHER, RETIRED))
WORKERS = frozenset((WORKER, HISTORICAL))


def error_text(exc):
    # OSError and decoder messages can hold paths or raw input.
    return str(exc) if type(exc) is ValueError else type(exc).__name__


def _present(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def _optional_text(data, *names):
    for name in names:
        require(data.get(name) is None or isinstance(data[name], str), f"invalid {name}")


def _objects(data, name, kind=dict):
    """An optional container whose items are all objects. No writer stores null, so null is damage."""
    if name not in data:
        return kind()
    value = data[name]
    require(isinstance(value, kind), f"invalid {name}")
    require(all(isinstance(x, dict) for x in (value.values() if kind is dict else value)), f"invalid {name}")
    return value


def environment_of(value, own):
    """`local`, an empty value and each name in `own` all mean this machine."""
    return layout.LOCAL if not value or value == layout.LOCAL or value in own else value


def _flow_host(record):
    return (record.get("host") or [None])[0]


def _check_group(data, path):
    validate_group_record(data, expected_path=path)
    require(data.get("status", "active") in ("active", "closed"), "invalid group status")
    _optional_text(data, "activeDispatcherThreadId", "environment")
    for task in _objects(data, "tasks").values():
        _optional_text(task, "workerThreadId", "remoteThreadId", "environmentId", "status", "transportMode")
        for name in ("cleanupIntent", "pendingContinuationCheck"):
            require(task.get(name) is None or isinstance(task[name], dict), f"invalid {name}")
        for row in _objects(task, "supersededReceipts", list):
            require(_is_text(row.get("receiptId")) and _is_text(row.get("contentDigest")), "invalid supersededReceipts")
        _optional_text(task.get("cleanupIntent") or {}, "commandId", "taskId", "workerThreadId",
                       "environmentId", "cleanupRunId", "expectedWorktree")
    for item in [*_objects(data, "commands").values(), *_objects(data, "decisions").values()]:
        _optional_text(item, "status", "taskId", "commandId")
    _objects(data, "outbox", list)
    for lead in _objects(data, "previousLeads", list):
        require(_is_text(lead.get("threadId")), "invalid previousLeads")
    for name in ("retiredDispatchers", "historicalExcludedWorkers"):
        value = data.get(name, [])
        require(isinstance(value, list) and all(x is None or isinstance(x, str) for x in value), f"invalid {name}")


def _check_flow(data, path):
    # The same scope rules as communication/store.py, plus the fields that this package reads.
    require(isinstance(data, dict) and type(data.get("version")) is int and data["version"] in (1, 2),
            "invalid dispatch version")
    require(_is_text(data.get("task")) and _is_text(data.get("coordinator")), "invalid dispatch scope")
    require(path.name == digest([data["coordinator"], data["task"]]) + ".json", "wrong dispatch scope")
    if data["version"] == 2:
        require(_is_text(data.get("groupId")) and data.get("groupScopeId") == data["coordinator"]
                and data.get("writerRole") == "dispatcher", "invalid grouped v2 dispatch scope")
    _optional_text(data, "thread", "run", "worker", "event")
    host = data.get("host")
    require(host is None or isinstance(host, list) and host and (host[0] is None or isinstance(host[0], str)),
            "invalid host")
    require(data.get("command") is None or isinstance(data["command"], dict), "invalid command")
    # The key is removed when the convergence is finished, and `overlay_v2_task` reads null as finished.
    require(isinstance(data.get("pendingGroupConvergence", {}), dict), "invalid pendingGroupConvergence")


def _read_directory(directory, check, *, wanted=lambda name: True, limit=None):
    """Return ([(name, record)], [(name, error)]). A missing directory holds no records. Files after the first
    `limit` ones are one error."""
    records, errors = [], []
    try:
        if not _present(directory):
            return records, errors
        ensure_private_dir(directory)
        names = sorted(n for n in os.listdir(directory) if n.endswith(".json") and wanted(n))
    except Exception as exc:
        return records, [(directory.name, error_text(exc))]
    if limit is not None and len(names) > limit:
        names = names[:limit]
        errors.append((directory.name, "too many records"))
    for name in names:
        path = directory / name
        try:
            data = read_private_json(path)
            check(data, path)
            records.append((name, data))
        except Exception as exc:
            errors.append((name, error_text(exc)))
    return records, errors


@dataclass
class Use:
    """One task of a current group, with its live flow state."""
    repository: "Repository"
    group: dict
    task_id: str
    entry: dict
    flow: dict

    def __post_init__(self):
        # The names of this machine for this task. A flow record of another task says nothing about this Worker.
        own = {self.group.get("environment"), _flow_host(self.flow)}
        self.task = overlay_v2_task(self.entry, self.flow)
        self.intent = self.entry.get("cleanupIntent") or {}
        home = environment_of(self.entry.get("environmentId"), own)
        bound = [(home, self.entry.get("workerThreadId")), (home, self.entry.get("remoteThreadId")),
                 (layout.LOCAL, self.flow.get("thread"))]
        self.bindings = {key for key in bound if key[1]}
        self.cleaned = (environment_of(self.intent.get("environmentId"), own), self.intent.get("workerThreadId"))
        self.threads = self.bindings | ({self.cleaned} if self.cleaned[1] else set())

    @property
    def is_open(self):
        return task_is_open(self.task)

    def leftovers(self):
        """Unfinished work that can remain beside a closed task status. Only an absent marker or its written
        finished value means finished: no command stores an empty marker, so an empty one is damage."""
        found = []
        if self.entry.get("awaitingRemoteRecheck", False) is not False:
            found.append(("remote_recheck", "the remote Worker must be checked again"))
        if "pendingContinuationCheck" in self.entry:
            # communication/reconcile.py removes the key when the check is finished. It writes no finished state.
            state = (self.entry["pendingContinuationCheck"] or {}).get("state")
            found.append(("continuation_check", state if _is_text(state) else "the state is missing or not recognized"))
        if "cleanupIntent" in self.entry and self.intent.get("settled") is not True:
            found.append(("cleanup", "cleanup was requested and is not settled"))
        return found


@dataclass
class Repository:
    cwd: str
    common: Path = None
    groups: list = field(default_factory=list)
    uses: list = field(default_factory=list)
    orphans: list = field(default_factory=list)
    flows: list = field(default_factory=list)
    envelopes: dict = field(default_factory=dict)
    unreadable: list = field(default_factory=list)

    def find(self, group_id):
        return next((g for g in self.groups if g["groupId"] == group_id), None)

    @property
    def environments(self):
        return {g.get("environment") for g in self.groups}

    @property
    def machine_names(self):
        """Every name that any record here has for this machine. Too broad to say where a Worker lives: use it
        only to block."""
        return self.environments | {_flow_host(record) for _name, record in self.flows}

    @cached_property
    def index(self):
        """Roles from this repository alone. Valid once loading has finished."""
        return Index([self])

    @property
    def has_records(self):
        return bool(self.groups or self.flows or self.unreadable)


def open_items(items, terminal):
    # A status that this version does not know counts as open.
    return [(key, item) for key, item in sorted((items or {}).items()) if item.get("status") not in terminal]


def open_commands(group):
    return open_items(group.get("commands"), TERMINAL_COMMAND_STATUSES)


def open_decisions(group):
    return open_items(group.get("decisions"), TERMINAL_DECISION_STATUSES)


def common_directory(cwd):
    """The resolved Git common directory, or None for a folder outside Git."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    proc = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=cwd, capture_output=True, text=True,
                          timeout=30, env={**env, "LC_ALL": "C"})
    if proc.returncode:
        # A linked worktree with a lost repository says "not a git repository: <path>" instead.
        require("not a git repository (or any" in proc.stderr, "git rev-parse failed")
        return None
    return (Path(cwd) / proc.stdout.rstrip("\n")).resolve(strict=True)


def load_repository(cwd, *, limit=None):
    """Read every group, flow record and open command envelope of one repository. `limit` bounds the files that are
    read from each directory; the rest is reported as unreadable."""
    result = Repository(str(cwd))
    try:
        result.common = common_directory(cwd)
    except Exception as exc:
        result.unreadable.append((".", error_text(exc)))
        return result
    if result.common is None:
        return result
    root = result.common / GROUPS_DIR_NAME
    for directory in (root, root / "commands"):
        try:
            if _present(directory):
                ensure_private_dir(directory)
        except Exception as exc:
            result.unreadable.append((directory.name, error_text(exc)))
    groups, errors = _read_directory(root / "groups", _check_group, limit=limit)
    result.unreadable += errors
    for name, group in groups:
        if result.find(group["groupId"]):
            result.unreadable.append((name, "duplicate groupId"))
        else:
            result.groups.append(group)
    result.flows, errors = _read_directory(result.common / FLOW_DIR_NAME, _check_flow, limit=limit)
    result.unreadable += errors
    _join_flows(result)
    for group in result.groups:
        for command_id, command in open_commands(group):
            try:
                frozen = load_verified_frozen_command(cwd, group["groupId"], command_id, command.get("digest"))
                require(frozen["command"].get("groupId") == group["groupId"]
                        and frozen["command"].get("commandId") == command_id, "wrong command scope")
                result.envelopes[group["groupId"], command_id] = frozen
            except Exception as exc:
                result.unreadable.append((f"{group['groupId']}-{command_id}.json", error_text(exc)))
    return result


def _join_flows(repository):
    """Attach each flow record to its current task. The rest are orphans and prove nothing."""
    bound = {}
    for _name, record in repository.flows:
        group = repository.find(record["groupId"]) if record["version"] == 2 else None
        entry = ((group or {}).get("tasks") or {}).get(record["task"])
        if entry and entry.get("transportMode") == "local-v2" and group["groupScopeId"] == record["coordinator"]:
            bound[group["groupId"], record["task"]] = record
        else:
            repository.orphans.append(record)
    for group in repository.groups:
        for task_id, entry in sorted((group.get("tasks") or {}).items()):
            repository.uses.append(Use(repository, group, task_id, entry, bound.get((group["groupId"], task_id), {})))


@dataclass
class Role:
    kind: str
    repository: Repository
    group: dict = None
    use: Use = None


class Index:
    """Recorded roles by (environmentId, threadId) over one or more repositories."""

    def __init__(self, repositories):
        self.roles = {}
        for repository in repositories:
            self._add_repository(repository)

    def _add(self, environment, thread, role):
        if thread:
            self.roles.setdefault((environment, thread), []).append(role)

    def _add_repository(self, repository):
        for group in repository.groups:
            active = group.get("status", "active") == "active"
            self._add(layout.LOCAL, group["leadThreadId"], Role(LEAD if active else CLOSED_LEAD, repository, group))
            for lead in group.get("previousLeads") or []:
                self._add(layout.LOCAL, lead["threadId"], Role(FORMER_LEAD, repository, group))
            self._add(layout.LOCAL, group.get("activeDispatcherThreadId"),
                      Role(DISPATCHER if active else RETIRED, repository, group))
            for thread in group.get("retiredDispatchers") or []:
                self._add(layout.LOCAL, thread, Role(RETIRED, repository, group))
            for thread in group.get("historicalExcludedWorkers") or []:
                self._add(layout.LOCAL, thread, Role(HISTORICAL, repository, group))
        for use in repository.uses:
            for environment, thread in sorted(use.threads):
                self._add(environment, thread, Role(WORKER, repository, use.group, use))
        for record in repository.orphans:
            self._add(layout.LOCAL, record.get("thread"), Role(ORPHAN, repository))
        for _name, record in repository.flows:
            if record["version"] == 1:
                self._add(layout.LOCAL, record["coordinator"], Role(LEGACY, repository))

    def of(self, key, *kinds, group_id=None):
        return [r for r in self.roles.get(key, ()) if (not kinds or r.kind in kinds)
                and (group_id is None or r.group is not None and r.group["groupId"] == group_id)]

    def kinds(self, key):
        return {r.kind for r in self.roles.get(key, ())}

    def conflicting(self, key):
        # An orphan flow record blocks archive only. It never makes a role conflict.
        kinds = self.kinds(key)
        return bool(kinds & COORDINATORS and kinds & (DISPATCHERS | WORKERS))

    def damaged(self, key):
        return any(r.repository.unreadable for r in self.roles.get(key, ()))

    def label(self, key):
        """The one role name of a plan, or None. An active record wins over a retired one of its kind."""
        kinds = self.kinds(key)
        if self.conflicting(key) or kinds & DISPATCHERS and kinds & WORKERS:
            return None
        for kind, name in ((LEAD, "coordinator"), (CLOSED_LEAD, "former_coordinator"),
                           (FORMER_LEAD, "former_coordinator"), (LEGACY, "coordinator"),
                           (DISPATCHER, "dispatcher"), (RETIRED, "retired_dispatcher"),
                           (WORKER, "worker"), (HISTORICAL, "worker"), (ORPHAN, "worker")):
            if kind in kinds:
                return name
        return None


def _receipt_errors(repository, group_id):
    """Unreadable receipts of one group. The file name must match the scope inside."""
    names = {"result": "result", "cont": "continuation", "pub": "pr.published", "cleanup": "cleanup",
             "conflict": None, "late-conflict": None, "standard": None, "wake-ack": None, "kenotex": None}
    prefixes = {f"{kind}-{group_id}-": kind for kind in names}

    def kind_of(name):
        return next((p for p in prefixes if name.startswith(p)), None)

    def check(data, path):
        prefix = kind_of(path.name)
        kind = prefixes[prefix]
        if names[kind]:
            continuation.validate_receipt_shape(data, kind_hint=names[kind])
        require(isinstance(data, dict) and data.get("groupId") == group_id, "wrong receipt scope")
        rest = path.stem[len(prefix):]
        if kind == "cleanup":
            require(rest == data["commandId"], "wrong receipt scope")
        elif kind == "wake-ack":
            require(rest == data.get("receiptId"), "wrong receipt scope")
        else:
            task = data.get("task") if kind == "standard" else data.get("taskId")
            expected = {"result": digest([task])[:12], "standard": digest([task])[:16]}.get(kind, digest(task)[:16])
            require(rest == expected or rest.startswith(expected + "-"), "wrong receipt scope")

    return _read_directory(repository.common / GROUPS_DIR_NAME / "receipts", check,
                           wanted=lambda name: kind_of(name) is not None)[1]


def _drift_work(repository, group, skip_worktree):
    """Blocking drift. New codes block until they are listed as advisory.

    The runtime diagnosis is advisory as a whole, so its process probes would be wasted here.
    """
    try:
        report = drift.compute_group_drift(repository.cwd, group, skip_worktree=skip_worktree,
                                           include_runtime_diagnostics=False)
    except Exception as exc:
        return [("unreadable", "drift", error_text(exc))]
    found = [(item, item.get("role") or "group") for item in report["groupDrifts"]]
    for task_id, result in sorted(report["taskDrifts"].items()):
        found += [(item, task_id) for item in result["drifts"]]
    return [("drift", item["code"], where) for item, where in found if item["code"] not in ADVISORY_DRIFT]


def open_work(repository, group, *, skip_worktree=frozenset()):
    """Everything on disk that must keep a Dispatcher active, as (kind, id, detail). The worktrees of the tasks
    in `skip_worktree` are not read."""
    work = [("unreadable", name, error) for name, error in repository.unreadable]
    if group is None:
        return work
    work += [("command", cid, f"{c.get('op')} is {c.get('status')}") for cid, c in open_commands(group)]
    work += [("decision", did, "waiting for an answer") for did, _ in open_decisions(group)]
    for use in repository.uses:
        if use.group is group:
            if use.is_open:
                work.append(("task", use.task_id, str(use.task.get("status"))))
            work += [(kind, use.task_id, detail) for kind, detail in use.leftovers()]
    for item in group.get("outbox") or []:
        # An acknowledged refresh stays pending until the Dispatcher claims it. A lost epoch or state is open.
        if (item.get("kind") == "dispatcher.refresh" and item.get("epoch") in (None, group["epoch"])
                and item.get("state") not in ("claimed", "superseded")):
            work.append(("refresh", str(item.get("outboxId")), "the refresh is not claimed"))
    receipts = _receipt_errors(repository, group["groupId"])
    work += [("unreadable", name, error) for name, error in receipts]
    if not receipts and not repository.unreadable:
        work += _drift_work(repository, group, skip_worktree)
    return work


def idle(repository, group_id, dispatcher, epoch):
    group = repository.find(group_id)
    work = open_work(repository, group)
    reasons = ["open_work"] if work else []
    if group is None:
        # A damaged group file may be the one that was asked for.
        reasons += [] if repository.unreadable else ["unknown_group"]
    else:
        if group.get("status", "active") != "active":
            reasons.append("group_closed")
        if group.get("activeDispatcherThreadId") != dispatcher:
            reasons.append("not_active_dispatcher")
        if group["epoch"] != epoch:
            reasons.append("stale_epoch")
    return {"settle": not reasons, "openWork": [dict(zip(("kind", "id", "detail"), w)) for w in work],
            "calls": [] if reasons else [layout.settle_self()], "reasons": reasons}
