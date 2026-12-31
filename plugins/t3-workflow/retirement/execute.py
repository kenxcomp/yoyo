"""The command `next`, which returns one verified step at a time."""
from communication import continuation, drift
from communication.cleanup_correction import history_runs
from sidebar import archive
from sidebar.layout import LOCAL
from wip import recovery
from wip.delivery import Note

from . import admission, direct, evidence, ledger as ledgers, messages, phases, plan as plans, preflight, \
    scope as ownership, targets
from .admission import collect, confirm, run_preflight, scope, status  # noqa: F401  (every command in one place)
from .facts import Local, Unit
from .phases import Stop, halt, wait

OPEN_ITEMS = ("open_command", "open_task", "open_decision")
TEXT = {
    "action": "Execute this action once, unchanged, and then call `next` with new evidence.",
    "done": "The retirement is complete.",
    "no_confirmation": "No confirmed plan exists. Run the preflight and let the user confirm it.",
    "ledger_damaged": "The private ledger is damaged. It is never replaced automatically.",
    "confirmation_void": "Something changed that the confirmed plan does not explain. Run a new preflight.",
    "action_refused": "The host or command refused the step, and nothing changed. Fix the cause and run a new preflight.",
    "cleanup_failed": "The cleanup did not finish. The Dispatcher ends its command, then run a new preflight.",
    "cleanup_receipt_missing": "The cleanup run ended without a valid receipt.",
    "cleanup_ambiguous": "Several runs of the Worker carry the cleanup marker.",
    "inputs_changed": "The inputs of the cleanup changed before it started. Nothing was deleted.",
    "result_unknown": "The result of the step stayed unknown after one repetition.",
    "archive_unproven": "The archive cannot be proven or must not be made.",
    "new_run": "A message arrived during the archive. The thread is restored. Send the message again.",
    "lost_message": "An archive cancelled a message. Unarchive the thread if needed and send the message again.",
    "schedule_not_deleted": "The schedule still exists. The session is disabled. Delete the schedule by hand.",
    "session_not_disabled": "The session is still enabled.",
    "late_receipt": "A receipt arrived that was not part of the confirmed plan. Read it before you continue.",
    "slot_reused": "Another group took the place of a confirmed group.",
    "summary_unconfirmed": "The user wrote something else than the code, or new work arrived. Show the summary again.",
    "cleanup_running": "The Worker runs its cleanup.",
    "dispatcher_working": "The Dispatcher is working. The user can continue here at any time.",
    "dispatcher_stalled": "The Dispatcher does nothing, although its work is not finished. It must finish or reject the "
                          "command, or deliver its message. The confirmation stays valid.",
    "wake_unsent": "The Dispatcher was not woken. Forward the `delivery.fallback` of the command and run its `ackCommand`.",
    "issuing_run_active": "The run that received the last step is still active.",
    "message_queued": "A message for this thread waits. End the turn, so that it is read before the next step.",
    "refresh_pending": "The Dispatcher has not claimed its refresh.",
    "summary_reply": "The user has to read the summary and reply with its code.",
    "evidence_missing": "Required evidence is missing. Collect it again.",
    "evidence_stale": "The evidence is too old or was used before. Collect it again.",
    "evidence_invalid": "The evidence is malformed or contradicts itself. Collect it again.",
}
NOT_FINAL = ("no_confirmation", "ledger_damaged", "summary_unconfirmed", "evidence_missing", "evidence_stale",
             "evidence_invalid")


# ---- next ----
def _answer(state, phase, reason=None, subject=None, detail="", changes=(), action=None, summary=None):
    text = " ".join(part for part in (TEXT[reason or state], detail) if part)
    return {"state": state, "phase": phase, "reason": reason,
            "final": state == "halt" and reason not in NOT_FINAL, "subject": subject, "message": text,
            "changes": list(changes), "action": action, "summary": summary}


