"""Bind Standard's review and checklist evidence to the actual task and commit."""
import time

from communication.state import git
from communication.contracts import digest, require, validate
from observability.store import collection_enabled


def text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 2048


def delegate(current, role, observed, head, lookup):
    fields = {"taskId", "batch", "selection"}
    if role == "RED":
        # A completed delegate can report failing or skipped tests.
        require(isinstance(observed, dict) and observed.get("result") in ("passed", "failed", "skipped")
                and text(observed.get("evidence")), "missing independent test result or evidence")
        fields.update(("result", "evidence"))
    require(isinstance(observed, dict) and set(observed) == fields
            and text(observed["batch"]) and text(observed["taskId"]), "invalid delegate observation")
    delegates = current["ownership"]["allDelegates"]
    matches = [x for x in delegates if x["taskId"] == observed["taskId"]]
    require(len(matches) == 1, "missing registered delegate")
    entry = matches[0]
    require(entry["role"] == role and entry["step"] == "standard"
            and entry["clientRequestId"] == observed["batch"]
            and entry["headSha"] == head and entry["terminalState"] == "completed"
            and text(entry["childThreadId"]) and entry["childThreadId"] not in
            (current["taskMeta"]["taskThreadId"], current["taskMeta"]["coordinatorThreadId"]),
            "delegate must independently complete on reviewed HEAD")
    require(all(other is entry or other["childThreadId"] != entry["childThreadId"] for other in delegates),
            "review and test delegates require fresh independent threads")
    require(all(other is entry or other["generation"] < entry["generation"] for other in delegates
                if other["role"] == role and other["step"] == "standard"), "superseded delegate generation")
    require(observed["selection"] == lookup(observed["batch"], role), "wrong delegate selection")
    return entry["childThreadId"]


def validate_disposition(item):
    validate("disposition", item)
    how = item["disposition"]
    resolution = item["resolution"]
    if how == "dismiss":
        require(resolution in ("false-positive", "duplicate"), "unsupported dismissal")
    else:
        require(resolution == "open", "a required fix needs a fresh review")
        if how == "defer":
            require(item["severity"] in ("P2", "P3"), "cannot defer material findings")
    require(("duplicateOf" in item) == (resolution == "duplicate")
            and item.get("duplicateOf") != item["finding"], "invalid duplicate source")


def findings(raw, decisions, head):
    require(type(raw) is list and type(decisions) is list, "expected finding and disposition lists")
    expected = {}
    for item in raw:
        require(isinstance(item, dict) and item.keys() == {"finding", "severity"}
                and item["finding"] not in expected, "invalid or duplicate finding")
        expected[item["finding"]] = item["severity"]
    open_ids = []
    canonical = {}
    duplicates = []
    for item in decisions:
        validate_disposition(item)
        key = item["finding"]
        require(expected.pop(key, None) == item["severity"], "missing, changed or duplicate finding")
        if item["resolution"] == "duplicate":
            duplicates.append(item)
        else:
            canonical[key] = item
        if item["disposition"] in ("blocking", "fix-now"):
            open_ids.append(key)
        require(item["head"] == head, "stale disposition evidence")
    require(not expected, "unresolved reviewer findings")
    for item in duplicates:
        source = canonical.get(item.get("duplicateOf"))
        require(source and source["severity"] <= item["severity"], "missing or downgraded duplicate source")
    return open_ids


def guard(current):
    return digest([current[k] for k in ("taskMeta", "mergeState", "planCalibration", "ownership")])


def verify_fixes(last, proof, head, tree, open_ids):
    pending = set(last.get("pending", []))
    if pending:
        require(head != last["head"], "required fixes need a new commit and independent review")
        require(tree != last["tree"], "unchanged tree after required fixes")
    # A previously blocking cause must remain open or have explicit retest
    # evidence. Dropping it or quietly relabelling it as deferred is insufficient.
    pending.difference_update(digest(key) for key in open_ids)
    resolved = proof.get("resolved", [])
    require(isinstance(resolved, list), "invalid fix verification")
    reported = {item["finding"] for item in proof["findings"]}
    for item in resolved:
        require(isinstance(item, dict) and item.keys() == {"finding", "evidence"}
                and text(item["evidence"]) and text(item["finding"])
                and item["finding"] not in reported and digest(item["finding"]) in pending,
                "invalid fix verification")
        pending.remove(digest(item["finding"]))
    require(not pending, "missing fix verification")


