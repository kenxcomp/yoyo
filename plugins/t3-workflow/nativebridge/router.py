"""The operation table, the envelope and the checks of queries and bodies (contract, sections 4 to 9)."""
from collections import namedtuple
import re
from urllib.parse import parse_qsl
from uuid import UUID

from communication.contracts import decode, digest, encode
from inquiry.wire import is_text

from . import (
    CONTRACT, STATUS, Refused, audit, capability, control, envelope, hub, model_settings, operations, project_groups,
    retry_adapter, status_of,
)

DEPTH, PAGE, TEXT = 32, 100, 2000
PREPARE, INSTRUCT, WRITE = "prepare", "instruction", "write"
MODULES = {"hub": hub, "groups": project_groups, "audit": audit, "retry": retry_adapter, "models": model_settings}
Read = namedtuple("Read", "required optional pages heavy")
# `?` marks a field that may be left out, `~` one that may also be null.
Action = namedtuple("Action", "kind target params expected confirmation heavy")


def _reads(required="", optional="", pages="", heavy=False):
    return Read(required.split(), optional.split(), pages.split(), heavy)


def _action(kind, target="", params="", expected=False, confirmation=None, heavy=False):
    return Action(kind, target.split(), params.split(), expected, confirmation, heavy)


# path: the query fields, and the lists that one page selects from.
READS = {
    "/v1/health": _reads(),
    "/v1/contexts": _reads(pages="repositories"),
    "/v1/hub": _reads(pages="bus queue claimed info requests today groupDecisions"),
    "/v1/groups": _reads(optional="repositoryId groupId taskId", pages="groups", heavy=True),
    "/v1/audit": _reads(optional="checkoutId threadId session usageOffset", pages="sessions"),
    "/v1/retry": _reads("checkoutId threadId", "sessionId candidateId", "runs snapshots sessions files", heavy=True),
    "/v1/models": _reads("checkoutId", "threadId taskId"),
}
OPERATION = re.compile(r"/v1/operations/([^/]+)")
_ITEM, _ANSWER = "item", "option? text?"
_RULE, _PLACE = "checkoutId threadId threadScope", "checkoutId threadId"
_SCOPE, _WORK = "checkoutId threadId~ threadScope~ taskId~", "repositoryId groupId taskId"
_ADOPT = "kind sessionId winnerId~ keepOthers?"
ACTIONS = {
    "hub": {
        "reply.prepare": _action(PREPARE, _ITEM, _ANSWER, True),
        "reply.instruction": _action(INSTRUCT, _ITEM, _ANSWER, True, "optional"),
        "show.instruction": _action(INSTRUCT, "item? request?", "", True),
        "request.instruction": _action(INSTRUCT, "checkoutId? projectId?", "text"),
        "continue.instruction": _action(INSTRUCT, "request", "choose? branch? stream?", True),
        "enable.instruction": _action(INSTRUCT),
        "chat.link": _action(INSTRUCT, "item? request?"),
    },
    "groups": {
        "settle.prepare": _action(PREPARE, _WORK, heavy=True),
        "settle.instruction": _action(INSTRUCT, _WORK, "", True, "required", True),
    },
    "audit": {
        "confirm": _action(WRITE, _RULE + " session", "category decisions", True),
        "rule.create": _action(WRITE, _RULE + " session", "category scope decisions", True),
        "rule.move": _action(WRITE, _RULE, "category from to", True),
        "rule.revoke": _action(WRITE, _RULE, "category scope", True),
    },
    "retry": {
        "snapshot.create": _action(WRITE, _PLACE, "anchor label? note? prompt?", True, heavy=True),
        "snapshot.rename": _action(WRITE, _PLACE, "snapshotId label", True),
        "snapshot.delete": _action(WRITE, _PLACE, "snapshotId", True),
        "combo.save": _action(WRITE, _PLACE, "name routes", True),
        "combo.delete": _action(WRITE, _PLACE, "name", True),
        "session.plan": _action(WRITE, _PLACE, "snapshotId? anchor? candidates mode? blind? prompt? originPrompt? "
                                               "replacePrompt?", True, heavy=True),
        "session.close": _action(WRITE, _PLACE, "sessionId outcome winnerId~", True, heavy=True),
        "adopt.prepare": _action(PREPARE, _PLACE, _ADOPT, heavy=True),
        "adopt.confirm": _action(WRITE, _PLACE, _ADOPT, True, "required", True),
    },
    "models": {
        "save": _action(WRITE, _SCOPE, "scope roles uiDesign?", True),
        "preset.save": _action(WRITE, _SCOPE, "name roles", True),
        "preset.delete": _action(WRITE, _SCOPE, "name", True),
        "uiDesign.save": _action(WRITE, _SCOPE, "scope mode~ prompt~", True),
    },
}


