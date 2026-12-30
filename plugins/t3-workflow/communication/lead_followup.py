"""What is left to do after an accepted rotation: `status`, `record` and `finish`.

Every step is judged by its postcondition in fresh host answers, so nothing here remembers that a call was made. Only
three facts are stored, because the host cannot show them again: how far the old thread was reviewed, how many
continuations were used, and the state of the old thread right before its archive.
"""
from pathlib import Path
import re
import shlex
import time

from autonomous import session
from sidebar import archive, layout, observations

from .contracts import ROOT
from .group_store import group_transaction, is_pending_outbox
from .lead_evidence import (
    INVALID, MISSING, check, iso, is_busy, load, messages, observation, refuse, seconds, text_of,
)
from .lead_rotate import (
    ACCEPTED, CANCELLED, FINISHED, continuity_of, load_group, require_lead, role_of, rotation_of, where,
)

ATTEMPT_STATE = ("runCount", "latestRunId", "activeRunId", "pendingRequestCount")
_MARKER = re.compile(r"T3_[A-Z0-9_]+_V1")
_READ = "t3_thread_read"
_WATCH, _UNWATCH = "watch_pull_request", "unwatch_pull_request"


def _call(tool, **args):
    return {"tool": tool, "args": args}


def _reason(code, subject=None):
    return {"code": code, "id": subject}


def _command(args, *words):
    from .transport import flow_cli_prefix
    named = ["--group", args.group, "--lead", args.lead]
    return " ".join([flow_cli_prefix(), "group", "lead-rotate", words[0], *map(shlex.quote, [*named, *words[1:]])])


def _entry(step, code, subjects=(), *, calls=(), command=None, ask=None, end_turn=False, **more):
    return {"step": step, "code": code, "subjects": list(subjects), "hostCalls": list(calls), "command": command,
            "ask": ask, "endTurn": end_turn, **more}


def _limit(record):
    """One continuation for each pull request, for a host that ends the turn after every watch call, and two more."""
    return len(record["watchedPullRequests"]) + 2


