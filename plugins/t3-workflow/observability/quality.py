"""Closed v1 quality events. Never persist raw workflow IDs or reviewer text."""
from functools import lru_cache
import re
import time

from communication.contracts import ROOT, field, require, validate as validate_contract
from .store import collection_enabled, decode, digest, integer, publish, directory, publish_outcome


@lru_cache(maxsize=1)
def contracts():
    schema = decode((ROOT / "references/quality-event.schema.json").read_bytes())

    def expand(spec):
        if spec.get("$ref", "").startswith("#/$defs/"):
            spec = schema["$defs"][spec["$ref"].split("/")[-1]]
        if spec.get("type") == "object" and "properties" in spec:
            return dict(spec, properties={k: expand(v) for k, v in spec["properties"].items()})
        if "items" in spec:
            return dict(spec, items=expand(spec["items"]))
        return spec

    return {branch["properties"]["kind"]["enum"][0]:
            (set(branch["required"]), {k: expand(v) for k, v in branch["properties"].items()})
            for branch in schema["oneOf"]}


def _validate_value(value, spec, name):
    if spec.get("$ref") == "risk.schema.json":
        validate_contract("risk", value)
        return
    if spec.get("type") == "object" and "properties" in spec:
        require(type(value) is dict, "invalid type for " + name)
        props = spec["properties"]
        required = set(spec.get("required", ()))
        require(required <= value.keys() <= props.keys(), "unexpected fields in " + name)
        for key, item in value.items():
            _validate_value(item, props[key], f"{name}.{key}")
        return
    if spec.get("type") == "array" and spec.get("items", {}).get("type") == "object":
        require(type(value) is list, "invalid type for " + name)
        require(spec["minItems"] <= len(value) <= spec["maxItems"], "invalid " + name)
        for item in value:
            _validate_value(item, spec["items"], name)
        return
    field(value, spec, name)
    if "minimum" in spec:
        require(spec["minimum"] <= value <= spec["maximum"], "value out of range for " + name)


def _route_key(route):
    return route["provider"], route["model"], route.get("effort", "")


def validate(event):
    require(type(event) is dict and type(event.get("kind")) is str and
            event["kind"] in contracts(), "unknown quality event")
    required, props = contracts()[event["kind"]]
    require(required <= event.keys() <= props.keys(), "unexpected quality fields")
    for name, value in event.items():
        _validate_value(value, props[name], name)
    if "assessment" in event and "risk" in event:
        require(event["risk"] == event["assessment"]["impact"], "inconsistent risk assessment")
    if event["kind"] == "comparison":
        outcome = event["outcome"]
        if outcome in ("selected", "merged"):
            require("winner" in event, "winner required for selected or merged comparison")
        if outcome in ("all_rejected", "cancelled"):
            require("winner" not in event, "winner disallowed for rejected or cancelled comparison")
        if "winner" in event:
            candidate_routes = {_route_key(c) for c in event["candidates"]}
            require(_route_key(event["winner"]) in candidate_routes,
                    "winner route (provider, model, effort) must match one of candidates")


def normalize(event, *, stored=False):
    validate(event)

    def identifier(value):
        if stored:
            require(re.fullmatch("[a-f0-9]{64}", value), "expected digest")
            return value
        return digest(value)

    def hash_route(route):
        item = route.copy()
        item["provider"] = identifier(item["provider"])
        item["model"] = identifier(item["model"])
        return item

    data = event.copy()
    for key in ("event_id", "reviewer", "finding"):
        if key in data:
            data[key] = identifier(data[key])
    if "reviewers" in data:
        require(set(data.get("omitted_reviewers", [])) <= set(data["reviewers"]), "unknown reviewer")
        data["reviewers"] = list(map(identifier, data["reviewers"]))
    if "omitted_reviewers" in data:
        data["omitted_reviewers"] = sorted(map(identifier, data["omitted_reviewers"]))
    if data["kind"] == "comparison":
        data["candidates"] = [hash_route(item) for item in data["candidates"]]
        if "origin" in data:
            data["origin"] = hash_route(data["origin"])
        if "winner" in data:
            data["winner"] = hash_route(data["winner"])
    if "assessment_source" in data or "reviewer_order_source" in data:
        from policy.shadow import check
        check(data)
    return data


def check_saved(row):
    require(set(row) == {"kind", "project", "coordinator", "task", "timestamp_ms", "event_id", "data"},
            "wrong quality envelope")
    integer(row["timestamp_ms"])
    event = normalize(row["data"], stored=True)
    require(event == row["data"] and row["event_id"] == event["event_id"], "invalid quality identity")


def quality_row(project, coordinator, task, event):
    data = normalize(event)
    return dict(project=digest(project), coordinator=digest(coordinator), task=digest(task),
                kind="quality", event_id=data["event_id"], data=data,
                timestamp_ms=time.time_ns() // 1_000_000)


def record_quality(*, project, coordinator, task, event):
    """Non-blocking observation boundary. No action here changes workflow gates."""
    try:
        if not collection_enabled():
            return False
        return publish(project, coordinator, task, quality_row(project, coordinator, task, event))
    except Exception:
        return False


def submit_quality(*, project, coordinator, task, event):
    """Store the event of an explicit command. Return created, replayed or conflict, and raise on a failure."""
    row = quality_row(project, coordinator, task, event)
    with directory(project, coordinator, task) as folder:
        return publish_outcome(folder, row)