def _number(value):
    return type(value) is int and value >= 1


def _free(value):
    return isinstance(value, str)


def _decisions(value):
    return isinstance(value, list) and value and all(
        isinstance(row, dict) and set(row) == {"id", "digest"} and all(map(_free, row.values())) for row in value)


# Every other field is one line of 1 to 200 characters. A field name has the same form in each action.
FORMS = {
    "option": _number, "choose": _number, "text": lambda value: is_text(value, TEXT, lines=True),
    "label": lambda value: value == "" or is_text(value), "note": _free, "prompt": _free, "originPrompt": _free,
    "blind": lambda value: type(value) is bool, "decisions": _decisions, "uiDesign": lambda value: isinstance(
        value, dict) and set(value) == {"mode", "prompt", "expected"} and _free(value["expected"]) and all(
            value[name] is None or _free(value[name]) for name in ("mode", "prompt")),
    "anchor": lambda value: value == {"type": "latest_stable"} or any(isinstance(value, dict) and set(
        value) == {"type", name} and value["type"] == kind and is_text(value[name]) for kind, name in (
            ("run", "runId"), ("checkpoint", "checkpointId"))),
    "roles": lambda value: isinstance(value, dict),
}
FORMS["replacePrompt"] = FORMS["keepOthers"] = FORMS["blind"]
FORMS["routes"] = FORMS["candidates"] = lambda value: isinstance(value, list) and 1 <= len(value) <= 12 and all(
    isinstance(row, dict) and {"provider", "model"} <= set(row) <= {"provider", "model", "effort"}
    and all(map(_free, row.values())) for row in value)


# ---- answers ----
def refusal(service, exc):
    data = dict(exc.data or {}) or None
    revision = data.pop("revision", None) if data else None
    return STATUS[exc.code], envelope(service, status_of(exc.code), error=exc.error, data=data, revision=revision)


# ---- input ----
def _invalid(message):
    raise Refused("invalid_request", message)


def _depth(value):
    if not isinstance(value, (dict, list)):
        return 0
    return 1 + max(map(_depth, value.values() if isinstance(value, dict) else value), default=0)


def decode_body(raw):
    try:
        data = decode(raw.decode("utf-8"))
        # Refuses an infinite number and half of a character, which the decoder takes and no writer could store.
        encode(data).encode("utf-8")
        valid = isinstance(data, dict) and _depth(data) <= DEPTH
    except (ValueError, RecursionError):
        valid = False
    if not valid:
        _invalid(f"The body is not one valid JSON object of at most {DEPTH} levels.")
    return data


def query_of(request, read):
    allowed = {*read.required, *read.optional, *(("limit", "cursor") if read.pages else ())}
    try:
        pairs = parse_qsl(request.query, keep_blank_values=True, strict_parsing=True) if request.query else []
    except ValueError:
        _invalid("The query is not valid.")
    found = dict(pairs)
    if len(found) < len(pairs) or set(found) - allowed or set(read.required) - set(found) or any(
            not is_text(value, 512) for value in found.values()):
        _invalid("The query has unknown, repeated, missing or invalid fields.")
    for name, low, top in (("limit", 1, PAGE), ("usageOffset", 0, 10 ** 9)):
        if name in found:
            if not re.fullmatch(r"[0-9]{1,10}", found[name]) or not low <= int(found[name]) <= top:
                _invalid(f"Invalid {name}.")
            found[name] = int(found[name])
    return found