class Run:
    """One call of `next`: verify the outstanding step, compare the unit, then issue the first step that is left."""

    def __init__(self, cwd, thread, directory, answer):
        self.local, self.directory, self.answer = Local(cwd, thread), directory, answer
        self.data = self.unit = self.forced = self.failed_schedule = None
        self.ended = []  # Worker threads of this machine whose end this call has proven.

    def result(self):
        try:
            self.data = ledgers.load(self.local.common, self.local.thread) if self.local.common else None
        except ledgers.Damaged:
            return _answer("halt", None, "ledger_damaged")
        if not self.data or not self.data["confirmation"]:
            return _answer("halt", None, "no_confirmation")
        if self.data["completed"]:
            return _answer("done", "D", subject=self.local.thread)
        if self.data["halt"]:
            return _answer("halt", **self.data["halt"])
        try:
            try:
                return self._advance()
            except Stop as stop:
                return self._stop(stop)
        except ledgers.Conflict:
            # Another call used the same facts first. Its step is the outstanding one now.
            return _answer("halt", self.phase, "evidence_stale")

    @property
    def phase(self):
        return (self.data["outstanding"] or self.data["confirmation"])["phase"]

    def _save(self):
        self.data = ledgers.save(self.local.common, self.local.thread, self.data, expected=self.data["revision"])

    def _stop(self, stop):
        fields = {"phase": self.phase, "reason": stop.reason, "subject": stop.subject, "detail": stop.detail,
                  "changes": stop.changes}
        if stop.state == "halt" and stop.reason not in NOT_FINAL:
            self.data["halt"] = fields
        # Unusable evidence leaves the stored run as it is, so the same step can be verified with better evidence.
        if not stop.reason.startswith("evidence_"):
            if self.unit:
                # What the facts show as done before a wait stays done, even if it is reverted before the comparison.
                self._follow_steps()
            self._save()
        return _answer(stop.state, **fields)

    def _advance(self):
        self._keep_answer()
        self._groups_exist()
        if self.local.scope.status == "refused":
            raise halt("confirmation_void", self.local.thread, changes=[
                {"subject": self.local.thread, "field": self.local.scope.reasons[0]}])
        self._load()
        if self.unit.coordinator["archived"]:
            return self._ended()
        self._nobody_vanished()
        self._reconcile()
        if self.forced is None:
            phases.background(self.unit, self.data["confirmation"])
            self._compare()
        return self._issue()

    def _keep_answer(self):
        """Nobody can repeat a reported result, so it is stored before any evidence is read."""
        step = self.data["outstanding"]
        if step and self.answer not in (None, step["answer"]):
            step["answer"] = self.answer
            self._save()
        self.answer = step and step["answer"]

    def _load(self):
        # It explains worktrees that a step has removed, so the unit is read after it.
        self.targets = targets.Progress(self.local, self.data)
        self.unit = admission.load_unit(self.local, self.directory, "next", self.data,
                                        **admission.freshness(self.data))
        for code, request, text in self.unit.evidence.problems:
            raise halt(code, request, text)
        if self.unit.evidence.get("identity", self.local.thread) != self.local.thread:
            raise halt("evidence_invalid", self.local.thread, "The host shows another current thread.")
        self.data["usedCollections"] = [*self.data["usedCollections"], self.unit.evidence.collection["id"]]

    def _nobody_vanished(self):
        """No later check can rely on a thread that the host has deleted since the confirmation."""
        gone = [name for name in self.unit.deleted if name not in self.data["plan"]["facts"]["deleted"]]
        if gone:
            raise halt("confirmation_void", gone[0], changes=[{"subject": name, "field": "deleted"} for name in gone])

    def _ended(self):
        step = self.data["outstanding"]
        if not step or step["step"] != "archive-self":
            raise halt("confirmation_void", self.local.thread,
                       changes=[{"subject": self.local.thread, "field": "archived"}])
        self.data.update(outstanding=None, completed=True)
        self.data["confirmation"]["phase"] = "D"
        self._save()
        return _answer("done", "D", subject=self.local.thread)

    def _groups_exist(self):
        """A confirmed group can lose its slot to a new group. Its receipts are read first."""
        repository = self.local.scope.repository
        for group_id in sorted(self.data["plan"]["facts"]["groups"]):
            if repository.unreadable or repository.find(group_id):
                continue
            late = self._late_receipts(group_id)
            if late:
                raise halt("late_receipt", f"{group_id}/{late[0]}")
            raise halt("slot_reused", group_id)

    def _late_receipts(self, group_id):
        flows = {row["task"]: row for row in self.local.scope.repository.orphans if row.get("groupId") == group_id}
        sidecars = drift._scan_group_sidecars_failsoft(self.local.cwd, group_id)
        found = plans.contents(
            (data.get("receiptId") or stem, continuation.canonical_payload_digest(data))
            for kind in ("continuations", "publications", "results") for _file, stem, data in sidecars[kind]
            if continuation.classify_receipt_state(data, flows.get(data.get("taskId"), {}),
                                                   receipt_id=data.get("receiptId") or stem) == "actionable")
        confirmed = self.data["plan"]["facts"]["groups"][group_id].get("receipts") or {}
        return [name for name, content in found.items() if confirmed.get(name) != content]

    # ---- the outstanding step ----
    def _reconcile(self):
        step = self.data["outstanding"]
        if not step:
            return
        if step["step"] == "deliver-summary":
            self._summary(step)
            return
        own = self.unit.coordinator
        issuing = own["activeRunId"] == step["issuedRunId"]
        if self.answer is None and issuing and own["latestRunId"] != step["issuedRunId"]:
            raise wait("issuing_run_active", step["subject"])
        if step["step"] == "send-cleanup":
            reached = self._sent(step)
        elif step["step"] == "reclaim-targets":
            reached = self.targets.is_finished(step["subject"])
        else:
            reached = phases.is_reached(self.unit, step)
            if reached:
                self._reached(step, issuing)
        if reached:
            self.data["outstanding"] = None
        elif self.answer == "refused" or self.answer is None and issuing:
            self._refused(step)
        elif self.answer == "ok":
            self._contradicted(step)
        elif step["attempt"] > 1:
            raise halt("result_unknown", step["subject"])
        else:
            # The issuing run has ended, so its call can no longer arrive. The step is evaluated again and issued once.
            self._force_again(step)
            self.data.update(outstanding=None, retry=step["action"])

    def _force_again(self, step):
        """No fact of the unit asks for a forced step, so an interrupted one is built again from the stored one."""
        if step["step"].startswith("unarchive-"):
            self._force_unarchive(step, step["step"])
        elif step["step"] == "disable-session" and step["before"]["failedSchedule"]:
            self._disable_after(step["before"]["failedSchedule"], step["subject"])

    def _sent(self, step):
        state, value = direct.outcome(self.unit, step)
        if state == "evidence":
            raise halt(value, step["subject"], "The messages of the Worker are incomplete.")
        if state == "running":
            raise wait("cleanup_running", step["subject"])
        if state == "failed":
            raise halt(value, step["subject"])
        if state == "done":
            self._take_proof(step, value)
        return state == "done"

    def _take_proof(self, step, value):
        """The proof outlives this run, so it is kept only when the cleanup explains every change of its Worker.

        The comparison of the whole unit is too late: a problem of another Worker can come first.
        """
        item = step["before"]["item"]
        proofs = {**self.data["proofs"], item: {**value, "confirmation": self.data["confirmation"]["id"]}}
        self.unit = Unit(self.local, self.unit.evidence, proofs)
        view = self.unit.workers[step["environmentId"], step["threadId"]]
        holds = view.runs.get(item) == value["runId"]
        runs = {*self._cleaned(self._expected()).get(view.subject, ()), value["runId"]}
        found = plans.changes_of(self.data["plan"]["facts"], view, {view.subject: runs}, self._archived())
        # A resource that was added beside the cleanup is no failure of the cleanup.
        if found and (holds or {row["field"] for row in found} <= {"ownership", "children"}):
            raise halt("confirmation_void", step["subject"], changes=found)
        if not holds:
            left = preflight.leftovers(view) if view.tree["ownership"] else []
            raise halt("cleanup_failed", step["subject"], "The worktree does not show a finished cleanup."
                       + (f" Left: {preflight.some(left)}." if left else ""))
        self.data["proofs"] = proofs
        self._has_ended(step)

    def _has_ended(self, step):
        if step["environmentId"] == LOCAL:
            self.ended.append(step["threadId"])

    def _force_unarchive(self, step, name):
        key = step["environmentId"], step["threadId"]
        self.forced = plans.Step(step["phase"], name, step["subject"], self.unit.workers.get(key))

    def _reached(self, step, issuing):
        name = step["step"]
        if name.startswith("unarchive-"):
            raise halt("new_run", step["subject"])
        if name == "settle-task" and issuing:
            # A reported result says nothing about the wake. A later run returns the same command again.
            view = self.unit.workers[step["environmentId"], step["threadId"]]
            stop = phases.progress(self.unit, self.data["confirmation"], view,
                                   next(item for item in view.items if item.name == step["subject"]))
            if stop and stop.reason == "wake_unsent":
                # The answer asks for the wake, which starts the cleanup.
                self._nothing_queued()
                raise stop
        if name in ("archive-worker", "archive-dispatcher"):
            after = self.unit.evidence.get("thread", step["threadId"], step["environmentId"])
            found = archive.archive_check(step["threadId"], step["environmentId"], step["before"], after)
            if found["calls"]:
                self._force_unarchive(step, f"un{name}")
            elif found["reasons"]:
                raise halt("archive_unproven", step["subject"], ", ".join(found["reasons"]))
            elif name == "archive-worker":
                # From now on the confirmed facts have it archived, whatever proves that later.
                self.data["plan"]["facts"]["workers"][step["action"][1]]["archived"] = True
                self._has_ended(step)
        elif name == "delete-schedule":
            self.data["deletedSchedules"] = [*self.data["deletedSchedules"], step["subject"]]
        elif name == "disable-session" and step["before"]["failedSchedule"]:
            raise halt("schedule_not_deleted", step["before"]["failedSchedule"])

    def _refused(self, step):
        """Nothing changed and nothing more can arrive. Only two steps have another way on."""
        if step["step"] == "delete-schedule":
            self._schedule_failed(step)
            return
        if step["step"] == "close-group":
            group = self.unit.scope.repository.find(step["subject"])
            if group is None or (ownership.record_digest(group, self.unit.scope.repository)
                                 != step["before"]["recordDigest"]):
                # The records moved after the comparison or are damaged. They are compared again below.
                self.data["outstanding"] = None
                return
        raise halt("action_refused", step["subject"], f"Step {step['step']}.")

    def _contradicted(self, step):
        """The host reported success, and a later read does not show it."""
        if step["step"] == "delete-schedule":
            self._schedule_failed(step)
            return
        self._compare()
        reasons = {"disable-session": "session_not_disabled", "archive-worker": "archive_unproven",
                   "archive-dispatcher": "archive_unproven", "archive-self": "archive_unproven"}
        raise halt(reasons.get(step["step"], "result_unknown"), step["subject"])

    def _schedule_failed(self, step):
        if self.unit.schedules[step["subject"]] != self.local.thread:
            # It belongs to another thread now, so nobody may be told to delete it. The comparison reports it.
            self._compare()
        # A wait can lie between this and the step. A later run could not conclude the refusal again.
        step["answer"] = self.answer or "refused"
        self._disable_after(step["subject"], step["before"]["session"])

    def _disable_after(self, schedule, name):
        """Disable the session once, so that automatic decisions stop, and then report the schedule."""
        session = next((row for row in self.unit.sessions if row["id"] == name), None)
        if session is None or not session["enabled"]:
            raise halt("schedule_not_deleted", schedule)
        # Until here the ledger still has the outstanding step, so the call after a wait comes to the same place.
        self._nothing_queued()
        self.data["outstanding"] = None
        self.forced = plans.Step("B", "disable-session", session["id"], session)
        self.failed_schedule = schedule

    def _summary_state(self):
        summary = self.data["summary"]
        read = self.unit.evidence.get("messages", self.local.thread)
        state = messages.summary_reply(read, summary["issuedRunId"], summary["mustInclude"], summary["code"])
        if state == "missing":
            raise halt("evidence_missing", self.local.thread, "The messages of the Coordinator are incomplete.")
        return state

    def _summary(self, step):
        state, own = self._summary_state(), self.unit.coordinator
        if state == "hidden":
            if own["activeRunId"] == step["issuedRunId"]:
                raise wait("issuing_run_active", step["subject"])
            # The issuing run ended before it showed the summary. Nobody could answer it, so it is issued again below.
            self.data.update(outstanding=None, summary=None)
            return
        if state == "silent":
            raise wait("summary_reply", step["subject"])
        if state != "confirmed":
            self._summary_again()
        self.data["outstanding"] = None

    def _summary_again(self):
        self.data.update(outstanding=None, summary=None)
        self.data["confirmation"]["phase"] = "D"
        raise halt("summary_unconfirmed", self.local.thread)

    # ---- comparison with the confirmation ----
    def _expected(self):
        return phases.expected_commands(self.unit, self.data["confirmation"])

    def _cleaned(self, expected):
        """{Worker: cleanup runs} of this confirmation."""
        found = {}
        for view in self.unit.workers.values():
            for item in view.items:
                proof = self.unit.proofs.get(item.name) or {}
                ours = proof.get("confirmation") == self.data["confirmation"]["id"]
                if item.use and item.use.intent.get("commandId") in expected.get(item.scope_name, {}):
                    ours = True
                if ours and item.name in view.runs:
                    # A refused cleanup and each of its corrections is a run of its own.
                    refused = history_runs(item.use.intent) if item.use else []
                    found.setdefault(view.subject, []).extend(dict.fromkeys([*refused, view.runs[item.name]]))
        return found

    def _archived(self):
        accepted = self.data["plan"]["accepted"]
        return {view.subject for view in self.unit.workers.values() if phases.is_archived(self.unit, view, accepted)}

    def _follow_steps(self):
        """Close every confirmed action that the facts no longer ask for. Return what was never confirmed."""
        self.steps = plans.steps(self.unit, frozenset(self.data["plan"]["retained"]), self.targets.open)
        self.data["plan"]["open"], found = plans.still_open(self.data["plan"]["open"], self.steps)
        return found

    def _compare(self):
        stored = self.data["plan"]
        decision = plans.Decision(self.unit, self._accepted(), retained=frozenset(stored["retained"]))
        rows = [row for row in decision.blockers if not self._was_accepted(row)]
        for row in rows:
            if row["code"].startswith("evidence_"):
                raise halt(row["code"], row["subject"], row["evidence"])
        for code, reason in (("lost_message", "lost_message"), ("receipt_unconsumed", "late_receipt")):
            found = next((row for row in rows if row["code"] == code and self._was_closed_here(row, code)), None)
            if found:
                raise halt(reason, found["subject"])
        if rows and all(row["code"] == "refresh_pending" for row in rows):
            raise wait("refresh_pending", rows[0]["subject"])
        expected = self._expected()
        found = [{"subject": row["subject"], "field": row["code"]} for row in rows]
        found += plans.changes(stored["facts"], self.unit, expected, self._cleaned(expected), self._archived(),
                               self.targets.reclaimed)
        found += self._follow_steps()
        if found:
            raise halt("confirmation_void", found[0]["subject"], changes=found)

    def _accepted(self):
        """The accepted names. A receipt that differs after the close of this run is a late one, not a changed one."""
        plan = self.data["plan"]
        names = plans.without_receipts(plan["accepted"])
        for group_id, facts in plan["facts"]["groups"].items():
            group = self.unit.scope.repository.find(group_id)
            now = plans.receipts(self.unit, group) if group and self._closed_since(group_id) else {}
            names += [f"{plans.RECEIPT}{group_id}/{name}" for name, content in (facts.get("receipts") or {}).items()
                      if now.get(name, content) == content]
        return names

    def _closed_since(self, group_id):
        group, before = self.unit.scope.repository.find(group_id), self.data["plan"]["facts"]["groups"].get(group_id)
        return bool(group and before) and before["status"] == "active" and not ownership.is_active(group)

    def _was_closed_here(self, row, code):
        return code == "lost_message" or self._closed_since(row["subject"].partition("/")[0])

    def _was_accepted(self, row):
        """An abandoned item stays open in the group that this run closed."""
        return row["code"] == "closed_group_item" and self._closed_since(row["subject"].partition("/")[0]) and any(
            f"{code}:{row['subject']}" in self.data["plan"]["accepted"] for code in OPEN_ITEMS)

    # ---- the next step ----
    def _issue(self):
        step = self.forced
        if step is None:
            step = next(row for row in self.steps if row.step != "deliver-summary" or not self.data["summary"])
            self._ready(step)
        before, summary = {}, None
        if step.step == "deliver-summary":
            action, before, summary = phases.deliver_summary(self.unit, step, self.data, self.data["revision"],
                                                             self.targets.summary())
        elif step.step == "reclaim-targets":
            action, before = self.targets.action(self.unit, step)
        elif step.step == "disable-session":
            action, before = phases.disable_session(self.unit, step, self.data, self.failed_schedule)
        else:
            action, before = phases.BUILDERS[step.step](self.unit, step, self.data)
        return self._store(step, action, before, summary)

    def _nothing_queued(self):
        if preflight.has_queue(self.unit.coordinator):
            # The user may have written it to cancel, and it cannot start before this run ends.
            raise wait("message_queued", self.local.thread)

    def _ready(self, step):
        if step.phase != "D":
            self._nothing_queued()
        if step.step == "close-group":
            phases.dispatcher_idle(self.unit, step.target.get("activeDispatcherThreadId"))
        if step.step == "archive-dispatcher":
            phases.dispatcher_idle(self.unit, step.subject)
        if step.step in ("unpin-self", "archive-self"):
            row = self.unit.row(self.unit.own_key)
            # A message that waits here would be cancelled by the archive, and nobody could report it.
            if self._summary_state() != "confirmed" or preflight.activity(self.unit, self.unit.coordinator, row,
                                                                          queued=True):
                self._summary_again()

    def _store(self, step, action, before, summary):
        own, confirmation = self.unit.coordinator, self.data["confirmation"]
        attempt = 2 if self.data["retry"] == step.action else 1
        environment, thread = step.key
        run = own["activeRunId"] or own["latestRunId"]
        action = {"id": phases.action_id(confirmation, step.step, step.subject, self.data["revision"]), **action}
        confirmation["phase"] = step.phase
        if summary is not None:
            self.data["summary"] = {**before, "issuedRunId": run}
        self.data.update(retry=None, outstanding={
            "id": action["id"], "step": step.step, "phase": step.phase, "subject": step.subject, "action": step.action,
            "threadId": thread, "environmentId": environment, "before": before, "issuedRunId": run,
            "issuedAt": evidence.iso(evidence.now()), "attempt": attempt, "answer": None})
        self._save()
        return _answer("action", step.phase, subject=step.subject, action=action, summary=summary)


def next_step(cwd, thread, directory, answer):
    run = Run(cwd, thread, directory, answer)
    result, note = run.result(), Note()
    for worker in run.ended:
        note.attempt(recovery.retired, note, run.local.common, worker)
    return note.attach(result)
