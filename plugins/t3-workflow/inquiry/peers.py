"""The caller's group, the live leads of other groups, and the probable owner of a resource (`discover`)."""
from communication.contracts import require
from communication.group_store import normalize_target_ref, normalize_worktree_path
from crossrepo import discovery, host
from retirement import gitfacts
from sidebar.layout import LOCAL
from sidebar.records import Index

from . import probe, wire
from .journal import Journal

READ_LIMIT = 300
PROBE_SECONDS = 10


# ---- saved host results ----
def thread_call(thread, save=None, **args):
    return {"tool": "t3_thread_read", "args": {"threadId": thread, **args}, "save": save or f"--read {thread}"}


def evidence_required(needed):
    """`needed` holds (call, subject, reason) for each missing or old result."""
    return {"outcome": "evidence_required", "calls": [call for call, _subject, _reason in needed],
            "missing": [{"subject": subject, "reason": reason} for _call, subject, reason in needed]}


def reads_required(missing):
    return evidence_required([(thread_call(thread), thread, reason) for thread, reason in missing.items()])


# ---- groups and leads ----
def own_group(args):
    """(repository, group) of the caller, who must lead this active group."""
    repository = discovery.load(".", explicit_status=True)
    require(repository.common is not None, "run this command from a checkout of the caller's repository")
    group = repository.find(args.group)
    require(group is not None and group["status"] == "active", "the caller's group does not exist or is closed")
    require(group["leadThreadId"] == args.lead, "the caller does not lead this group")
    return repository, group


def peer(group):
    return {"projectId": group["project"], "groupId": group["groupId"], "leadThreadId": group["leadThreadId"]}


class Neighbours:
    """The listed projects, their repositories and the saved reads of their leads."""

    def __init__(self, args, own, limit):
        self.rows, self.reads = host.projects(args.projects, "--projects"), host.Reads(args.read, limit)
        self.common, self.unchecked = host.inspect(self.rows)
        self.repositories = {own.common: own}

    def load(self, project):
        """The repository of a listed project, or None when it is not listed or no repository."""
        row = next((row for row in self.rows if row["id"] == project), None)
        common = self.common.get(project)
        require(row is None or project in self.common, f"project {project} cannot be read")
        if common and common not in self.repositories:
            self.repositories[common] = discovery.load(row["workspaceRoot"], explicit_status=True)
        return self.repositories.get(common)

    def projects_of(self, repository):
        return [row for row in self.rows if self.common.get(row["id"]) == repository.common]

    def judge(self, repository, group):
        """`discovery.judge` for one lead. A lead in another project is inactive, and a missing link is no obstacle."""
        lead, projects = group["leadThreadId"], [row["id"] for row in self.projects_of(repository)]
        if not self.reads.missing(lead):
            row = self.reads.thread(lead)
            if row and row["projectId"] not in (group["project"], *projects):
                return discovery.INACTIVE, "foreign_project"
        state, reason, _link = discovery.judge(group, Index(self.repositories.values()), self.reads,
                                               [{"projectId": project} for project in projects])
        return (discovery.CANDIDATE, None) if reason == "link" else (state, reason)

    def check(self, named):
        """(call for a missing read, why the named peer is no live lead). Both are None for a live one."""
        repository = self.load(named["projectId"])
        group = repository and repository.find(named["groupId"])
        if group is None or group["status"] != "active":
            return None, "group_closed"
        if peer(group) != named:
            return None, "lead_changed"
        state, reason = self.judge(repository, group)
        return (reads_required({named["leadThreadId"]: reason}), None) if state == discovery.MISSING else (None, reason)


# ---- the tasks behind a resource ----
def worktree_of(use):
    path = use.task.get("worktreePath") or use.intent.get("expectedWorktree")
    return normalize_worktree_path(path) if path else None


def workflow_state(use):
    """The workflow state of a task whose worktree still exists, or None."""
    path = worktree_of(use)
    return gitfacts.workflow_state(path, use.repository.common) if path and gitfacts.git_directory(
        path, use.repository.common) else None


def children_of(state):
    return [row["canonicalWorktreePath"] for row, _kept in gitfacts.child_entries(state and state["ownership"])]


def _holds_simulator(use, udid):
    rows = ((workflow_state(use) or {}).get("ownership") or {}).get("simulators", [])
    return any(str(row.get("udid")).upper() == udid and row.get("hostId") in (None, "", LOCAL) for row in rows)


def locate(resource, repositories, seen):
    """The tasks whose recorded worktree holds the resource, or only the open ones of them."""
    uses = [use for repository in repositories for use in repository.uses]
    if resource["kind"] == wire.SIMULATOR:
        found = [use for use in uses if _holds_simulator(use, resource["id"])]
    else:
        path = resource["id"] if resource["kind"] == wire.LOCKFILE else seen and seen.directory
        found = [use for use in uses if path and worktree_of(use) and any(
            probe.is_inside(path, root) for root in (worktree_of(use), *children_of(workflow_state(use))))]
    return [use for use in found if use.is_open] or found