def _fields(value, spec, name):
    """The given fields of a closed object. A nullable field that is left out is null."""
    if not isinstance(value, dict):
        _invalid(f"{name} is not an object.")
    names = {item.rstrip("?~"): item[-1] for item in spec}
    if set(value) - set(names) or any(mark not in "?~" and key not in value for key, mark in names.items()):
        _invalid(f"{name} has unknown or missing fields.")
    for key, item in value.items():
        if not (item is None and names[key] == "~") and not FORMS.get(key, is_text)(item):
            _invalid(f"{key} is not valid.")
    return {**{key: None for key, mark in names.items() if mark == "~"}, **value}


class Call:
    """One checked action."""

    def __init__(self, module, action, spec, body):
        self.module, self.action, self.spec = module, action, spec
        self.target = _fields(body.get("target", {}), spec.target, "target")
        self.params = _fields(body.get("params", {}), spec.params, "params")
        self.expected, self.confirmation = body.get("expected"), body.get("confirmation")
        self.operation, self.facts = body.get("operationId"), None
        self.digest = digest([module, action, self.target, self.params, self.expected, self.confirmation])


def _check_head(service, body, code):
    if type(body.get("version")) is not int or not isinstance(body.get("instanceId"), str):
        _invalid("version or instanceId is missing.")
    if body["version"] != CONTRACT:
        raise Refused("contract_unsupported")
    if body["instanceId"] != service.instance:
        raise Refused(code)


def parse_action(service, module, body):
    name = body.get("action")
    spec = ACTIONS[module].get(name) if isinstance(name, str) else None
    if spec is None:
        _invalid("Unknown action.")
    _check_head(service, body, "operation_expired" if spec.kind == WRITE else "instance_changed")
    allowed = {"version", "instanceId", "action", "target", "params"}
    allowed |= {field for field, given in (("operationId", spec.kind == WRITE), ("expected", spec.expected),
                                           ("confirmation", spec.confirmation)) if given}
    if set(body) - allowed:
        _invalid("The body has unknown fields.")
    if spec.expected and not is_text(body.get("expected")):
        _invalid("expected is missing.")
    if spec.kind == WRITE:
        try:
            valid = str(UUID(body["operationId"])) == body["operationId"]
        except (KeyError, ValueError, AttributeError, TypeError):
            valid = False
        if not valid:
            _invalid("operationId is not a UUID.")
    if "confirmation" in body and not is_text(body["confirmation"]):
        raise Refused("confirmation_invalid")
    return Call(module, name, spec, body)


# ---- pages ----
def _page(service, request, query, data, names):
    """(data with one page of every list, cursor of the next page)."""
    def cursor(at):
        # The query belongs to it, so a cursor of another list or instance is not valid.
        same = [f"{name}={value}" for name, value in sorted(query.items()) if name not in ("limit", "cursor")]
        return f"{at}.{service.contexts.handle('cursor', request.path, *same, str(at))}"

    offset = query.get("cursor", "0").partition(".")[0]
    if "cursor" in query and not (re.fullmatch(r"[1-9][0-9]{0,8}", offset) and query["cursor"] == cursor(offset)):
        raise Refused("invalid_cursor")
    start, limit = int(offset), query.get("limit", PAGE)
    # With the files of one candidate, the pages count files.
    names = ("files",) if isinstance(data.get("files"), list) else names
    lists = {name: data[name] for name in names if isinstance(data.get(name), list)}
    end = start + limit
    more = any(len(rows) > end for rows in lists.values())
    return {**data, **{name: rows[start:end] for name, rows in lists.items()}}, (
        cursor(end) if more else None)