class Plan:
    """The open steps of the caller, from the records and one file of host answers."""

    def __init__(self, repo, args, group):
        self.repo, self.args, self.group, self.me = repo, args, group, args.lead
        self.lead = group["leadThreadId"]
        self.record = rotation_of(group)
        self.state = self.record["state"] if self.record else None
        self.attempt = continuity_of(group).get("archiveAttempt")
        self.is_open = self.state == ACCEPTED and group.get("status", "active") == "active"
        self.seen = None
        self.notes, self.reasons, self.entries = [], [], []

    # ---- facts of the records ----
    @property
    def handoff_id(self):
        return self.record.get("handoffId") if self.record else None

    @property
    def old(self):
        """The former lead of the accepted handoff, unless a takeover made it the lead again."""
        old = self.record["fromLeadThreadId"] if self.is_open else None
        return old if old != self.lead else None

    @property
    def former(self):
        """The threads that led since the handoff was prepared, without the live lead."""
        rows = self.group.get("previousLeads") or [] if self.is_open else []
        found = dict.fromkeys(row["threadId"] for row in rows[self.record["period"]:]) if rows else {}
        return [thread for thread in found if thread != self.lead]

    @property
    def displaced(self):
        """The caller lost the lead to the thread that its own archive call can still hit."""
        return (self.me != self.lead and bool(self.attempt) and self.attempt["issuedBy"] == self.me
                and self.attempt["threadId"] == self.lead)

    def reads(self):
        """The first page of each read. The caller adds the further ones."""
        threads = [self.lead, self.me] if self.displaced else [self.me, *self.former]
        if not (self.is_open or self.attempt):
            return []
        if self.attempt:
            threads += [self.attempt["threadId"], self.attempt["issuedBy"]]
        found = [_call(_READ, threadId=thread, limit=100 if thread == self.old else 1)
                 for thread in dict.fromkeys(threads)]
        if self.is_open and not self.displaced:
            found.append(_call("t3_thread_list", projectId=self.record["projectId"]))
            found += [_call("list_thread_pull_requests", threadId=thread) for thread in (self.me, *self.former)]
            found.append(_call("list_scheduled_tasks"))
        return found

    # ---- the file ----
    def use(self, data):
        """Take the answers of a file. Without a usable one there are only `reasons`."""
        self.seen, code = observation(data, self.handoff_id)
        if code:
            self.reasons.append(_reason(code, self.handoff_id))
            return
        for call in self.reads():
            args = {name: value for name, value in call["args"].items() if name != "limit"}
            there, _result = self.seen.last(call["tool"], lambda given: args.items() <= given.items())
            if not there:
                self.reasons.append(_reason(MISSING, args.get("threadId") or call["tool"]))
        if self.reasons:
            self.seen = None
            return
        self.threads = {call["args"]["threadId"]: self.seen.thread(call["args"]["threadId"])
                        for call in self.reads() if call["tool"] == _READ}
        self.reasons += [_reason(code, thread) for thread, (_row, code) in self.threads.items()
                         if code in (MISSING, INVALID)]
        if self.reasons:
            self.seen = None

    def row(self, thread):
        """The last read of a thread, or None when the host does not have it any more."""
        return self.threads[thread][0]

    # ---- the archive attempt ----
    def _difference(self):
        """The reasons of `archive-check` for the stored attempt and the present read."""
        thread = self.attempt["threadId"]
        before = {**{name: self.attempt[name] for name in ATTEMPT_STATE}, "threadId": thread, "archived": False}
        return archive.archive_check(thread, layout.LOCAL, before, self.row(thread))["reasons"]

    def _is_own_run(self):
        own = self.row(self.me)
        return (self.attempt["issuedBy"] == self.me and bool(own) and own["activeRunId"] is not None
                and own["activeRunId"] == self.attempt["issuedRunId"])

    def _issuer_ended(self):
        issuer = self.row(self.attempt["issuedBy"])
        return issuer is None or issuer["activeRunId"] != self.attempt["issuedRunId"]

    @property
    def is_settled(self):
        """Whether the stored attempt can neither act nor teach anything any more."""
        if not self.attempt or self.row(self.attempt["threadId"]) is None:
            return True
        if self.row(self.attempt["threadId"]).get("archived") is True:
            return not self._difference()
        return self._is_own_run() or self._issuer_ended()

    def _restore(self, step):
        """An archive is undone without a question only on the host's own answer to this very call."""
        thread = self.attempt["threadId"]
        if self._is_own_run() and self.seen.archived_by_call(thread):
            return _entry(step, "message_during_archive", [thread], calls=[layout.organize("unarchive", thread)])
        what = ("The new lead of this group is archived." if thread == self.lead else
                "A message reached the former lead while it was being archived, and T3 cancelled it.")
        return _entry(step, "message_during_archive", [thread], ask=f"{what} Shall I unarchive thread {thread}?")

    def _judge_attempt(self, step):
        """What an archived thread with a stored attempt still needs."""
        found = self._difference()
        if "new_run" in found:
            self.entries.append(self._restore(step))
        elif found:
            self.entries.append(_entry(step, MISSING, [self.attempt["threadId"]]))

    # ---- the steps ----
    def judge(self):
        """Fill `entries` in their order."""
        if self.displaced:
            if self.row(self.lead) is not None and self.row(self.lead).get("archived") is True:
                self.entries.append(self._restore("lead_archived"))
            return
        if self.is_open:
            self._pin()
            self.notes += [_reason("former_lead", thread) for thread in self.former if thread != self.old]
            for step in (self._wait, self._messages, self._patrol, self._watches):
                # The pin holds up nothing but the archive. Every other step waits for the ones before it.
                if all(entry["step"] == "pin" for entry in self.entries):
                    step()
            if self.old:
                self._archive()
        if self.attempt and self.attempt["threadId"] not in (self.old, self.lead):
            row = self.row(self.attempt["threadId"])
            if row is not None and row.get("archived") is True:
                self._judge_attempt("earlier_archive")

    def _pin(self):
        rows, _complete = self.seen.listed(self.record["projectId"])
        if (rows.get(self.me) or {}).get("pinned") is not True:
            script = shlex.quote(str(Path(ROOT) / "scripts/t3-sidebar.py"))
            words = ["pin", "--thread", self.me, "--group", self.args.group]
            self.entries.append(_entry("pin", "not_pinned", [self.me],
                                       command=" ".join(["python3", "-B", script, *map(shlex.quote, words)])))

    def _wait(self):
        busy = [thread for thread in self.former if self.row(thread) is not None and is_busy(self.row(thread))]
        if busy:
            self.entries.append(_entry("wait", "lead_active", busy,
                                       calls=[_call("t3_thread_wait", threadId=thread) for thread in busy]))

    def _messages(self):
        if not self.old or self.row(self.old) is None:
            return
        bound = self.record.get("reviewedThrough", self.record["preparePosition"])
        pages, whole = self.seen.pages(self.old)
        try:
            items, runs = messages(pages, self.old)
        except ValueError:
            items, runs, whole = [], {}, False
        if not whole and not any(item["position"] <= bound for item in items):
            self.entries.append(_entry("messages", MISSING, [self.old], messages=[]))
            return
        found = [self._message(item, runs) for item in items
                 if item["type"] == "user_message" and item["position"] > bound]
        if found:
            self.entries.append(_entry("messages", "messages_open", [self.old], messages=found, command=_command(
                self.args, "record", "--reviewed-through", str(found[0]["position"]))))

    def _message(self, item, runs):
        text = text_of(item)
        first = (text.split(maxsplit=1) or [""])[0]
        return {"position": item["position"], "messageId": item.get("messageId"), "sender": item.get("senderThreadId"),
                "createdBy": item.get("createdBy"), "creationSource": item.get("creationSource"),
                "marker": first if _MARKER.fullmatch(first) else None, "runId": item.get("runId"),
                "runStatus": (runs.get(item.get("runId")) or {}).get("status"),
                "commandId": f"{self.handoff_id}-m{item['position']}", "text": text[:200]}

    def _patrol(self):
        try:
            data = session.enabled(self.repo, self.group)
        except session.DAMAGED:
            self.entries.append(_entry("patrol", "patrol_open"))
            return
        if data and (session.has_open_takeover(self.group, data)
                     or session.operation(data) and not session.is_settled_pause(data)):
            self.entries.append(_entry("patrol", "patrol_open", command=session.check_command(
                self.group["groupId"], self.group["targetRef"], data["sessionId"], self.me)))

    def _watches(self):
        own, owed, moved, unreadable = self.seen.pull_requests(self.me), {}, {}, {}
        for thread in self.former:
            found = self.seen.pull_requests(thread)
            if found.failure:
                unreadable[thread] = None
            for key, row in found.rows.items():
                if found.is_ended(row) or row.get("watching") is False:
                    continue
                here = own.rows.get(key)
                if own.failure or not found.is_open(row) or row.get("watching") is not True \
                        or here and not isinstance(here.get("watching"), bool):
                    unreadable[row["url"]] = None
                elif here and here["watching"]:
                    moved.setdefault(row["url"], []).append(thread)
                else:
                    owed[row["url"]] = here is not None
        if (owed or moved) and self.seen.refused_tool(_WATCH, _UNWATCH):
            self.entries.append(_entry("watches", "watch_unavailable", [*moved, *owed]))
            return
        if unreadable:
            # One gap is enough: the lead changes no watch before the host can show all of them.
            self.entries.append(_entry("watches", "watch_unreadable", unreadable))
            return
        if moved:
            self.entries.append(_entry("watches", "watch_moved", moved, calls=[
                _call(_UNWATCH, url=url, threadId=thread) for url, threads in moved.items() for thread in threads]))
        if owed:
            self.entries.append(self._watch(owed))

    def _watch(self, owed):
        code = self._continuation()
        if code:
            command = _command(self.args, "record", "--continuation") if code == "continuation_missing" else None
            return _entry("watches", code, owed, command=command)
        calls = []
        for url, is_linked in owed.items():
            calls += [] if is_linked else [_call("link_pull_request", url=url, threadId=self.me)]
            calls.append(_call(_WATCH, url=url, threadId=self.me))
        return _entry("watches", "watch_missing", owed, calls=calls, end_turn=True)

    def _continuation(self):
        """None when a one-time task is proven to wake this thread after the watch call has ended its turn."""
        rows = self.seen.schedules(self.handoff_id)
        if rows is None:
            return "continuation_blocked"
        now = time.time()
        # A task without a next run, or with one in the past, has run.
        rows = [row for row in rows if row.get("nextRunAt") is not None
                and (seconds(row["nextRunAt"]) is None or seconds(row["nextRunAt"]) > now)]
        if any(row.get("boundThreadId") == self.me and row.get("enabled") is True
               and row.get("blockedByPolicy") is not True and seconds(row["nextRunAt"]) for row in rows):
            return None
        if rows:
            return "continuation_blocked"
        used = self.record.get("continuations", 0)
        return "continuation_limit" if used >= _limit(self.record) else "continuation_missing"

    def _archive(self):
        old, row = self.old, self.row(self.old)
        mine = bool(self.attempt) and self.attempt["threadId"] == old
        if row is None or row.get("archived") is True:
            if row is not None and mine:
                self._judge_attempt("archive")
            else:
                self.notes.append(_reason("archived_without_check", old))
            return
        if self.entries:
            self.entries.append(_entry("archive", "blocked", [old]))
            return
        rows, _complete = self.seen.listed(self.record["projectId"])
        code = _archive_failure(row, rows.get(old)) or (role_of(self.repo, old) and "role_conflict")
        if not self.is_settled:
            self.entries.append(_entry("archive", "attempt_outstanding", [self.attempt["threadId"]]))
        elif code:
            self.entries.append(_entry("archive", code, [old]))
        elif rows[old].get("pinned") is not False:
            self.entries.append(_entry("archive", "still_pinned", [old], calls=[layout.organize("unpin", old)]))
        else:
            self.entries.append(_entry("archive", "ready", [old],
                                       command=_command(self.args, "record", "--archive-before")))

    # ---- the answer ----
    def answer(self):
        record, idle = self.record or {}, not (self.is_open or self.attempt)
        action = ("none" if idle else "observe" if self.seen is None else "remaining" if self.entries
                  else "done" if self.is_open else "none")
        return {
            "action": action, "groupId": self.group["groupId"], "handoffId": self.handoff_id, "state": self.state,
            "fromLeadThreadId": record.get("fromLeadThreadId"), "toLeadThreadId": record.get("toLeadThreadId"),
            "leadThreadId": self.lead,
            "request": {"purpose": "check", "issuedAt": iso(time.time()), "snapshot": None,
                        "operationId": self.handoff_id},
            "reads": self.reads(), "remaining": self.entries, "pendingDeliveries": self._deliveries(),
            "notes": self.notes, "reasons": self.reasons, "checkCommand": _command(self.args, "status"),
        }

    def _deliveries(self):
        from .transport import derive_outbox_owner_role
        return [item["outboxId"] for item in self.group.get("outbox") or [] if is_pending_outbox(item)
                and (item.get("targetThreadId") == self.lead or derive_outbox_owner_role(self.group, item) == "lead")]


