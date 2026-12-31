"""Everything known about the unit at one moment: records, local worktrees, sessions and host evidence."""
from dataclasses import dataclass, field
from functools import cached_property
import os
import re

from communication import cleanup_correction, continuation
from communication.contracts import validate
from communication.group_store import read_private_json, receipts_dir
from sidebar import archive, layout

from . import evidence, gitfacts, ledger as ledgers, listings, preflight, scope as ownership
from .messages import ordinal

REMOTE = "remote"
_PR_URL = re.compile(r"(https://[^/]+/[^/]+/.+?/(?:pull|pulls|pull-requests|merge_requests)/[0-9]+)(?:[/?#].*)?")


@dataclass
class Place:
    """The worktree of one Worker as far as it is known without host evidence."""
    kind: str
    path: str = None
    branch: str = None
    state: dict = None
    error: str = None
    urls: list = field(default_factory=list)
    targets: dict = field(default_factory=dict)      # item name -> target branch or None
    search_bases: list = field(default_factory=list)


def _short(ref):
    return ref.removeprefix("refs/heads/")


def _recorded_urls(worker, state, origin):
    """PR URLs of this repository that the records name, the newest record first.

    A recorded URL may point to a tab or comment of the PR. One without a PR number names no PR.
    """
    found = [((state or {}).get("crState") or {}).get("prUrl")]
    for item in worker.items:
        for source in (item.flow, item.use.entry if item.use else {}):
            rows = [source.get("completedPublication"), source.get("reportedPublication"),
                    *reversed(source.get("settledPublications") or [])]
            found += [row.get("prUrl") for row in rows if isinstance(row, dict)]
    # The records come from several writers, so a value of another type names no PR.
    named = [_PR_URL.fullmatch(url) for url in found if isinstance(url, str) and continuation.is_valid_pr_url(url)]
    return [url for url in dict.fromkeys(match[1] for match in named if match)
            if origin and gitfacts.hosted_repository(url) == origin]


def _is_remote(worker):
    """Whether this repository cannot show the worktree: another machine, or a frozen target in another repository."""
    if worker.key[0] != layout.LOCAL:
        return True
    from crossrepo import guard
    try:
        return all(item.use and guard.frozen_target(item.use.repository.cwd, item.group, item.task_id)
                   for item in worker.items)
    except guard.READ_ERRORS:
        return False


def _place(worker, common, registered, origin):
    if _is_remote(worker):
        return Place(REMOTE, worker.worktree, urls=_recorded_urls(worker, None, origin))
    place = Place(gitfacts.path_class(worker.worktree, common, registered), worker.worktree)
    place.branch = next((item.flow["branch"] for item in worker.items if item.flow.get("branch")), None)
    if place.kind == gitfacts.VALID:
        place.branch = registered[os.path.realpath(place.path)]["branch"] or place.branch
        try:
            place.state = gitfacts.workflow_state(place.path, common)
        except (ValueError, OSError, RecursionError) as exc:
            place.error = str(exc) if type(exc) is ValueError else type(exc).__name__
        place.urls = _recorded_urls(worker, place.state, origin)
    meta = (place.state or {}).get("taskMeta") or {}
    for item in worker.items:
        place.targets[item.name] = _short(item.group["targetRef"]) if item.group else meta.get("targetBranch") or None
    if place.kind == gitfacts.VALID and place.branch and origin and not place.urls:
        place.search_bases = sorted({base for base in place.targets.values() if base and base != place.branch})
    return place


