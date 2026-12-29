"""The blocker catalog and the evaluation of the complete unit (contract section 4)."""
import os

from communication import continuation, drift, settlement, transport
from sidebar import archive, layout, records

from . import evidence as collected, gitfacts, scope as ownership, settled

RETAIN, ABANDON, ACKNOWLEDGE, INCLUDE = "retain", "abandon-at-close", "acknowledge", "include"
AGAIN = "Then run the preflight again."
KEEP = "Or accept the blocker to retain the Worker: it stays completely untouched and is listed."

# code: (decision, explanation, next step)
CATALOG = {
    "identity_mismatch": (None, "The host shows another current thread.", "Run the skill in the Coordinator thread."),
    "records_unreadable": (None, "A workflow record of this repository cannot be read.",
                           "Repair the named file or restore it from a backup."),
    "record_contradiction": (None, "The records of this unit contradict each other.",
                             "Correct the binding with the normal workflow commands."),
    "shared_thread": (None, "Another Coordinator of this repository also names this thread.",
                      "Finish or correct the other record first."),
    "orphan_record": (None, "A flow record names this unit without a current task.",
                      "Reconcile the task, or move the orphan record away after checking it."),
    "worktree_foreign": (None, "The recorded path is no worktree of this repository. No Git command was run there.",
                         "Restore the registered worktree at that path, or move the other folder away."),
    "thread_busy": (None, "The thread runs, waits or has queued work.", "Let it finish or stop it."),
    "coordinator_busy": (None, "The Coordinator has queued messages, open requests, background tasks or working children.",
                         "Let them finish or stop them."),
    "dispatcher_unavailable": (None, "A grouped cleanup needs an idle, unarchived Dispatcher.",
                               "Unarchive it, finish its requests, or rotate to a new Dispatcher."),
    "launch_unbound": (None, "A task was launched and no Worker is bound to it.",
                       "Bind the Worker, or let the Dispatcher reject the task."),
    "receipt_unconsumed": (None, "A Worker receipt was not processed.",
                           "Let the Dispatcher reconcile the task."),
    "refresh_pending": (None, "A refresh of the Dispatcher is not claimed.",
                        "Deliver the refresh and let the Dispatcher claim it."),
    "group_drift": (None, "The group has unfinished deliveries or drift.",
                    "Deliver or acknowledge the item, or let the Dispatcher reconcile it."),
    "session_unreadable": (None, "An autonomous session file of this unit cannot be read.",
                           "Repair the named session file."),
    "schedule_unknown": (None, "A schedule wakes this Coordinator and no enabled session of the unit owns it.",
                         "Delete the schedule or bind it to another thread."),
    "schedule_foreign": (None, "A schedule of this session is or can get bound to another thread. It is never deleted.",
                         "Run patrol-check of the session to the end, or disable the session."),
    "evidence_missing": (None, "Required evidence is missing or incomplete.", "Collect this request again."),
    "evidence_stale": (None, "The evidence is too old.", "Run scope and collect new evidence."),
    "evidence_invalid": (None, "The evidence is malformed or contradicts itself.", "Collect this request again."),
    "acceptance_invalid": (None, "The acceptance matches no blocker that allows a decision.",
                           "Use CODE:SUBJECT exactly as a current blocker shows it."),
    "thread_deleted": (RETAIN, "The host no longer has the thread of this Worker.",
                       "Save the work that its worktree still holds."),
    "worktree_dirty": (RETAIN, "The worktree has uncommitted or unignored files.", "Commit or remove them."),
    "worktree_missing": (RETAIN, "The worktree is gone and no cleanup is proven.", "Restore the worktree."),
    "worktree_mismatch": (RETAIN, "The thread is attached to another checkout than its records name.",
                          "Attach the thread to the recorded worktree."),
    "child_mismatch": (RETAIN, "A child worktree differs from the recorded branch or commit.",
                       "Correct the child worktree or its entry in the workflow state."),
    "child_dirty": (RETAIN, "A child worktree has uncommitted or unignored files.", "Save or remove them."),
    "merge_unproven": (RETAIN, "Nothing proves that the work is on the target branch.",
                       "Merge the work, or fetch the target branch."),
    "commits_after_merge": (RETAIN, "The branch has commits after its merged pull request.", "Merge them too."),
    "target_unproven": (RETAIN, "The target branch is unknown or does not exist here.",
                        "Record or fetch the target branch."),
    "pr_open": (RETAIN, "The pull request is open.", "Merge or close it."),
    "pr_closed_unmerged": (RETAIN, "The pull request was closed without a merge.", "Merge the work another way."),
    "stage_unfinished": (RETAIN, "The recorded task stage is not finished.", "Finish the task in its Worker."),
    "state_missing": (RETAIN, "The workflow state of this task is missing.",
                      "Restore the workflow state, or clean the task up in its Worker."),
    "remote_cleanup_required": (RETAIN, "Nothing here can prove the worktree of a remote Worker.",
                                "Finish the task with the normal task.settle flow while its group is active."),
    "mixed_cleanup_lanes": (RETAIN, "The Worker has uncleaned tasks in an active group and outside of it.",
                            "Clean up the tasks of the active group with the normal flow first."),
    "worker_reached": (RETAIN, "An open item still names this Worker.", "Resolve the item."),
    "lost_message": (RETAIN, "An archive cancelled a message to this Worker.",
                     "Unarchive the Worker if needed and send the message again."),
    "archived_with_newer_run": (RETAIN, "The archived Worker worked after its cleanup.", "Unarchive the Worker."),
    "archived_with_leftovers": (RETAIN, "The archived Worker still owns temporary resources.", "Unarchive the Worker."),
    "archived_cleanup_unknown": (RETAIN, "Nothing shows what the archived Worker left behind.", "Unarchive the Worker."),
    "open_command": (ABANDON, "The command is open.", "Let the Dispatcher finish or reject it."),
    "open_task": (ABANDON, "The task has unfinished work.", "Finish the task or let the Dispatcher reject it."),
    "open_decision": (ABANDON, "The decision has no answer.", "Answer the decision."),
    "dispatcher_deleted": (ACKNOWLEDGE, "The host no longer has the thread of this Dispatcher.",
                           "Accept the blocker. Nothing is left to archive."),
    "closed_group_item": (ACKNOWLEDGE, "The item stayed open in a closed group and cannot be finished there.",
                          "Accept the blocker after checking the item."),
    "coordinator_checkout_dirty": (ACKNOWLEDGE, "The checkout of the Coordinator has uncommitted or unignored files.",
                                   "Commit or remove them."),
    "coordinator_commits_unpushed": (ACKNOWLEDGE, "The worktree of the Coordinator has unpushed commits.",
                                     "Push them."),
    "session_enabled": (INCLUDE, "An autonomous session is enabled.", "Disable it and delete its schedule."),
}
ACCEPT = {ABANDON: "Or accept the blocker to abandon the item when the group is closed.",
          ACKNOWLEDGE: "Or accept the blocker to leave everything as it is.",
          INCLUDE: "Or accept the blocker to disable it as part of this plan."}
