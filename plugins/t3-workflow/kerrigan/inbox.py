"""The inbox: `route` and `publish` for coordinators, `turn` and `retire` for the hub, and the autonomous filter."""
from contextlib import contextmanager, suppress
from pathlib import Path
import time

from communication.contracts import digest, encode, require
from communication.group_store import (
    GROUPS_DIR_NAME, TERMINAL_DECISION_STATUSES, find_group, group_slot_key, read_private_json,
    repo_groups_lock,
)
from communication.state import common
from crossrepo import discovery, guard, host
from sidebar import records

from . import registry, store, wire
from .store import CLAIMED, CLOSED, INFO, ITEMS, OPEN, REPLIES, REQUESTS, SENT, Stop

OUTPUT_LIMIT = 16000
AUTONOMOUS_EVENTS = ("pr-opened", "pr-merged", "settled", "autonomous-ended")
HUMAN_BLOCKER = "external-blocker-requires-human"


# ---- groups ----
def source_of(repository, group):
    """What a record keeps of its group. The link never belongs to an earlier lead."""
    lead = group["leadThreadId"]
    return {"repository": str(repository), "groupId": group["groupId"], "project": group["project"],
            "targetRef": group["targetRef"], "stream": group.get("stream") or "", "lead": lead,
            "link": discovery.lead_link(group) or lead}


def current(item, group):
    """The item with the link of the thread that leads its group now. The stored one is as old as the last turn."""
    return {**item, "source": source_of(item["source"]["repository"], group)}


def slot_group(source):
    """The group in the slot of a stored source, or None when it is closed. An unreadable record proves nothing."""
    path = Path(source["repository"], GROUPS_DIR_NAME, "groups",
                group_slot_key(source["targetRef"], source["stream"]) + ".json")
    group = read_private_json(path)
    records._check_group(group, path)
    return group if group.get("status", "active") == "active" else None


def group_of(source):
    """The active group of a stored source, or None when it is gone."""
    group = slot_group(source)
    return group if group and group["groupId"] == source["groupId"] else None


def closed_decision(group, item):
    """The final status of the group decision that an item shows, or None."""
    name = item["envelope"].get("decision")
    status = ((group.get("decisions") or {}).get(name) or {}).get("status") if name else None
    return status if status in TERMINAL_DECISION_STATUSES else None


@contextmanager
def led(group_id, lead):
    """The group, kept from a takeover and a close, when this thread leads it. Otherwise it stops."""
    with repo_groups_lock(".", write=False):
        group = find_group(".", group_id=group_id, strict=True)
        if group is None or group.get("status", "active") != "active":
            raise Stop(store.GROUP_CLOSED)
        if group["leadThreadId"] != lead:
            raise Stop("not_lead")
        yield group


def _own_group(args):
    group = find_group(".", group_id=args.group, strict=True)
    require(group is not None and group.get("status", "active") == "active", "this group does not exist or is closed")
    require(group["leadThreadId"] == args.lead, "the calling thread does not lead this group")
    return str(common(".")), group


# ---- route ----
def command_prefix(item):
    return item["claimId"] + "-"


def commands(group, item):
    """What already exists for a claim: rows that were admitted, and command files whose submit broke off."""
    prefix, rows = command_prefix(item), group.get("commands") or {}
    found = [{"commandId": name, "state": "admitted", "status": row.get("status")}
             for name, row in rows.items() if name.startswith(prefix)]
    folder = Path(item["source"]["repository"], GROUPS_DIR_NAME, "commands")
    for path in sorted(folder.glob(f"{group['groupId']}-{prefix}*.json")):
        name = path.stem[len(group["groupId"]) + 1:]
        if name not in rows:
            frozen = read_private_json(path)
            found.append({"commandId": name, "state": "frozen", "command": frozen["command"],
                          "payload": frozen.get("payload")})
    return found


def item_facts(state, item, group):
    """An unfinished item for its coordinator."""
    label = store.label(state, item)
    facts = {"label": label, "version": store.version(state, item), "state": item["state"],
             "sourceId": item["sourceId"]}
    if item["state"] == OPEN:
        return {**facts, "text": wire.item(label, current(item, group))}
    return {**facts, "answer": item["answer"], "commandPrefix": command_prefix(item),
            "commands": commands(group, item)}


