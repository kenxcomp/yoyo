"""The commands: scope, evidence, preflight and confirmation, and `next`, which returns one verified step at a time."""
from uuid import uuid4

from communication import continuation, drift
from communication.contracts import digest
from sidebar import archive

from . import direct, evidence, ledger as ledgers, messages, phases, plan as plans, preflight, scope as ownership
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
    "dispatcher_working": "The Dispatcher is working or its message is not acknowledged. The user can continue here at any time.",
    "issuing_run_active": "The run that received the last step is still active.",
    "refresh_pending": "The Dispatcher has not claimed its refresh.",
    "summary_reply": "The user has to read the summary and reply with its code.",
    "evidence_missing": "Required evidence is missing. Collect it again.",
    "evidence_stale": "The evidence is too old or was used before. Collect it again.",
    "evidence_invalid": "The evidence is malformed or contradicts itself. Collect it again.",
}
NOT_FINAL = ("no_confirmation", "ledger_damaged", "summary_unconfirmed", "evidence_missing", "evidence_stale",
             "evidence_invalid")


# ---- scope, evidence, preflight and confirmation ----
def _ledger(local):
    """The ledger for reading. A damaged one offers no proof and stops only `confirm` and `next`."""
    try:
        return ledgers.load(local.common, local.thread) if local.common else None
    except ledgers.Damaged:
        return None


def scope(cwd, thread):
    local = Local(cwd, thread)
    found = local.scope
    known = found.status != "refused"
    return {
        "status": found.status, "threadId": thread, "reasons": found.reasons,
        "collection": evidence.new_collection(thread) if known else None,
        "owned": {
            "groups": [{"groupId": g["groupId"], "status": g.get("status", "active")} for g in found.groups],
            "workers": [{"threadId": w.key[1], "environmentId": w.key[0], "tasks": [i.name for i in w.items],
                         "worktree": w.worktree} for _key, w in sorted(found.workers.items())],
            "dispatchers": [{"threadId": d.thread, "groupId": d.group_id, "active": d.active}
                            for d in found.dispatchers]},
        "unproven": found.unproven, "requests": local.requests(_ledger(local))}


def _freshness(ledger):
    if not ledger:
        return {}
    step = ledger["outstanding"]
    return {"used": ledger["usedCollections"], "after": step and step["issuedAt"]}


def collect(cwd, thread, directory):
    local = Local(cwd, thread)
    if local.scope.status == "refused":
        return {"collection": None, "written": [], "missing": []}
    ledger = _ledger(local)
    return evidence.collect(directory, local.requests(ledger), thread, local.origin, **_freshness(ledger))


def _unit(local, directory, command, ledger, **freshness):
    found = evidence.load(directory, local.requests(ledger), command, local.thread, local.origin, **freshness)
    return Unit(local, found, ledger["proofs"] if ledger else {})


def run_preflight(cwd, thread, directory, acceptances):
    local = Local(cwd, thread)
    if local.scope.status == "refused":
        return {"verdict": "refused", "reasons": local.scope.reasons, "digest": None, "code": None, "blockers": [],
                "accepted": [], "dryRun": {"threads": [], "actions": [], "stays": [],
                                           "notChecked": ["other_repositories"]}}
    return plans.Plan(_unit(local, directory, "preflight", _ledger(local)), acceptances).report()


def _confirmation_problem(unit, plan, wanted):
    codes = [row["code"] for row in plan.blockers if row["code"].startswith("evidence_")]
    codes += [code for code, _request, _text in unit.evidence.problems]
    if codes:
        return list(dict.fromkeys(codes))
    if not plan.clean:
        return ["not_clean"]
    return [] if plan.digest == wanted else ["plan_changed"]


