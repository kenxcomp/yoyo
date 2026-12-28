"""The Kerrigan hub: its sealed state as data, and the exact messages that the user can send (contract, section 9.1).

Nothing here is a hub turn. A message has an effect only after the user has submitted it."""
import copy
from datetime import datetime
import os

from communication.group_store import canonicalize_slot
from kerrigan import inbox, store, wire
from sidebar import records

from . import Refused, operations
from .contexts import RECORD_LIMIT

CHAT_ONLY = "chat-only:"
LISTS = ("bus", "queue", "claimed", "info", "requests", "today", "groupDecisions")


def _load():
    """The state as the next hub turn would leave it, with the groups that it names, or (None, {})."""
    state = store.read()
    if state is None:
        return None, {}
    state, groups = copy.deepcopy(state), inbox.survey(state)
    inbox._refresh(state, groups)
    return state, groups


def is_active(state):
    return bool(state and state["registry"] and state["registry"]["status"] == store.ACTIVE)


# ---- rows ----
def _place(source):
    return {"repository": wire.repository(source["repository"]), "project": source["project"],
            "groupId": source["groupId"], "branch": wire.slot(source["targetRef"], ""), "stream": source["stream"],
            "link": source["link"]}


def _interaction(item):
    data = item["envelope"]
    blocked = data["kind"] == wire.BLOCKER
    reason = ("human_blocker" if blocked and "pendingDecision" in data else
              "marked" if item["sourceId"].startswith(CHAT_ONLY) else
              "unclear" if blocked and not data.get("options") else None)
    return {"mode": "chat" if reason else "answer", "reason": reason}


def _pending(state, item):
    return next((row for row in state[store.REPLIES] if row["number"] == item["number"]
                 and row["state"] == store.PENDING), None)


def _item(state, item):
    data, sent = item["envelope"], _pending(state, item)
    return {"label": store.label(state, item), "version": store.version(state, item), "rev": item["rev"],
            "state": item["state"], "kind": data["kind"], "event": data.get("event"), **_place(item["source"]),
            "summary": data["summary"], "options": data.get("options", []),
            "recommendation": data.get("recommendation"), "links": data.get("links", []), "strict": item["strict"],
            "listed": item["listed"], "interaction": _interaction(item),
            "pendingReply": {"replyId": sent["id"]} if sent else None, "createdAt": item["createdAt"]}


def _continuation(row):
    if row["state"] == store.CHOOSING:
        return "resume" if not row["prompt"] else "choose" if row["offers"] else "branch"
    return None


def _request(state, row):
    label = store.label(state, row)
    return {**{name: row[name] for name in ("state", "outcome", "prompt", "link")}, "label": label,
            "version": store.version(state, row), "offers": [offer["text"] for offer in row["offers"]],
            "target": _place(row["target"]) if row["target"] else None,
            "line": None if row["state"] == store.CLOSED else wire.request_line(label, row),
            "continuation": _continuation(row)}


def _today(state):
    """(the records that ended today, whether none of them can be missing)."""
    start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    rows, complete = [], True
    for kind, name in ((store.ITEMS, "item"), (store.REPLIES, "reply"), (store.REQUESTS, "request")):
        ended = [row for row in state[kind] if row["endedAt"]]
        # The hub keeps a fixed number of ended records, so a full list that starts today may have lost some.
        complete &= len(ended) < store.KEPT or min(row["endedAt"] for row in ended) < start
        rows += [{"label": store.label(state, row), "kind": name, "reason": row["reason"], "endedAt": row["endedAt"],
                  "link": row["link"] if kind == store.REQUESTS else row["source"]["link"],
                  "summary": row["envelope"]["summary"] if kind == store.ITEMS else row["quotes"][0]["text"]}
                 for row in ended if row["state"] == store.CLOSED and row["endedAt"] >= start]
    if state["generation"]:
        # A recovery started an empty history.
        try:
            complete &= os.stat(store.root() / f"{store.COPY}{state['generation']}").st_mtime < start
        except OSError:
            complete = False
    return sorted(rows, key=lambda row: row["endedAt"], reverse=True), complete


def _bus(state, groups):
    sources = [item["source"] for item in state[store.ITEMS]] + [
        row["target"] for row in state[store.REQUESTS] if row["target"] and row["target"]["groupId"]]
    found = []
    for key, source in {store.group_key(row): row for row in [*state["identities"].values(), *sources]}.items():
        if isinstance(groups.get(key), dict):
            found.append({**_place(inbox.source_of(source["repository"], groups[key])), "open": sum(
                item["state"] == store.OPEN and store.group_key(item["source"]) == key for item in state[store.ITEMS])})
    return sorted(found, key=lambda row: (row["repository"], row["branch"], row["stream"]))


