"""The proofs from the saved transcript for `turn` and `reply`, and the three ways to accept or finish an answer."""
from contextlib import contextmanager
from datetime import datetime
import os
import re
from uuid import uuid4

from communication import host_response
from communication.contracts import decode, digest, require
from communication.group_store import group_transaction
from communication.state import common
from crossrepo import discovery, guard, host
from retirement import messages

from . import inbox, registry, store, wire
from .store import CLAIMED, ITEMS, OPEN, PENDING, REPLIES, Stop

READ_AGE = 60
PAGE = {"limit": 100, "maxCharsPerItem": wire.READ_LIMIT, "runLimit": 50}
QUEUED = "confirmation_queued"


# ---- the own thread ----
class Transcript:
    """The saved messages of the calling thread and its running run."""

    def __init__(self, thread, path):
        self.thread = thread
        reason = "read" if path is None else host.Reads([f"{thread}={path}"], READ_AGE).missing(thread)
        if reason:
            raise self._needed(reason)
        pages = guard._saved_pages(host.load(path, "--own-read"), "--own-read")
        self.found = messages.parse(pages, thread)
        self.head = host_response.header(pages[0]["thread"])
        self.run = self.head.get("activeRunId")
        self.earlier = pages[-1].get("earlierPosition")
        require(host.is_text(self.run), "--own-read shows no running run")

    def _needed(self, reason, **more):
        return Stop("evidence_required", calls=[{"tool": "t3_thread_read", "args": {
            "threadId": self.thread, **PAGE, **more}}], missing=[{"threadId": self.thread, "reason": reason}])

    def _asked(self, first=False):
        """The messages to this thread in the running run, or only the `first` one of the thread."""
        asked = [item for item in self.found.items if item["type"] == "user_message"]
        if not (self.found.whole if first else self.found.holds_start_of(self.run)):
            raise self._needed("read", beforePosition=self.earlier)
        return asked[:1] if first else [item for item in asked if item.get("runId") == self.run]

    def ordered(self, marker, name, *, first=False):
        """The messages with this marker line in the running run, or only the `first` message of the thread."""
        return [item for item in self._asked(first) if f"{marker} {name}" in messages.text_of(item).splitlines()]

    def refreshed(self, token, epoch):
        """The start of the running run in seconds, when the doorbell with this token began it, or None."""
        for item in self._asked()[:1]:
            text = messages.text_of(item)
            if _is_agent_message(item, self.thread) and not messages.is_cut([item]) and token in text and (
                    wire.doorbell_epoch(text) == epoch):
                return _seconds(self.found.runs.get(self.run, {}).get("startedAt"))
        return None

    def prints(self, line):
        """Whether an answer of this thread has this line. The last line of a cut text can be longer."""
        return line is not None and any(
            line in map(str.strip, messages.text_of(guard._complete_lines(item)).splitlines())
            for item in self.found.items if item["type"] == "assistant_message"
            and (item.get("visibility"), item.get("sourceThreadId")) == ("local", self.thread))


def _is_agent_message(item, thread):
    """Whether another thread sent this message to `thread` with an MCP tool."""
    return [item.get(name) for name in ("visibility", "sourceThreadId", "createdBy", "creationSource")] == [
        "local", thread, "agent", "mcp"]


def _seconds(value):
    """A host time such as 2026-12-29T09:00:00.000Z in seconds, or None for anything else."""
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%f%z").timestamp()
    except (TypeError, ValueError):
        return None


def _holds(shown, part):
    """Whether these words stand there and are not cut out of a longer word. Other scripts have no such borders."""
    start, stop = (r"(?<![0-9A-Za-z_])" if re.match(r"[0-9A-Za-z_]", part) else "",
                   r"(?![0-9A-Za-z_])" if re.search(r"[0-9A-Za-z_]\Z", part) else "")
    return re.search(start + re.escape(part) + stop, shown) is not None