class Local:
    """Records, registered worktrees and recorded PRs. Enough to know which host facts are needed."""

    def __init__(self, cwd, thread):
        self.cwd, self.thread = str(cwd), thread
        self.scope = ownership.load(cwd, thread)
        self.common = self.scope.repository.common
        self.registered, self.origin, self.places = {}, None, {}
        self.reclaimed = frozenset()    # the Workers whose worktree a finished cleanup of its targets has removed
        if self.scope.status == "refused":
            return
        try:
            self.registered = gitfacts.worktrees(cwd)
            self.origin = gitfacts.origin(cwd)
        except gitfacts.GitError:
            # Without the list no path is a registered worktree, so every local Worker blocks.
            self.registered = {}
        self.places = {key: _place(worker, self.common, self.registered, self.origin)
                       for key, worker in self.scope.workers.items()}

    @property
    def main(self):
        return next(iter(self.registered), None)

    def requests(self, ledger=None):
        if self.scope.status == "refused":
            return []
        ledger = ledger or {"outstanding": None, "summary": None}
        subjects = listings.guessed(ownership.recorded_projects(self.scope))
        if keeps_wide_listing(ledger):
            subjects = dict.fromkeys(subjects, [listings.ALL])
        return evidence.requests(self.scope, self.places, subjects, ledger["outstanding"], ledger["summary"])


def keeps_wide_listing(ledger):
    """Whether an active run was confirmed before its Dry-Run named `idle_children`.

    Its user confirmed one listing of all projects that did not change while it was read, so it never gets less.
    """
    plan = (ledger or {}).get("plan")
    return plan is not None and ledgers.is_active(ledger) and listings.IDLE_CHILDREN not in plan.get("disclosed", ())


def _is_busy(thread, row):
    """Whether a thread runs, waits or has queued work. An unknown status counts as running."""
    return bool(thread["status"] not in archive.IDLE_STATUSES or thread["activeRunId"] or thread["pendingRequestCount"]
                or row and (row["waitingForInput"] or row["pendingBackgroundTasks"] or row["waits"]))


class WorkerView:
    """One Worker with its host state, its cleanups and its tree."""

    def __init__(self, unit, worker):
        self.unit, self.worker, self.place = unit, worker, unit.local.places[worker.key]
        self.key, self.subject, self.items = worker.key, worker.subject, worker.items
        self.thread = unit.evidence.get("thread", worker.key[1], worker.key[0])
        self.row = unit.row(worker.key)
        self.runs = {item.name: run for item in self.items if (run := self._cleanup_run(item))}
        self.run = max(self.runs.values(), key=lambda run: ordinal(run) or 0, default=None)

    @property
    def remote(self):
        return self.place.kind == REMOTE

    @property
    def archived(self):
        return bool(self.thread and self.thread["archived"])

    @property
    def deleted(self):
        return self.unit.evidence.is_deleted(self.key)

    @property
    def busy(self):
        return bool(self.thread and _is_busy(self.thread, self.row))

    @property
    def lost_message(self):
        # An archive cancels a queued message and restores latestRunId. Only the count keeps the trace.
        return bool(self.thread and self.thread["runCount"] > (ordinal(self.thread["latestRunId"]) or 0))

    def _cleanup_run(self, item):
        """The run that proves a finished cleanup of this task, or None."""
        found = []
        proof = self.unit.proofs.get(item.name)
        if item.kind != ownership.ACTIVE and proof and proof["thread"] == self.key[1] and self._still_holds(proof):
            found.append(proof["runId"])
        if item.use and not archive.cleanup_failures(item.use) and (not self.remote or self._verified(item)):
            found.append(item.use.intent["cleanupRunId"])
        return max(found, key=lambda run: ordinal(run) or 0, default=None)

    def _still_holds(self, proof):
        """Whether the worktree is exactly as the proven cleanup left it. A new receipt becomes a proof by this check."""
        if self.place.kind == gitfacts.MISSING:
            return True  # Somebody has reclaimed it since then.
        return (self._is_cleaned(proof["head"]) and proof["ownership"] == self.tree["ownership"]
                and proof["children"] == gitfacts.child_rows(self.tree))

    def _is_cleaned(self, head):
        """Whether the worktree shows a finished cleanup at this commit, with nothing left for another one."""
        if self.tree_error or self.tree is None or self.tree["head"] != head or self.tree["changes"]:
            return False
        try:
            return self.place.state is None or (
                self.tree["stage"] == "cleaned-up" and not self.stage_reasons and not preflight.leftovers(self))
        except ValueError:
            return False

    def _verified(self, item):
        receipt = self.unit.cleanup_receipt(item)
        return bool(receipt and receipt["status"] == "verified" and receipt.get("source") == "dispatcher"
                    and receipt["gitStatusClean"] is True)

    @cached_property
    def uncleaned(self):
        """The tasks that need a cleanup. Work after the last cleanup makes its task unclean again."""
        missing = [item for item in self.items if item.name not in self.runs]
        if missing or self.archived or not self.thread or self.thread["latestRunId"] == self.run:
            return missing
        return [next(item for item in self.items if self.runs[item.name] == self.run)]

    @cached_property
    def tree(self):
        """One snapshot of the worktree. Comparison and input digest use the same one."""
        if self.place.kind != gitfacts.VALID:
            return None
        return gitfacts.read_tree(self.place.path, self.unit.local.common, self.unit.local.registered, self.place.state)

    @cached_property
    def tree_error(self):
        try:
            return self.place.error or (self.tree and None)
        except (ValueError, OSError, KeyError) as exc:
            return str(exc) if type(exc) in (ValueError, gitfacts.GitError) else type(exc).__name__

    @cached_property
    def stage_reasons(self):
        """Reasons of the cleanup gate. It starts a shell, and a plan with retained Workers is evaluated twice."""
        return gitfacts.stage_gate(self.place.path)

    @cached_property
    def pull_requests(self):
        """The PRs of this Worker, or None when their evidence is unusable."""
        found = [self.unit.evidence.get("pr", url) for url in self.place.urls]
        found += [self.unit.evidence.get("pr_search", f"{self.place.branch}...{base}")
                  for base in self.place.search_bases]
        return None if None in found else [pr for rows in found for pr in rows]

    @cached_property
    def merges(self):
        """{target: (proof, failure)} for each target of the tasks."""
        if self.tree_error or self.tree is None or self.pull_requests is None:
            return {}
        return {target: gitfacts.merge_proof(self.unit.local.cwd, self.tree["head"], self.place.branch, target,
                                             self.pull_requests)
                for target in dict.fromkeys(self.place.targets.values())}

    @property
    def merge_proof(self):
        proofs = [proof for proof, _failure in self.merges.values()]
        if self.remote and self.pull_requests and all(pr["state"] == "merged" for pr in self.pull_requests):
            return "merged_pr"
        return proofs[0] if proofs and all(proofs) else None


