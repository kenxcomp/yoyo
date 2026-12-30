"""The four gates of a release. `gather` reads local facts, and `evaluate` turns them into one verdict."""
from dataclasses import dataclass, field

from communication import continuation, host_response
from retirement import gitfacts, listings
from retirement.facts import _PR_URL
from retirement.messages import ordinal
from sidebar import archive
from sidebar.layout import LOCAL

from . import peers, probe, wire
from .journal import Journal

IN_USE, RETAINED, NOT_OWNED, DECLINED = "in_use", "idle_retained", "not_owned", "declined"
UNPROVEN = "lifecycle_unproven"
NAMES = ("ownership", "lifecycle", "stale_holder", "bounded")
ACTIVE_LIMIT = 20
WORKER_FIELDS = ("archived", "settled", "status", "latestRunId", "activeRunId", "pendingRequestCount", "runCount")


class Missing(Exception):
    """Host results that a gate needs, as (call, subject, reason)."""


class Stop(Exception):
    """A gate that does not pass. `reason` is the one of a `declined` reply."""

    def __init__(self, status, code, reason=None, **evidence):
        super().__init__(code)
        self.status, self.code, self.evidence = status, code, evidence
        self.reason = reason or code if status == DECLINED else None


@dataclass
class Facts:
    """Everything that the gates look at. Nothing here comes from the message."""
    group: dict
    repository: object
    resource: dict
    checkouts: tuple                # registered worktrees, the main one first
    host: object
    releasable: bool
    seen: probe.Seen = None         # None for a kind without a check
    registration: dict = None       # only when it names a task and fits what is visible
    located: list = field(default_factory=list)     # without such a registration: the tasks whose worktree holds it
    task: object = None             # the task of the registration, when it is one of this group
    state: dict = None              # the workflow state of the task
    others: object = lambda roots: ()               # processes that work in one of these folders


# ---- local facts ----
def _state(use):
    """The workflow state of a task. A damaged one proves nothing, like a missing one."""
    try:
        return peers.workflow_state(use)
    except (ValueError, OSError, RecursionError):
        return None


def gather(repository, group, resource, checkouts, host, budget, releasable=False):
    """Read records and probe the holder. It starts no Git, so it can run under the group locks."""
    facts = Facts(group, repository, resource, checkouts, host, releasable)
    facts.seen = probe.look(resource, budget)
    row = Journal(repository.common).owned(resource, facts.seen)
    if row and row["groupId"] and probe.fits(row, facts.seen):
        facts.registration = row
        facts.task = next((use for use in repository.uses if use.group is group and use.task_id == row["taskId"]), None)
        facts.state = facts.task and _state(facts.task)
    else:
        facts.located = peers.locate(resource, [repository], facts.seen)
    facts.others = lambda roots: probe.others_inside(roots, facts.seen, budget)
    return facts


# ---- gate 1 ----
def _roots(facts):
    """The worktree of the registration, the one of its task and the recorded child worktrees."""
    return [facts.registration["worktree"], peers.worktree_of(facts.task), *peers.children_of(facts.state)]


def _unregistered(facts):
    """What a location or a simulator entry can still say. It never leads to a release."""
    kind, own = facts.resource["kind"], [use for use in facts.located if use.group is facts.group]
    if facts.located and not own:
        raise Stop(NOT_OWNED, "other_group")
    if own:
        known = {"taskId": own[0].task_id, "ownership": "recorded" if kind == wire.SIMULATOR else "located"}
        if own[0].is_open:
            raise Stop(IN_USE, "task_open", **known)
        if archive.cleanup_failures(own[0]):
            raise Stop(RETAINED, "cleanup_unsettled", **known)
        raise Stop(DECLINED, "no_release_adapter" if kind == wire.SIMULATOR else "ownership_unproven")
    if kind in (wire.PORT, wire.SIMULATOR):
        raise Stop(NOT_OWNED, "other_holder")
    raise Stop(DECLINED, "ownership_unproven")


def _ownership(facts):
    seen, row = facts.seen, facts.registration
    if seen and seen.state == probe.FREE:
        raise Stop(NOT_OWNED, "free")
    if facts.resource["kind"] == wire.PORT and not (seen.holder and seen.directory):
        raise Stop(DECLINED, "holder_unverifiable")
    if row is None:
        _unregistered(facts)
    if row["groupId"] != facts.group["groupId"]:
        raise Stop(NOT_OWNED, "other_group")
    if facts.task is None or not peers.worktree_of(facts.task):
        raise Stop(DECLINED, "ownership_contradictory")
    roots, worktree = _roots(facts), row["worktree"]
    claims = [peers.worktree_of(other) for other in facts.repository.uses if other.group is not facts.group]
    claims += [record.get("worker") for record in facts.repository.orphans]
    if (worktree not in facts.checkouts[1:] or not any(probe.is_one(worktree, root) for root in roots[1:])
            or any(probe.is_same(claim, root) for claim in claims for root in roots)):
        raise Stop(DECLINED, "ownership_contradictory")
    return {"taskId": row["taskId"], "worktree": worktree, "holder": seen and seen.holder and seen.holder.shown()}


