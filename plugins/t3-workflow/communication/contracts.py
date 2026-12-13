"""Wire contracts. Only the closed, flat schema subset used by our local
contracts is supported. Never evaluate a schema supplied by a sender.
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
    require(kind in ("command", "event", "risk", "strategy", "disposition"), "unknown contract")
    return decode((ROOT / "references" / (kind + ".schema.json")).read_bytes())


def field(value, spec, name):
    expected = {"integer": int, "string": str, "boolean": bool, "array": list}[spec["type"]]
    require(type(value) is expected, "invalid type for " + name)
    if "enum" in spec:
        require(value in spec["enum"], "invalid " + name)
    if expected is str:
        require(spec.get("minLength", 1) <= len(value.strip()) and
                len(value) <= spec.get("maxLength", 2048), "invalid length for " + name)
        require("\x00" not in value, "invalid string")
        if "pattern" in spec:
            require(re.fullmatch(spec["pattern"], value), "invalid " + name)
    if expected is list:
        require(spec["minItems"] <= len(value) <= spec["maxItems"], "invalid " + name)
        for item in value:
            field(item, spec["items"], name)
        if spec.get("uniqueItems"):
            require(len(value) == len(set(value)), "duplicate " + name)


def validate(kind, data):
    spec = schema(kind)
    props = spec["properties"]
    require(isinstance(data, dict), "object required")
    require(set(data) <= props.keys(), "unexpected field")
    for name in spec["required"]:
        require(name in data, "missing " + name)
    for k, v in data.items():
        field(v, props[k], k)
    if kind in ("risk", "strategy", "disposition"):
        return data
    if kind == "command":
        require(data["op"] == "decision.resolved" or (data["op"] == "stage.resume") == (data["stage"] != 1),
                "incompatible command and stage")
        return data

    event = data["event"]
    extras = set(data).difference(spec["required"])
    expected = {"blocked": {"summary"}, "failed": {"summary", "retryable"},
                "decision.required": {"summary", "options", "recommendation"}}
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
