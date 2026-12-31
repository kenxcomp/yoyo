"""The commands of `scripts/t3-cleanup-targets.py`. Each returns one JSON answer, and a refusal is an answer too."""
import os
from pathlib import Path
from uuid import uuid4

from communication.group_receipts import authoritative_task_binding
from policy import cleanup_preferences as preferences
from retirement import gitfacts, targets
from sidebar import records
from sidebar.layout import LOCAL

from . import choice, claims, entries, execute, facts as local, journal, observe, planning, prompts, remote
from .eligibility import Subject, some
from .entries import Refused
from .reasons import WORKTREE
from .store import Damaged, Store

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/t3-cleanup-targets.py"
KEPT = "keep"


def refused(reason, **fields):
    return {"status": "refused", **fields, "reason": reason}


class Context:
    """One call: the repository of the current folder, its private store, and Git with the network settings of the
    caller."""

    def __init__(self, cwd, network):
        self.cwd, self.network = str(cwd), network
        self.repository = local.Repository.load(cwd)
        self.store = Store(self.repository.common)
        self.book = journal.Journal(self.store)

    @property
    def main(self):
        return self.repository.main

    def worktree(self, path):
        """The resolved path of a registered worktree."""
        place = os.path.realpath(path)
        if place not in self.repository.registered:
            raise Refused("subject_unknown")
        return place

    def new_or_known(self, name, entry, binding, chosen, subject, ignored, *, registration=None):
        """The record of an operation. A first run binds what is there now, unless the entry bound a registration."""
        known = self.book.read(name)
        if known:
            return known
        found, origin = planning.destination(self.network, self.main), None
        if isinstance(found, remote.Destination) and any(chosen["targets"].values()):
            try:
                origin = remote.observe(self.network, self.main, found, [])
            except remote.Unavailable:
                pass        # The first check finds this again and retains the targets.
        bound_registration = local.registration_of(self.repository, subject.path) if registration is None else registration
        return journal.new(name, entry, binding, chosen, subject, main=self.main,
                           registration=bound_registration,
                           ignored=ignored or {"copies": [], "unknown": []}, origin=planning.origin_facts(found, origin))


# ---- the question ----
def prompt(context, workflow, thread, *, group=None, tasks=(), worktree=None):
    if group:
        repository = records.load_repository(context.cwd)
        known = {use.task_id for use in repository.uses if use.group["groupId"] == group}
        if not known.issuperset(tasks):
            return refused("subject_unknown")
        subjects = [f"task:{group}/{task}" for task in dict.fromkeys(tasks)]
    elif worktree:
        subjects = [entries.subject_of(context.worktree(worktree))]
    else:
        subjects = [f"retirement:{thread}"]
    return prompts.ask(context.store, workflow, thread, subjects, preferences.read(choice.project_of(context.cwd)))


# ---- plans ----
def _needed(facts, **fields):
    return {"status": "evidence_needed", "rows": [], **fields, "evidenceNeeded": facts.missing}


def _task(context, group_id, task_id):
    """(group, task use, worktree path, whether it is on this machine and in this repository)."""
    from crossrepo import guard
    repository = records.load_repository(context.cwd)
    use = next((use for use in repository.uses if (use.group["groupId"], use.task_id) == (group_id, task_id)), None)
    if use is None:
        raise Refused("subject_unknown")
    path = authoritative_task_binding(context.cwd, use.group, task_id)[1]
    own = {use.group.get("environment"), (use.flow.get("host") or [None])[0]}
    is_here = (records.environment_of(use.entry.get("environmentId"), own) == LOCAL
               and guard.frozen_target(context.cwd, use.group, task_id) is None)
    return use, path, is_here


def _need_for_task(context, uses, path, target, coordinators=()):
    subject = planning.subject_at(context.repository, path, target)
    found = planning.destination(context.network, context.main)
    return subject, found, planning.need(uses, [subject], found, threads=coordinators)