def belongs(request, key, group):
    """Whether this group has to finish a claimed request. A launch belongs to the group that its thread founded."""
    target = request["target"]
    if target["groupId"] is not None:
        return key == (target["repository"], target["groupId"])
    leads = [group["leadThreadId"], *(row["threadId"] for row in group.get("previousLeads") or ())]
    return (key[0] == target["repository"] and request["claimedBy"] in leads
            and discovery.in_slot(group, target["targetRef"], target["stream"]))


def route(args):
    empty = {"items": [], "requests": []}
    try:
        if store.read() is None:
            return {"outcome": "direct", "reason": "none", **empty}
        repository, group = _own_group(args)
        busy = False
        try:
            state = store.snapshot()
        except store.Busy:
            # The file is always whole, so the unfinished items are still known.
            busy, state = True, store.read()
    except store.Damaged as exc:
        return {"outcome": "direct", "reason": "damaged", "note": f"Kerrigan is not available: {exc}", **empty}
    key = repository, args.group
    unfinished = {
        "items": [item_facts(state, item, group) for item in state[ITEMS] if item["state"] in (OPEN, CLAIMED)
                  and key == (item["source"]["repository"], item["source"]["groupId"])],
        "requests": [{"label": store.label(state, row), "requestId": row["id"], "state": row["state"],
                      "quotes": [quote["text"] for quote in row["quotes"]], "context": row["context"]}
                     for row in state[REQUESTS] if row["state"] == CLAIMED and belongs(row, key, group)]}
    reason = "busy" if busy else registry.unusable(state, host.Reads([], 0))
    if reason == "unproven":
        return {**host.evidence_required({state["registry"]["threadId"]: "read"}), **unfinished}
    return {"outcome": "direct", "reason": reason, **unfinished}


# ---- publish ----
def passes(session, data):
    """Whether the hub gets this envelope while the session of the group has this state."""
    if session is None or not session["enabled"]:
        return True
    if data["kind"] == wire.MILESTONE:
        return data["event"] in AUTONOMOUS_EVENTS
    name = data.get("pendingDecision")
    return name is not None and any(
        row.get("id") == name and row.get("status") == "pending" and row.get("category") == HUMAN_BLOCKER
        for row in session.get("pendingDecisions") or ())


def _source_id(args, data, session):
    """The durable ID of the item. Each session counts its pending decisions from PD-001 again."""
    if "pendingDecision" not in data:
        require(args.source_id is not None, "--source-id is required")
        return wire.source_id(args.source_id)
    require(args.source_id is None, "--source-id is left out with pendingDecision")
    require(session is not None and (session["enabled"] or any(
        row.get("id") == data["pendingDecision"] for row in session.get("pendingDecisions") or ())),
        "pendingDecision names no entry of the session of this group")
    return f"{session['sessionId']}:{data['pendingDecision']}"


def publish(args):
    data = wire.envelope(args.envelope)
    require(args.source_id is None or wire.source_id(args.source_id), "invalid --source-id")
    try:
        if store.read() is None:
            raise Stop("direct", reason="none")
        repository, group = _own_group(args)
        try:
            session, damage = guard.group_session(".", group), None
        except guard.READ_ERRORS as exc:
            session, damage = None, str(exc)
            if "pendingDecision" in data:
                raise Stop("direct", reason="session_damaged", note=damage) from None
        name = _source_id(args, data, session)
        reads = host.Reads(args.read, registry.READ_AGE)
        with repo_groups_lock(".", write=False):
            _repository, group = _own_group(args)
            with store.change() as state:
                item = Publication(args, state, data, name, source_of(repository, group))
                return item.store(group, registry.unusable(state, reads), passes(session, data), damage)
    except store.Busy:
        return {"outcome": "direct", "reason": "busy"}
    except store.Damaged as exc:
        return {"outcome": "direct", "reason": "damaged", "note": f"Kerrigan is not available: {exc}"}


