"""The cleanup targets of a retirement: their rows in the plan, their one step for each Worker, and its proof.

A plan without a choice never comes here. Nothing in this module deletes a target or writes the journal of the operations:
the action of the step starts the shared executor, and `next` only reads what that has recorded.
"""
from dataclasses import replace
import os
from typing import NamedTuple

from cleanup_targets import choice, claims, facts as local_facts, journal, observe, planning
from cleanup_targets.claims import Coordinators
from cleanup_targets.eligibility import Subject, some
from cleanup_targets.entries import Entry, Refused
from cleanup_targets.facts import GONE, PARTIAL, PRESENT
from cleanup_targets.reasons import TABLE, VOID, WORKTREE, status_of
from cleanup_targets.store import Damaged, Store
from communication.contracts import ROOT, digest
from inquiry import probe
from sidebar import layout

from . import evidence, gitfacts, ledger as ledgers, phases, scope as ownership
from .facts import REMOTE, Local, Unit
from .phases import halt, wait

EXECUTOR = str(ROOT / "scripts/t3-cleanup-targets.py")
STEP = "reclaim-targets"
USES = ("preflight", "confirm")
NOT_CONSENTED = ("detail", "observedSha", "text")   # they can differ between two looks at the same facts


class Option(NamedTuple):
    """The choice file of a command, and Git with the network settings of its caller."""
    path: str
    network: object


class Candidate(NamedTuple):
    """The checkout of one Worker on this machine. `earlier` is the operation that has removed it before."""
    subject: Subject
    registration: str = None
    earlier: dict = None
    failure: str = None


def _is_gone(path, registered):
    return bool(path) and local_facts.is_missing(path) and os.path.realpath(path) not in registered


# ---- earlier operations ----
def _has_ended(common, record):
    """Whether the retirement of this operation can never continue it."""
    try:
        data = ledgers.load(common, record["binding"]["coordinator"])
    except ledgers.Damaged:
        return False
    return data is not None and not (ledgers.is_active(data)
                                     and data["confirmation"]["id"] == record["binding"]["confirmationId"])


def _worktree_row(record):
    return next(row for row in record["targets"] if row["target"] == WORKTREE)


def _has_removed(common, record):
    row = _worktree_row(record)
    if row["status"] == journal.ATTEMPTING:
        # The attempt was written after every check. A settlement or standalone operation can still be resumed.
        return record["entry"] == journal.RETIREMENT and _has_ended(common, record)
    return "acknowledged" in row and row["status"] in (journal.DELETED, "skipped")


def _earlier(book, local, path, thread):
    """The last operation for this Worker that has removed the worktree at `path`, or None. No other fact tells who did."""
    found = [record for _name, record in book.records()
             if record and record["binding"]["thread"] == thread
             and probe.is_same(record["identity"]["worktreePath"], path)
             and _has_removed(local.common, record) and journal.liveness(record) == journal.ENDED
             and local_facts.tree_left(local, path, record["identity"]["registration"]) == GONE]
    return max(found, key=lambda record: record["createdAt"], default=None)


def _attribution(record):
    row = _worktree_row(record)
    return journal.EXECUTOR if row["status"] == journal.DELETED else journal.UNKNOWN


def _reclaimed(book, local):
    """The Workers whose worktree a finished operation has removed, so that nothing is missing there."""
    found = set()
    for key, place in local.places.items():
        if place.kind == gitfacts.MISSING and _is_gone(place.path, local.registered):
            record = _earlier(book, local, os.path.realpath(place.path), key[1])
            if record and record["state"] == journal.FINISHED:
                found.add(ownership.subject(key))
    return frozenset(found)


# ---- planning ----
def _text(row, outcome):
    by = f", removed by {row['attribution']}" if row["attribution"] else ""
    return planning.describe(row, outcome) + by