def confirm(cwd, thread, wanted, directory, acceptances):
    def refused(*reasons):
        return {"confirmed": False, "reasons": list(reasons), "confirmationId": None, "digest": None}

    local = Local(cwd, thread)
    if local.scope.status == "refused":
        return refused("not_clean")
    try:
        stored = ledgers.load(local.common, thread)
    except ledgers.Damaged:
        return refused("ledger_damaged")
    if ledgers.is_active(stored) and stored["outstanding"]:
        return refused("run_outstanding")
    unit = _unit(local, directory, "confirm", stored)
    plan = plans.Plan(unit, acceptances)
    problem = _confirmation_problem(unit, plan, wanted)
    if problem:
        return refused(*problem)
    own = unit.coordinator
    item, reason = messages.confirmation(unit.evidence.get("messages", thread), plan.code,
                                         own["activeRunId"] or own["latestRunId"], stored and stored["usedMessage"])
    if reason:
        return refused(reason)
    data = ledgers.new(local.common, thread, stored)
    data["usedMessage"] = item["position"]
    data["confirmation"] = {"id": uuid4().hex, "digest": plan.digest, "phase": "A", "messageId": item["messageId"],
                            "runId": item["runId"], "confirmedAt": evidence.iso(evidence.now())}
    data["plan"] = {
        "facts": plan.facts, "accepted": plan.decision.names, "retained": sorted(plan.decision.retained),
        "stays": plans.stays(unit, plan.decision),
        "links": {row["threadId"]: row["link"] for row in plans.threads(unit, plan.decision.retained)}}
    try:
        ledgers.save(local.common, thread, data, expected=data["revision"])
    except ledgers.Conflict:
        return refused("run_outstanding")
    return {"confirmed": True, "reasons": [], "confirmationId": data["confirmation"]["id"], "digest": plan.digest}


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
        self.data = self.unit = self.forced = None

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
            self._save()
        return _answer(stop.state, **fields)

    def _advance(self):
        self._groups_exist()
        if self.local.scope.status == "refused":
            raise halt("confirmation_void", self.local.thread, changes=[
                {"subject": self.local.thread, "field": self.local.scope.reasons[0]}])
        self._load()
        if self.unit.coordinator["archived"]:
            return self._ended()
        self._reconcile()
        if self.forced is None:
            phases.background(self.unit, self.data["confirmation"])
            self._compare()
        return self._issue()

    def _load(self):
        self.unit = _unit(self.local, self.directory, "next", self.data, **_freshness(self.data))
        for code, request, text in self.unit.evidence.problems:
            raise halt(code, request, text)
        if self.unit.evidence.get("identity", self.local.thread) != self.local.thread:
            raise halt("evidence_invalid", self.local.thread, "The host shows another current thread.")
        self.data["usedCollections"] = [*self.data["usedCollections"], self.unit.evidence.collection["id"]]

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
        return [data.get("receiptId") or stem for kind in ("continuations", "publications", "results")
                for _file, stem, data in sidecars[kind] if continuation.classify_receipt_state(
                    data, flows.get(data.get("taskId"), {}), receipt_id=data.get("receiptId") or stem) == "actionable"
                and f"receipt_unconsumed:{group_id}/{data.get('receiptId') or stem}" not in self.data["plan"]["accepted"]]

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
        else:
            reached = phases.is_reached(self.unit, step)
            if reached:
                self._reached(step)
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
            self.data.update(outstanding=None, retry=[step["step"], step["subject"]])

    def _sent(self, step):
        state, value = direct.outcome(self.unit, step)
        if state == "evidence":
            raise halt(value, step["subject"], "The messages of the Worker are incomplete.")
        if state == "running":
            raise wait("cleanup_running", step["subject"])
        if state == "failed":
            raise halt(value, step["subject"])
        if state == "done":
            self.data["proofs"] = {**self.data["proofs"], step["before"]["item"]: {
                **value, "confirmation": self.data["confirmation"]["id"]}}
            self.unit = Unit(self.local, self.unit.evidence, self.data["proofs"])
        return state == "done"

    def _reached(self, step):
        name = step["step"]
        if name.startswith("unarchive-"):
            raise halt("new_run", step["subject"])
        if name in ("archive-worker", "archive-dispatcher"):
            after = self.unit.evidence.get("thread", step["threadId"], step["environmentId"])
            found = archive.archive_check(step["threadId"], step["environmentId"], step["before"], after)
            if found["calls"]:
                self.forced = plans.Step(step["phase"], f"un{name}", step["subject"], found["calls"][0])
            elif found["reasons"]:
                raise halt("archive_unproven", step["subject"], ", ".join(found["reasons"]))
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
            if ownership.record_digest(group, self.unit.scope.repository) != step["before"]["recordDigest"]:
                # The records moved after the comparison. They are compared again below.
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
        """Disable the session once, so that automatic decisions stop, and then report the schedule."""
        session = next(row for row in self.unit.sessions if row["id"] == step["before"]["session"])
        if not session["enabled"]:
            raise halt("schedule_not_deleted", step["subject"])
        self.data["outstanding"] = None
        self.forced = plans.Step("B", "disable-session", session["id"], session)
        self.failed_schedule = step["subject"]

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
    def _cleaned(self, expected):
        """{Worker: cleanup runs} of this confirmation."""
        found = {}
        for view in self.unit.workers.values():
            for item in view.items:
                proof = self.data["proofs"].get(item.name) or {}
                ours = proof.get("confirmation") == self.data["confirmation"]["id"]
                if item.use and item.use.intent.get("commandId") in expected.get(item.scope_name, {}):
                    ours = True
                if ours and item.name in view.runs:
                    found.setdefault(view.subject, []).append(view.runs[item.name])
        return found

    def _compare(self):
        stored = self.data["plan"]
        decision = plans.Decision(self.unit, stored["accepted"], retained=frozenset(stored["retained"]))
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
        expected = phases.expected_commands(self.unit, self.data["confirmation"])
        found = [{"subject": row["subject"], "field": row["code"]} for row in rows]
        found += plans.changes(stored["facts"], self.unit, expected, self._cleaned(expected))
        left = plans.steps(self.unit, decision.retained)
        if left[0].phase == "A":
            # Outside of this run nobody may close a group whose Workers still need their Dispatcher.
            found += [{"subject": group["groupId"], "field": "status"} for group in self.unit.scope.groups
                      if self._closed_since(group["groupId"])]
        if found:
            raise halt("confirmation_void", found[0]["subject"], changes=found)
        self.steps = left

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
        if step.step.startswith("unarchive-"):
            action = {"step": step.step, "kind": "host", "tool": step.target["tool"], "args": step.target["args"]}
        elif step.step == "deliver-summary":
            action, before, summary = phases.deliver_summary(self.unit, step, self.data, self.data["revision"])
        elif step.step == "disable-session":
            action, before = phases.disable_session(self.unit, step, self.data,
                                                    getattr(self, "failed_schedule", None))
        else:
            action, before = phases.BUILDERS[step.step](self.unit, step, self.data)
        return self._store(step, action, before, summary)

    def _ready(self, step):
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
        attempt = 2 if self.data["retry"] == [step.step, step.subject] else 1
        environment, thread = self._thread_of(step)
        run = own["activeRunId"] or own["latestRunId"]
        action = {"id": f"{step.step}-{digest([confirmation['id'], step.step, step.subject, self.data['revision']])[:12]}",
                  **action}
        confirmation["phase"] = step.phase
        if summary is not None:
            self.data["summary"] = {**before, "issuedRunId": run}
        self.data.update(retry=None, outstanding={
            "id": action["id"], "step": step.step, "phase": step.phase, "subject": step.subject, "threadId": thread,
            "environmentId": environment, "before": before, "issuedRunId": run,
            "issuedAt": evidence.iso(evidence.now()), "attempt": attempt})
        self._save()
        return _answer("action", step.phase, subject=step.subject, action=action, summary=summary)

    def _thread_of(self, step):
        """(environment, thread) that the step acts on, for its later verification."""
        if step.step.startswith("unarchive-"):
            args = step.target["args"]
            return args.get("environmentId", "local"), args["threadId"]
        target = step.target[0] if isinstance(step.target, tuple) else step.target
        return getattr(target, "key", ("local", step.subject))


def next_step(cwd, thread, directory, answer):
    return Run(cwd, thread, directory, answer).result()


def status(cwd, thread):
    return ledgers.status(Local(cwd, thread).common, thread)