def names(text, name, tail=""):
    """The match of a label, branch or stream that is no part of a longer one, or None."""
    return re.search(rf"(?<![0-9A-Za-z_/-]){re.escape(name)}(?![0-9A-Za-z_/-]|\.[0-9A-Za-z]){tail}", text)


class Statement:
    """Quotes that a human typed in this thread. At least one of them stands in the running run."""

    def __init__(self, talk, quotes):
        self.talk, self.rows, self.items, self.queued = talk, [], [], False
        for quote in quotes:
            item = next((item for item in talk.found.items if item.get("messageId") == quote["messageId"]), None)
            reason = "message_not_found" if item is None else messages.human_failure(talk.found, item)
            if reason not in (None, QUEUED) or messages.is_cut([item]) or not _holds(
                    messages.text_of(item), quote["text"].strip()):
                raise Stop("not_human", reason=reason if reason not in (None, QUEUED) else "not_a_complete_part")
            self.queued |= reason == QUEUED
            self.items.append(item)
            self.rows.append({"messageId": quote["messageId"], "runId": item.get("runId"), "text": quote["text"]})
        if all(item.get("runId") != talk.run for item in self.items):
            raise Stop("not_human", reason="not_in_the_running_run")

    def names(self, label, rev):
        """Whether a quote names this label. Another revision is another name."""
        found = [names(row["text"], label.partition(" ")[0], r"(?:\s*r(\d+))?") for row in self.rows]
        return any(match and match[1] in (None, str(rev)) for match in found)

    @property
    def is_fresh(self):
        """One message that was typed after the last run ended."""
        return not self.queued and len({row["messageId"] for row in self.rows}) == 1

    def check_shown(self, label, rev, texts, block):
        """Stop unless an earlier run showed all `texts` before each quoted message."""
        if self.queued and (rev > 1 or not self.names(label, rev)):
            # The user may have typed it before this version was on the screen.
            raise Stop("item_changed", label=label, text=block)
        wanted = [wire.plain(part) for part in texts]
        for quoted in self.items:
            shown = {}
            for item in self.talk.found.items:
                run = item.get("runId")
                if (item["type"] == "assistant_message" and run not in (None, quoted.get("runId"))
                        and item["position"] < quoted["position"]):
                    # The host can split one answer over several messages, also inside a text.
                    shown[run] = wire.plain(f"{shown.get(run, '')} {messages.text_of(item)}")
            if not any(all(messages._shows(seen, part) for part in wanted) for seen in shown.values()):
                raise Stop("not_shown", label=label, text=block)


# ---- the hub turn ----
def turn(args):
    """`turn` with what the own thread proves. Only the pending token needs a read. An unknown one is ignored."""
    state = registry.fence(store.read(), args)
    if args.item is not None:
        return inbox.show(state, args.item)
    talk, started, pending = None, None, registry.is_pending(state, args.refresh)
    if pending or args.own_read is not None:
        missing = args.own_read is None or not os.path.exists(args.own_read)
        talk = Transcript(args.thread, None if missing else args.own_read)
    if pending:
        started = talk.refreshed(args.refresh, args.epoch)
    return inbox.turn(args, state, talk, started)


# ---- reply ----
def _answerable(state, name):
    kind, item = store.find(state, name)
    if kind != ITEMS:
        raise Stop("unknown_item")
    if item["state"] != OPEN:
        reason = store.refusal(item) if item["state"] == CLAIMED or item["reason"] != store.RESOLVED else "closed"
        raise Stop("closed" if item["state"] == store.INFO or reason == store.DISMISSED else reason,
                   label=store.label(state, item))
    return item


def _option_text(item, option):
    options = item["envelope"].get("options", [])
    require(option is None or 1 <= option <= len(options), "--option names no option of this item")
    return options[option - 1] if option else None