def _archive_failure(thread, listed):
    """Why the present state does not allow the archive. A former lead need not be settled, as in the retirement."""
    if listed is None:
        return MISSING
    try:
        row = observations.parse_row(listed)
    except ValueError:
        return MISSING
    found = archive.lead_failures(thread, row)
    return "busy" if "busy" in found else MISSING if found else None


# ---- commands ----
def status(repo, args, path):
    group = load_group(repo, args, closed=True)
    plan = Plan(repo, args, group)
    if args.lead != plan.lead and not plan.displaced:
        refuse("not_lead", "only the live lead may run this command", where(group, args.lead))
    if group.get("status", "active") != "active":
        plan.attempt = None
    if path is not None:
        plan.use(load(path))
        if plan.seen is not None:
            plan.judge()
            if plan.displaced and not plan.entries:
                refuse("not_lead", "only the live lead may run this command", where(group, args.lead))
    return plan.answer()


def _observed(plan, path):
    """A judged plan for a command that writes. A file that `status` would ask for again is refused."""
    plan.use(load(path))
    if plan.seen is None:
        found = plan.reasons[0]
        refuse(found["code"], f"the file does not prove the present state ({found['id']}); run status again")
    plan.judge()
    return plan


def _accepted(group, args):
    """The accepted handoff that the live lead follows up."""
    require_lead(group, args)
    record = rotation_of(group)
    if record is None or record["state"] not in (ACCEPTED, CANCELLED, FINISHED):
        refuse("no_handoff", "the group has no accepted handoff")
    if record["state"] == CANCELLED:
        refuse("handoff_cancelled", "the handoff is cancelled")
    return record


