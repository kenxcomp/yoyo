#!/usr/bin/env python3
"""Read committed CR receipts, project only provenance and send it to Yoyo."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


COLLECTOR = Path(__file__).resolve().parents[2] / "t3-workflow/scripts/t3-contribution.py"
STATUS = {
    "dispatching": "claimed", "running": "dispatched",
    "failed": "failed", "interrupted": "interrupted",
    "completed_valid": "completed", "completed_invalid": "failed", "cancelled": "cancelled",
}
TERMINAL = {"completed_valid", "completed_invalid", "failed", "interrupted", "cancelled"}
EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra",
           "ultrathink", "persistent", "auto"}


def read(path, expected=None):
    limit = 8 * 1024 * 1024
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("invalid receipt")
        data = file.read(limit + 1)
    if len(data) > limit or (expected is not None and hashlib.sha256(data).hexdigest() != expected):
        raise ValueError("unusable receipt")
    return data


def fields(path):
    return dict(s.split("=", 1) for s in read(path).decode().splitlines() if "=" in s)


def case_id(state_dir):
    state = fields(state_dir / "state")
    key = [state["branch"], state["created_at"], state.get("review_nonce", "")]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def slot_event(slot, receipt):
    # These are the frozen dispatch request options. Verified usage is a
    # separate receipt. Never interpret an omitted option as a model default.
    try:
        options = json.loads(receipt["optionsJson"])
    except ValueError:
        options = {}
    effort = ""
    if isinstance(options, dict):
        values = [options[k] for k in ("effort", "reasoningEffort", "thought_level") if k in options]
        if len(values) == 1 and isinstance(values[0], str) and values[0] in EFFORTS:
            effort = values[0]
    event = dict(kind="cr_slot", slot=slot, attempt=receipt["attempt"], effort=effort,
                 model=receipt["model"], provider=receipt["providerInstanceId"],
                 status=STATUS[receipt["state"]])
    if receipt.get("childRunId"):
        event["run"] = receipt["childRunId"]
    return event


def class_headers(data):
    # parse-review.pl emits exactly one single-line header per merged finding,
    # in order. Do not infer class identity from title, location or sources[].
    return re.findall(r"^### (C[0-9]+)( \(reopened\))? \[(P[0-3])\] ", data.decode(), re.M)


def reclassified(directory, review, classes, merged):
    """Accept a severity change only if fragment, seal and verdict record the same one."""
    entries = []
    for index, ((cause, _, level), record) in enumerate(zip(classes, merged)):
        if level != record["severity"]:
            if (record["severity"], level) != ("P2", "P3"):
                raise ValueError("inconsistent ledger")
            entries.append({"index": index, "class": cause, "original": "P2", "effective": "P3",
                            "rule": "ui-test-only-v1"})
    # Compare as text: Python equates true with 1.
    expected = [json.dumps(entries, sort_keys=True, separators=(",", ":"))] if entries else []
    sealed = [json.dumps(review["reclassified"], sort_keys=True, separators=(",", ":"))] if "reclassified" in review else []
    shown = [line.split("=", 1)[1] for line in read(directory / "verdict").decode().splitlines()
             if line.startswith("RECLASSIFIED=")]
    if not expected == sealed == shown:
        raise ValueError("inconsistent reclassification")


def findings(directory, review):
    merged = json.loads(read(directory / "merged-result.json", review["mergedSha256"]))
    classes = class_headers(read(directory / "ledger-fragment.md"))
    if len(classes) != len(merged["findings"]):
        raise ValueError("missing ledger provenance")
    reclassified(directory, review, classes, merged["findings"])

    reports, aliases = {}, {}
    for slot, receipt in review["slots"].items():
        if receipt["state"] != "completed_valid":
            continue
        filename = f"result-{slot}-a{receipt['attempt']}.json"
        if "/" in filename:
            raise ValueError("invalid slot")
        report = json.loads(read(directory / filename, receipt["resultSha256"]))
        reports[slot] = report["findings"]
        alias = receipt["providerInstanceId"] + "/" + receipt["model"]
        aliases.setdefault(alias, []).append(slot)

    def resolve(name):
        if name in reports:
            return name
        slot, = aliases[name]
        return slot

    claimed, rows = set(), {}

    def add(slot, index, cause, level, reopened, outcome):
        source = reports[slot][index]
        row = dict(kind="cr_finding", slot=slot, finding=cause, severity=level,
                   original_severity=source["severity"], reopened=reopened, outcome=outcome,
                   evidence="location" if source.get("location", "").strip() else "unknown")
        old = rows.get((slot, cause))
        if old:
            if (old["reopened"], old["outcome"]) != (reopened, outcome):
                raise ValueError("ambiguous disposition")
            for key in ("original_severity", "severity"):
                row[key] = min(row[key], old[key])
            if old["evidence"] == "location":
                row["evidence"] = "location"
        rows[slot, cause] = row
        claimed.add((slot, index))

    for pos, ((cause, reopened, level), record) in enumerate(zip(classes, merged["findings"])):
        if len(reports) == 1:
            # The single valid report was checked byte-for-field by finish.
            add(next(iter(reports)), pos, cause, level, bool(reopened), "confirmed")
        else:
            for ref in record["merged_from"]:
                add(resolve(ref["slot"]), ref["index"], cause, level, bool(reopened), "confirmed")

    dismissed = {}
    if review.get("dismissedSha256"):
        for item in json.loads(read(directory / "dismissed-findings.json", review["dismissedSha256"])):
            # Only an explicit indexed Host disposition may classify an omission.
            index = item.get("index")
            if type(index) is int:
                dismissed[resolve(item["slot"]), index] = item

    for ordinal, slot in enumerate(review["slotOrder"], start=1):
        for index, raw in enumerate(reports.get(slot, [])):
            if (slot, index) in claimed:
                continue
            item = dismissed.get((slot, index), {})
            outcome = "pending"
            if (item.get("outcome") in ("false_positive", "excluded", "decision")
                    and all(item.get(k) == raw[k] for k in ("severity", "title"))
                    and (item.get("reopens") or "") == raw["reopens"]):
                outcome = item["outcome"]
            cause = f"U{review['round']}-{ordinal}-{index}"
            # A proposed reopen is a distinct claim until the ledger accepts it.
            add(slot, index, cause, raw["severity"], False, outcome)
    return list(rows.values())


def revisions(directory, decision):
    number, action, causes = decision.split(":")
    if action == "must-fix":
        return []  # retaining a blocking finding does not change its attribution
    # Only machine-generated decision fields are used. The free-form note,
    # reason, evidence and any autonomous session ID stay in the branch ledger.
    outcome = {"lower": "confirmed", "out-of-scope": "excluded",
               "accept": "decision", "downgrade-to-risk": "decision"}[action]
    ledger = read(directory / "ledger.full")
    levels = {c: level for c, _, level in class_headers(ledger)}
    return [dict(kind="cr_revision", round=number, finding=cause, outcome=outcome, basis=action,
                 severity=levels[cause] if action == "out-of-scope" else max("P2", levels[cause]),
                 revision=len(ledger)) for cause in causes.split(",")]


def events(state_dir, action, directory, *extra):
    if action == "revision":
        return revisions(directory, extra[0])
    if directory.parent != state_dir / "rounds" or directory.is_symlink():
        raise ValueError("unknown round")
    review = json.loads(read(directory / "active_round.json"))
    scope = "bound" if os.environ.get("T3_MODEL_WORKFLOW") else "standalone"
    number = str(review["round"])
    if action in ("prepare", "id"):
        base = review["baseSha"]
        if review["mode"] == "incremental":
            base = fields(directory / "meta")["since"]
        if action == "id":
            if not all(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value)
                       for value in (base, review["reviewedHead"])) or not number.isdecimal():
                raise ValueError("invalid identity")
            headers = []
            if review["status"] == "finished":
                headers = class_headers(read(directory / "ledger-fragment.md"))
            print(f"CASE={case_id(state_dir)}\nROUND={number}\nBASE={base}\nHEAD={review['reviewedHead']}")
            print("FINDINGS=" + ",".join(dict.fromkeys(c for c, _, _ in headers)))
            return []
        purpose = review["purpose"]
        if purpose == "full" and number == "1":
            purpose = "initial-full"
        rows = [dict(kind="cr_start", purpose=purpose, head=review["reviewedHead"],
                     base=base, slots=review["slotOrder"])]
    elif action == "slot":
        slot = extra[0]
        receipt = review["slots"][slot]
        if receipt.get("observeScope") != scope:
            return []
        # Cancellation can be requested before a dispatch ever received a task ID.
        if receipt["state"] in ("waiting", "cancel_requested"):
            return []
        if receipt["state"] == "running" and not receipt.get("taskId"):
            return []
        rows = [slot_event(slot, receipt)]
    elif action in ("cancel", "finish"):
        sealed = ("cancelled", "drifted") if action == "cancel" else ("finished",)
        if review["status"] not in sealed or review.get("observeScope") != scope:
            return []
        # A slot may have closed before the round under different consent.
        eligible = {"cancelled"} if action == "cancel" else TERMINAL
        rows = [slot_event(slot, receipt) for slot, receipt in review["slots"].items()
                if receipt["attempt"] and receipt["state"] in eligible and receipt.get("observeScope") == scope]
        end = dict(kind="cr_end", status="cancelled")
        if "closedMs" in review:  # Old seals have no trustworthy closure time.
            end["closed_ms"] = review["closedMs"]
        if action == "finish":
            reports = findings(directory, review)
            # The merge can happen after a reviewer opted out. Keep the
            # expected count so a withheld claim cannot look like a clean review.
            rows.extend(r for r in reports if review["slots"][r["slot"]].get("observeScope") == scope)
            complete = all(r["state"] == "completed_valid" for r in review["slots"].values())
            end.update(status="completed" if complete else "partial", findings=len(reports))
        rows.append(end)
    else:
        raise ValueError("invalid action")
    return [dict(event, round=number) for event in rows]


def main(repo, state, action, path, *extra):
    state_dir = Path(state)
    rows = events(state_dir, action, Path(path), *extra)
    if rows:
        case = case_id(state_dir)
        payload = "".join(json.dumps(dict(row, case=case)) + "\n" for row in rows)
        subprocess.run([sys.executable, "-I", "-B", str(COLLECTOR), "capture", "--repo", repo],
                       input=payload.encode(), timeout=3, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.SubprocessError):
        sys.exit(1)
