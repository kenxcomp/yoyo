"""Who owns what: the Coordinator's role, its Workers and Dispatchers with proof, and competing claims."""
from dataclasses import dataclass, field

from communication import groups
from communication.group_store import normalize_worktree_path
from sidebar import layout, observations, records

ACTIVE, CLOSED, VERSION1 = "active", "closed", "v1"
OWN_KINDS = {records.LEAD, records.CLOSED_LEAD, records.LEGACY}
# Transports without a flow record whose Worker is in the project of its group.
SAME_PROJECT = ("local-direct-legacy", "non-shared-legacy")


@dataclass
class Item:
    """One task of this Coordinator: a group task or a version 1 record."""
    name: str
    kind: str
    task_id: str
    key: tuple
    worktree: str = None
    flow: dict = field(default_factory=dict)
    use: records.Use = None

    @property
    def group(self):
        return self.use.group if self.use else None

    @property
    def scope_name(self):
        return self.name.partition("/")[0]


@dataclass
class Worker:
    key: tuple
    items: list
    worktree: str = None

    @property
    def subject(self):
        return subject(self.key)


@dataclass
class Dispatcher:
    thread: str
    group_id: str
    active: bool

    @property
    def role(self):
        return "dispatcher" if self.active else "retired_dispatcher"


@dataclass
class Scope:
    thread: str
    status: str = "ok"
    repository: records.Repository = None
    reasons: list = field(default_factory=list)
    groups: list = field(default_factory=list)
    workers: dict = field(default_factory=dict)
    dispatchers: list = field(default_factory=list)
    unbound: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    unproven: list = field(default_factory=list)
    problems: list = field(default_factory=list)   # (code, subject, record, evidence)

    def problem(self, code, name, record, evidence):
        if (code, name) not in {(row[0], row[1]) for row in self.problems}:
            self.problems.append((code, name, record, evidence))

    @property
    def owned_keys(self):
        return {*self.workers, *((layout.LOCAL, d.thread) for d in self.dispatchers), (layout.LOCAL, self.thread)}


def subject(key):
    return key[1] if key[0] == layout.LOCAL else f"{key[0]}/{key[1]}"


def is_active(group):
    return group.get("status", "active") == "active"


def _refused(thread, repository, reason):
    return Scope(thread, "refused", repository, [reason])


def _role_reason(repository, thread):
    """Why this thread cannot retire, or None for a Coordinator."""
    kinds = {role.kind for key, roles in repository.index.roles.items() if key[1] == thread for role in roles}
    if not kinds:
        return "role_unreadable" if repository.unreadable else "unknown_thread"
    if not kinds & OWN_KINDS:
        return "role_unreadable" if repository.unreadable else "not_a_coordinator"
    # A former lead of one group can lead another one. Any background role is a contradiction.
    return "role_conflict" if kinds - records.COORDINATORS else None


def load(cwd, thread):
    repository = records.load_repository(cwd)
    if repository.common is None:
        return _refused(thread, repository, "role_unreadable" if repository.unreadable else "not_a_repository")
    reason = _role_reason(repository, thread)
    if reason:
        return _refused(thread, repository, reason)
    scope = Scope(thread, repository=repository)
    for name, error in repository.unreadable:
        scope.problem("records_unreadable", name, name, error)
    scope.groups = sorted((g for g in repository.groups if g["leadThreadId"] == thread), key=lambda g: g["groupId"])
    items = _items(scope)
    _workers(scope, items)
    for group in scope.groups:
        _dispatchers(scope, group)
    _unproven(scope)
    _orphans(scope)
    _claims(scope)
    scope.reasons = list(dict.fromkeys(row[0] for row in scope.problems))
    scope.status = "blocked" if scope.problems else "ok"
    return scope