class Rows:
    """The planned rows of all Workers, in every form that a plan needs."""

    def __init__(self, chosen, rows, bound, missing):
        self.missing, self.bound = missing, bound
        self._rows = [{**row, "text": _text(row, row["disposition"])} for row in rows]
        self.stored = {"choice": chosen, "rows": self._rows}

    @property
    def consent(self):
        """What the user confirms beside the bound facts."""
        return [self.stored["choice"], [{name: value for name, value in row.items() if name not in NOT_CONSENTED}
                                        for row in self._rows]]

    @property
    def planned(self):
        return [row for row in self._rows if row["disposition"] != planning.KEEP]

    @property
    def workers(self):
        return frozenset(row["worker"] for row in self.planned)

    @property
    def kept(self):
        return [{"kind": "cleanup_target", "subject": row.get("path") or row.get("ref") or row["worker"],
                 "reason": row["reason"], "worker": row["worker"], "target": row["target"], "text": row["text"],
                 **({"attribution": row["attribution"]} if row["attribution"] else {})}
                for row in self._rows if row["disposition"] == planning.KEEP]

    @property
    def texts(self):
        """Every row, and every ignored file that the removal of a worktree takes along."""
        found = [row["text"] for row in self._rows]
        for row in self.planned:
            for name in row.get("inventory", {}).get("copies", ()):
                found.append(f"{os.path.join(row['path'], name)}: an ignored copy, deleted with the worktree")
            for name in row.get("inventory", {}).get("unknown", ()):
                found.append(f"{os.path.join(row['path'], name)}: ignored, and the worktree stays while it is there")
        return found