class Publication:
    """One envelope of a proven lead against the locked state."""

    def __init__(self, args, state, data, name, source):
        self.args, self.state, self.data, self.name, self.source = args, state, data, name, source
        self.identity = wire.identity(source["repository"], source["groupId"], name)
        self.item = next((row for row in state[ITEMS] if row["identity"] == self.identity), None)

    def _own(self, row):
        return store.group_key(row["source"]) == store.group_key(self.source)

    def _pruned(self):
        return self.state["identities"].get(store.group_key(self.source), {"numbers": {}})["numbers"]

    def _target(self):
        """The unfinished item that a summary or resolution ends, or None when it has already ended."""
        name = self.data.get("resolves")
        if name is None:
            return None
        generation, number, _rev = store.parse_label(name, exact=True)
        if generation == self.state["generation"] and number in self._pruned().values():
            return None
        try:
            _kind, row = store.find(self.state, name, exact=True, missing="unknown")
        except Stop as exc:
            require(exc.result["outcome"] != "unknown", f"resolves names no item of this group: {name}")
            raise
        require("envelope" in row and self._own(row), f"resolves names no item of this group: {name}")
        return row if row["state"] in (OPEN, CLAIMED) else None

    def _resolve(self):
        """Apply `resolves`. Return whether this envelope closes an item."""
        target = self._target()
        if target:
            store.end(self.state, target, store.RESOLVED, reported=True)
        return "resolves" in self.data

    def store(self, group, reason, allowed, damage):
        number = self.item["number"] if self.item else self._pruned().get(self.identity)
        if number and not (self.item and self.item["state"] in (OPEN, INFO)):
            with suppress(Stop):
                self._resolve()
            return {"outcome": "closed", "label": store.label(self.state, self.item or {"number": number, "rev": 1})}
        reason = reason or damage and "session_damaged"
        closes = self._resolve()
        if reason or not allowed:
            if closes:
                return {"outcome": "closed", "resolves": self.data["resolves"]}
            return {"outcome": "direct", "reason": reason, **({"note": damage} if damage else {})} if reason else {
                "outcome": "filtered"}
        self._check_decision(group)
        strict = self.args.strict or bool(self.item and self.item["strict"])
        content = digest([self.data, strict])
        repeated = self.item is not None and self.item["digest"] == content
        if not repeated:
            self._save(content, strict)
        label, number, rev = store.label(self.state, self.item), self.item["number"], self.item["rev"]
        token = registry.doorbell_token(self.state, number, rev, not repeated)
        return {"outcome": "ready", "label": label, "rev": rev, "repeated": repeated, "hostCall": wire.doorbell(
            self.state["registry"]["threadId"], store.epoch(self.state), label, number, rev, wire.place(self.source),
            token)}

    def _check_decision(self, group):
        name = self.data.get("decision")
        require(name is None or name in (group.get("decisions") or {}), f"this group has no decision {name}")
        status = closed_decision(group, {"envelope": self.data})
        if status:
            raise Stop(store.DECISION_CLOSED, status=status)

    def _save(self, content, strict):
        kept = {"digest": content, "envelope": self.data, "strict": strict, "source": self.source, "listed": False,
                "state": OPEN if self.data["kind"] in wire.QUESTIONS else INFO}
        if self.item is None:
            require(self.args.update is None, "--update needs an item with this source ID")
            self.item = store.add(self.state, ITEMS, kept.pop("state"), identity=self.identity, sourceId=self.name,
                                  **kept)
            return
        label = store.label(self.state, self.item)
        shown = {"label": label, "rev": self.item["rev"],
                 "text": wire.item(label, {**self.item, "source": self.source})}
        if self.args.update is None:
            raise Stop("exists", **shown)
        generation, number, rev = store.parse_label(self.args.update, exact=True)
        require((generation, number) == (self.state["generation"], self.item["number"]),
                "--update names another item than --source-id")
        if rev != self.item["rev"]:
            raise Stop(store.STALE_VERSION, **shown)
        now = time.time() if kept["state"] == INFO else None
        self.item.update(kept, rev=rev + 1, endedAt=now)