def _items(scope):
    items = []
    for use in scope.repository.uses:
        if not any(use.group is group for group in scope.groups):
            continue
        name = f"{use.group['groupId']}/{use.task_id}"
        kind = ACTIVE if is_active(use.group) else CLOSED
        item = Item(name, kind, use.task_id, None, use.intent.get("expectedWorktree") or use.task.get("worktreePath"),
                    use.flow, use)
        keys = sorted(use.threads)
        if len(keys) > 1:
            scope.problem("record_contradiction", name, use.group["groupId"], "the task names more than one Worker")
        elif not keys:
            (scope.rejected if use.task.get("status") == "rejected" else scope.unbound).append(item)
        if keys:
            item.key = keys[0]
            items.append(item)
    for _file, record in scope.repository.flows:
        if record["version"] == 1 and record["coordinator"] == scope.thread:
            item = Item(f"v1/{record['task']}", VERSION1, record["task"], None, record.get("worker"), record)
            if record.get("thread"):
                item.key = (layout.LOCAL, record["thread"])
                items.append(item)
            else:
                scope.unbound.append(item)
    return items


def _same_folder(paths):
    try:
        return len({normalize_worktree_path(path) for path in paths}) <= 1
    except ValueError:
        return False


def _workers(scope, items):
    environments = {}
    for item in sorted(items, key=lambda i: i.name):
        worker = scope.workers.setdefault(item.key, Worker(item.key, []))
        worker.items.append(item)
        environments.setdefault(item.key[1], set()).add(item.key[0])
    for key, worker in scope.workers.items():
        paths = [item.worktree for item in worker.items if item.worktree]
        worker.worktree = paths[0] if paths else None
        if not _same_folder(paths):
            scope.problem("record_contradiction", worker.subject, worker.items[0].name,
                          "the tasks of this Worker name different worktrees")
        if len(environments[key[1]]) > 1:
            scope.problem("record_contradiction", worker.subject, worker.items[0].name,
                          "the tasks of this Worker name different environments")


def _init_targets(group):
    """Targets of the `dispatcher.init` items by epoch."""
    found = {}
    for item in group.get("outbox") or []:
        if item.get("kind") == "dispatcher.init":
            prefix, _, epoch = str(item.get("businessKey")).rpartition(":e")
            if prefix == f"dispatcher.init:{group['groupId']}" and epoch == str(item.get("epoch")):
                found.setdefault(item["epoch"], []).append(item.get("targetThreadId"))
    return found


def _carried_over(group):
    retired = group.get("retiredDispatchers") or []
    return retired[:max(0, len(retired) - group["epoch"] + 1)]


def _dispatchers(scope, group):
    """The active Dispatcher and the last `epoch - 1` retired ones. Only `bind_dispatcher` retires a Dispatcher, and it
    increments `epoch` in the same transaction. Earlier entries were carried over from another group."""
    group_id, retired, inits = group["groupId"], group.get("retiredDispatchers") or [], _init_targets(group)
    count, active = group["epoch"] - 1, group.get("activeDispatcherThreadId")
    known = {d.thread for d in scope.dispatchers}
    if len(retired) < count:
        scope.problem("record_contradiction", f"{group_id}/dispatchers", group_id,
                      "the record has fewer retired Dispatchers than rotations")
        return
    own = retired[len(_carried_over(group)):]
    for epoch, thread in enumerate([*own, *([active] if active else [])], 1):
        if inits.get(epoch) != [thread]:
            scope.problem("record_contradiction", f"{group_id}/dispatchers", group_id,
                          f"the start record of Dispatcher epoch {epoch} is missing or names another thread")
        elif thread not in known:
            known.add(thread)
            scope.dispatchers.append(Dispatcher(thread, group_id, epoch > count))


def _unproven(scope):
    """Bare IDs that an earlier group of the slot left behind. They are listed and never touched."""
    proven = {key[1] for key in scope.owned_keys}
    for group in scope.groups:
        for thread in [*_carried_over(group), *(group.get("historicalExcludedWorkers") or [])]:
            row = {"threadId": thread, "record": group["groupId"], "reason": "unproven_carried_over"}
            if thread and thread not in proven and row not in scope.unproven:
                scope.unproven.append(row)