def _apply_checkpoint(target, record, current, proof, head, base, open_ids, passed):
    identity = digest(proof["reviewer"]["taskId"])
    history = target.setdefault("reviews", {})
    previous = history.get(identity)
    token = digest(proof)
    if previous:
        require(previous == token and target["review"]["proof"] == token, "review receipt conflict")
        require(target["review"]["guard"] == guard(current), "state changed since review")
    else:
        tree = git(record["worker"], "rev-parse", head + "^{tree}")
        verify_fixes(target.get("review", {}), proof, head, tree, open_ids)
        history[identity] = token
        target["review"] = dict(head=head, base=base, tree=tree, guard=guard(current), proof=token,
                                ready=passed and not open_ids, unresolved=len(open_ids),
                                pending=[digest(key) for key in open_ids])
        # Bind consent to this exact proof. A legacy writer can replace a
        # review without clearing private fields it doesn't know about.
        target["reviewObservation"] = {token: time.time_ns() // 1_000_000} if collection_enabled() else {}
    return dict(ready=target["review"]["ready"], head=head, unresolved=open_ids,
                checksPassed=passed, proof=token)


def checkpoint(record, current, proof, head, lookup, *, repo=None):
    require("standard" in record and current["stage"] == "stage2-calibrated",
            "Standard checkpoint requires calibration")
    meta = current["taskMeta"]
    if not meta["hasTrellis"]:
        require(meta["planDocRef"] == "standard:" + record["standard"]["planDigest"],
                "Standard brief changed")
    require(isinstance(proof, dict) and proof.keys() - {"resolved"} == {
        "v", "head", "base", "reviewer", "tester", "findings", "dispositions", "checks"
    } and type(proof["v"]) is int and proof["v"] == 1 and proof["head"] == head
        and text(proof["base"]), "wrong Standard evidence scope")
    base = proof["base"]
    if base != record["base"]:
        # A moving target requires an observed target ref, a fresh commit and review.
        root = record["worker"]
        require(git(root, "rev-parse", "--verify", "--end-of-options", meta["baseRef"] + "^{commit}") == base,
                "unverified target baseline")
        git(root, "merge-base", "--is-ancestor", record["base"], base)
        git(root, "merge-base", "--is-ancestor", base, head)
    reviewer = delegate(current, "CR_REVIEWER", proof["reviewer"], head, lookup)
    if proof["tester"] is not None:
        tester = delegate(current, "RED", proof["tester"], head, lookup)
        require(reviewer != tester, "reviewer and tester must be independent")
    else:
        require(not record["standard"]["independentTest"], "independent test required")
    open_ids = findings(proof["findings"], proof["dispositions"], head)
    required = set(current["taskMeta"]["completionEvidence"])
    require(isinstance(proof["checks"], list), "missing checklist")
    for check in proof["checks"]:
        require(isinstance(check, dict) and check.keys() == {"item", "result", "evidence"}
                and check["item"] in required and check["result"] in ("passed", "failed", "skipped")
                and text(check["evidence"]), "invalid checklist evidence")
        required.remove(check["item"])
    require(not required, "missing checklist evidence")
    passed = (all(c["result"] == "passed" for c in proof["checks"])
              and (proof["tester"] is None or proof["tester"]["result"] == "passed"))
    if record.get("version") == 2 and record.get("groupId"):
        from communication.group_commands import standard_evidence_transaction
        with standard_evidence_transaction(repo or record["worker"], record["groupId"],
                                           record["task"], write=True) as ev:
            return _apply_checkpoint(ev, record, current, proof, head, base, open_ids, passed)
    return _apply_checkpoint(record, record, current, proof, head, base, open_ids, passed)


def verify(record, current, head, *, repo=None):
    from communication.group_commands import load_standard_evidence
    source = load_standard_evidence(repo or record["worker"], record)
    ready = source.get("review", {})
    require(ready.get("ready") and ready["head"] == head and ready["guard"] == guard(current)
            and current["crState"]["reviewedBaseSha"] == ready["base"],
            "Standard review missing, blocked or stale")


def quality(record, proof, *, repo=None):
    from communication.group_commands import load_standard_evidence
    source = load_standard_evidence(repo or record["worker"], record)
    receipt = source.get("reviewObservation")
    if not isinstance(receipt, dict):
        return
    closed_ms = receipt.get((source.get("review") or {}).get("proof"))
    if type(closed_ms) is not int or closed_ms <= 0 or not collection_enabled():
        return
    from observability.contribution import standard_review
    from observability.quality import record_quality
    scope = {key: record[key] for key in ("project", "coordinator", "task")}
    standard_review(scope, proof, closed_ms=closed_ms)
    prefix = digest(proof["reviewer"]["taskId"])
    for index, check in enumerate(proof["checks"]):
        outcome = "ran" if check["result"] == "passed" else check["result"]
        record_quality(**scope, event=dict(v=1, event_id=f"{prefix}:test:{index}", kind="test",
                                           outcome=outcome, stage=2))
    if proof["tester"] is not None:
        test = proof["tester"]
        outcome = "ran" if test["result"] == "passed" else test["result"]
        record_quality(**scope, event=dict(v=1, event_id=digest(test["taskId"]) + ":red",
                                           kind="test", outcome=outcome, stage=2))
    if proof.get("resolved"):
        record_quality(**scope, event=dict(v=1, event_id=prefix + ":fix", kind="rework",
                                           outcome="fix", stage=2))
    for item in proof["dispositions"]:
        outcome = {"false-positive": "false_positive", "duplicate": "duplicate"}.get(
            item["resolution"], "confirmed")
        record_quality(**scope, event=dict(v=1, event_id=prefix + ":finding:" + item["finding"], stage=2,
                                           kind="finding", outcome=outcome, reviewer="slot1",
                                           finding=item.get("duplicateOf", item["finding"]), severity=item["severity"]))