# ---- the hub turn ----
def survey(state):
    """{group key: the group, None when it is gone, or an error text} for everything that a turn can end."""
    rows = [row["source"] for kind in (ITEMS, REPLIES) for row in state[kind]
            if row["state"] != CLOSED and not (row["state"] == INFO and row["listed"])]
    rows += [row["target"] for row in state[REQUESTS] if row["state"] in (SENT, CLAIMED) and row["target"]["groupId"]]
    found = {}
    for source in [*rows, *state["identities"].values()]:
        key = store.group_key(source)
        if key not in found:
            try:
                found[key] = group_of(source)
            except guard.READ_ERRORS as exc:
                found[key] = records.error_text(exc)
    return found


def _refresh(state, groups):
    """End what its group can no longer finish, and follow each group to its current lead."""
    for kind in (ITEMS, REPLIES, REQUESTS):
        for row in state[kind]:
            source = row["target"] if kind == REQUESTS else row["source"]
            if row["state"] in (CLOSED, store.CHOOSING) or not source["groupId"]:
                continue
            group = groups.get(store.group_key(source), "not read")
            if isinstance(group, str) or group is None and row["state"] == INFO:
                continue
            if group is None:
                store.end(state, row, store.GROUP_CLOSED, unconfirmed=row["state"] in (CLAIMED, store.ACCEPTED),
                          reported=kind == REPLIES and row["state"] == store.ACCEPTED)
            elif row["state"] in (store.PENDING, SENT) and group["leadThreadId"] != source["lead"]:
                store.end(state, row, "lead_changed")
            else:
                source.update(source_of(source["repository"], group))
                if kind == REQUESTS:
                    row["link"] = source["link"]
                status = closed_decision(group, row) if kind == ITEMS else None
                if status and not (row["state"] == CLAIMED and any(
                        name.startswith(command_prefix(row)) for name in group.get("commands") or ())):
                    store.end(state, row, store.DECISION_CLOSED, detail=status)
    for key in [key for key in state["identities"] if groups.get(key, "not read") is None]:
        del state["identities"][key]


def key(kind, row):
    """What a batch calls an ended record."""
    return [kind, row["id"] if kind == REPLIES else row["number"]]


def _ended(state):
    """(key, entry) of every record whose end the user has not been told."""
    found = []
    for kind in (ITEMS, REPLIES, REQUESTS):
        for row in state[kind]:
            if row["state"] == CLOSED and not row["reported"]:
                said = row["answer"]["quotes"] if kind == ITEMS and row["answer"] else [
                    quote["text"] for quote in row.get("quotes") or ()]
                link = row["link"] if kind == REQUESTS else row["source"]["link"]
                found.append((key(kind, row), {
                    "label": store.label(state, row),
                    "kind": {ITEMS: "item", REPLIES: "reply", REQUESTS: "request"}[kind],
                    "reason": row["reason"], "detail": row["detail"], "unconfirmed": row["unconfirmed"],
                    "quotes": said, "link": link}))
    return found


def _news(state):
    """(key, entry) of every new or changed item."""
    return [([item["number"], item["rev"]], {
        "label": store.label(state, item), "kind": item["envelope"]["kind"], **_address(item["source"]),
        "text": wire.item(store.label(state, item), item)})
        for item in state[ITEMS] if not item["listed"] and item["state"] in (OPEN, INFO)]


def _confirm(state, batch):
    """The user has seen this batch."""
    for item in state[ITEMS]:
        item["listed"] = item["listed"] or [item["number"], item["rev"]] in batch["items"]
    for kind in (ITEMS, REPLIES, REQUESTS):
        for row in state[kind]:
            row["reported"] = row["reported"] or key(kind, row) in batch["closed"]


def _is_printed(state, talk):
    """Whether the own thread shows the receipt of the current batch. `talk` is its transcript or None."""
    return talk is not None and talk.prints(wire.receipt(store.epoch(state), state["batch"]))


def _renew(state, items, closed):
    """Store the next batch. Returns what the output says about it."""
    state["batch"] = {"number": state["batch"]["number"] + 1, "items": items, "closed": closed}
    registry.note_batch(state)
    receipt = wire.receipt(store.epoch(state), state["batch"])
    return {"batch": state["batch"]["number"], **({"receipt": receipt} if receipt else {})}