class Selection:
    """The admitted choice of one command. Raises `choice.Refused`."""

    def __init__(self, option, local):
        self.local, self.network = local, option.network
        self.choice = choice.load(option.path, choice.COORDINATOR)
        self.repository = local_facts.Repository.load(local.cwd)
        store = Store(self.repository.common)
        choice.check(store, self.choice, choice.project_of(local.cwd), f"retirement:{local.thread}")
        self.is_empty = choice.is_empty(self.choice)
        self.book = journal.Journal(store)
        local.reclaimed = _reclaimed(self.book, local)
        self.destination = None if self.is_empty else planning.destination(self.network, self.repository.main)
        self.candidates = {key: found for key, place in local.places.items() if (found := self._candidate(key, place))}
        self.coordinators = _others(self.repository.main, local.thread)

    def _candidate(self, key, place):
        """None stands for a checkout that is not here and that no operation has removed."""
        if place.kind == REMOTE or not place.path:
            return None
        path, targets = os.path.realpath(place.path), {name for name in place.targets.values() if name}
        target = next(iter(targets)) if len(targets) == 1 else None
        if path in self.repository.registered:
            try:
                return Candidate(planning.subject_at(self.repository, path, target),
                                 local_facts.registration_of(self.repository, path))
            except (local_facts.Unreadable, gitfacts.GitError) as exc:
                return Candidate(Subject(path, place.branch, None, target), failure=str(exc))
        record = _earlier(self.book, self.repository, path, key[1]) \
            if _is_gone(place.path, self.repository.registered) else None
        if record is None:
            return None
        known = record["identity"]
        # Without the worktree a task outside of a group no longer names its target branch.
        return Candidate(Subject(path, known["taskBranch"], known["expectedHeadSha"],
                                 target if targets else known["targetBranch"]), known["registration"], record)

    def _need(self, retained=frozenset()):
        subjects = [found.subject for key, found in self.candidates.items()
                    if not found.failure and ownership.subject(key) not in retained]
        if self.is_empty or not subjects:
            return observe.Need(USES)
        return planning.need(USES, subjects, self.destination, threads=self.coordinators.evidence)

    def requests(self):
        return observe.requests(self._need())

    def collect(self, directory):
        return observe.collect(directory, self._need(), self.network, self.repository.main, thread=self.local.thread)

    def planner(self, directory):
        """What `plan.Plan` calls with its unit and its decision."""
        def select(unit, decision):
            facts = observe.load(directory, self._need(decision.retained), thread=self.local.thread)
            if facts.missing:
                return Rows(self.choice, [], {}, facts.missing)

            def read(name):
                # A group can start after the collection, and then only the host can tell where its Coordinator works.
                return (True, facts.threads[name]) if name in facts.threads else observe.live_thread(name)
            answers = {} if self.is_empty else self.coordinators.ask(read)
            rows, bound = [], {}
            for view in unit.workers.values():
                found, bound[view.subject] = self._worker(unit, decision, view, facts, answers)
                rows += [{**row, "worker": view.subject} for row in found]
            return Rows(self.choice, rows, bound, [])
        return select

    # ---- one Worker ----
    def _sharing(self, unit, view):
        """The Workers on this machine that name the same worktree or branch, in the order of the plan."""
        def names(other):
            found = self.candidates.get(other.key)
            return other.place.path, found.subject.branch if found else other.place.branch
        path, branch = names(view)
        return [other for other in unit.workers.values() if not other.remote and (
            other is view or path and names(other)[0] and probe.is_same(names(other)[0], path)
            or branch and names(other)[1] == branch)]

    def _kept(self, unit, decision, view, sharing):
        """(code, detail) that keeps all targets of this Worker, whatever Git says about them."""
        if view.remote:
            return "linked_machine", "its cleanup continues on the other machine or in the other repository"
        kept = [other.subject for other in sharing if other.subject in decision.retained]
        if kept:
            return "worker_retained", f"the user keeps {kept[0]}"
        if self.is_empty:
            return "not_selected", TABLE["not_selected"].text
        if sharing[-1] is not view:
            return "owned_by_workflow", f"the rows of {sharing[-1].subject} decide about the same worktree or branch"
        for other in sharing:
            if other.archived and other.uncleaned:
                return "cleanup_unfinished", f"{other.subject} is archived without a proven cleanup"
            if other.archived and not phases.is_archived(unit, other, decision.names):
                return "archive_unproven", f"the archive of {other.subject} is not proven"
        found = self.candidates.get(view.key)
        if found is None:
            return "ownership_unproven", "no finished cleanup of its targets explains why the worktree is not here"
        if found.failure:
            return "evidence_unreadable", found.failure
        if len({name for name in view.place.targets.values() if name}) > 1:
            return "ownership_unproven", "its tasks name several target branches"
        # Another workflow can have started since the unit was read, because the host reads take time.
        owner = claims.running(claims.load(self.repository.main), found.subject.path, coordinator=unit.scope.thread)
        return ("owned_by_workflow", owner) if owner else None

    def _worker(self, unit, decision, view, facts, answers):
        """(the three rows, the facts that they rest on). `answers` are the reads of the other Coordinators."""
        found, sharing = self.candidates.get(view.key), self._sharing(unit, view)
        subject = found.subject if found else Subject(view.place.path, view.place.branch, None, None)
        kept, inventory = self._kept(unit, decision, view, sharing), local_facts.Inventory()
        if kept:
            rows = planning.keep_all(subject, *kept)
            for row in rows:
                if not self.choice["targets"][row["target"]] and kept[0] not in ("linked_machine", "worker_retained"):
                    row.update(reason="not_selected", detail=TABLE["not_selected"].text)
        else:
            own = (unit.coordinator or {}).get("worktreePath") or self.repository.main
            protected, silent = ((), ()) if found.earlier else self.coordinators.judge(subject.path, answers)
            rows, inventory = planning.rows(planning.case_of(
                self.repository, subject, self.destination, facts, protected=(own, *protected),
                unanswered=some([f"thread {name}" for name in silent]),
                tree=GONE if found.earlier else PRESENT), self.choice["targets"], clears_untracked=False)
        rows = [{**row, "attribution": None} for row in rows]
        is_untouched = kept and kept[0] in ("linked_machine", "worker_retained")
        if not is_untouched and _is_gone(view.place.path, self.repository.registered):
            rows[0].update(reason="already_absent", detail="the worktree is gone",
                           attribution=_attribution(found.earlier) if found else None)
        return rows, {
            "worktreePath": subject.path, "registration": found and found.registration, "taskBranch": subject.branch,
            "expectedHeadSha": subject.expected, "targetBranch": subject.target,
            "origin": planning.origin_facts(self.destination, facts.origin),
            "onOrigin": bool(subject.expected) and rows[-1]["observedSha"] == subject.expected,
            "ignored": inventory.shown(), "earlier": found.earlier["operationId"] if found and found.earlier else None,
            "workers": [other.subject for other in sharing] or [view.subject]}