def plan(context, group_id, task_id, chosen, evidence):
    use, path, is_here = _task(context, group_id, task_id)
    choice.check(context.store, chosen, choice.project_of(context.cwd), f"task:{group_id}/{task_id}", "a new command")
    target_ref = use.group["targetRef"]
    target, flags = target_ref.removeprefix(local.HEADS), chosen["targets"]

    def answer(rows, field=None):
        return {"status": "planned", "rows": rows, "cleanupTargets": field, "evidenceNeeded": []}
    if not is_here:
        return answer(planning.keep_all(Subject(path, None, None, target), "linked_machine",
                                        "its cleanup continues on the other machine or in the other repository"))
    path = path and os.path.realpath(path)
    if path not in context.repository.registered:
        gone = Subject(path, None, None, target)
        rows = planning.keep_all(gone, "ownership_unproven", "the worktree of the task is not registered here")
        if path and not os.path.lexists(path):
            rows[0] = planning.row(WORKTREE, gone, None, KEPT, "already_absent", "the worktree is gone")
        return answer(rows)
    if choice.is_empty(chosen):
        subject = planning.subject_at(context.repository, path, target)
        return answer(planning.keep_all(subject, "not_selected", "not selected"), {**chosen, "identity": None})
    subject, found, need = _need_for_task(context, ("plan",), path, target)

    def owner():
        return claims.running(claims.load(context.cwd), path, task=(group_id, task_id))
    if name := owner():
        return answer(planning.keep_all(subject, "owned_by_workflow", name))
    facts = observe.load(evidence, need)
    if facts.missing:
        return _needed(facts, cleanupTargets=None)
    coordinators = entries.settling(context.main, use.group)
    answers = coordinators.ask(observe.live_thread)
    # These reads can take minutes, and another workflow can start meanwhile.
    if name := owner():
        return answer(planning.keep_all(subject, "owned_by_workflow", name))
    # The Coordinator runs this in its own checkout.
    own = gitfacts.git_line(context.cwd, "rev-parse", "--show-toplevel")
    case = planning.case_of(context.repository, subject, found, facts,
                            protected=(own, *coordinators.judge(path, answers)[0]))
    rows, inventory = planning.rows(case, flags, clears_untracked=True)
    if subject.branch is None and (flags["localBranch"] or flags["remoteBranch"]):
        # The frozen choice cannot name a branch that is not there, so the command goes without targets.
        return answer(planning.keep_all(subject, "ownership_unproven", "the worktree has no branch checked out"))
    if subject.branch != context.repository.registered[path]["branch"]:
        # A paused operation hides the branch, and `group submit` accepts only what the worktree shows. Every row is kept.
        return answer(rows)
    if not local.registration_of(context.repository, path):
        # Without a readable registration `group submit` refuses the payload, while every row is already kept.
        return answer(rows)
    return answer(rows, {**chosen, "identity": {
        "worktreePath": path, "taskBranch": subject.branch, "expectedHeadSha": subject.expected, "targetRef": target_ref,
        "ignored": inventory.shown()}})


def _target_branch(context, path, option):
    """The target branch that the workflow state names, or the option for a worktree without one."""
    if gitfacts.path_class(path, context.repository.common, context.repository.registered) != gitfacts.VALID:
        return option
    state = gitfacts.workflow_state(path, context.repository.common)
    return (state["taskMeta"]["targetBranch"] if state else None) or option


def _standalone_rows(context, path, thread, chosen, evidence, option):
    """(subject, rows, inventory, origin facts, missing evidence) of a directly invoked cleanup."""
    damage = None
    try:
        target = _target_branch(context, path, option)
    except (ValueError, OSError, RecursionError):
        target, damage = None, "the workflow state is not readable"
    target = target and target.removeprefix(local.HEADS)
    coordinators = entries.Standalone(thread, path, context.main).coordinators
    subject, found, need = _need_for_task(context, ("prepare",), path, target, coordinators.evidence)
    bound = planning.origin_facts(found, None)
    kept = None
    if choice.is_empty(chosen):
        kept = "not_selected", "not selected"
    elif owner := claims.running(claims.load(context.cwd), path):
        kept = "owned_by_workflow", owner
    elif damage or target is None:
        kept = "ownership_unproven", damage or "no record names the target branch"
    if kept:
        return subject, planning.keep_all(subject, *kept), local.Inventory(), bound, None
    facts = observe.load(evidence, need)
    if facts.missing:
        return subject, [], None, bound, facts
    protected, silent = coordinators.judge(path, facts.threads)
    case = planning.case_of(context.repository, subject, found, facts, protected=protected,
                            unanswered=some([f"thread {name}" for name in silent]))
    rows, inventory = planning.rows(case, chosen["targets"], clears_untracked=True)
    return subject, rows, inventory, planning.origin_facts(found, facts.origin), None