def registered(resource, repositories, seen):
    """The newest registration that still fits what is visible, or None."""
    rows = filter(None, (Journal(repository.common).owned(resource, seen) for repository in repositories))
    newest = max(rows, key=lambda row: row["registeredAt"], default=None)
    return newest if newest and probe.fits(newest, seen) else None


# ---- discover ----
def _matches(resource, repositories):
    """(tasks, whether a holder is visible) from local evidence."""
    try:
        seen = probe.look(resource, probe.Budget(PROBE_SECONDS), lock=False)
    except (probe.Unverifiable, probe.OutOfTime):
        seen = None
    row = registered(resource, repositories, seen)
    if row:
        return [use for repository in repositories for use in repository.uses
                if (use.group["groupId"], use.task_id) == (row["groupId"], row["taskId"])], True
    # A busy port has a holder, also when another account hides it. A lockfile has one while its process is alive.
    return locate(resource, repositories, seen), bool(
        seen and (seen.holder or resource["kind"] == wire.PORT and seen.state == probe.BUSY))


def _by_evidence(found, group, near):
    """The outcome of tasks that local evidence names."""
    own = next((use for use in found if use.group is group), None)
    if own:
        return {"outcome": "own_group", "taskId": own.task_id}
    owners = {use.group["groupId"]: (use.repository, use.group) for use in found}
    if len(owners) == 1:
        repository, owner = next(iter(owners.values()))
        state, reason = near.judge(repository, owner) if owner["status"] == "active" else (
            discovery.INACTIVE, "group_closed")
        if state in (discovery.INACTIVE, discovery.NO_LEAD):
            return {"outcome": "owner_inactive", "groupId": owner["groupId"], "threadId": owner["leadThreadId"],
                    "reason": reason}
    return _by_leads([pair for pair in owners.values() if pair[1]["status"] == "active"], near, "evidence", [])


def _by_leads(groups, near, match, unchecked):
    states = [(group, *near.judge(repository, group)) for repository, group in groups]
    missing = {group["leadThreadId"]: reason for group, state, reason in states if state == discovery.MISSING}
    if missing:
        return reads_required(missing)
    rows = [{"projectId": group["project"], "groupId": group["groupId"], "threadId": group["leadThreadId"],
             "targetRef": group["targetRef"], "stream": group.get("stream") or "", "link": discovery.lead_link(group)}
            for group, state, _reason in states if state == discovery.CANDIDATE]
    if unchecked:
        return {"outcome": "incomplete", "unchecked": unchecked, "candidates": rows}
    outcome = "none" if not rows else "one" if len(rows) == 1 else "many"
    return {"outcome": outcome, "candidates": rows, **({"match": match} if outcome == "one" else {})}


def _remote(args, rows):
    """The outcome for a target on a linked environment, or None. No remote path is opened."""
    own, linked = host.environment_links(args.environment_links)
    listings = dict(host.assignment(value, "--linked-projects") for value in args.linked_projects)
    if args.environment not in (None, LOCAL, own):
        require(linked is None or args.environment in linked, f"environment {args.environment} is not linked")
        return {"outcome": "remote_only", "environmentId": args.environment}
    if args.target_project is None or any(row["id"] == args.target_project for row in rows):
        return None
    for environment, path in listings.items():
        if any(row["id"] == args.target_project for row in host.projects(path, "--linked-projects")):
            return {"outcome": "remote_only", "environmentId": environment, "projectId": args.target_project}
    raise ValueError(f"unknown project {args.target_project}")


def _searched(args, own, near):
    """(repositories to search, projects that could not be inspected) for the options of the caller."""
    if args.scope:
        return [own], []
    chosen = [row for row in near.rows if args.target_project in (None, row["id"])]
    unchecked = [row for row in near.unchecked if args.target_project in (None, row["projectId"])]
    found = [near.load(row["id"]) for row in chosen if near.common.get(row["id"])]
    if args.target_project and not found:
        # The selected folder is gone or is no repository any more.
        return [], [{"projectId": row["id"], "workspaceRoot": row["workspaceRoot"]} for row in chosen]
    repositories = found if args.target_project else [own, *found]
    return list({repository.common: repository for repository in repositories}.values()), unchecked


def discover(args):
    own, group = own_group(args)
    require(args.target_project or not (args.branch or args.stream), "--branch and --stream need --target-project")
    subject = wire.resource_subject(host.load(args.resource, "--resource")) if args.resource else None
    near = Neighbours(args, own, READ_LIMIT)
    remote = _remote(args, near.rows)
    if remote:
        return remote
    repositories, unchecked = _searched(args, own, near)
    tasks, visible = _matches(subject, repositories) if subject else ([], False)
    if tasks:
        return _by_evidence(tasks, group, near)
    if visible and not unchecked:
        return {"outcome": "none", "holder": "unrecorded", "candidates": []}
    branch = normalize_target_ref(args.branch) if args.branch else None
    groups = [(repository, item) for repository in repositories if not visible
              for item in discovery.active_groups(repository)
              if item is not group and discovery.in_slot(item, branch or item["targetRef"], args.stream)]
    return _by_leads(groups, near, "selected" if args.target_project else "only_peer", unchecked)
