"""The asking side: one ordered send for each event, and one final outcome of its answer (`ask`, `collect`)."""
import os
import time

from communication import host_response
from communication.contracts import encode, require
from crossrepo import host
from retirement import messages

from . import peers, probe, resuming, sessions, wire
from .journal import FINAL, ORDERED, RESERVED, SENT, Journal, sent_name

READ_LIMIT, SEND_SECONDS, EVIDENCE_SECONDS, WAIT_LIMIT_MS = 60, 15, 30, 45000
ENDED = ("completed", "failed", "cancelled", "interrupted", "rolled_back")
CANDIDATE = ("projectId", "groupId", "threadId", "targetRef", "stream", "link")
PAGE = {"limit": 100, "maxCharsPerItem": 20000, "runLimit": 50}
FALLBACK = "Use another resource, or ask the user. Do not send a second question for this event."
NEXT_STEP = {
    "released": "Continue only when resourceNow is free. It is no reservation.",
    "idle_retained": "Somebody keeps it on purpose. Ask the user or use another resource. Never take it over.",
    "fact_answered": "Use the answer as data, together with its references.",
    "not_owned": f"Check the resource once more. {FALLBACK}", "declined": f"Check once more. {FALLBACK}",
}


def _wait_seconds(args):
    raw = args.wait_seconds or os.environ.get("T3_PEER_INQUIRY_WAIT_SECONDS") or "90"
    require(raw.isascii() and raw.isdigit() and 30 <= int(raw) <= 300, "the wait is an integer from 30 to 300 seconds")
    return int(raw)


# ---- ask ----
def _pause(group, decision_id, kind, subject):
    """The open pause of a Worker whose first option waits for exactly this subject."""
    decision = (group.get("decisions") or {}).get(decision_id) or {}
    require(decision.get("status") == "open" and decision.get("taskId"), "no open pause of a task has this decision ID")
    option = (decision.get("options") or [None])[0]
    words = option.split(" ", 2) if isinstance(option, str) else []
    if len(words) == 3 and words[0] == wire.RELEASE_OPTION:
        words = wire.pause_option(wire.OCCUPANCY, wire.canonical(*words[1:])).split(" ", 2)
    require(" ".join(words) == wire.pause_option(kind, subject), "the first option of this pause names another subject")
    return {"decisionId": decision_id, "taskId": decision["taskId"], "option": option,
            "originReceiptId": decision.get("originReceiptId")}


def _send_before(record):
    return wire.moment(record["createdAt"]) + SEND_SECONDS


def _asked(record, outcome="already_asked"):
    ordered = record["state"] != RESERVED
    call = ordered and {"tool": "t3_thread_send", "args": {
        "threadId": record["target"]["leadThreadId"], "mode": "queue",
        "clientRequestId": f"peer-{record['inquiryId']}", "message": wire.render_inquiry(record)}}
    shown = {name: record[name] for name in ("inquiryId", "eventId", "state", "target", "deadline")}
    return {"outcome": outcome, **shown,
            "sendBefore": wire.iso(_send_before(record)) if ordered else None,
            "hostCall" if outcome == "ready" else "issuedCall": call or None}


