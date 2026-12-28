"""Wire contracts. Only the closed schema subset used by our local contracts
is supported. Never evaluate a schema supplied by a sender.
"""
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def decode(raw):
    def invalid(_):
        raise ValueError("non-finite JSON number")
    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def schema(kind):
    require(kind in ("command", "event", "risk", "strategy", "disposition",
                     "group-command", "group-notification", "group-cleanup-receipt"),
            "unknown contract")
    return decode((ROOT / "references" / (kind + ".schema.json")).read_bytes())


def closed_object(value, spec, name):
    require(set(value) <= spec["properties"].keys(), "unexpected field in " + name)
    for key in spec["required"]:
        require(key in value, f"missing {name}.{key}")
    for key, item in value.items():
        field(item, spec["properties"][key], f"{name}.{key}")


def field(value, spec, name):
    expected = {"integer": int, "string": str, "boolean": bool, "array": list, "object": dict}[spec["type"]]
    require(type(value) is expected, "invalid type for " + name)
    if "enum" in spec:
        require(value in spec["enum"], "invalid " + name)
    if expected is int and "minimum" in spec:
        require(value >= spec["minimum"], "invalid " + name)
    if expected is str:
        require(spec.get("minLength", 1) <= len(value.strip()) and
                len(value) <= spec.get("maxLength", 2048), "invalid length for " + name)
        require("\x00" not in value, "invalid string")
        if "pattern" in spec:
            require(re.fullmatch(spec["pattern"], value), "invalid " + name)
    if expected is dict:
        closed_object(value, spec, name)
    if expected is list:
        require(spec.get("minItems", 0) <= len(value) <= spec["maxItems"], "invalid " + name)
        for item in value:
            field(item, spec["items"], name)
        if spec.get("uniqueItems"):
            require(len(value) == len(set(value)), "duplicate " + name)


def _validate_group_command(data):
    op = data["op"]
    require(".." not in data["targetRef"], "invalid targetRef")
    if data["authSource"] == "autonomous-policy":
        require("autonomousSessionId" in data and "decisionAuditId" in data,
                "autonomous command requires session and audit ID")
    if data["authSource"] == "standing-rule":
        require(op in ("stage.advance", "plan.approve", "task.resolve"), f"a standing rule never authorizes {op}")
        require("autonomousSessionId" not in data and "decisionAuditId" not in data,
                "standing command cannot carry session fields")
        require(op == "stage.advance" or "decisionId" in data, f"standing {op} requires decisionId")
    required_by_op = {
        "task.launch": ("taskId", "transportMode"),
        "plan.approve": ("taskId", "expectedHeadSha"),
        "stage.advance": ("taskId", "stage"),
        "task.resolve": ("taskId", "decisionId", "choice"),
        "task.steer": ("taskId", "summary"),
        "task.settle": ("taskId",),
        "pr.merge": ("taskId", "expectedHeadSha", "prUrl"),
        "dispatcher.refresh": ("freshContext",),
        "reconcile.confirm": ("taskId", "confirmDecisionId", "receiptId", "payloadDigest", "observedRunId", "expectedHeadSha"),
    }
    for req in required_by_op[op]:
        require(req in data, f"{op} requires {req}")
    if op == "stage.advance":
        require(data["stage"] in (2, 3), "stage.advance requires stage 2 or 3")
    if op == "dispatcher.refresh":
        require(data["freshContext"] is True, "dispatcher.refresh requires freshContext=true")
    return data


def _validate_group_notification(data):
    kind = data["kind"]
    if kind in ("ack", "milestone"):
        require(data["terminal"] is True, f"{kind} notification must be terminal")
        for forbidden in ("decisionId", "options", "recommendation"):
            require(forbidden not in data, f"{kind} notification cannot include {forbidden}")
    else:
        require(data["terminal"] is False, "decision.required notification must be non-terminal")
        for req in ("decisionId", "options", "recommendation"):
            require(req in data, f"decision.required notification requires {req}")
    return data


def validate(kind, data):
    spec = schema(kind)
    props = spec["properties"]
    require(isinstance(data, dict), "object required")
    require(set(data) <= props.keys(), "unexpected field")
    for name in spec["required"]:
        require(name in data, "missing " + name)
    for k, v in data.items():
        field(v, props[k], k)
    if kind in ("risk", "strategy", "disposition", "group-cleanup-receipt"):
        return data
    if kind == "group-command":
        return _validate_group_command(data)
    if kind == "group-notification":
        return _validate_group_notification(data)
    if kind == "command":
        require(data["op"] == "decision.resolved" or (data["op"] == "stage.resume") == (data["stage"] != 1),
                "incompatible command and stage")
        return data

    event = data["event"]
    extras = set(data).difference(spec["required"])
    expected = {"blocked": {"summary"}, "failed": {"summary", "retryable"},
                "decision.required": {"summary", "options", "recommendation"}}
    if event == "decision.required":
        allowed_opt = {"decisionKind"}
        require(expected[event] <= extras <= (expected[event] | allowed_opt), "wrong fields for " + event)
    else:
        require(extras == expected.get(event, set()), "wrong fields for " + event)
    ref = "incident"
    if event == "stage.completed":
        require(data["stage"] in (1, 2), "invalid stage completion")
        ref = "plan" if data["stage"] == 1 else "calibration"
    if event == "task.completed":
        require(data["stage"] in (1, 3), "invalid delivery stage")
        ref = "delivery"
    require(data["evidenceRef"] == ref, "incorrect evidence reference")
    return data