def _live_lead(args, item):
    """The current group of an open item, whose lead takes work."""
    label = {"label": item["label"]}
    group = inbox.group_of(item["source"])
    if group is None:
        raise Stop(store.GROUP_CLOSED, **label)
    if inbox.closed_decision(group, item):
        raise Stop(store.DECISION_CLOSED, **label)
    lead, reads = group["leadThreadId"], host.Reads(args.read, READ_AGE)
    missing = reads.missing(lead)
    if missing:
        raise Stop(**host.evidence_required({lead: missing}))
    row = reads.thread(lead)
    reason = host.inactive(row)
    if reason:
        raise Stop("lead_inactive", reason=reason, link=(row or {}).get("link") or discovery.lead_link(group) or lead,
                   **label)
    return group


def reply(args):
    state, quotes = registry.fence(store.read(), args), wire.quotes(args.quotes)
    item = _answerable(state, args.item)
    label, option_text = store.label(state, item), _option_text(item, args.option)
    group = _live_lead(args, {**item, "label": label})
    talk = Transcript(args.thread, args.own_read)
    statement = digest([item["number"], item["rev"], quotes, args.option])
    # The newest one counts: a lead takeover makes a second reply of the same words.
    old = next((row for row in reversed(state[REPLIES])
                if row["statement"] == statement and row["hub"] == args.thread), None)
    lead = group["leadThreadId"]
    if old and (old["run"] != talk.run or old["state"] != PENDING):
        raise Stop("unconfirmed", label=label, replyId=old["id"])
    if old and old["source"]["lead"] == lead:
        return {"outcome": "ready", "label": label, "replyId": old["id"], "hostCall": old["call"]}
    said, block = Statement(talk, quotes), wire.item(label, inbox.current(item, group))
    if item["strict"] and not (said.queued and item["rev"] > 1) and not (
            said.is_fresh and said.names(label, item["rev"])):
        raise Stop("confirm_here", label=label, text=block)
    said.check_shown(label, item["rev"], wire.item_texts(label, item["envelope"]), block)
    with store.change() as state:
        registry.fence(state, args)
        item = _answerable(state, store.version(state, item))
        for row in state[REPLIES]:
            if row["number"] == item["number"] and row["state"] == PENDING:
                store.end(state, row, store.SUPERSEDED, reported=True)
        item["listed"] = True       # The proof above says so, also when no later turn confirmed the batch.
        source, name = inbox.source_of(item["source"]["repository"], group), "kr-" + uuid4().hex
        call = wire.send(lead, "kerrigan-reply-", (name, args.epoch), wire.reply(
            name, label, args.epoch, item, said.rows, args.option))
        store.add(state, REPLIES, PENDING, id=name, statement=statement, number=item["number"], rev=item["rev"],
                  epoch=args.epoch, hub=args.thread, run=talk.run, quotes=said.rows, option=args.option,
                  optionText=option_text, source=source, call=call)
        return {"outcome": "ready", "label": label, "replyId": name, "hostCall": call}


# ---- the receiver ----
def check_message(state, talk, found, record, unknown):
    """Stop unless one of the found messages is exactly the ordered one from its hub. `unknown` means no record."""
    refused = "message_not_found"
    for item in found:
        ours, text = _is_agent_message(item, talk.thread), messages.text_of(item).strip()
        if ours and record is None:
            hub = state["registry"]["threadId"] if state and state["registry"] else None
            now = store.epoch(state) if state else None
            refused = (store.STALE_EPOCH if _epoch_of(text) not in (None, now) else
                       unknown if item.get("senderThreadId") == hub else "foreign_sender")
        elif not ours or item.get("senderThreadId") != record["hub"]:
            refused = "foreign_sender"
        elif messages.is_cut([item]) or text != record["call"]["args"]["message"].strip():
            refused = "message_changed"
        else:
            return
    raise Stop(refused)