def _group_decisions(service):
    """Open decisions of the groups themselves, for the time without a hub."""
    rows, problems = [], []
    for repository_id, common, path in service.contexts.repositories():
        if path is None:
            continue
        repository = records.load_repository(path, limit=RECORD_LIMIT)
        if repository.unreadable:
            problems.append({"scope": repository_id, "code": "unreadable"})
        for group in repository.groups:
            if group.get("status", "active") == "active":
                link = inbox.source_of(common, group)["link"]
                rows += [{"repository": wire.repository(common), "groupId": group["groupId"],
                          "taskId": row.get("taskId"), "decisionId": name, "options": row.get("options") or [],
                          "recommendation": row.get("recommendation"), "link": link}
                         for name, row in records.open_decisions(group)]
    return rows, problems


def read(service, _query):
    data = {"registration": {"status": "never", "threadId": None, "link": None, "epoch": None}, "active": None,
            "historyComplete": True, **{name: [] for name in LISTS}}
    problems = []
    try:
        state, groups = _load()
        status = "missing" if state is None else "ok"
    except store.Damaged:
        state, groups, status = None, {}, "damaged"
    if state:
        if state["registry"]:
            data["registration"] = {**{name: state["registry"][name] for name in ("status", "threadId", "link")},
                                    "epoch": store.epoch(state)}
        rows = {name: sorted((item for item in state[store.ITEMS] if item["state"] == name),
                             key=lambda item: item["number"]) for name in (store.OPEN, store.CLAIMED, store.INFO)}
        active = next((item for item in rows[store.OPEN] if not _pending(state, item)), None)
        rows[store.OPEN] = [item for item in rows[store.OPEN] if item is not active]
        data["today"], data["historyComplete"] = _today(state)
        data.update(bus=_bus(state, groups), active=active and _item(state, active),
                    requests=[_request(state, row) for row in state[store.REQUESTS] if row["state"] != store.CLOSED],
                    **{name: [_item(state, item) for item in rows[kind]] for name, kind in (
                        ("queue", store.OPEN), ("claimed", store.CLAIMED), ("info", store.INFO))})
        names = {store.group_key(item["source"]): item["source"]["groupId"] for item in state[store.ITEMS]}
        problems = [{"scope": names.get(key, "hub"), "code": "unreadable"}
                    for key, group in groups.items() if isinstance(group, str)]
    if not is_active(state):
        data["groupDecisions"], found = _group_decisions(service)
        problems += found
    data["problems"] = problems
    if status == "ok":
        filled = data["active"] or any(data[name] for name in LISTS if name != "bus")
        status = "partial" if problems else "ok" if filled else "empty"
    return status, data, state["seal"] if state else None


# ---- instructions ----
def _state(active=True):
    try:
        state, _groups = _load()
    except store.Damaged:
        state = None
    if state is None or active and not is_active(state):
        raise Refused("unknown_target", "The hub is not active.")
    return state


def _find(call, kind, state):
    """The row that the target names by its label or version. The name of an older revision gives `state_changed`."""
    try:
        generation, number, revision = store.parse_label(call.target[kind])
        found, row = store.find(state, f"{generation}-{number}")
    except (store.Stop, ValueError):
        raise Refused("unknown_target") from None
    if found != (store.ITEMS if kind == "item" else store.REQUESTS):
        raise Refused("unknown_target")
    # A label names its revision only from the second one on.
    if (revision or 1) != row["rev"]:
        _changed(state, kind, row)
    return row


def _current(call, kind, state):
    """The row that the target names, in the version that the client has shown."""
    row = _find(call, kind, state)
    version = store.version(state, row)
    if call.expected != version:
        _changed(state, kind, row)
    # Label and version are the same target for a confirmation.
    call.target[kind] = version
    return row, version


def _changed(state, kind, row):
    raise Refused("state_changed", data={"current": (_item if kind == "item" else _request)(state, row)})


def _label(state, row, version):
    """The start of every message about a record. The hub finds the label only in the quoted message."""
    name = store.label(state, {**row, "rev": 1})
    return f"{name} r{row['rev']} [{version}, epoch {store.epoch(state)}]"


