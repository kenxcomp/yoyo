"""Closed v1 quality events. Never persist raw workflow IDs or reviewer text."""
from functools import lru_cache
import re
import time

from communication.contracts import ROOT, field, require, validate as validate_contract
from .store import collection_enabled, decode, digest, integer, publish


@lru_cache(maxsize=1)
def contracts():
    schema = decode((ROOT / "references/quality-event.schema.json").read_bytes())

    def expand(spec):
        if spec.get("$ref", "").startswith("#/$defs/"):
            return schema["$defs"][spec["$ref"].split("/")[-1]]
        if "items" in spec:
            return dict(spec, items=expand(spec["items"]))
        return spec

    return {branch["properties"]["kind"]["enum"][0]:
            (set(branch["required"]), {k: expand(v) for k, v in branch["properties"].items()})
            for branch in schema["oneOf"]}


def validate(event):
    require(type(event) is dict and type(event.get("kind")) is str and
            event["kind"] in contracts(), "unknown quality event")
    required, props = contracts()[event["kind"]]
    require(required <= event.keys() <= props.keys(), "unexpected quality fields")
    for name, value in event.items():
        spec = props[name]
        if spec.get("$ref") == "risk.schema.json":
            validate_contract("risk", value)
            continue
        field(value, spec, name)
        if "minimum" in spec:
            require(spec["minimum"] <= value <= spec["maximum"], "value out of range for " + name)
    if "assessment" in event and "risk" in event:
        require(event["risk"] == event["assessment"]["impact"], "inconsistent risk assessment")


def normalize(event, *, stored=False):
    validate(event)

    def identifier(value):
        if stored:
            require(re.fullmatch("[a-f0-9]{64}", value), "expected digest")
            return value
        return digest(value)

    data = event.copy()
    for key in ("event_id", "reviewer", "finding"):
        if key in data:
            data[key] = identifier(data[key])
    if "reviewers" in data:
        require(set(data.get("omitted_reviewers", [])) <= set(data["reviewers"]), "unknown reviewer")
        data["reviewers"] = list(map(identifier, data["reviewers"]))
    if "omitted_reviewers" in data:
        data["omitted_reviewers"] = sorted(map(identifier, data["omitted_reviewers"]))
    return data


def check_saved(row):
    require(set(row) == {"kind", "project", "coordinator", "task", "timestamp_ms", "event_id", "data"},
            "wrong quality envelope")
    integer(row["timestamp_ms"])
    event = normalize(row["data"], stored=True)
    require(event == row["data"] and row["event_id"] == event["event_id"], "invalid quality identity")


def record_quality(*, project, coordinator, task, event):
    """Non-blocking observation boundary. No action here changes workflow gates."""
    try:
        if not collection_enabled():
            return False
        data = normalize(event)
        row = dict(project=digest(project), coordinator=digest(coordinator), task=digest(task),
                   kind="quality", event_id=data["event_id"], data=data,
                   timestamp_ms=time.time_ns() // 1_000_000)
        return publish(project, coordinator, task, row)
    except Exception:
        return False