def _epoch_of(text):
    """The epoch that an unknown message claims, or None."""
    try:
        return decode(text.rpartition("\n")[2])["epoch"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None


@contextmanager
def _claiming(args):
    """The state for a claim by the current lead. No decision of its group closes before the write."""
    repository = str(common("."))
    require(args.group is not None, "--group is required")
    with inbox.led(args.group, args.lead) as group, group_transaction(
            ".", group["targetRef"], stream=group.get("stream"), write=False) as group, store.change() as state:
        yield state, group, store.group_key({"repository": repository, "groupId": args.group})


def _claim(state, group, key, item, quotes, option):
    """Give an open item to the lead of its group."""
    if item is None or store.group_key(item["source"]) != key:
        raise Stop("unknown_item" if item is None else "wrong_target")
    if item["state"] != OPEN:
        raise Stop(store.refusal(item) if item["state"] != store.INFO else "unknown_item")
    if inbox.closed_decision(group, item):
        raise Stop(store.DECISION_CLOSED)
    item.update(state=CLAIMED, claimId="kc-" + uuid4().hex[:16], answer=_answer(item, quotes, option))


def _answer(item, quotes, option):
    return {"quotes": quotes, "option": option, "optionText": _option_text(item, option)}


def _accepted(state, item, outcome):
    return {"outcome": outcome, "label": store.label(state, item), "answer": item["answer"],
            "commandPrefix": inbox.command_prefix(item)}


def accept_reply(args):
    talk = Transcript(args.lead, args.own_read)
    found = talk.ordered(wire.REPLY, args.reply)
    with _claiming(args) as (state, group, key):
        row = store.by_id(state, REPLIES, args.reply)
        check_message(state, talk, found, row, "unknown_item")
        if store.group_key(row["source"]) != key:
            raise Stop("wrong_target")
        item = next((item for item in state[ITEMS] if item["number"] == row["number"]), None)
        if row["state"] == store.ACCEPTED:
            return _accepted(state, item, "already_accepted")
        if row["state"] == store.CLOSED:
            raise Stop({store.APPLIED: store.ANSWERED, "lead_changed": "not_lead"}.get(row["reason"], row["reason"]))
        _claim(state, group, key, item, [quote["text"] for quote in row["quotes"]], row["option"])
        row["state"] = store.ACCEPTED
        return _accepted(state, item, "accepted")


def accept_local(args):
    """Claim an item with words from the coordinator thread. The user may correct them until a command exists."""
    words = [wire.answer(args.answer)]
    with _claiming(args) as (state, group, key):
        kind, item = store.find(state, args.local, exact=True)
        item = item if kind == ITEMS else None
        if item and item["state"] == CLAIMED and store.group_key(item["source"]) == key and not any(
                row["number"] == item["number"] and row["state"] == store.ACCEPTED for row in state[REPLIES]):
            if (item["answer"]["quotes"], item["answer"]["option"]) == (words, args.option):
                return _accepted(state, item, "already_accepted")
            if inbox.commands(group, item):
                return _accepted(state, item, "in_progress")    # Also when that command has closed the decision.
            if inbox.closed_decision(group, item):
                raise Stop(store.DECISION_CLOSED)
            item["answer"] = _answer(item, words, args.option)
        else:
            _claim(state, group, key, item, words, args.option)
        return _accepted(state, item, "accepted")


def finish_item(args, repository, name):
    """`--done` for an item. The group comes from the record when the caller leaves it out."""
    source = store.find(store.read(), name)[1]["source"]
    if source["repository"] != repository:
        raise Stop("wrong_target")
    with inbox.led(args.group or source["groupId"], args.lead) as group, store.change() as state:
        _kind, item = store.find(state, name)
        if store.group_key(item["source"]) != store.group_key({"repository": repository, "groupId": group["groupId"]}):
            raise Stop("wrong_target")
        if item["state"] == CLAIMED:
            store.end(state, item, store.APPLIED, reported=True)
        elif item["state"] != store.CLOSED:
            raise Stop("not_claimed")
        elif item["reason"] not in (store.APPLIED, store.RESOLVED):
            raise Stop(store.refusal(item))
        return {"outcome": "done", "label": store.label(state, item)}