def ask(args):
    wait = _wait_seconds(args)
    repository, group = peers.own_group(args)
    chosen = host.load(args.candidate, "--candidate")
    wire.closed(chosen, "candidate", CANDIDATE)
    if args.resource:
        kind, subject = wire.OCCUPANCY, wire.resource_subject(host.load(args.resource, "--resource"))
    else:
        kind, subject = wire.FACT, wire.question_subject(host.load(args.question, "--question"))
    target = {"projectId": chosen["projectId"], "groupId": chosen["groupId"], "leadThreadId": chosen["threadId"]}
    event, store = args.event or args.decision, Journal(repository.common)
    require(wire.is_text(event), "invalid event ID")
    inquiry, name = wire.inquiry_id(group["groupId"], event, target, kind, subject), sent_name(group["groupId"], event)
    record = store.read(SENT, name)
    if record and record["inquiryId"] != inquiry:
        return {"outcome": "event_conflict", "inquiryId": record["inquiryId"]}
    if record and record["state"] != RESERVED:
        return _asked(record)
    require(target["groupId"] != group["groupId"], "the own group cannot be asked")
    pause = _pause(group, args.decision, kind, subject) if args.decision else None
    step, reason = peers.Neighbours(args, repository, READ_LIMIT).check(target)
    if step or reason:
        return step or {"outcome": "target_changed", "reason": reason}
    audit = sessions.bind(".", group, inquiry)
    with store.lock(SENT):
        record = store.read(SENT, name) or {
            "version": 1, "state": RESERVED, "inquiryId": inquiry, "eventId": event, "kind": kind, "subject": subject,
            "source": peers.peer(group), "target": target, "pause": pause, "audit": None, "createdAt": None,
            "deadline": None, "runId": None, "final": None, "resume": None}
        if record["inquiryId"] != inquiry:
            return {"outcome": "event_conflict", "inquiryId": record["inquiryId"]}
        if record["state"] == RESERVED:
            store.write(SENT, name, {**record, "audit": record["audit"] or audit})
    sessions.admit(store, SENT, name, ".", group)
    with store.lock(SENT):
        record = store.read(SENT, name)
        if record["state"] != RESERVED:
            return _asked(record)
        now = time.time()
        record.update(state=ORDERED, createdAt=wire.iso(now), deadline=wire.iso(now + wait))
        store.write(SENT, name, record)
    # A slow disk can use up the time to send. The question is lost then, and `collect` ends it.
    return _asked(record, "ready" if time.time() < _send_before(record) else "already_asked")


# ---- collect ----
def _replies(page, record):
    """{reply text: (reply, finish time)} of the marked run. The host can split a long text over several messages."""
    found, items = {}, _answers(page, record)
    for number, first in enumerate(items):
        joined = ""
        for last in items[number:]:
            joined += messages.text_of(last)
            for reply in wire.replies_at(joined, record, len(messages.text_of(first))):
                at = wire.moment(last["updatedAt"])
                found[encode(reply)] = reply, min(at, found.get(encode(reply), (None, at))[1])
            if len(joined) - len(messages.text_of(first)) > wire.REPLY_LIMIT:
                break
    return found


def _answers(page, record):
    return [item for item in page.items if item["type"] == "assistant_message" and item.get("runId") == record["runId"]
            and host_response.is_local(item, page.thread)]


def _find_run(page, record, complete):
    """(run ID, None) of the one run that the message started, (None, None) while it is queued, or (None, reason)."""
    if page is None:
        return None, "evidence_incomplete" if record["runId"] else "delivery_unproven"
    if record["runId"]:
        return record["runId"], None
    marker, created = f"{wire.INQUIRY} {record['inquiryId']}", wire.moment(record["createdAt"])
    if not page.whole and not (page.items and wire.moment(page.items[0]["updatedAt"]) < created):
        return None, "evidence_incomplete"
    # A marked message of an unproven source proves no run, but it still counts, so it cannot hide a second one.
    runs = [run if host_response.is_local(item, page.thread) else None for item in page.items
            for run in messages.marked_runs(page, [item], marker, record["source"]["leadThreadId"])]
    if runs == [None] and not complete:
        return None, None
    return (runs[0], None) if len(set(runs)) == 1 and runs[0] else (None, "delivery_unproven")


def _result(page, record, complete):
    """(outcome, reason, reply) that the page proves, or None while the run can still answer.

    `complete` says that the page was read after the deadline.
    """
    deadline, run = wire.moment(record["deadline"]), page.runs.get(record["runId"], {})
    ended = run.get("status") in ENDED
    if not ended and not complete:
        return None
    if not page.holds_start_of(record["runId"]) or messages.is_cut(_answers(page, record)):
        return "unreachable", "evidence_incomplete", None
    accepted = [reply for reply, at in _replies(page, record).values() if at <= deadline]
    if accepted:
        return (accepted[0]["status"], accepted[0]["reason"], accepted[0]) if len(accepted) == 1 else (
            "unreachable", "no_valid_reply", None)
    if ended and not (run.get("completedAt") and wire.moment(run["completedAt"]) > deadline):
        return "unreachable", "no_valid_reply" if run["status"] == "completed" else "run_failed", None
    started = run.get("startedAt") and wire.moment(run["startedAt"]) <= deadline
    return "timeout", "not_finished" if started else "not_started", None