class Unit:
    """The complete unit for one command. Records, trees and evidence are each read once."""

    def __init__(self, local, found, proofs):
        self.local, self.scope, self.evidence, self.proofs = local, local.scope, found, proofs
        self.sessions, self.session_errors = evidence.sessions(local.cwd, local.scope)
        self.rows = {environment: self._merged(environment) for environment in {key[0] for key in self.scope.owned_keys}}
        self._cross_check()
        self.workers = {key: WorkerView(self, worker) for key, worker in sorted(
            local.scope.workers.items(), key=lambda pair: (pair[0][1], pair[0][0]))}

    @property
    def own_key(self):
        return layout.LOCAL, self.scope.thread

    @property
    def coordinator(self):
        return self.evidence.get("thread", self.scope.thread)

    @property
    def schedules(self):
        return self.evidence.get("schedules", self.scope.thread)

    def row(self, key):
        return (self.rows[key[0]] or {}).get(key[1])

    def thread(self, thread):
        return self.evidence.get("thread", thread)

    @property
    def deleted(self):
        """Subjects of the owned threads that the host no longer has."""
        return sorted(ownership.subject(key) for key in self.scope.owned_keys if self.evidence.is_deleted(key))

    def is_busy(self, thread):
        found = self.thread(thread)
        return bool(found and _is_busy(found, self.row((layout.LOCAL, thread))))

    def _listed(self, environment):
        """The subjects of the listings of one environment."""
        return [subject for kind, at, subject in self.evidence.ids if (kind, at) == ("listing", environment)]

    def _merged(self, environment):
        """{thread ID: row} of all listings of one environment, or None if one of them is unusable."""
        merged, subjects = {}, self._listed(environment)
        for subject in subjects:
            rows = self.evidence.get("listing", subject, environment)
            if rows is None:
                return None
            if any(merged.setdefault(name, row) != row for name, row in rows.items()):
                self.evidence.problem("evidence_invalid", "listing", subject,
                                      "two listings show different rows for one thread", environment)
                return None
        return merged

    def _listing_problem(self, code, found, environment, text):
        """Report it against the listing that should have the thread. No row of the environment is used then."""
        subjects = self._listed(environment)
        subject = found.get("projectId") if found.get("projectId") in subjects else subjects[0]
        self.evidence.problem(code, "listing", subject, text, environment)
        self.rows[environment] = None

    @staticmethod
    def _contradicts(row, found):
        """Whether a row speaks against the read. A row without a run or an archive says nothing about them."""
        return bool(row["settled"] != found["settled"] or row["status"] != found["status"]
                    or row["showsRun"] and row["latestRunId"] != found["latestRunId"]
                    or row["archived"] and not found["archived"])

    def _cross_check(self):
        """A read and a listing row of one thread must agree, and an unarchived thread must be listed."""
        for key in sorted(self.scope.owned_keys):
            environment, thread = key
            found, rows = self.evidence.get("thread", thread, environment), self.rows[environment]
            if self.evidence.is_deleted(key) and (key == self.own_key or thread in (rows or {})):
                self.evidence.problem("evidence_invalid", "thread", thread,
                                      "the thread read shows a deleted thread that still exists", environment)
            if not found or rows is None:
                continue
            row = rows.get(thread)
            if row is None:
                if not found["archived"]:
                    self._listing_problem("evidence_missing", found, environment,
                                          f"{ownership.subject(key)} is not listed")
                continue
            needed = ["settled", "status", "waitingForInput", "pendingBackgroundTasks",
                      *(["pinned"] if key == self.own_key else [])]
            if any(row[name] is None for name in needed):
                self._listing_problem("evidence_missing", found, environment,
                                      f"the row of {ownership.subject(key)} is incomplete")
            elif self._contradicts(row, found):
                self.evidence.problem("evidence_invalid", "thread", thread,
                                      "the thread read and the listing contradict each other", environment)

    def cleanup_receipt(self, item):
        """The valid cleanup receipt of the task's intent, or None."""
        command = item.use.intent.get("commandId") if item.use else None
        return self.receipt_of(item, command) if command else None

    def receipt_of(self, item, command):
        path = receipts_dir(self.local.cwd) / f"cleanup-{item.group['groupId']}-{command}.json"
        try:
            data = read_private_json(path)
            validate("group-cleanup-receipt", data)
        except (ValueError, OSError, RecursionError):
            return None
        return data if data["workerThreadId"] == item.key[1] and data.get("taskId") in (None, item.task_id) else None

    def refused_receipts(self, item):
        """The readable receipts of the refused cleanup runs of the task's intent."""
        found = []
        paths = cleanup_correction.refused_receipts(self.local.cwd, item.group["groupId"], item.use.intent) \
            if item.group and item.use else []
        for path in paths:
            try:
                data = read_private_json(path)
                validate("group-cleanup-receipt", data)
            except (ValueError, OSError, RecursionError):
                continue
            found.append(data)
        return found

    @cached_property
    def children(self):
        """Working threads that the Coordinator started and does not own. They only show that it is busy."""
        found = [rows for rows in self.rows.values() if rows]
        found += [rows for key, rows in self.evidence.results.items() if key[0] == "active_children"]
        # Both sources can show the same child at two moments. Working in one of them is enough.
        return sorted({row["threadId"] for rows in found for row in rows.values() if row["parent"] == self.scope.thread
                       and row["threadId"] not in {key[1] for key in self.scope.owned_keys}
                       and (row["status"] not in archive.IDLE_STATUSES or row["waitingForInput"]
                            or row["pendingBackgroundTasks"])})