def _review(record, position):
    bound = record.get("reviewedThrough", record["preparePosition"])
    if position > bound:
        record["reviewedThrough"] = position
    return {"action": "recorded" if position > bound else "unchanged", "reviewedThrough": max(position, bound)}


def _continue(args, record):
    number = record.get("continuations", 0) + 1
    check(number <= _limit(record), "continuation_limit",
          f"{_limit(record)} continuations were used; name the open steps to the user")
    # Stored before the call, so no number is used twice, also when the host forgets a task that has run.
    record["continuations"] = number
    handoff_id = record["handoffId"]
    prompt = (f"Continue the follow-up of lead rotation {handoff_id} (skill t3-branch-coordinator, section \"Rotate "
              f"the lead\"). Run this command and do what it returns: {_command(args, 'status')}\n"
              "`done` means that `finish` follows. If its action is `none`, stop without a message.")
    return {"action": "recorded", "number": number, "hostCall": _call(
        "schedule_task", title=f"Lead rotation follow-up ({handoff_id}, {number})", prompt=prompt,
        schedule={"type": "once", "runAt": iso(time.time() + 120)}, bindToCurrentThread=True,
        clientRequestId=f"{handoff_id}-c{number}")}


def _attempt_archive(repo, args, group, path):
    plan = _observed(Plan(repo, args, group), path)
    codes = [(entry["step"], entry["code"]) for entry in plan.entries]
    check(not plan.attempt or plan.is_settled, "attempt_outstanding",
          "the last archive call can still arrive, or its result needs a decision of the user")
    check(codes == [("archive", "ready")], "steps_open", "run status; the archive is not the next step")
    old, own = plan.row(plan.old), plan.row(args.lead)
    check(own is not None and own["activeRunId"] is not None, MISSING, "the read of the own thread shows no active run")
    group["leadContinuity"] = {**continuity_of(group), "archiveAttempt": {
        "issuedBy": args.lead, "issuedRunId": own["activeRunId"], "threadId": plan.old,
        **{name: old[name] for name in ATTEMPT_STATE}}}
    return {"action": "recorded", "hostCall": layout.organize("archive", plan.old)}


