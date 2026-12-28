"""Autonomous sessions, standing rules and their use, as the audit panel shows them (contract, section 9.3)."""
from autonomous_audit import confirmations, panel, sessions, view
from communication.contracts import digest
from standing import audit as usage, context, store
from standing.location import UnsafeLocation

from . import PLUGIN_ROOT, Refused
from .contexts import hold_scope
from .operations import Plan

SESSIONS, SCOPES, PATROLS, USAGE_PAGE = 200, 2000, 100, 10
PROJECT, SCOPE = "checkout", "scope"


class _Found:
    """The sessions that one request may name: those of a checkout, or without one those of every scope.

    An action always has a checkout, so it asks for both with `scoped`."""

    def __init__(self, service, checkout, scoped=False):
        # Without a checkout the plugin folder only stands for a place that has no session of its own to show.
        self.ctx = context.resolve(checkout.path if checkout else PLUGIN_ROOT)
        self.rows, self.unreadable = {}, []
        if checkout:
            self._add(service, (PROJECT, checkout.key), "", *sessions.listing(self.ctx, SESSIONS))
        for label, listing in sessions.scopes(self.ctx, SCOPES).items() if scoped or not checkout else ():
            self._add(service, (SCOPE, label), label, *listing)

    def _add(self, service, owner, label, rows, unreadable):
        self.unreadable += unreadable
        for source, data, archived in rows:
            handle = service.contexts.handle("session", *owner, data["sessionId"])
            self.rows[handle] = source, data, archived, label

    def session(self, handle):
        """(Source, scope label) of a handle. It never resolves in another checkout or scope."""
        if handle not in self.rows:
            raise Refused("unknown_target")
        source, _data, _archived, label = self.rows[handle]
        return source, label


def _revision(session_id, category, refs):
    return digest([session_id, category, sorted((ref["id"], ref["digest"]) for ref in refs)])


def _selected(found, handle, rules):
    source, label = found.session(handle)
    app = panel.AuditPanelApp(found.ctx, source, label)
    try:
        data = source.load()
    except (ValueError, OSError):
        raise Refused("unknown_target", "This session can no longer be read.") from None
    try:
        confirmations.load(sessions.scope_context(found.ctx, label), source.session_id)
        receipts = "ok"
    except (ValueError, OSError):
        receipts = "damaged"
    rows = [{**row, "revision": _revision(source.session_id, row["category"], row["decisions"])}
            for row in app._categories(data, rules)]
    return {"session": handle, "categories": rows, "pendingDecisions": view.records(data, "pendingDecisions"),
            "refusedWaivers": view.refused_rows(data), "schedule": view.schedule(data), "receipts": receipts}


def _usage(ctx, query):
    offset, limit = query.get("usageOffset", 0), query.get("limit", USAGE_PAGE)
    try:
        page = usage.page(ctx, limit=limit, offset=offset)
        return {"status": "partial" if page.unreadable else "ok", "total": page.total, "offset": offset,
                "limit": limit, "items": page.receipts, "unreadable": page.unreadable}
    except (ValueError, OSError):
        return {"status": "damaged", "total": 0, "offset": offset, "limit": limit, "items": [], "unreadable": 0}


def read(service, query):
    checkout = service.contexts.checkout(query["checkoutId"]) if "checkoutId" in query else None
    thread = query.get("threadId")
    if thread and not checkout:
        raise Refused("invalid_request", "threadId needs checkoutId.")
    scope = service.contexts.scope(checkout, thread).view() if thread else None
    found, rules, rows = _Found(service, checkout), None, []
    status, used = "missing", {"status": "missing", "total": 0, "offset": 0, "limit": USAGE_PAGE, "items": [],
                               "unreadable": 0}
    if checkout:
        used = _usage(found.ctx, query)
        try:
            rules, status = store.read_rules(found.ctx), "ok"
            rows = rules.rows(found.ctx.project_key)
        except (ValueError, OSError):
            rules, status = None, "damaged"
    selected = _selected(found, query["session"], rules) if "session" in query else None
    problems = [{"scope": name, "code": "damaged"} for name, state in (
        ("rules", status), ("usage", used["status"]), ("receipts", selected and selected["receipts"]))
        if state in ("damaged", "partial")] + [{"scope": name, "code": "unreadable"} for name in found.unreadable]
    patrols = [{**row, "sessionId": data["sessionId"]} for _source, data, _archived, _label in found.rows.values()
               for row in view.records(data, "patrols")]
    data = {
        "sessions": [{"session": handle, "archived": archived, **{
            name: value for name, value in view.session_row(row, bool(label)).items() if name != "targetRef"}}
            for handle, (_source, row, archived, label) in found.rows.items()],
        "selected": selected, "rules": {"status": status, "digest": rules and rules.digest, "items": rows},
        "usage": used, "scope": scope, "problems": problems,
        "patrols": sorted(patrols, key=lambda row: view.text(row.get("at")), reverse=True)[:PATROLS]}
    return "partial" if problems else "ok" if data["sessions"] or rows else "empty", data, None