# The planned cleanup of an uncleaned Worker clears these reasons of the archive predicate.
CLEARED = {"task_open", "cleanup_unconfirmed", "binding_mismatch"}


def is_retain(code):
    return CATALOG[code][0] == RETAIN


def blocker(code, subject, record, evidence, decisions=None):
    decision, explanation, step = CATALOG[code]
    decisions = [decision] if decisions is None and decision else decisions or []
    way = [KEEP if decisions == [RETAIN] else ACCEPT[decisions[0]]] if decisions else []
    return {"code": code, "subject": subject, "record": record, "evidence": evidence, "explanation": explanation,
            "nextSteps": [f"{step} {AGAIN}", *way], "decisions": decisions}


class Evaluation:
    """All blockers of the unit. `retained` are the subjects of Workers that the user keeps, and `accepted` the names of
    the accepted blockers."""

    def __init__(self, unit, retained=frozenset(), *, running=False, accepted=()):
        self.unit, self.scope, self.retained, self.running = unit, unit.scope, retained, running
        self.accepted = set(accepted)
        self.found, self.reached = {}, {}
        self._sources()
        for view in unit.workers.values():
            self._worker(view)
        for group in self.scope.groups:
            self._group(group)
        for item in self.scope.unbound:
            closed = item.kind != ownership.ACTIVE
            self.add("launch_unbound", item.name, item.scope_name, _close_reason(item.group) or "no Worker is bound",
                     [ACKNOWLEDGE] if closed else [])
        for view in unit.workers.values():
            self._reached(view)
        for dispatcher in self.scope.dispatchers:
            self._dispatcher(dispatcher)
        self._coordinator()

    def add(self, code, subject, record, evidence, decisions=None):
        self.found.setdefault((code, subject), blocker(code, subject, record, evidence, decisions))

    @property
    def blockers(self):
        return [self.found[key] for key in sorted(self.found)]

    def codes(self, subject):
        return {code for code, name in self.found if name == subject}

    def _sources(self):
        unit, thread = self.unit, self.scope.thread
        for code, subject, record, text in self.scope.problems:
            self.add(code, subject, record, text)
        for code, request, text in unit.evidence.problems:
            self.add(code, request, "evidence", text)
        current = unit.evidence.get("identity", thread)
        if current is not None and current != thread:
            self.add("identity_mismatch", thread, "evidence", f"the current thread is {current}")
        for name, error in unit.session_errors:
            self.add("session_unreadable", name, name, error)
        owned = set()
        for session in unit.sessions:
            if session["enabled"]:
                owned.add(session["schedule"])
                self.add("session_enabled", session["id"], session["id"],
                         f"schedule {session['schedule']}" if session["schedule"] else "no schedule")
        for schedule, bound in sorted((unit.schedules or {}).items()):
            if bound == thread and schedule not in owned:
                self.add("schedule_unknown", schedule, "schedules",
                         f"it is bound to this Coordinator, with the title {unit.schedules.titles[schedule]!r}")
        for subject, record, text in collected.foreign_schedules(unit.sessions, unit.schedules, thread):
            self.add("schedule_foreign", subject, record, text)

    # ---- Workers ----
    def _worker(self, view):
        def add(code, evidence):
            self.add(code, view.subject, view.items[0].name, evidence)

        if view.deleted:
            # Nothing that a deleted thread has left can be cleaned, so only its retention is left to decide.
            add("thread_deleted", "the host answers thread_not_found")
            return
        if view.busy:
            add("thread_busy", f"status {view.thread['status']}, {view.thread['pendingRequestCount']} pending requests")
        if view.lost_message:
            add("lost_message", f"{view.thread['runCount']} runs were started, the last one is "
                                f"{view.thread['latestRunId']}")
        if view.archived and not view.uncleaned and view.thread["latestRunId"] != view.run:
            add("archived_with_newer_run", f"the cleanup run is {view.run}, the last run {view.thread['latestRunId']}")
        if view.thread and not view.archived and "worktree_mismatch" in archive.state_failures(
                view.thread, view.key, None, view.worker.worktree):
            add("worktree_mismatch", f"the thread shows {view.thread['worktreePath']}")
        if view.remote:
            self._remote(view, add)
            return
        if view.place.kind == gitfacts.FOREIGN:
            add("worktree_foreign", str(view.place.path))
        elif view.place.kind == gitfacts.MISSING:
            if view.uncleaned:
                add("worktree_missing", str(view.place.path or "no worktree is recorded"))
        elif view.tree_error:
            add("evidence_invalid", view.tree_error)
        else:
            self._tree(view, add)
        kinds = {item.kind == ownership.ACTIVE for item in view.uncleaned}
        if len(kinds) > 1 and not view.archived:
            add("mixed_cleanup_lanes", ", ".join(item.name for item in view.uncleaned))

    def _remote(self, view, add):
        if view.uncleaned:
            add("remote_cleanup_required", ", ".join(item.name for item in view.uncleaned))
        states = {pr["state"]: pr["url"] for pr in view.pull_requests or []}
        if "open" in states:
            add("pr_open", f"{states['open']} is open")
        elif "closed" in states:
            add("pr_closed_unmerged", f"{states['closed']} is closed and not merged")

    def _tree(self, view, add):
        tree = view.tree
        if tree["changes"]:
            add("worktree_dirty", some([change[1] for change in tree["changes"]]))
        for _proof, failure in view.merges.values():
            if failure:
                add(*failure)
        if not view.uncleaned:
            return
        if view.archived:
            if tree["ownership"] is None:
                add("archived_cleanup_unknown", "the worktree has no workflow state")
            elif found := leftovers(view):
                add("archived_with_leftovers", some(found))
            return
        for child in tree["children"]:
            # An entry whose folder is gone needs no removal. A kept one is never touched.
            if child["removable"] and child["class"] != gitfacts.MISSING:
                # The workflow state records a detached worktree with an empty branch.
                same = child["class"] == gitfacts.VALID and [child["branch"] or "", child["head"]] == child["recorded"]
                if not same or child["disposition"] in gitfacts.DONE:
                    add("child_mismatch", child["path"])
                elif child["changes"]:
                    add("child_dirty", child["path"])
        self._stage(view, add)

    def _stage(self, view, add):
        for item in view.uncleaned:
            if item.kind == ownership.VERSION1 and item.flow.get("event") != "task.completed":
                add("stage_unfinished", f"{item.name} has not reported its completion")
        if view.place.state is None:
            if any(item.flow and not item.flow.get("direct") for item in view.uncleaned):
                add("state_missing", str(view.place.path))
            return
        if all(item.use and item.use.task.get("status") == "rejected" for item in view.uncleaned):
            finished = True
        else:
            published = (view.place.state.get("crState") or {}).get("publishStatus") == "published"
            finished = view.tree["stage"] in ("completed", "cleaned-up", *(["stage3-cr-pr"] if published else []))
        try:
            reasons = view.stage_reasons
        except ValueError as exc:
            add("evidence_invalid", str(exc))
            return
        if reasons or not finished:
            add("stage_unfinished", some(reasons) if reasons else f"the stage is {view.tree['stage']}")

    def _reached(self, view):
        """Every planned archive must pass the record predicate, except for what the planned cleanup clears."""
        if view.archived:
            return
        failures = archive.record_failures(self.scope.repository, [], view.key, None)
        reached = self.reached.setdefault(view.key, [])
        # A running plan was offered its decisions before. The close of the group has changed their code since then.
        accepted = self.accepted if self.running else {
            name for (code, subject), row in self.found.items()
            if row["decisions"] and (name := f"{code}:{subject}") in self.accepted}
        waived = settled.waived(self.unit, view.key, accepted)
        reached += [code for code in ("open_command", "open_decision") if code in failures and code not in waived]
        if reached:
            self.add("worker_reached", view.subject, view.items[0].name, some(sorted(set(reached))))
        # Version 1 records are orphans to the predicate, and `scope` has checked all claims.
        expected = {"open_command", "open_decision", "records_unreadable", records.ORPHAN, "orphan_record"}
        expected |= CLEARED if view.uncleaned or reached or view.runs and self._proven_direct(view) else set()
        rest = [code for code in failures if code not in expected]
        if rest and not self.scope.problems:
            self.add("record_contradiction", view.subject, view.items[0].name, some(rest))

    def _proven_direct(self, view):
        return any(item.name in self.unit.proofs for item in view.items)

    # ---- groups ----
    def _skipped_worktrees(self, group):
        """Tasks with a recorded path that is no valid worktree here. Nothing may be read there."""
        skipped = set()
        for use in self.scope.repository.uses:
            if use.group is group:
                paths = [use.flow.get("worker"), use.entry.get("worktreePath"), use.intent.get("expectedWorktree")]
                if any(path and gitfacts.path_class(path, self.unit.local.common, self.unit.local.registered)
                       != gitfacts.VALID for path in paths):
                    skipped.add(use.task_id)
        return frozenset(skipped)

    def _group(self, group):
        group_id, active = group["groupId"], ownership.is_active(group)
        items = {item.task_id: (view, item) for view in self.unit.workers.values() for item in view.items
                 if item.group is group}
        drifts = []
        for kind, name, detail in records.open_work(self.scope.repository, group,
                                                    skip_worktree=self._skipped_worktrees(group)):
            subject = f"{group_id}/{name}"
            if kind == "unreadable":
                self.add("records_unreadable", name, name, detail)
            elif kind == "drift":
                drifts.append((name, detail))
            elif kind == "refresh":
                # A closed group has no Dispatcher that could claim it, and the close has superseded it.
                if active:
                    self.add("refresh_pending", subject, group_id, detail)
            elif kind in ("command", "decision"):
                self._item(group, f"open_{kind}", name, detail)
            elif name in items and not self._is_planned(*items[name], kind):
                self._item(group, "open_task", name, detail)
                self.reached.setdefault(items[name][0].key, []).append(subject)
        listed = self._receipts(group)
        if active:
            self._drift(group, drifts, listed)

    def _item(self, group, code, name, detail):
        subject = f"{group['groupId']}/{name}"
        if not ownership.is_active(group):
            self.add("closed_group_item", subject, group["groupId"], f"{detail}; {_close_reason(group)}")
        elif (code == "open_command" and self.needs_cleanup(group)
              and not settled.is_dead_hold(self.unit, group, name)):
            # The wake for the cleanup would make the Dispatcher execute this command too.
            self.add(code, subject, group["groupId"], detail, [])
        else:
            self.add(code, subject, group["groupId"], detail)

    def _is_planned(self, view, item, kind):
        """Whether the planned cleanup itself finishes this open task."""
        use = item.use
        if kind == "cleanup":
            return use.intent.get("commandId") not in dict(records.open_commands(use.group))
        if kind != "task" or item.kind != ownership.ACTIVE:
            return False
        others = [name for name, _detail in use.leftovers() if name != "cleanup"]
        # No command records the delivery of this mode, so only `task.settle` closes such a task.
        return (use.entry.get("transportMode") == "local-direct-legacy" and not others and not view.archived
                and view.subject not in self.retained and not self.codes(view.subject)
                and view.merge_proof is not None and view.thread is not None)

    def needs_cleanup(self, group):
        return any(item.group is group for view in self.unit.workers.values()
                   if not view.archived and not view.remote and view.subject not in self.retained
                   for item in view.uncleaned)

    def _receipts(self, group):
        """Receipts that nobody has processed. The same rule holds before and after the close, so that the close itself
        cannot bring up a receipt that the user has never seen."""
        group_id, found = group["groupId"], open_receipts(self.unit, group)
        # One name can stand for several files, and an acceptance covers all of them.
        fixed = {receipt for code, receipt, task, _content in found if ownership.is_active(group) and not (
            code == "unconsumed_publication_receipt" and settled.qualifies(self.unit, group, task))}
        for _code, receipt, task, _content in found:
            self.add("receipt_unconsumed", f"{group_id}/{receipt}", group_id, f"task {task}",
                     [] if receipt in fixed else [ACKNOWLEDGE])
        return {(code, task) for code, _receipt, task, _content in found}

    def _drift(self, group, drifts, listed):
        group_id = group["groupId"]
        command_ids = {name for name, _ in records.open_commands(group)}
        decision_ids = {name for name, _ in records.open_decisions(group)}
        for item in transport.select_deliverable_outbox(group):
            payload = item.get("frozenPayload") or {}
            # The open command, decision or refresh is already a blocker of its own.
            if (item.get("kind") != "dispatcher.refresh" and item.get("commandId") not in command_ids
                    and payload.get("decisionId") not in decision_ids):
                self.add("group_drift", f"{group_id}/{item['outboxId']}", group_id, f"{item['kind']} is not acknowledged")
        unprocessed = {task for _code, task in listed}
        for code, task in drifts:
            known = (code.startswith("unacked_outbox") or code == "pending_continuation_check" or (code, task) in listed
                     or code == "worker_wake_unacked" and task in unprocessed)
            if not known:
                self.add("group_drift", f"{group_id}/{task}", group_id, code)

    # ---- Dispatchers and Coordinator ----
    def _dispatcher(self, dispatcher):
        thread = self.unit.thread(dispatcher.thread)
        group = self.scope.repository.find(dispatcher.group_id)
        needed = dispatcher.active and ownership.is_active(group) and self.needs_cleanup(group)
        if self.unit.evidence.is_deleted((layout.LOCAL, dispatcher.thread)):
            self.add("dispatcher_deleted", dispatcher.thread, dispatcher.group_id, "the host answers thread_not_found")
            if needed:
                self.add("dispatcher_unavailable", dispatcher.thread, dispatcher.group_id, "it is deleted")
        if thread is None:
            return
        if needed and (thread["archived"] or not thread["activeRunId"] and self.unit.is_busy(dispatcher.thread)):
            self.add("dispatcher_unavailable", dispatcher.thread, dispatcher.group_id,
                     "archived" if thread["archived"] else "it has open requests or background tasks")
        elif not self.running and self.unit.is_busy(dispatcher.thread):
            self.add("thread_busy", dispatcher.thread, dispatcher.group_id, f"status {thread['status']}")

    def _coordinator(self):
        for group in self.scope.groups:
            if (ownership.is_active(group) and not group.get("activeDispatcherThreadId") and self.needs_cleanup(group)):
                self.add("dispatcher_unavailable", group["groupId"], group["groupId"], "no Dispatcher is bound")
        name, thread, row = self.scope.thread, self.unit.coordinator, self.unit.row(self.unit.own_key)
        if thread:
            for text in activity(self.unit, thread, row, queued=not self.running):
                self.add("coordinator_busy", name, name, text)
            self._checkout(name, thread["worktreePath"])
        elif not self.unit.evidence.problems:
            self.add("coordinator_busy", name, name, "its state is unknown")

    def _checkout(self, name, path):
        local = self.unit.local
        path = path or local.main
        kind = gitfacts.path_class(path, local.common, local.registered)
        if kind == gitfacts.FOREIGN:
            self.add("worktree_foreign", name, name, str(path))
        if kind != gitfacts.VALID:
            return
        try:
            changes, _ignored = gitfacts.tree_status(path)
            if changes:
                self.add("coordinator_checkout_dirty", name, name, some([change[1] for change in changes]))
            if os.path.realpath(path) != local.main:
                branch = local.registered[os.path.realpath(path)]["branch"]
                targets = [group["targetRef"].removeprefix("refs/heads/") for group in self.scope.groups]
                count = gitfacts.unpushed(path, branch, [*targets, local.registered[local.main]["branch"]])
                if count:
                    self.add("coordinator_commits_unpushed", name, name, f"{count} commits")
        except gitfacts.GitError as exc:
            self.add("evidence_invalid", name, name, str(exc))