def prepare(context, path, thread, chosen, evidence, target=None):
    path = context.worktree(path)
    subject_name = entries.subject_of(path)
    blocking = context.book.blocking(path)
    if blocking:
        return refused("operation_open", operationId=blocking["operationId"])
    replaced = context.book.untouched(path)
    choice.check(context.store, chosen, choice.project_of(context.cwd), subject_name, "a new operation", replaced)
    subject, rows, inventory, origin, missing = _standalone_rows(context, path, thread, chosen, evidence, target)
    if missing:
        return _needed(missing)
    name = journal.operation_id(journal.STANDALONE, path, uuid4().hex)
    record = journal.new(name, journal.STANDALONE, {"thread": thread}, chosen, subject, main=context.main,
                         registration=local.registration_of(context.repository, path), ignored=inventory.shown(),
                         origin=origin)
    if chosen["source"] == choice.USER:
        choice.consume(context.store, chosen, subject_name, name, replaced)
    blocking = context.book.prepare(record)
    if blocking:
        return refused("operation_open", operationId=blocking["operationId"])
    needed = [] if choice.is_empty(chosen) else observe.requests(
        execute.need_of(record, entries.standalone(record), context.network))
    return {"status": "prepared", "operationId": name, "rows": rows, "mainRoot": context.main, "argv": [
        "python3", "-B", str(SCRIPT), "run", "--operation", name, "--evidence", "{evidence}"], "evidenceNeeded": needed}


def audited(context, name):
    """Record that the task cleanup of a standalone operation and its final audit have ended. Only then `run` may delete a
    target, whatever the workflow state says."""
    try:
        record, _entry = _by_operation(context, name)
        if record["entry"] != journal.STANDALONE or record["state"] != journal.OPEN:
            raise Refused("operation_unknown")
        if entries.bound_directory(record) is None:
            raise Refused("subject_unknown")
        if not context.book.audit(name):
            raise Refused("operation_unknown")
    except journal.Busy as exc:
        return {"status": "busy", "operationId": name, "reason": exc.reason}
    except Damaged:
        return refused("operation_damaged", operationId=name)
    except Refused as exc:
        return refused(str(exc), operationId=name)
    return {"status": "audited", "operationId": name}


# ---- execution ----
def _by_command(context, group_id, command_id):
    return entries.settlement(context.cwd, group_id, command_id, context.new_or_known)


def _by_operation(context, name):
    """(record, entry) of an operation that a settlement or a standalone cleanup has started."""
    try:
        record = context.book.read(name)
    except Damaged:
        raise Refused("operation_damaged") from None
    if record is None:
        raise Refused("operation_unknown")
    if record["entry"] == journal.RETIREMENT:
        raise Refused("retirement_operation")
    if record["entry"] == journal.STANDALONE:
        return record, entries.standalone(record)
    found = _by_command(context, record["binding"]["groupId"], record["binding"]["commandId"])
    if found is None or found[0]["operationId"] != name:
        raise Refused("operation_damaged")
    return found


def _find(context, *, group=None, command=None, operation=None, retirement=None, action=None):
    try:
        if retirement:
            return targets.operation(context.book, context.repository, context.cwd, retirement, action)
        return _by_operation(context, operation) if operation else _by_command(context, group, command)
    except Damaged:
        raise Refused("operation_damaged") from None


def run(context, evidence, **subject):
    """`subject` names one operation in one of the forms of `_find`."""
    try:
        found = _find(context, **subject)
    except Refused as exc:
        return refused(str(exc), operationId=subject.get("operation"))
    if found is None:
        return {"status": "no_targets", "operationId": None, "rows": []}
    return execute.run(context.book, *found, evidence, context.network)


# ---- evidence ----
def collect(context, evidence, *, group=None, task=None, worktree=None, thread=None, target=None, **subject):
    """Run the local reads for a plan or for an execution. The store stays as it is."""
    if any(subject.values()):
        found = _find(context, group=group, **subject)
        is_needed = found and not choice.is_empty(found[0]["choice"])
        need = execute.need_of(*found, context.network) if is_needed else observe.Need(("run",))
    else:
        required = ()
        if task:
            use, path, is_here = _task(context, group, task)
            target, uses = use.group["targetRef"].removeprefix(local.HEADS), ("plan",)
            path = path and os.path.realpath(path)
            is_needed = is_here and path in context.repository.registered
        else:
            path, uses, is_needed = context.worktree(worktree), ("prepare",), True
            required = entries.Standalone(thread, path, context.main).coordinators.evidence
        need = _need_for_task(context, uses, path, target, required)[2] if is_needed else observe.Need(uses)
    return observe.collect(evidence, need, context.network, context.main)