# ---- gate 2: records ----
def _tasks(facts):
    """Every task of this group that has the worktree of the registered one or one of its child worktrees."""
    roots = _roots(facts)
    return [use for use in facts.repository.uses if use.group is facts.group
            and any(probe.is_same(peers.worktree_of(use), root) for root in roots)]


def _check_records(facts, uses):
    """Running work first, then what is kept, then what is missing."""
    ownership = facts.state["ownership"] if facts.state else {}
    rows = [row for kind in gitfacts.OWNED_KINDS for row in ownership.get(kind, ())]
    if any(use.is_open for use in uses):
        raise Stop(IN_USE, "task_open")
    # The command of a settled cleanup did its work, although nobody may have completed it yet.
    done = {use.intent.get("commandId") for use in uses if use.intent.get("settled") is True}
    reached = {row.code for use in uses for key in use.threads for row in archive.reaching(facts.repository, key)
               if row.code != "open_command" or row.item_id not in done}
    if reached:
        raise Stop(IN_USE, min(reached))
    if any("active" in (row.get("terminalState"), row.get("disposition")) for row in rows):
        raise Stop(IN_USE, "resource_active")
    run = ((facts.state or {}).get("testGate") or {}).get("activeRun")
    if run and facts.seen and any(run.get("pid") == item.pid or run.get("pgid") == item.group
                                  for item in facts.seen.table.values()):
        raise Stop(IN_USE, "test_run_active")
    if facts.registration["lifetime"] == "keep":
        raise Stop(RETAINED, "kept")
    failures = {code for use in uses for code in archive.cleanup_failures(use)}
    if failures - {"binding_mismatch"}:
        raise Stop(RETAINED, "cleanup_unsettled")
    if any(row.get("disposition") in gitfacts.KEPT for row in rows):
        raise Stop(RETAINED, "resource_retained")
    # A run without a process ID can still be alive. A task in another worktree has a workflow state that nobody read.
    if (facts.registration["lifetime"] != "task" or facts.state is None or failures
            or run and not (run.get("pid") and run.get("pgid"))
            or any(peers.worktree_of(use) != peers.worktree_of(facts.task) for use in uses)):
        raise Stop(DECLINED, "records_incomplete", UNPROVEN)


# ---- gate 2: host evidence ----
def _publications(facts, uses):
    """URLs of every recorded pull request."""
    found = [(facts.state.get("crState") or {}).get("prUrl")]
    for source in (source for use in uses for source in (use.flow, use.entry)):
        rows = [source.get("completedPublication"), source.get("reportedPublication"),
                *(source.get("settledPublications") or ())]
        found += [row.get("prUrl") for row in rows if row]
    # For a legacy task the milestone in the group can be the only record.
    found += [row.get("prUrl") for row in (facts.group.get("notifications") or {}).values()
              if row.get("taskId") in {use.task_id for use in uses}]
    named = [_PR_URL.fullmatch(url) if continuation.is_valid_pr_url(url) else None for url in found if url]
    if None in named:
        raise Stop(DECLINED, "pull_request_unknown", UNPROVEN)
    return list(dict.fromkeys(match[1] for match in named))


def _check_state(row, code, *names):
    """Stop unless the read shows these fields. Its thread is already identified."""
    try:
        host_response.header(row, *names)
    except ValueError:
        raise Stop(DECLINED, code, UNPROVEN) from None


def _check_worker(row, cleanup):
    """Whether nothing ran in this Worker after its cleanup run."""
    _check_state(row, "worker_unproven", *WORKER_FIELDS)
    if row["latestRunId"] is None or ordinal(cleanup) is None:
        raise Stop(DECLINED, "worker_unproven", UNPROVEN)
    if row["status"] not in archive.IDLE_STATUSES or row["activeRunId"] or row["pendingRequestCount"]:
        raise Stop(IN_USE, "worker_running")
    if row["latestRunId"] != cleanup or not (row["settled"] or row["archived"]):
        raise Stop(RETAINED, "worker_not_ended")
    # The count is the only trace of a later message that an archive cancelled.
    if row["runCount"] > ordinal(cleanup):
        raise Stop(DECLINED, "worker_message_unseen", UNPROVEN)


def _is_working(row):
    """An unknown state counts as work."""
    return bool(row["status"] not in archive.IDLE_STATUSES or row["waitingForInput"] is not False
                or row["pendingBackgroundTasks"] != [] or row["waits"])