def has_queue(thread):
    return bool(thread["pendingRequestCount"] or thread["activeRunId"] not in (None, thread["latestRunId"]))


def activity(unit, thread, row, *, queued):
    """What keeps the Coordinator from ending besides its own active run. `queued` adds messages that wait for it."""
    found = []
    if queued and has_queue(thread):
        found.append(f"{thread['pendingRequestCount']} pending requests")
    if row and (row["waitingForInput"] or row["pendingBackgroundTasks"]):
        found.append("waits for input or background tasks")
    if unit.children:
        found.append(f"working children: {some(unit.children)}")
    return found


def open_receipts(unit, group):
    """[(drift code, receipt ID, task ID, content)] of the receipts that the shared classifier calls actionable."""
    sidecars = drift._scan_group_sidecars_failsoft(unit.local.cwd, group["groupId"])
    flows = {use.task_id: use.flow for use in unit.scope.repository.uses if use.group is group}
    views, found = {item.task_id: view for view in unit.workers.values() for item in view.items if item.group is group}, []
    for key, kind in (("continuations", "continuation"), ("publications", "publication"), ("results", "result")):
        for _file, stem, data in sidecars[key]:
            task, receipt = data.get("taskId"), data.get("receiptId") or stem
            view = views.get(task)
            entry = (group.get("tasks") or {}).get(task) or {}
            # A publication of an older commit stays one that nobody has read, as `drift` sees it too.
            tree = view.tree if (view and not settlement.is_closed(entry) and view.place.kind == gitfacts.VALID
                                 and not view.tree_error) else None
            state = settlement.receipt_state(
                entry, data, flows.get(task, {}), receipt_id=receipt, current_head=tree and tree["head"],
                current_pr_url=tree and continuation.published_pr_url(view.place.state))
            if state == "actionable":
                found.append((f"unconsumed_{kind}_receipt", receipt, task, continuation.canonical_payload_digest(data)))
    return found