def _others(main, thread):
    """The Coordinators beside the one of this retirement, whose own checkout is bound."""
    return Coordinators(main, without=thread, is_required=True)


# ---- the step ----
def _operation(data, worker):
    """The ID of the operation of one Worker. A repeated action of the same confirmation finds the same one."""
    return journal.operation_id(journal.RETIREMENT, data["confirmation"]["id"], worker,
                                digest(data["plan"]["facts"]["targets"][worker]))


class Progress:
    """How far the targets of a confirmed plan are. Everything stays empty for a plan without them."""

    def __init__(self, local, data):
        self.local, self.data, self.plan = local, data, data["plan"].get("targets")
        self.bound = data["plan"]["facts"]["targets"] if self.plan else {}
        self.rows = self.plan["rows"] if self.plan else []
        self.book, self._reclaimed = journal.Journal(Store(local.common)), set()
        if self.plan:
            local.reclaimed = _reclaimed(self.book, local)
            for worker in filter(self._planned, self.bound):
                self._explain(worker, self.bound[worker])

    def _explain(self, worker, bound):
        """Take what the step of this Worker has done to its worktree as a result of the plan.

        A folder that Git could not delete completely is no worktree any more. For this run it is as good as gone, and only
        a new preflight reports it. So this has to happen before the unit is read."""
        record, path = self._record(worker), bound["worktreePath"]
        row = _worktree_row(record) if record else {}
        if "acknowledged" not in row:
            return
        left = local_facts.tree_left(self.local, path, bound["registration"])
        if left == GONE:
            self._reclaimed.update(bound["workers"])
        elif left == PARTIAL and (row["status"] == journal.ATTEMPTING or row["reason"] == "removal_incomplete"):
            # The executor can have ended before it has recorded what is left. Its next run does that.
            for key, place in self.local.places.items():
                if ownership.subject(key) in bound["workers"] and probe.is_same(place.path, path):
                    self.local.places[key] = replace(place, kind=gitfacts.MISSING, state=None, error=None)
                    self._reclaimed.add(ownership.subject(key))

    def _planned(self, worker):
        return [row for row in self.rows if row["worker"] == worker and row["disposition"] != planning.KEEP]

    def _record(self, worker):
        """The operation, or None before its first run. A damaged one proves nothing."""
        try:
            return self.book.read(_operation(self.data, worker))
        except Damaged:
            return None

    @property
    def open(self):
        """The Workers whose step is left."""
        found = set()
        for worker in {row["worker"] for row in self.rows if row["disposition"] != planning.KEEP}:
            record = self._record(worker)
            if record is None or record["state"] != journal.FINISHED:
                found.add(worker)
        return found

    def is_finished(self, worker):
        """Whether the outstanding step is done. Halts when a changed fact has kept a target."""
        record = self._record(worker)
        if record is None:
            return False
        if record["state"] != journal.FINISHED:
            if journal.liveness(record) != journal.ENDED:
                raise wait("cleanup_running", worker, "The program that deletes its targets has not ended.")
            return False
        planned = {row["target"] for row in self._planned(worker)}
        reasons = [row["reason"] for row in record["targets"] if row["target"] in planned
                   and row["status"] == "retained" and TABLE[row["reason"]].transition == VOID]
        if reasons:
            raise halt("confirmation_void", worker,
                       changes=[{"subject": worker, "field": reason} for reason in dict.fromkeys(reasons)])
        return True

    @property
    def reclaimed(self):
        """The Workers whose worktree this confirmation has removed, completely or in part, which explains every fact that
        went with it."""
        return frozenset(self._reclaimed)

    def action(self, unit, step):
        accepted, workers = self.data["plan"]["accepted"], self.bound[step.subject]["workers"]
        for view in (view for view in unit.workers.values() if view.subject in workers):
            if not phases.is_archived(unit, view, accepted):
                raise halt("archive_unproven", view.subject, "Its targets are deleted only after its proven archive.")
        name = phases.action_id(self.data["confirmation"], step.step, step.subject, self.data["revision"])
        argv = ["python3", "-B", EXECUTOR, "run", "--retirement", unit.scope.thread, "--action", name,
                "--evidence", "{evidence}"]
        return phases._command(step, argv, {"operationId": _operation(self.data, step.subject)})

    def summary(self):
        """One row for each target with its last state, or None for a plan without targets."""
        if self.plan is None:
            return None
        found = []
        for row in self.rows:
            last = {**row, "status": status_of(row["reason"])} if row["disposition"] == planning.KEEP else next(
                item for item in journal.shown(self._record(row["worker"])) if item["target"] == row["target"])
            place = "path" if row["target"] == WORKTREE else "ref"
            found.append({"worker": row["worker"], "target": row["target"], place: row[place], "status": last["status"],
                          "reason": last["reason"], "attribution": last["attribution"],
                          "text": _text({**row, **last}, last["status"])})
        return found