def tell(state, kind, row, talk):
    """Number a new batch for an end that a command returns itself. The former number then confirms nothing.

    The new batch also holds the entries before, unless the transcript `talk` shows their receipt.
    """
    before = state["batch"]
    if _is_printed(state, talk):
        _confirm(state, before)
        before = {"items": [], "closed": []}
    return _renew(state, before["items"], [*before["closed"], key(kind, row)])


def _fit(ended, news):
    """What one output holds of both lists, at least one entry."""
    size = count = 0
    for _name, entry in [*ended, *news]:
        size += len(encode(entry))
        if count and size > OUTPUT_LIMIT:
            break
        count += 1
    return ended[:count], news[:max(0, count - len(ended))]


def _address(source):
    """The coordinator of a record, as `request --project ID --group ID` needs it."""
    return {"link": source["link"], "groupId": source["groupId"], "project": source["project"]}


def _open(state, item):
    """One line for an unfinished item, with an answer that its coordinator has not accepted yet."""
    label = store.label(state, item)
    sent = next((row for row in state[REPLIES]
                 if row["number"] == item["number"] and row["state"] == store.PENDING), None)
    return {"label": label, "state": item["state"], **_address(item["source"]),
            "line": wire.line(label, item, bool(sent)),
            **({"replyId": sent["id"], "quotes": [quote["text"] for quote in sent["quotes"]]} if sent else {})}


def request_facts(state, row):
    label = store.label(state, row)
    return {"label": label, "state": row["state"], **(_address(row["target"]) if row["target"] else {}),
            "link": row["link"], "line": wire.request_line(label, row),
            **({"text": wire.request(label, row)} if row["state"] == store.CHOOSING and row["prompt"] else {})}


def show(state, name):
    """The complete block of one record, for `turn --item`."""
    kind, row = store.find(state, name)
    label = store.label(state, row)
    shown = wire.item(label, row) if kind == ITEMS else wire.request(label, {
        **row, "prompt": row["prompt"] or f"State: {row['state']}"})
    return {"outcome": "item", "label": label, "state": row["state"], "text": shown}


def turn(args, state, talk, started):
    """One counted turn. `talk` is the own transcript or None, `started` the start of a run that proves the token."""
    groups = survey(state)
    with store.change() as state:
        registry.fence(state, args)
        proven = registry.use_token(state, args.refresh, started)
        state["registry"]["turns"] = 1 if proven else state["registry"]["turns"] + 1
        if args.shown == state["batch"]["number"] or _is_printed(state, talk):
            _confirm(state, state["batch"])
        _refresh(state, groups)
        ended, news = _ended(state), _news(state)
        closed, items = _fit(ended, news)
        page = [name for name, _entry in items]
        told = _renew(state, page, [name for name, _entry in closed])
        unread = {store.group_key(item["source"]): f"The group of {store.label(state, item)} cannot be read now "
                  f"({groups[store.group_key(item['source'])]}). Its items stay open."
                  for item in state[ITEMS] if item["state"] in (OPEN, CLAIMED)
                  and isinstance(groups.get(store.group_key(item["source"])), str)}
        return {"outcome": "turn", "registration": registry.shown(state), **told,
                "items": [entry for _name, entry in items],
                "more": len(closed) + len(items) < len(ended) + len(news),
                "open": [_open(state, item) for item in state[ITEMS]
                         if item["state"] == CLAIMED
                         or item["state"] == OPEN and [item["number"], item["rev"]] not in page],
                "requests": [request_facts(state, row) for row in state[REQUESTS] if row["state"] != CLOSED],
                "closed": [entry for _name, entry in closed], "notes": list(unread.values()),
                "refreshDue": state["registry"]["turns"] >= registry.REFRESH_TURNS}


def retire(args):
    groups = survey(registry.fence(store.read(), args, retired=True))
    with store.change() as state:
        registry.fence(state, args, retired=True)
        state["registry"]["status"] = store.RETIRED
        _refresh(state, groups)
        return {"outcome": "retired", "registration": registry.shown(state),
                "open": [_open(state, item) for item in state[ITEMS] if item["state"] in (OPEN, CLAIMED)],
                "unfinished": [request_facts(state, row) for row in state[REQUESTS] if row["state"] != CLOSED],
                "closed": [entry for _name, entry in _ended(state)]}