def leftovers(view):
    """Resources of the ownership manifest that no cleanup has brought to their intended end."""
    found, tree = [], view.tree
    for child in tree["children"]:
        if child["removable"]:
            branch = child["recorded"][0]
            kept = branch and branch != view.place.branch and gitfacts.exists(view.place.path, f"refs/heads/{branch}")
            # A deleted folder that Git still lists is not removed.
            present = child["class"] != gitfacts.MISSING or child["listed"]
            if present or kept:
                found.append(child["path"] if present else branch)
    ownership_ = tree["ownership"]
    found += [f"{row.get('role')} is active" for row in ownership_["allDelegates"] if row.get("terminalState") == "active"]
    for row in ownership_["simulators"]:
        ended = row.get("disposition") in ("deleted", "retained") or (
            row.get("disposition") == "closed" and row.get("origin") == "pre-existing")
        if not ended:
            found.append(f"simulator {row.get('udid')}")
    for row in ownership_["buildOutputs"]:
        if row.get("disposition") not in gitfacts.KEPT and os.path.lexists(
                os.path.join(view.place.path, str(row.get("path")))):
            found.append(str(row.get("path")))
    return found


def _close_reason(group):
    if group is None or ownership.is_active(group):
        return ""
    return f"the group is closed: {group.get('closeReason') or 'no reason was recorded'}"


def some(values):
    # A file name need not be valid UTF-8, but the ledger stores this text.
    shown = ", ".join(str(value).encode("utf-8", "backslashreplace").decode() for value in values[:5])
    return shown + (f" and {len(values) - 5} more" if len(values) > 5 else "")