def record(repo, args):
    group = load_group(repo, args)
    with group_transaction(repo, group["targetRef"], stream=group.get("stream"), write=True) as group:
        found = _accepted(group, args)
        if found["state"] == FINISHED:
            refuse("handoff_finished", "the rotation is finished")
        if args.reviewed_through is not None:
            return _review(found, args.reviewed_through)
        return _continue(args, found) if args.continuation else _attempt_archive(repo, args, group, args.archive_before)


def _drop_attempt(plan, waived):
    """Remove an attempt that has no more use. A waiver is the user's decision about one whose call cannot arrive."""
    if not plan.attempt:
        return False
    known = plan.seen is not None
    if known and plan.is_settled or waived and (plan.attempt["issuedBy"] == plan.me or known and plan._issuer_ended()):
        plan.group["leadContinuity"] = {name: value for name, value in continuity_of(plan.group).items()
                                        if name != "archiveAttempt"}
        return True
    return False


def finish(repo, args):
    waived = args.waive.strip() if args.waive is not None else None
    check(waived is None or 1 <= len(waived) <= 512 and waived.isprintable(), "confirmation_invalid",
          "--waive needs the reason in one line")
    group = load_group(repo, args)
    with group_transaction(repo, group["targetRef"], stream=group.get("stream"), write=True) as group:
        found, plan = _accepted(group, args), Plan(repo, args, group)
        is_finished = found["state"] == FINISHED
        check(waived or is_finished or args.file is not None, MISSING, "finish needs --file, or --waive after a yes")
        if args.file is not None:
            _observed(plan, args.file)
            check(waived or is_finished or not plan.entries, "steps_open",
                  "open steps: " + ", ".join(f"{entry['step']} {entry['code']}" for entry in plan.entries))
        changed = _drop_attempt(plan, waived) or not is_finished
        if not is_finished:
            found.update(state=FINISHED, finishedAt=iso(time.time()), **({"waived": waived} if waived else {}))
        tasks = plan.seen.schedules(plan.handoff_id) or [] if plan.seen else []
        return {"action": "finished" if changed else "unchanged", "groupId": args.group,
                "handoffId": found["handoffId"], "state": FINISHED,
                "hostCalls": [_call("delete_scheduled_task", scheduledTaskId=row["scheduledTaskId"]) for row in tasks]}


def run(repo, args):
    if args.rotate_op == "status":
        return status(repo, args, args.file)
    return record(repo, args) if args.rotate_op == "record" else finish(repo, args)