# ---- routes ----
def answer(service, lease, request, read_body):
    """(HTTP status, envelope) of a request that passed checks 1 to 6."""
    try:
        return _route(service, lease, request, read_body)
    except ConnectionError:
        raise       # A lost connection has no one to answer.
    except Exception as exc:
        return refusal(service, exc if isinstance(exc, Refused) else Refused("internal"))


def _route(service, lease, request, read_body):
    if service.gate.draining:
        raise Refused("draining")
    path, other = request.path, re.match(r"/v([0-9]+)(?:/|$)", request.path)
    if other and other[1] != str(CONTRACT):
        raise Refused("contract_unsupported")
    module, operation = path[4:-7] if path.endswith("/action") else None, OPERATION.fullmatch(path)
    methods = {name for name, found in (
        ("GET", path in READS or operation),
        ("POST", path in ("/v1/contexts", "/v1/consumer") or path.startswith("/v1/") and module in ACTIONS)) if found}
    if not methods:
        raise Refused("unknown_route")
    if request.method not in methods:
        raise Refused("method_not_allowed")
    if request.method == "GET":
        if operation:
            query_of(request, _reads())
            return service.operations.lookup(service, operation[1])
        return 200, _read(service, request)
    if request.query:
        _invalid("This route takes no query.")
    body = read_body()
    if path == "/v1/consumer":
        return 200, _greet(service, lease, body)
    if path == "/v1/contexts":
        return 200, _add_facts(service, body)
    call = parse_action(service, module, body)
    if call.spec.kind == WRITE:
        return service.operations.perform(service, lease, call, MODULES[module])
    with service.work(call.spec.heavy):
        if call.spec.kind == INSTRUCT:
            return 200, envelope(service, "ok", data=MODULES[module].instruct(service, lease, call))
        expected, preview, facts = MODULES[module].prepare(service, call)
        given = operations.confirm(lease, call, expected, facts)
        return 200, envelope(service, "ok", data={"confirmation": given, "expected": expected, "preview": preview})


def _read(service, request):
    path, spec = request.path, READS[request.path]
    query = query_of(request, spec)
    if path == "/v1/health":
        return envelope(service, "ok", data={"service": service.info, "capability": capability.detect(service.gate)})
    if path == "/v1/contexts":
        rows = service.contexts.view()
        status, data, revision = "ok" if rows else "missing", {"repositories": rows}, None
    else:
        with service.work(spec.heavy):
            status, data, revision = MODULES[path[4:]].read(service, query)
    data, cursor = _page(service, request, query, data, spec.pages)
    return envelope(service, status, data=data, revision=revision, cursor=cursor)


def _greet(service, lease, body):
    _check_head(service, body, "instance_changed")
    if set(body) != {"version", "instanceId", "consumerId"} or not isinstance(body["consumerId"], str):
        _invalid("The body has unknown or missing fields.")
    if body["consumerId"] != lease.consumer:
        raise Refused("consumer_mismatch")
    service.gate.greet(lease)
    return envelope(service, "ok", data={"helloExpiresInSeconds": control.HELLO_SECONDS,
                                         "capability": capability.detect(service.gate)})


def _add_facts(service, body):
    _check_head(service, body, "instance_changed")
    if set(body) - {"version", "instanceId", "checkoutId", "threadId", "catalog", "runs"} or not is_text(
            body.get("checkoutId")) or not (body.get("threadId") is None or is_text(body["threadId"])):
        _invalid("The body has unknown, missing or invalid fields.")
    catalog, runs, thread = (body.get(name) for name in ("catalog", "runs", "threadId"))
    if catalog is None and runs is None or runs is not None and thread is None:
        _invalid("catalog, or runs with threadId, is needed.")
    try:
        catalog = None if catalog is None else model_settings.parse_catalog(catalog)
        runs = None if runs is None else retry_adapter.parse_runs(runs)
    except (ValueError, KeyError, TypeError, AttributeError):
        _invalid("catalog or runs is not valid.")
    checkout = service.contexts.checkout(body["checkoutId"])
    service.contexts.scope(checkout, thread)
    return envelope(service, "ok", data=service.contexts.add_facts(checkout, thread, catalog, runs))