def _family(rows, threads):
    found, size = set(threads), 0
    while size != len(found):
        size = len(found)
        found |= {name for name, row in rows.items() if row["parent"] in found}
    return found


def _check_listings(facts, rows, workers):
    delegates = [row.get("childThreadId") for row in facts.state["ownership"]["allDelegates"]]
    family = [rows[name] for name in _family(rows, {*workers, *filter(None, delegates)}) if name in rows]
    if any(None in (row["status"], row["waitingForInput"], row["pendingBackgroundTasks"]) for row in family) or any(
            name not in rows and not row["archived"] for name, row in workers.items()):
        raise Stop(DECLINED, "listing_incomplete", UNPROVEN)
    if any(map(_is_working, family)):
        raise Stop(IN_USE, "background_work")
    active = sorted(name for name, row in rows.items() if _is_working(row))
    if len(active) > ACTIVE_LIMIT:
        raise Stop(DECLINED, "too_many_threads", UNPROVEN)
    reads = [facts.host.thread(name) for name in active]
    facts.host.settle()
    for read in reads:
        _check_state(read, "thread_unproven", "worktreePath")
    if any(read["worktreePath"] and probe.is_inside(read["worktreePath"], root) for read in reads
           for root in _roots(facts)):
        raise Stop(IN_USE, "thread_in_worktree")


def _check_host(facts, uses):
    cleanups = {thread: use.intent["cleanupRunId"] for use in uses for home, thread in use.bindings if home == LOCAL}
    if len(cleanups) != len(uses):
        raise Stop(DECLINED, "worker_unproven", UNPROVEN)
    workers = {thread: facts.host.thread(thread) for thread in cleanups}
    pulls = [facts.host.pull_request(url) for url in _publications(facts, uses)]
    try:
        rows = facts.host.rows()
    except listings.Incomplete:
        raise Stop(DECLINED, "listing_incomplete", UNPROVEN) from None
    facts.host.settle()
    for thread, row in workers.items():
        _check_worker(row, cleanups[thread])
    if "open" in pulls:
        raise Stop(RETAINED, "pull_request_open")
    if set(pulls) - {"merged", "closed"}:
        raise Stop(DECLINED, "pull_request_unknown", UNPROVEN)
    _check_listings(facts, rows, workers)


def _lifecycle(facts):
    uses = _tasks(facts)
    _check_records(facts, uses)
    if facts.seen is None:
        return None         # Without a release the rest of this gate decides nothing.
    _check_host(facts, uses)
    return {"tasks": [use.task_id for use in uses][:10]}


# ---- gates 3 and 4 ----
def _stale_holder(facts):
    seen, row = facts.seen, facts.registration
    if seen is None:
        return None
    if facts.resource["kind"] == wire.LOCKFILE:
        if seen.holder and seen.holder.shown() != row["holder"]:
            raise Stop(DECLINED, "holder_unverifiable")     # the process ID is in use again
        if seen.holder or seen.locked or seen.clients:
            raise Stop(DECLINED, "holder_not_stale")
    elif seen.clients:
        raise Stop(DECLINED, "holder_has_clients")
    elif seen.holder.terminal or seen.ports != {facts.resource["id"]}:
        raise Stop(DECLINED, "holder_not_stale")
    try:
        found = facts.others(_roots(facts))
    except probe.Unverifiable:
        raise Stop(DECLINED, "worktree_unverifiable") from None
    if found:
        raise Stop(IN_USE, "worktree_in_use", processes=sorted(found)[:10])
    return {}


def _bounded(facts):
    if not facts.releasable:
        raise Stop(DECLINED, "no_release_adapter")
    return {"object": facts.resource}


def evaluate(facts):
    """(status, declined reason, evidence) of the first gate that does not pass. The status is None when all pass.

    Raises `Missing` when a gate needs more host results.
    """
    gates = [{"gate": number, "name": name, "passed": None, "code": None, "evidence": {}}
             for number, name in enumerate(NAMES, 1)]
    known = {"taskId": facts.registration["taskId"], "ownership": "registered"} if facts.registration else {}
    for gate, check in zip(gates, (_ownership, _lifecycle, _stale_holder, _bounded)):
        try:
            found = check(facts)
        except Stop as exc:
            if exc.status == NOT_OWNED:
                return NOT_OWNED, None, {"observed": exc.code}
            gate.update(passed=False, code=exc.code, evidence=exc.evidence)
            more = {} if exc.status == DECLINED else {**known, **exc.evidence, "code": exc.code}
            return exc.status, exc.reason, {**more, "gates": gates}
        gate.update(passed=None if found is None else True, evidence=found or {})
    return None, None, {"gates": gates}