def _load_page(args, record):
    """(page, time of the read, None) or (None, None, reason). The page of a deleted thread is None."""
    thread, reads = record["target"]["leadThreadId"], host.Reads(args.read, READ_LIMIT)
    reason = reads.missing(thread)
    taken = None if reason else os.stat(reads.files[thread]).st_mtime
    if reason or taken < wire.moment(record["createdAt"]):
        return None, None, reason or "stale"
    page = reads.thread(thread) and messages.parse([host.load(reads.files[thread], "--read")], thread)
    return page, taken, None


def _open_step(record, now, reason=None):
    """The next read-only call while there is no outcome. `reason` says why the page must be read first."""
    thread, left = record["target"]["leadThreadId"], wire.moment(record["deadline"]) - now
    read = peers.thread_call(thread, **PAGE)
    if left <= 0 or reason and record["runId"] is None:
        return peers.evidence_required([(read, thread, reason or "stale")])
    # A queued message has no run yet. Without an ID the wait is for the run that keeps the thread busy.
    run = {"runId": record["runId"]} if record["runId"] else {}
    wait = {"tool": "t3_thread_wait", "save": None, "args": {
        "threadId": thread, **run, "timeoutMs": max(1, min(WAIT_LIMIT_MS, int(left * 1000)))}}
    # The wait can report the end of the run before the deadline. Only this read shows it to `collect`.
    return {"outcome": "waiting", "inquiryId": record["inquiryId"], "deadline": record["deadline"], "calls": [wait],
            "readAfterEnd": read}


def _change(store, name, record, **fields):
    """Store new facts of an open inquiry. A final outcome of another process wins."""
    with store.lock(SENT):
        stored = store.read(SENT, name)
        if stored["final"] is None:
            require(stored["runId"] in (None, fields.get("runId", stored["runId"])), "another run is already stored")
            stored.update(fields)
            store.write(SENT, name, stored)
        return stored


def _advance(args, store, name, record):
    """(record, next step or None when the outcome is final)."""
    now, page = time.time(), None
    if args.send_failed:
        require(record["runId"] is None, "the message was sent, because its run is known")
        result = "unreachable", f"send_{args.send_failed}", None
    elif now > wire.moment(record["deadline"]) + EVIDENCE_SECONDS:
        result = ("timeout", "not_finished", None) if record["runId"] else ("unreachable", "delivery_unproven", None)
    else:
        page, taken, reason = _load_page(args, record)
        if reason:
            return record, _open_step(record, now, reason)
        complete = taken >= wire.moment(record["deadline"])
        run, reason = _find_run(page, record, complete)
        if run and run != record["runId"]:
            record = _change(store, name, record, runId=run)
        result = ("unreachable", reason, None) if reason else run and _result(page, record, complete)
        if result is None:
            return record, _open_step(record, now)
    outcome, reason, reply = result
    return _change(store, name, record, state=FINAL, final={
        "outcome": outcome, "reason": reason, "reply": reply, "late": False}), None


def _is_late(args, record):
    """Whether a saved page shows another reply than the accepted one."""
    if record["runId"] is None or not args.read:
        return False
    page = _load_page(args, record)[0]
    known = encode(record["final"]["reply"])
    return page is not None and any(text != known for text in _replies(page, record))


def collect(args):
    repository, group = peers.own_group(args)
    store, name = Journal(repository.common), sent_name(group["groupId"], args.event)
    record = store.read(SENT, name)
    require(record is not None and record["state"] != RESERVED, "no question was sent for this event")
    if record["final"] is None:
        if args.run_id:
            record = _change(store, name, record, runId=args.run_id)
        record, step = _advance(args, store, name, record)
        if step:
            return step
    late, final = record["final"]["late"] or _is_late(args, record), record["final"]
    if final["outcome"] == "released":
        # Somebody can take the resource again at any time, so its state is never stored.
        final = {**final, "resourceNow": probe.state(record["subject"], probe.Budget(peers.PROBE_SECONDS))}
    resume = resuming.resume(".", group, {**record, "final": final})
    if late != record["final"]["late"] or resume and resume != record["resume"]:
        with store.lock(SENT):
            record = store.read(SENT, name)
            record["final"]["late"], record["resume"] = late, resume or record["resume"]
            store.write(SENT, name, record)
    sessions.conclude(store, SENT, name, ".", group["leadThreadId"])
    return {"inquiryId": record["inquiryId"], "terminal": True, **final, "late": late, "resume": resume,
            "nextStep": NEXT_STEP.get(final["outcome"], FALLBACK)}