def _orphans(scope):
    owned_groups = {group["groupId"] for group in scope.groups}
    for record in scope.repository.orphans:
        if record["version"] != 2:
            continue
        group_id = record["groupId"]
        # A record of a group that is gone proves nothing, but it must not name a thread that this run would archive.
        if group_id in owned_groups or (scope.repository.find(group_id) is None
                                        and (layout.LOCAL, record.get("thread")) in scope.owned_keys):
            scope.problem("orphan_record", f"{group_id}/{record['task']}", group_id,
                          "a flow record names this group, but no current task of the group has it")


def _claims(scope):
    """Owned threads that a record of another Coordinator names, or that hold two roles."""
    index, dispatchers = scope.repository.index, {(layout.LOCAL, d.thread) for d in scope.dispatchers}
    for key in sorted(scope.owned_keys):
        name = subject(key)
        for role in index.of(key):
            if role.group is not None and role.group["leadThreadId"] != scope.thread:
                # A former lead and carried-over IDs are history. They prove no owner, so they are no claim either.
                history = (role.kind == records.HISTORICAL or key[1] == scope.thread and role.kind == records.FORMER_LEAD
                           or role.kind == records.RETIRED and key[1] in _carried_over(role.group)
                           and key[1] != role.group.get("activeDispatcherThreadId"))
                if not history:
                    scope.problem("shared_thread", name, role.group["groupId"],
                                  f"the group {role.group['groupId']} of another Coordinator names this thread")
            elif role.kind == records.LEGACY and key[1] != scope.thread:
                scope.problem("shared_thread", name, name, "this thread is itself a version 1 Coordinator")
        for record in scope.repository.orphans:
            if key != (layout.LOCAL, record.get("thread")):
                continue
            if record["version"] == 1 and record["coordinator"] != scope.thread:
                scope.problem("shared_thread", name, f"v1/{record['task']}",
                              "a version 1 record of another Coordinator names this thread")
            elif record["version"] == 2 and (scope.repository.find(record["groupId"]) or {}).get(
                    "leadThreadId", scope.thread) != scope.thread:
                # `_orphans` reports the records of owned and of vanished groups.
                scope.problem("shared_thread", name, f"{record['groupId']}/{record['task']}",
                              "a flow record of another Coordinator's group names this thread")
    for key in sorted(dispatchers & {*scope.workers}):
        scope.problem("record_contradiction", subject(key), subject(key), "the records name it as Dispatcher and Worker")
    for key in sorted(k for k in scope.workers if k[1] == scope.thread):
        scope.problem("record_contradiction", subject(key), subject(key), "the Coordinator is recorded as its own Worker")


def _flow_project(record):
    host = record.get("host") or []
    return host[1] if len(host) > 1 else None


def _item_projects(item):
    """The recorded projects of the Worker of one task. An entry that is no text is unknown."""
    from crossrepo import guard
    if item.kind == VERSION1:
        return [_flow_project(item.flow)]
    mode, group = item.use.entry.get("transportMode"), item.group
    if mode == guard.REMOTE_LEGACY:
        try:
            target = guard.frozen_target(item.use.repository.cwd, group, item.task_id)
        except guard.READ_ERRORS:
            target = None
        return [target and target.get("projectId")]
    if item.key[0] != layout.LOCAL:
        return [None]
    if item.flow:
        return [_flow_project(item.flow), group.get("project")]
    return [group.get("project") if mode in SAME_PROJECT else None]


def recorded_projects(scope):
    """{owned key: the projects that the records name for it}, with None where they do not show one."""
    version1 = [item for worker in scope.workers.values() for item in worker.items if item.kind == VERSION1]
    version1 += [item for item in scope.unbound if item.kind == VERSION1]
    own = [*(group.get("project") for group in scope.groups), *(_flow_project(item.flow) for item in version1)]
    found = {key: own for key in scope.owned_keys}
    found.update({key: [name for item in worker.items for name in _item_projects(item)]
                  for key, worker in scope.workers.items()})
    return {key: set(names) if names and all(map(observations.is_text, names)) else None
            for key, names in found.items()}


def record_digest(group, repository):
    """The digest that `group close --expect-record` compares, built from the records that were already read."""
    return groups.record_content_digest(group, {u.task_id: u.flow for u in repository.uses if u.group is group})