# ---- the executor ----
def _outstanding(common, thread, action):
    """The ledger whose outstanding action is this one."""
    try:
        data = ledgers.load(common, thread)
    except ledgers.Damaged:
        data = None
    step = data["outstanding"] if ledgers.is_active(data) else None
    if not step or step["step"] != STEP or step["id"] != action:
        raise Refused("action_not_outstanding")
    return data


class RetirementEntry(Entry):
    """The targets of one Worker in a confirmed retirement. Its ledger says what is allowed, and only while it waits for
    exactly this action."""

    def __init__(self, cwd, common, thread, action, data):
        self.cwd, self.common, self.thread, self.action, self.data = cwd, common, thread, action, data
        self.bound = data["plan"]["facts"]["targets"][data["outstanding"]["subject"]]
        self.threads = tuple(self.bound["workers"])
        self.exempt = {"coordinator": thread}
        self.protected = tuple(row["subject"] for row in data["plan"]["stays"] if row["kind"] == "checkout")
        self.coordinators = Coordinators(cwd, also=thread, is_required=True)

    def fence(self):
        _outstanding(self.common, self.thread, self.action)

    def prove(self, found, threads):
        """The archive predicate of `next`, with the threads read again."""
        gone = [name for name in self.threads if not (threads[name] and threads[name]["archived"])]
        if gone:
            found.add("archive_unproven", f"{gone[0]} is not archived")
            return
        seen = evidence.Evidence()
        seen.results = {("thread", layout.LOCAL, name): threads[name] for name in self.threads}
        here = Local(self.cwd, self.thread)
        Progress(here, self.data)       # The proof of a direct Worker holds only when `here` explains its worktree.
        unit = Unit(here, seen, self.data["proofs"])
        views = {view.subject: view for view in unit.workers.values()}
        for name in self.threads:
            if name not in views or not phases.is_archived(unit, views[name], self.data["plan"]["accepted"]):
                found.add("archive_unproven", f"the archive of {name} is not proven any more")

    def absent(self, _target):
        return "confirmed_facts_changed", "it was gone before this step has started"

    def prove_absence(self, found):
        if not self.bound["earlier"]:
            found.add("ownership_unproven", "no finished cleanup explains why the worktree is gone")


def operation(book, repository, cwd, thread, action):
    """(record, entry) of the outstanding step. A first run takes everything from the confirmed plan."""
    data = _outstanding(repository.common, thread, action)
    worker, plan = data["outstanding"]["subject"], data["plan"]
    entry, name = RetirementEntry(cwd, repository.common, thread, action, data), _operation(data, worker)
    record = book.read(name)
    if record is None:
        bound = entry.bound
        origin = bound["origin"] and {**bound["origin"], "onOrigin": bound["onOrigin"]}
        record = journal.new(
            name, journal.RETIREMENT, {"coordinator": thread, "confirmationId": data["confirmation"]["id"],
                                       "thread": worker},
            plan["targets"]["choice"],
            Subject(bound["worktreePath"], bound["taskBranch"], bound["expectedHeadSha"], bound["targetBranch"]),
            main=repository.main, registration=bound["registration"], ignored=bound["ignored"], origin=origin)
        for row in plan["targets"]["rows"]:
            if row["worker"] == worker and row["disposition"] == planning.KEEP:
                journal.finish_row(record, row["target"], row["reason"], row["detail"], observed=row["observedSha"],
                                   attribution=row["attribution"])
    return record, entry
