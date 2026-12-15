"""Closed, pseudonymous native receipts. No chat, prompts, source or model output."""
import json
from pathlib import Path
import re
import subprocess
import time

from communication.contracts import require
from .review_evidence import Review, review_order
from .store import (choice, collection_enabled, digest, EFFORTS, integer, PROBLEMS,
                    directory, publish, publish_locked, _records)

OWNER = "native-contributions-v1"
OUTCOMES = {"confirmed", "false_positive", "excluded", "decision", "pending"}
EVIDENCE = {"location", "static", "reproduction", "test", "fix_verified", "unknown"}
LEVELS = {"P0", "P1", "P2", "P3"}
EFFORT = EFFORTS | {"", "ultra", "persistent", "ultrathink", "auto"}
RISK = {"low", "medium", "high", "critical", "unknown"}
# Required, optional and logical identity fields, within a single round.
FIELDS = {
    "plan_start": ("", "", ""),
    "plan_void": ("", "reason", ""),
    "plan_result": ("candidates winner judge", "", ""),
    "cr_start": ("purpose base head slots", "risk timed", ""),
    "cr_slot": ("slot attempt provider model effort status", "run", "slot attempt status"),
    "cr_finding": ("slot finding severity outcome evidence", "original_severity reopened", "slot finding"),
    "cr_end": ("status", "findings closed_ms", ""),
    "cr_revision": ("finding severity outcome revision", "basis", "finding revision"),
    "cr_impact": ("finding action evidence proof", "", "finding action"),
    "cr_check": ("slot finding evidence result proof", "", "slot finding"),
    "cr_miss": ("finding severity source status revision proof", "existed in_scope unreported", "finding revision"),
    "cr_rework": ("proof", "tokens elapsed_ms cost_micros", ""),
    "cr_usage": ("slot attempt provider model effort proof", "version run tokens elapsed_ms cost_micros", "slot attempt"),
    "plan_execution": ("position provider model effort proof", "version", "position"),
    "plan_adoption": ("status revision proof", "", "revision"),
    "context": ("risk problem proof", "", ""),
}
ANNOTATIONS = {"cr_rework", "cr_check", "plan_execution", "cr_miss", "cr_impact", "cr_usage", "plan_adoption", "context"}
STATUS = {
    "plan_adoption": {"retained", "discarded", "implemented", "delivered"},
    "cr_slot": {"claimed", "dispatched", "completed", "failed", "cancelled", "missing", "interrupted"},
    "cr_miss": {"confirmed", "withdrawn", "new_change", "unfixed", "accepted_risk", "out_of_scope"},
    "cr_end": {"completed", "partial", "cancelled"},
}
ENUMS = {
    "result": {"verified", "failed"}, "effort": EFFORT, "risk": RISK, "problem": PROBLEMS,
    "basis": {"lower", "out-of-scope", "accept", "downgrade-to-risk"},
    "purpose": {"initial-full", "full", "step-back", "incremental", "confirmation-full",
                "post-rebase-confirmation", "standard"},
    "reason": {"failed", "superseded", "cancelled", "unknown"},
    "severity": LEVELS, "original_severity": LEVELS, "outcome": OUTCOMES,
    "evidence": EVIDENCE, "action": {"fix", "test", "block", "redesign", "accept_risk"},
    "source": {"test", "review", "feedback", "rollback"},
}
HASHES = {"case", "round", "provider", "model", "slot", "finding", "run", "version", "proof", "base", "head"}


def identifier(value, saved=False):
    require(isinstance(value, str) and value.strip() and len(value) <= 2048, "invalid identifier")
    if saved:
        require(re.fullmatch("[0-9a-f]{64}", value), "expected digest")
        return value
    return digest(value)


def route(obj, saved, candidate):
    required = {"provider", "model", "effort"} | ({"picks"} if candidate else set())
    require(isinstance(obj, dict) and required <= obj.keys() <= required | {"version"}, "invalid plan route")
    if candidate and obj["picks"] is not None:
        integer(obj["picks"])
    choice(obj["effort"], EFFORT)
    return {k: identifier(v, saved) if k in HASHES else v for k, v in obj.items()}