def _words(value):
    try:
        return wire.text(value, "text", 2000)
    except ValueError:
        raise Refused("invalid_request", "The text is empty, too long or has a reserved marker.") from None


def _one(call, *names):
    """The only given field of `names`."""
    given = [name for name in names if name in call.params or name in call.target]
    if len(given) != 1:
        raise Refused("invalid_request", f"Exactly one of {', '.join(names)} is needed.")
    return given[0]


def _answer(call, state):
    """(item, version, message) of an answer that the hub may take."""
    kind = _one(call, "option", "text")
    item, version = _current(call, "item", state)
    if item["state"] != store.OPEN:
        _changed(state, "item", item)
    if _interaction(item)["mode"] == "chat":
        raise Refused("chat_only", "This question is answered in the thread of its coordinator.")
    strict = item["strict"]
    if kind == "option":
        number = call.params["option"]
        if number > len(item["envelope"].get("options", ())):
            raise Refused("invalid_request", "The item has no such option.")
        said = f"I explicitly confirm option {number}." if strict else f"I choose option {number}."
    else:
        said = f"{'I explicitly confirm this answer' if strict else 'My answer'}: {_words(call.params['text'])}"
    return item, version, f"Kerrigan {_label(state, item, version)} — {said}"


def prepare(_service, call):
    state = _state()
    item, version, text = _answer(call, state)
    if not item["strict"]:
        raise Refused("invalid_request", "This item needs no second confirmation.")
    return version, {"item": _item(state, item), "text": text}, None


def _continue(call, state):
    row, version = _current(call, "request", state)
    kind, given = _continuation(row), set(call.params)
    if kind is None:
        _changed(state, "request", row)
    if given == {"choose"} and kind == "choose" and call.params["choose"] <= len(row["offers"]):
        said = f"For my request I choose offer {call.params['choose']}."
    elif given == set() and kind == "resume":
        said = "Continue my request."
    elif given in ({"branch"}, {"branch", "stream"}) and row["prompt"] and row["outcome"] != "ambiguous":
        try:
            slot = canonicalize_slot(target_ref=call.params["branch"], stream=call.params.get("stream"))
        except ValueError:
            raise Refused("invalid_request", "The branch or line of work is not a valid name.") from None
        branch, stream = slot["targetRef"].removeprefix("refs/heads/"), slot["stream"]  # as the hub looks for them
        said = f"For my request use branch {_words(branch)}" + (
            f", line of work {_words(stream)}." if stream else ".")
    else:
        raise Refused("invalid_request", "This request does not take this answer.")
    return version, f"Kerrigan {_label(state, row, version)} — {said}"


def _new_request(service, call):
    where = ""
    if call.target:
        if set(call.target) != {"checkoutId", "projectId"}:
            raise Refused("invalid_request", "checkoutId and projectId belong together.")
        project = call.target["projectId"]
        if all(row["projectId"] != project for row in service.contexts.checkout(call.target["checkoutId"]).projects):
            raise Refused("unknown_context")
        where = f" for project {project}"
    return f"Kerrigan — New request{where}: {_words(call.params['text'])}"


def _link(call):
    if call.target:
        kind = _one(call, "item", "request")
        state = _state(active=kind != "item")
        row = _find(call, kind, state)
        source = row["source" if kind == "item" else "target"]
        if source and source["lead"]:
            return operations.instruction("openThread", source["lead"], source["link"])
    registry = _state()["registry"]
    return operations.instruction("openThread", registry["threadId"], registry["link"])


def instruct(service, lease, call):
    name = call.action
    if name == "enable.instruction":
        return operations.instruction("newThread", text="/t3-kerrigan", module="hub", version=None,
                                      expects="hub_registered")
    if name == "chat.link":
        return _link(call)
    state, version = _state(), None
    if name == "request.instruction":
        text, expects = _new_request(service, call), "request_created"
    elif name == "continue.instruction":
        (version, text), expects = _continue(call, state), "request_progress"
    elif name == "show.instruction":
        row, version = _current(call, _one(call, "item", "request"), state)
        text = f"Kerrigan — Show {_label(state, row, version)} in full for my review. This is not an answer."
        expects = "item_shown"
    else:
        item, version, text = _answer(call, state)
        if item["strict"]:
            operations.consume(lease, call)
        elif call.confirmation is not None:
            raise Refused("confirmation_invalid")
        expects = "reply_accepted"
    registry = state["registry"]
    return operations.instruction("compose", registry["threadId"], registry["link"], text, module="hub",
                                  version=version, expects=expects)
