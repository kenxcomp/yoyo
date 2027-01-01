"""The only code that deletes a selected target. One set of checks and one order of records serve all three entries.

For each target: every check, the durable `attempting`, the Git command, its recorded success, the read back, and the durable
terminal row. Only then the next target starts, so a run that ends anywhere can be continued.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import time

from inquiry import probe
from policy.cleanup_preferences import TARGETS
from retirement import gitfacts

from . import claims, facts as local, journal, mutations, observe, planning, remote, usage
from .eligibility import Case, Subject, examine, guard, some
from .entries import CLEANED, Refused
from .facts import GONE, PARTIAL, PRESENT
from .journal import ATTEMPTING, DELETED, EXECUTOR, TERMINAL, UNKNOWN
from .reasons import ALL, LOCAL_BRANCH, REMOTE_BRANCH, TABLE, WORKTREE, Findings
from .store import Damaged

COLLECTIONS = 2
FRESH_SECONDS = 5.0
FRESH_WAVES = 2
STALE_REF = "a later git fetch --prune removes the tracking ref of origin"


class _Aged(Exception):
    """Live observations could not complete within FRESH_SECONDS; leave pending for retry."""


class _Run:
    def __init__(self, book, record, entry, directory, network):
        self.book, self.record, self.entry, self.network = book, record, entry, network
        self.directory, self.facts = directory, None
        identity = record["identity"]
        self.main, self.path, self.branch = identity["mainRoot"], identity["worktreePath"], identity["taskBranch"]
        self.expected = identity["expectedHeadSha"]
        self.subject = Subject(self.path, self.branch, self.expected, identity["targetBranch"])

    # ---- records ----
    def _row(self, target):
        return next(row for row in self.record["targets"] if row["target"] == target)

    def _finish(self, target, code, detail, **fields):
        journal.finish_row(self.record, target, code, detail, **fields)
        self.book.save(self.record)

    def _deleted(self, target, detail):
        self._finish(target, None, detail, status=DELETED, attribution=EXECUTOR)

    def _vanished(self, target):
        """Gone after an attempt whose success nobody has recorded."""
        self._finish(target, "already_absent", "it is gone after an attempt without a recorded success",
                     attribution=UNKNOWN)

    # ---- what is there now ----
    def _tree(self):
        return tree_of(self.record["identity"])

    def _bound(self):
        return {"registration": self.record["identity"]["registration"], "ignored": self.record["ignored"],
                "origin": self.record["origin"]}

    def _probe(self):
        """(destination, observation of origin), each possibly a failure."""
        found = planning.destination(self.network, self.main)
        if not isinstance(found, remote.Destination):
            return found, None
        try:
            names = [name for name in (self.branch, self.subject.target) if name]
            return found, remote.observe(self.network, self.main, found, names)
        except remote.Unavailable as exc:
            return found, exc

    def _is_bound(self, destination):
        bound = self.record["origin"]
        return (isinstance(destination, remote.Destination) and bound is not None
                and (bound["destination"], bound["routing"]) == (destination.digest, destination.routing))

    # ---- after an attempt ----
    def _read_back(self, target, *, tried):
        """Write the terminal row that the state of an attempted target proves. False leaves an unchanged one to a new
        attempt, which only a run that has not `tried` yet may make."""
        done = self._row(target).get("acknowledged") is True
        return {WORKTREE: self._read_worktree, LOCAL_BRANCH: self._read_local,
                REMOTE_BRANCH: self._read_remote}[target](done, tried)

    def _gone(self, target, done, detail):
        if done:
            self._deleted(target, detail)
        else:
            self._vanished(target)
        return True

    def _read_worktree(self, done, tried):
        state, bound = self._tree(), self.record["identity"]["registration"]
        if state == GONE:
            return self._gone(WORKTREE, done, "the folder and its registration are gone")
        if state == PRESENT and (done or local.registration_of(local.Repository.load(self.main), self.path) not in (
                None, bound)):
            self._finish(WORKTREE, "confirmed_facts_changed", "the worktree was added again after the attempt")
        elif state == PARTIAL:
            self._finish(WORKTREE, "removal_incomplete", f"only a part of {self.path} or its registration is left")
        elif tried:
            self._finish(WORKTREE, "removal_incomplete", "Git refused to remove the worktree")
        else:
            return False
        return True

    def _read_local(self, done, tried):
        found = local.tip(self.main, self.branch)
        if local.is_symbolic(self.main, self.branch):
            self._finish(LOCAL_BRANCH, "ownership_unproven", "the branch is a symbolic ref now")
        elif found is None:
            return self._gone(LOCAL_BRANCH, done, "the ref is gone")
        elif found != self.expected:
            self._finish(LOCAL_BRANCH, "local_tip_moved", f"the branch is at {found[:12]} now", observed=found)
        elif done:
            self._finish(LOCAL_BRANCH, "confirmed_facts_changed", "the branch was created again", observed=found)
        elif tried:
            self._finish(LOCAL_BRANCH, "removal_incomplete", "Git refused to delete the ref", observed=found)
        else:
            return False
        return True

    def _read_remote(self, done, tried):
        destination, origin = self._probe()
        if not self._is_bound(destination):
            self._finish(REMOTE_BRANCH, "confirmed_facts_changed", "origin is configured in another way since the attempt")
            return True
        if not isinstance(origin, remote.Origin):
            said = "Git reported the deletion, but" if done else "after the attempt"
            self._finish(REMOTE_BRANCH, "remote_unreachable", f"{said} origin gives no answer")
            return True
        found = origin.tip(self.branch)
        if found is None:
            return self._gone(REMOTE_BRANCH, done, f"origin has no such branch any more, and {STALE_REF}")
        if found != self.expected:
            self._finish(REMOTE_BRANCH, "remote_tip_moved", f"origin has {found[:12]} now", observed=found)
        elif done:
            self._finish(REMOTE_BRANCH, "confirmed_facts_changed", "the branch was created again", observed=found)
        elif tried:
            self._finish(REMOTE_BRANCH, "remote_rejected", "origin still has the branch after the push", observed=found)
        else:
            return False
        return True

    # ---- before an attempt ----
    def _absent(self, target):
        """Write the row of a target that is gone without an attempt of this operation."""
        if target == REMOTE_BRANCH:
            if self.record["origin"] is not None or planning.destination(self.network, self.main) is not None:
                return False
            self._finish(target, "no_origin", TABLE["no_origin"].text)
            return True
        if self._tree() != GONE if target == WORKTREE else local.has_ref(self.main, self.branch):
            return False
        self._finish(target, *self.entry.absent(target))
        return True

    def _absent_on_origin(self):
        """Write the row of a branch that the bound origin does not have."""
        if not self._lacks_branch(*self._probe()):
            return False
        self._finish(REMOTE_BRANCH, "already_absent", f"origin has no such branch. If there is one, {STALE_REF}")
        return True

    def _lacks_branch(self, destination, origin):
        return self._is_bound(destination) and isinstance(origin, remote.Origin) and origin.tip(self.branch) is None

    def _shared(self):
        """The reason of an earlier target that retains this one too."""
        for row in self.record["targets"]:
            if row["status"] == "retained" and TABLE[row["reason"]].veto == ALL:
                return row["reason"], row["detail"]
        return None

    def _missing(self):
        """The requests for evidence that is still needed, or None when the checks can go on."""
        if self.facts:
            return None
        need = need_of(self.record, self.entry, self.network)
        facts = observe.load(self.directory, need)
        if facts.missing:
            seen = self.record["collections"]
            if facts.collection and facts.collection not in seen:
                self.record["collections"] = [*seen, facts.collection]
                self.book.save(self.record)
            if len(self.record["collections"]) < COLLECTIONS:
                return facts.missing
        self.facts, self.need = facts, need
        return None

    def _unanswered(self):
        return some([f"{kind} {name}" for kind, name in self.facts.unknown(self.need)])

    def _thread(self, name):
        """(whether the thread is known, the thread), read again when the host answers."""
        is_known, thread = observe.live_thread(name)
        return (True, thread) if is_known else (name in self.facts.threads, self.facts.threads.get(name))

    def _owner(self, found):
        owner = claims.running(claims.load(self.main), self.path, **self.entry.exempt)
        if owner:
            found.add("owned_by_workflow", owner)

    def _resources(self, found, common):
        opened = local.registered_resources(common, self.path)
        if opened:
            found.add("resource_open", some(opened))

    def _workflow(self, found, repository):
        """What the checkout itself says about the steps before the deletion."""
        path, common = self.path, repository.common
        state = gitfacts.workflow_state(path, common)
        if state:
            if state["stage"] != CLEANED:
                found.add("cleanup_unfinished", f"the stage of the workflow is {state['stage']}")
            for reason in gitfacts.stage_gate(path)[:1]:
                found.add("cleanup_unfinished", reason)
            left = gitfacts.leftovers(path, self.branch, gitfacts.read_tree(path, common, repository.registered, state))
            if left:
                found.add("resource_open", some(left))

    def _observe_wave(self, need_coordinators):
        """Run origin probe, entry.threads, and all active Coordinator reads concurrently, stamping each answer."""
        def read_probe():
            return self._probe(), time.monotonic()

        def read_threads():
            return {name: thread for name in self.entry.threads
                    for is_known, thread in [self._thread(name)] if is_known}

        coord_times = {}

        def read_coordinators():
            return self.entry.coordinators.ask(self._thread, timestamps=coord_times) if need_coordinators else {}

        with ThreadPoolExecutor(max_workers=3) as pool:
            probe_future = pool.submit(read_probe)
            threads_future = pool.submit(read_threads)
            coords_future = pool.submit(read_coordinators)
            (destination, origin), t_probe = probe_future.result()
            threads = threads_future.result()
            answers = coords_future.result()
        return destination, origin, t_probe, threads, answers, coord_times

    def _examine(self, target):
        """(findings and observed commits, how much of the checkout is left, destination, observation of origin).

        Phase 1 runs potentially slow local prerequisite checks (including process-exit wait) first so waiting
        for a lingering process does not age out the live origin/Coordinator observation wave.
        Phase 2 then executes one concurrent observation wave (origin + entry threads + per-read-stamped
        Coordinators), revalidates local prerequisites (resources, workflow state, and active processes)
        against the fresh checkout state, and verifies per-observation freshness directly before returning to _attempt.
        """
        deadline, attempted = time.monotonic() + self.entry.wait_seconds, "acknowledged" in self._row(WORKTREE)
        for _cycle in range(FRESH_WAVES + 1):
            # Phase 1: wait out any lingering process before starting the final live wave.
            pre_found = Findings()
            pre_repo, pre_state = local.Repository.load(self.main), self._tree()
            if pre_state == PARTIAL and not attempted:
                pre_state = PRESENT
            if pre_state != GONE:
                guard(pre_found, lambda: self._resources(pre_found, pre_repo.common))
            if pre_state == PRESENT:
                guard(pre_found, lambda: self._workflow(pre_found, pre_repo))
                if not pre_found.of(target) and self._is_free(pre_found, deadline) is None:
                    # A process exited after waiting; re-verify slow local checks before the final wave.
                    continue

            # Phase 2: concurrent final wave + fresh local-prerequisite revalidation directly before mutation.
            recheck = False
            for _wave in range(FRESH_WAVES):
                destination, origin, t_probe, threads, answers, coord_times = self._observe_wave(
                    self._tree() != GONE)
                repository, state = local.Repository.load(self.main), self._tree()
                if state == PARTIAL and not attempted:
                    # A part of a checkout tells nothing. Only the checks before an attempt can speak for it.
                    state = PRESENT
                protected, silent = self.entry.coordinators.judge(self.path, answers) if state != GONE else ((), ())
                result = examine(Case(repository, self.subject, destination, origin,
                                      self.facts.pull_requests.get(self.branch), (*self.entry.protected, *protected),
                                      self._bound(), state))
                found = result.findings
                if silent:
                    found.add("evidence_unreadable", f"no usable answer for the Coordinator {some(silent)}")
                guard(found, lambda: self.entry.prove(found, threads))
                if state != GONE:
                    guard(found, lambda: self._owner(found))
                    guard(found, lambda: self._resources(found, repository.common))
                if state == PRESENT:
                    guard(found, lambda: self._workflow(found, repository))
                    guard(found, lambda: self._used_by_threads(found, threads))
                elif state == GONE and not attempted:
                    self.entry.prove_absence(found)
                if self.record["entry"] == journal.STANDALONE and not self.record.get("auditedAt"):
                    # The claim lets a state pass that contradicts the end of the cleanup, and it can change since then.
                    found.add("cleanup_unfinished", "no audit of this operation proves the end of the task cleanup")
                if state == PRESENT and not found.of(target) and self._is_free(found, deadline) is None:
                    # A process entered during the wave and exited after waiting; start a fresh cycle.
                    recheck = True
                    break
                if found.of(target):
                    return result, state, destination, origin
                eval_now = time.monotonic()
                probe_aged = isinstance(origin, remote.Origin) and eval_now - t_probe > FRESH_SECONDS
                coord_aged = state != GONE and any(
                    eval_now - ts > FRESH_SECONDS for name, ts in coord_times.items() if name in answers)
                if not probe_aged and not coord_aged:
                    return result, state, destination, origin
            if not recheck:
                raise _Aged()
        raise _Aged()

    def _used_by_threads(self, found, threads):
        names = usage.threads(self.path, {name: self.facts.threads[name] for name in self.facts.active
                                          if name not in (self.entry.threads if self.entry.is_own else ())})
        if names:
            found.add("worktree_in_use", f"the active thread {some(names)}")

    def _is_free(self, found, deadline):
        """True without a process inside, and False with a finding. None means that the wait was long enough to make the
        checks before it old."""
        answer = [False]

        def look():
            if not usage.processes(self.path, exempt_self=self.entry.is_own):
                answer[0] = True
                return
            names = usage.processes(self.path, exempt_self=self.entry.is_own, deadline=deadline)
            if names:
                found.add("worktree_in_use", some(names))
            else:
                answer[0] = None
        guard(found, look)
        return answer[0]

    def _take(self, target):
        result, tree, destination, origin = self._examine(target)
        observed = result.observed[target]
        reason = result.findings.of(target)
        if target == REMOTE_BRANCH and self._lacks_branch(destination, origin):
            # Somebody has deleted it since the probe before the checks, so nothing is left to keep.
            self._finish(target, "already_absent", "origin has no such branch any more")
        elif reason:
            self._finish(target, *reason, observed=observed)
        elif target == LOCAL_BRANCH and tree != GONE:
            self._finish(target, "worktree_retained", TABLE["worktree_retained"].text, observed=observed)
        elif target == REMOTE_BRANCH and planning.destination(self.network, self.main) != destination:
            self._finish(target, "confirmed_facts_changed", "origin was configured in another way during the checks")
        else:
            self._attempt(target, observed, destination)

    def _attempt(self, target, observed, destination):
        self.entry.fence()
        row = self._row(target)
        row.update(status=ATTEMPTING, observedSha=observed, acknowledged=False)
        try:
            self.book.save(self.record)
        except (OSError, ValueError):
            # No Git command has started. Without a record of the attempt none may.
            del row["acknowledged"]
            self._finish(target, "evidence_unreadable", "the attempt could not be recorded, so nothing was deleted",
                         observed=observed)
            return
        options = {}
        if target == WORKTREE:
            argv = mutations.remove_worktree(self.main, self.path)
        elif target == LOCAL_BRANCH:
            argv = mutations.delete_branch(self.main, self.branch, self.expected)
        else:
            argv = remote.delete_command(self.main, destination, self.branch, self.expected)
            options = {"environment": self.network.environment, "seconds": mutations.PUSH_SECONDS}
        code = mutations.run(argv, register=self._register, **options)
        row["acknowledged"], self.record["child"] = code == 0, None
        self.book.save(self.record)
        self._read_back(target, tried=True)

    def _register(self, child):
        self.record["child"] = child
        self.book.save(self.record)

    # ---- all targets ----
    def _is_selected(self, target):
        return self.record["choice"]["targets"][target] and (target == WORKTREE or self.branch is not None)

    def all(self):
        """The requests that are missing, or an empty list once every row is terminal."""
        for target in TARGETS:
            row = self._row(target)
            if row["status"] in TERMINAL:
                continue
            if not self._is_selected(target):
                self._finish(target, "not_selected", TABLE["not_selected"].text)
                continue
            if row["status"] == ATTEMPTING and self._read_back(target, tried=False):
                continue
            is_new = row["status"] != ATTEMPTING
            reason = self.entry.unready()
            if not reason and target == REMOTE_BRANCH and is_new and self._absent_on_origin():
                # Nothing is left to keep, whatever has kept an earlier target.
                continue
            reason = reason or self._shared()
            if reason:
                self._finish(target, *reason)
                continue
            if is_new and self._absent(target):
                continue
            missing = self._missing()
            if missing:
                return missing
            if self.facts.unknown(self.need):
                self._finish(target, "evidence_unreadable", f"no usable answer for {self._unanswered()}")
                continue
            self._take(target)
        return []


def tree_of(identity):
    """How much is left now of the checkout that an operation has bound."""
    return local.tree_left(local.Repository.load(identity["mainRoot"]), identity["worktreePath"], identity["registration"])


def need_of(record, entry, network):
    """The host evidence that a run of this operation needs. The executor observes origin itself, and nobody uses or leads
    from a worktree that is gone."""
    identity = record["identity"]
    is_there = tree_of(identity) != GONE
    found = planning.destination(network, identity["mainRoot"])
    branches = (identity["taskBranch"],) if identity["taskBranch"] else ()
    return observe.Need(("run",), branches, found if isinstance(found, remote.Destination) else None,
                        threads=(*entry.threads, *(entry.coordinators.evidence if is_there else ())), usage=is_there)


def _answer(status, record, **fields):
    return {"status": status, "operationId": record["operationId"], **fields}


def finished(record):
    rows = journal.shown(record)
    return _answer("finished", record, rows=rows, report=[planning.describe(row, row["status"], full=True) for row in rows])


def is_inside_target(path):
    """Whether this program would lose its folder or its own files with the target."""
    return any(probe.is_inside(place, path) for place in (os.getcwd(), Path(sys.argv[0]).resolve(), __file__))


def run(book, record, entry, directory, network):
    """Continue one operation, or start `record`. Every answer releases the claim."""
    try:
        known = book.read(record["operationId"])
    except Damaged:
        return _answer("refused", record, reason="operation_damaged")
    if known and known["state"] == journal.FINISHED:
        return finished(known)
    if is_inside_target(record["identity"]["worktreePath"]):
        return _answer("refused", record, reason="inside_target")
    try:
        claimed = book.claim(record, entry.admit)
    except journal.Busy as exc:
        return _answer("busy", record, reason=exc.reason)
    except Refused as exc:
        return _answer("refused", record, reason=str(exc))
    if claimed is None:
        return _answer("refused", record, reason="operation_unknown")
    record = claimed
    if record["state"] == journal.FINISHED:
        return finished(record)
    try:
        missing = _Run(book, record, entry, directory, network).all()
    except _Aged:
        return _answer("busy", record, reason="observations_aged", rows=journal.shown(record))
    except Refused as exc:
        return _answer("refused", record, reason=str(exc))
    finally:
        book.release(record)
    if missing:
        return _answer("evidence_needed", record, rows=journal.shown(record), evidenceNeeded=missing)
    return finished(record)