def normalize(raw, saved=False):
    require(isinstance(raw, dict), "object required")
    kind = choice(raw.get("kind"), FIELDS)
    fields, optional, _ = FIELDS[kind]
    required = {"kind", "case", "round", *fields.split()}
    require(required <= raw.keys() <= required | set(optional.split()), "unexpected contribution fields")
    data = raw.copy()
    for k in data.keys() & ENUMS.keys():
        choice(data[k], ENUMS[k])
    for k in data.keys() & HASHES:
        if not saved and k in ("base", "head"):
            require(isinstance(data[k], str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", data[k]),
                    "full commit required")
        if kind == "cr_slot" and k in ("provider", "model") and data[k] == "":
            continue
        data[k] = identifier(data[k], saved)
    for k in data.keys() & {"attempt", "revision", "winner", "findings", "tokens", "elapsed_ms", "cost_micros", "closed_ms"}:
        require(integer(data[k]) >= int(k in ("attempt", "revision")), "invalid counter")
    for key in data.keys() & {"reopened", "timed", "existed", "in_scope", "unreported"}:
        require(type(data[key]) is bool, "invalid flag")
    if kind == "plan_execution":
        require(integer(data["position"]) <= 3, "invalid candidate or judge")
    if kind in STATUS:
        choice(data["status"], STATUS[kind])
    if kind == "cr_end" and data["status"] != "cancelled":
        require("findings" in data, "missing result count")
    if kind == "cr_start":
        slots = data["slots"]
        require(isinstance(slots, list) and 1 <= len(slots) <= 32, "invalid slots")
        data["slots"] = [identifier(s, saved) for s in slots]
        require(len(set(data["slots"])) == len(slots), "duplicate slots")
    if kind == "plan_result":
        entries = data["candidates"]
        require(isinstance(entries, list) and len(entries) == 3 and data["winner"] < 3, "invalid plan")
        data["candidates"] = [route(c, saved, True) for c in entries]
        require(len({(c["provider"], c["model"]) for c in data["candidates"]}) == 3, "duplicate route")
        if data["judge"] is not None:
            data["judge"] = route(data["judge"], saved, False)
    if kind == "cr_miss":
        choice(data["severity"], {"P0", "P1"})
        if data["status"] == "confirmed":
            require(all(data.get(k) is True for k in ("existed", "in_scope", "unreported")),
                    "original scope and omission require explicit verification")
    return data


def event_id(data):
    kind = data["kind"]
    keys = ["case", "round", "kind", *FIELDS[kind][2].split()]
    return digest(json.dumps([data[k] for k in keys]))


def check_saved(row):
    require(set(row) == {"kind", "project", "coordinator", "task", "timestamp_ms", "event_id", "data", "scope"}
            and row["coordinator"] == digest(OWNER), "invalid contribution")
    integer(row["timestamp_ms"])
    choice(row["scope"], {"standalone", "bound"})
    data = normalize(row["data"], True)
    require(data["case"] == row["task"] and event_id(data) == row["event_id"], "wrong identity")


def _row(project, scope, data):
    row = dict(kind="contribution", data=data, project=digest(project), task=data["case"],
               coordinator=digest(OWNER), scope=scope, event_id=event_id(data),
               timestamp_ms=time.time_ns() // 1_000_000)
    check_saved(row)
    return row


def record(project, scope, raw):
    if not collection_enabled():
        return False
    row = _row(project, scope, normalize(raw))
    return publish(project, OWNER, raw["case"], row)


def grouped_events(rows, now, health=None):
    """Only unambiguous rounds can establish prior knowledge or support feedback."""
    grouped = {}
    for row in rows:
        if row["kind"] == "contribution" and row["timestamp_ms"] <= now:
            data = row["data"]
            grouped.setdefault(data["round"], []).append(dict(data, at=row["timestamp_ms"], scope=row["scope"]))
    eligible = {}
    for number, events in grouped.items():
        groups = {e["kind"].split("_")[0] for e in events} - {"context"}
        if len(groups) != 1 or len({e["scope"] for e in events}) != 1:
            if health is not None:
                health["ambiguous_rounds"] += 1
            continue
        eligible[number] = groups.pop(), events
    return eligible


def _prior_locked(folder, number):
    rows, health = _records(folder)
    # Unpublished .pending files never participate in the original round.
    require(not health["malformed"] and not health["conflicts"], "unreliable case")
    groups = grouped_events(rows, time.time_ns() // 1_000_000)
    require(number in groups, "missing or inconsistent round")
    _, events = groups[number]
    # Keep storage metadata out of normalized annotation identity checks.
    matches = [x["data"] for x in rows if x["kind"] == "contribution" and x["data"]["round"] == number]
    require(len(matches) == len(events), "round contains future receipts")
    return events[0]["scope"], matches, groups


def _check_prior_reports(groups, miss):
    target = review_order(groups[miss["round"]][1])
    for group, events in groups.values():
        if group == "cr" and review_order(events) < target:
            require(not any(e["kind"] == "cr_finding" and e["finding"] == miss["finding"]
                            for e in events), "already reported in earlier review")


def _closed_findings(rows, *, full_roster):
    review = Review(rows)
    require(review.closed, "review not closed")
    require(review.intact, "incomplete findings")
    require(not full_roster or review.complete, "missing participants")
    return review.rows["cr_finding"]


def current_reveals(repo, requests):
    """Check known (case, round, scope) keys in one read-only native lookup."""
    wanted = {" ".join(key): key for key in requests}
    if not wanted or repo is None:
        return set()
    lib = Path(__file__).resolve().parents[2] / "t3-tri-plan/scripts/lib"
    if not (lib / "TriContribution.pm").is_file():
        return set()
    try:
        result = subprocess.run(
            ["perl", "-I", lib, "-MTriContribution", "-e", "TriContribution::current_reveals($ARGV[0])", "--", repo],
            input="\n".join(wanted), text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=5, check=True)
        return {wanted[line] for line in result.stdout.splitlines() if line in wanted}
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return set()


def annotate(project, raw, *, repo=None):
    """A human-attested outcome must match a specific observed review or revealed plan."""
    require(isinstance(raw, dict) and raw.get("verified") is True, "verification required")
    entry = raw.copy()
    del entry["verified"]
    choice(entry.get("kind"), ANNOTATIONS)
    identifier(entry["case"])
    number = identifier(entry["round"])
    # Exclude native appends and competing revisions until the validated
    # annotation is visible. Do not recursively lock via record() or load().
    with directory(project, OWNER, entry["case"], exclusive=True, create=False) as folder:
        scope, rows, groups = _prior_locked(folder, number)
        data = _validate_annotation(entry, rows)
        if data["kind"] == "cr_miss" and data["status"] == "confirmed":
            _check_prior_reports(groups, data)
        if not collection_enabled():
            return False
        if data["kind"] == "plan_adoption":
            key = data["case"], data["round"], scope
            require(key in current_reveals(repo, [key]), "cannot confirm current revealed plan")
        return publish_locked(folder, _row(project, scope, data))


def _validate_annotation(entry, rows):
    kind = entry["kind"]
    start = next((e for e in rows if e["kind"] == "cr_start"), None)
    if start:
        require(kind not in ("plan_adoption", "plan_execution") and all(digest(entry.pop(k)) == start[k] for k in ("base", "head")),
                "wrong original review")
    else:
        require(kind in ("plan_adoption", "plan_execution", "context") and any(e["kind"] == "plan_result" for e in rows),
                "missing revealed result")
    data = normalize(entry)
    if kind == "plan_adoption":
        require(not any(e["kind"] == "plan_void" for e in rows), "plan no longer current")
    if kind == "plan_execution":
        plan = next(e for e in rows if e["kind"] == "plan_result")
        target = (plan["candidates"] + [plan["judge"]])[data["position"]]
        require(target and all(target[k] == data[k] for k in ("provider", "model"))
                and target["effort"] in ("", data["effort"])
                and target.get("version") in (None, data.get("version")), "wrong plan route")
    if kind in ("cr_miss", "cr_impact", "cr_check"):
        findings = _closed_findings(rows, full_roster=kind == "cr_miss")
        found = any(e["finding"] == data["finding"] for e in findings)
        if kind == "cr_miss":
            if data["status"] == "confirmed":
                require(not found, "already reported")
            if data["status"] in ("unfixed", "accepted_risk"):
                require(found, "unknown finding")
        elif kind == "cr_check":
            require(any(e["finding"] == data["finding"] and e["slot"] == data["slot"] for e in findings),
                    "unknown original claim")
        else:
            require(found, "unknown finding")
    if kind == "cr_rework":
        require(any(e["kind"] == "cr_end" and e["status"] == "completed" for e in rows)
                and data.keys() & {"tokens", "elapsed_ms", "cost_micros"}, "missing closed rework totals")
    if kind == "cr_usage":
        slots = [e for e in rows if e["kind"] == "cr_slot" and e["slot"] == data["slot"]
                 and e["attempt"] == data["attempt"]]
        require(slots and all(e[k] == data[k] for e in slots for k in ("provider", "model")), "wrong route")
        require(all(e["effort"] in ("", data["effort"]) and
                    ("run" not in e or e["run"] == data.get("run")) for e in slots), "wrong attempt")
    same = [e for e in rows if event_id(e) == event_id(data)]
    require(not same or same == [data], "conflicting annotation")
    if "revision" in data and not same:
        history = [e for e in rows if e["kind"] == kind and e.get("finding") == data.get("finding")]
        require(data["revision"] == 1 + max((e["revision"] for e in history), default=0),
                "unexpected annotation revision")
        if kind == "cr_miss" and data["status"] == "withdrawn":
            require(history, "missing original miss")
    return data


def standard_review(scope, proof, *, closed_ms=None):
    """Called only after the Standard checkpoint verified the observed delegate."""
    try:
        if not collection_enabled():
            return
        reviewer = proof["reviewer"]
        selection = reviewer["selection"]
        case = digest(json.dumps([scope["coordinator"], scope["task"]]))
        number = reviewer["batch"]

        options = selection.get("options", {})
        values = [options[k] for k in ("reasoningEffort", "effort", "thought_level") if k in options]
        effort = values[0] if len(values) == 1 and isinstance(values[0], str) and values[0] in EFFORT else ""
        events = []

        def prepare(kind, **fields):
            raw = dict(kind=kind, case=case, round=number, **fields)
            normalize(raw)
            events.append(raw)

        # Validate the complete checkpoint before publishing any of its rows.
        prepare("cr_start", purpose="standard", timed=False, base=proof["base"], head=proof["head"], slots=["slot1"])
        prepare("cr_slot", slot="slot1", attempt=1, provider=selection["providerInstanceId"],
                model=selection["model"], effort=effort, status="completed")
        count = 0
        for item in proof["dispositions"]:
            if item["resolution"] == "duplicate":
                continue
            count += 1
            outcome = "false_positive" if item["resolution"] == "false-positive" else "confirmed"
            prepare("cr_finding", slot="slot1", finding=item["finding"], severity=item["severity"],
                    outcome=outcome, evidence="unknown")
        timing = {} if closed_ms is None else {"closed_ms": closed_ms}
        prepare("cr_end", status="completed", findings=count, **timing)
        for event in events:
            if not record(scope["project"], "bound", event):
                return
    except Exception:
        # Checkpoint acceptance is authoritative even when optional telemetry fails.
        return