# ---- writes ----
def query_of(call):
    if call.facts:
        return {"session": call.target["session"]}
    return {name: call.target[name] for name in ("checkoutId", "threadId", "session") if name in call.target}


def _write(call, ctx, source, label, writing):
    """The owner's own write. Its result is the new state of the rules, or the confirmed category."""
    params, category = call.params, call.params["category"]

    def displayed():
        """The decisions that the user has seen are still the whole category."""
        refs = view.decision_refs(view.by_category(source.load()).get(category, []))
        shown = _revision(source.session_id, category, params["decisions"])
        if not refs or shown != _revision(source.session_id, category, refs) or (
                call.action == "confirm" and shown != call.expected):
            raise Refused("state_changed", "The decisions of this category have changed.")

    try:
        if call.action == "confirm":
            displayed()
            confirmations.confirm(sessions.scope_context(ctx, label), source, category, params["decisions"],
                                  start=writing.start(displayed))
            return {"category": category}
        if call.action == "rule.create":
            if label:
                raise ValueError("a session of a scope takes no standing rule")
            displayed()
            rules = store.create_rule(ctx, category, params["scope"], call.expected, session_id=source.session_id,
                                      start=writing.start(displayed))
        elif call.action == "rule.move":
            rules = store.move_rule(ctx, category, params["from"], params["to"], call.expected, start=writing.start())
        else:
            found = store.revoke_rule(ctx, category, params["scope"], call.expected, start=writing.start())
            return {"digest": found.rules.digest, "effective": found.effective}
        return {"digest": rules.digest}
    except (confirmations.Outdated, store.StaleRules):
        raise Refused("state_changed") from None
    except UnsafeLocation:
        raise Refused("owner_refused", data={"reason": "the storage location is not safe"}) from None


def plan(service, call):
    checkout, thread = service.contexts.checkout(call.target["checkoutId"]), call.target["threadId"]
    service.contexts.scope(checkout, thread)
    found = _Found(service, checkout, scoped=True)
    source, label = found.session(call.target["session"]) if "session" in call.target else (None, "")
    call.facts = label      # `query_of` reads a session of a scope without the checkout.

    def run(writing):
        with hold_scope(service, checkout, thread, call.target["threadScope"]):
            return _write(call, found.ctx, source, label, writing)

    return Plan(run, {"repository": checkout.path, "scope": label, "session": source and source.session_id})


def classify(_service, entry):
    """(state, result, leftovers, offers) from the receipt or the rules."""
    owner, params, action = entry["owner"], entry["params"], entry["action"]
    ctx, category = context.resolve(owner["repository"]), params["category"]
    if action == "confirm":
        receipts = confirmations.load(sessions.scope_context(ctx, owner["scope"]), owner["session"])
        done, result = confirmations.covers(receipts, category, params["decisions"]), {"category": category}
    else:
        rules = store.read_rules(ctx)
        new, old = (rules.scoped(ctx.project_key, scope).get(category) if scope else None for scope in (
            params.get("to") or params.get("scope"), params.get("from")))
        done = not new if action == "rule.revoke" else bool(new) and not old
        if action == "rule.create" and done:
            done = new["origin"].get("sessionId") == owner["session"] and new["createdAt"] >= entry["createdAt"]
        result = {"digest": rules.digest}
    return ("completed", result, [], []) if done else ("failed", None, [], [])
