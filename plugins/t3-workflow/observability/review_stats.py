"""CR attribution from frozen round receipts. No model ranking or dispatch decisions."""
from collections import Counter, defaultdict

LIMIT = 40
USAGE = ("cost_micros", "tokens", "elapsed_ms")


class Totals:
    def __init__(self):
        self.counts = Counter(attempts=0, completed=0, zero_findings=0, confirmed=0,
                              p0=0, p1=0, unique_p0_p1=0, shared_p0_p1=0,
                              uncertain_unique_p0_p1=0, peer_misses=0,
                              false_positive=0, pending=0, decision=0, excluded=0)
        self.evidence = Counter()
        self.checks = Counter()
        self.adjustments = Counter()
        self.impacts = Counter()
        self.impact_evidence = Counter()
        self.original = Counter()
        self.misses = Counter()
        self.usage = Counter()
        self.measured = Counter()
        self.cases = set()
        self.cost_gaps = set()

    def attempt(self, events):
        self.counts["attempts"] += 1
        # The claim, dispatch and terminal receipts can all refer to one billed run.
        for key in USAGE:
            values = {e[key] for e in events if e.get(key) is not None}
            if len(values) == 1:
                self.measured[key] += 1
                self.usage[key] += values.pop()

    def result(self):
        counts = self.counts
        denominator = counts["confirmed"] + counts["false_positive"]
        severe = counts["p0"] + counts["p1"]
        result = dict(counts, cases=len(self.cases), adjudicated=denominator,
                      false_positive_rate=counts["false_positive"] / denominator if denominator else None,
                      original_severity=dict(self.original), evidence=dict(self.evidence), evidence_checks=dict(self.checks),
                      adjustments=dict(self.adjustments), impacts=dict(self.impacts), impact_evidence=dict(self.impact_evidence),
                      miss_sources=dict(self.misses),
                      known_misses=sum(self.misses.values()) if self.misses else None,
                      measured_attempts=dict(self.measured), measured_usage=dict(self.usage),
                      cost_gaps=sorted(self.cost_gaps))
        for key in USAGE:
            complete = not self.cost_gaps and counts["attempts"] and self.measured[key] == counts["attempts"]
            total = self.usage[key] if complete else None
            result[key] = total
            result[key + "_per_severe"] = total / severe if complete and severe else None
            result[key + "_per_case"] = total / len(self.cases) if complete and self.cases else None
        return result


def _effort_evidence(event):
    return event["effort"], event.get("verified", False)


def _route(event, start):
    effort, verified = _effort_evidence(event)
    return (event["provider"], event["model"], effort, start["scope"],
            start["purpose"], start.get("risk", "unknown"), verified,
            event.get("version") or "", start.get("problem", "unknown"))


def _participants(events, start, models, team, coverage):
    attempts = defaultdict(list)
    for event in events:
        attempts[event["slot"], event["attempt"]].append(event)
    completed = defaultdict(list)
    routes_by_slot = defaultdict(set)
    numbers = defaultdict(set)
    gaps = set()
    for (slot, number), receipts in sorted(attempts.items()):
        verified = [e for e in receipts if e.get("verified")]
        routes = {_route(event, start) for event in verified or receipts
                  if event["provider"] and event["model"]}
        if any(e["status"] == "dispatched" for e in receipts):
            coverage["dispatched_attempts"] += 1
        terminal = {e["status"] for e in receipts} - {"claimed", "dispatched"}
        if slot not in start["slots"] or len(routes) > 1 or len(terminal) > 1:
            coverage["ambiguous_attempts"] += 1
            gaps.add("ambiguous_attempt")
            continue
        team.attempt(receipts)
        if routes:
            route = routes.pop()
        else:
            # A valid report with missing identity still affects team coverage.
            # Keep the opaque slot separate internally and never export it.
            coverage["unknown_models"] += 1
            route = ("", slot)
        routes_by_slot[slot].add(route)
        numbers[slot].add(number)
        model = models[route]
        model.attempt(receipts)
        state = next(iter(terminal), "incomplete")
        if state == "incomplete":
            gaps.add("incomplete_attempt")
            coverage["not_returned" if any(e["status"] == "dispatched" for e in receipts)
                     else "claim_only"] += 1
        if state == "completed":
            completed[slot].append(route)
        else:
            for target in (team, model):
                target.counts[state + "_attempts"] += 1
    # A finding carries the slot, not an attempt. Never guess between two results.
    valid = {slot: routes[0] for slot, routes in completed.items() if len(routes) == 1}
    coverage["ambiguous_slots"] += sum(len(routes) > 1 for routes in completed.values())
    coverage["missing_slots"] += len(start["slots"]) - len(valid)
    touched = {models[r] for routes in routes_by_slot.values() for r in routes}
    for slot, ids in numbers.items():
        if len(ids) != max(ids):
            gaps.add("missing_attempt")
            coverage["attempt_gaps"] += 1
        # Never move a failed attempt into a different verified model/version.
        # Team usage can still be complete when a slot switched routes.
        if len(routes_by_slot[slot]) > 1:
            for route in routes_by_slot[slot]:
                models[route].cost_gaps.add("split_retry")
    if start["purpose"] == "standard":
        gaps.add("checkpoint_only")
    for target in touched | {team}:
        target.cost_gaps.update(gaps)
    return valid, touched


def _latest(events):
    """Only a unique verdict at the greatest revision can replace the original."""
    maximum = max(e["revision"] for e in events)
    final = [e for e in events if e["revision"] == maximum]
    return final[0] if len(final) == 1 else None


def _record_claim(target, reports, outcome, severity, actions):
    target.counts[outcome] += 1
    original = min(e.get("original_severity", e["severity"]) for e in reports)
    target.original[original] += 1
    target.checks.update({e.get("check", "unknown") for e in reports})
    target.evidence.update({e["evidence"] for e in reports})
    if outcome == "confirmed":
        target.counts[severity.lower()] += 1
        target.counts["downgraded"] += original < severity
    if outcome in ("confirmed", "decision"):
        target.impacts.update({action for action, _ in actions})
        target.impact_evidence.update({evidence for _, evidence in actions})


def _root(reports, revision, actions, start, valid, complete, team, models):
    # A reviewer may list several lines for one cause. Keep all evidence types,
    # but assign one verdict per distinct route and one per team.
    claims = defaultdict(list)
    for event in reports:
        claims[valid[event["slot"]]].append(event)
    # Independence is a property of slots, even when two use the same model.
    def verdict(entries):
        outcomes = {(revision or e)["outcome"] for e in entries}
        if "confirmed" in outcomes:
            return "confirmed"
        return next(iter(outcomes)) if len(outcomes) == 1 else "pending"

    hit_slots = {e["slot"] for e in reports if (revision or e)["outcome"] == "confirmed"}
    pending = {e["slot"] for e in reports if (revision or e)["outcome"] == "pending"}
    hit = {valid[slot] for slot in hit_slots}
    outcome = verdict(reports)
    severity = revision["severity"] if revision else min(
        e["severity"] for e in reports if not hit or e["slot"] in hit_slots)
    if revision:
        for target in [team] + [models[route] for route in claims]:
            target.adjustments[revision.get("basis", "unknown")] += 1
    _record_claim(team, reports, outcome, severity, actions)
    for route, entries in claims.items():
        _record_claim(models[route], entries, verdict(entries), severity, actions)
    if not hit or severity not in ("P0", "P1"):
        return
    if len(hit_slots) > 1:
        label = "shared_p0_p1"
    elif not complete or pending:
        label = "uncertain_unique_p0_p1"
    elif len(valid) == 1:
        label = "solo_p0_p1"
    else:
        label = "unique_p0_p1"
    team.counts[label] += 1
    for route in hit:
        models[route].counts[label] += 1
    for slot, route in valid.items():
        if slot not in hit_slots and slot not in pending:
            models[route].counts["peer_misses"] += 1
    # Mirror policy.routing's predeclared first-slot counterfactual, never a
    # retrospective selection of the strongest reviewer after seeing results.
    if complete and len(valid) > 1 and not pending:
        if start["slots"][0] not in hit_slots:
            team.counts["omitted_" + label] += 1


def _misses(entries, valid, complete, models, team, coverage, seen):
    by_root = defaultdict(list)
    for event in entries:
        by_root[event["finding"]].append(event)
    for finding, history in by_root.items():
        last = _latest(history)
        if not last:
            coverage["ambiguous_misses"] += 1
        elif last["status"] == "withdrawn":
            coverage["withdrawn_misses"] += 1
        elif last["status"] != "confirmed":
            coverage[last["status"]] += 1
        elif (last["case"], finding) in seen or not complete:
            coverage["unverifiable_misses"] += 1
        else:
            for target in [team] + [models[key] for key in set(valid.values())]:
                target.misses[last["source"]] += 1
                target.counts["missed_" + last["severity"].lower()] += 1


def _with_rework(team, coverage, rework):
    """Non-review work is measured once per interval, never charged to a reporter."""
    result = dict(rounds_with_rework_receipt=len(rework))
    complete = (len(rework) == coverage["complete_rounds"] == coverage["rounds"]
                and not coverage["unmatched_rounds"] and not coverage["ambiguous_attempts"])
    severe = team["p0"] + team["p1"]
    for key in USAGE:
        total = None
        if complete and team[key] is not None and all(key in interval for interval in rework):
            total = team[key] + sum(interval[key] for interval in rework)
        result[key] = total
        result[key + "_per_severe"] = total / severe if severe and total is not None else None
        result[key + "_per_case"] = total / team["cases"] if team["cases"] and total is not None else None
    return result


def summarize(rounds):
    """Group by actual model, effort and review context. Input order is immaterial."""
    coverage = Counter(rounds=0, complete_rounds=0, missing_slots=0, partial_rounds=0)
    models = defaultdict(Totals)
    team = Totals()
    revisions, impacts = defaultdict(list), defaultdict(set)
    ordered = []
    unmatched_efforts = defaultdict(set)
    for events in rounds:
        kinds = defaultdict(list)
        for event in events:
            kinds[event["kind"]].append(event)
        for event in kinds["cr_revision"]:
            revisions[event["case"], event["finding"]].append(event)
        for event in kinds["cr_impact"]:
            impacts[event["case"], event["finding"]].add((event["action"], event["evidence"]))
        if len(kinds["cr_start"]) == 1:
            ordered.append((kinds["cr_start"][0], kinds))
        else:
            # A missing start cannot create participation. Preserve dated facts
            # so later rechecks still see previously reported classes.
            if not events or not events[0].get("context_only"):
                coverage["unmatched_rounds"] += 1
                team.cost_gaps.add("missing_start")
                # Missing purpose/risk prevents assigning usage to a specific
                # model group. Retain the once-per-attempt team measurement.
                attempts = defaultdict(list)
                for e in kinds["cr_slot"]:
                    attempts[e["slot"], e["attempt"]].append(e)
                    if e["provider"] and e["model"]:
                        unmatched_efforts[e["provider"], e["model"], e["scope"]].add(_effort_evidence(e))
                for receipts in attempts.values():
                    team.attempt(receipts)
            if events:
                first = min(events, key=lambda e: e["at"])
                ordered.append((dict(first, context_only=True), kinds))

    seen = set()
    wall_ms = 0
    rework = []
    for start, kinds in sorted(ordered, key=lambda pair: (pair[0]["at"], pair[0]["round"])):
        case = start["case"]
        if start.get("context_only"):
            seen.update((case, event["finding"]) for event in kinds["cr_finding"])
            continue
        rework.extend(kinds["cr_rework"])
        coverage["rounds"] += 1
        valid, touched = _participants(kinds["cr_slot"], start, models, team, coverage)
        end = kinds["cr_end"][0] if len(kinds["cr_end"]) == 1 else None
        findings = kinds["cr_finding"]
        closed = bool(end and end["status"] in ("completed", "partial"))
        intact = (closed and end.get("findings", len(findings)) == len(findings)
                  and all(e["slot"] in valid for e in findings))
        complete = (intact and end["status"] == "completed"
                    and len(valid) == len(start["slots"]) and bool(valid))
        coverage["complete_rounds" if complete else "partial_rounds"] += 1
        if not complete:
            for target in touched | {team}:
                target.cost_gaps.add("incomplete_round")
        if not intact:
            coverage["unknown_results"] += 1
            # Lost receipts prevent attribution, but a recorded problem was
            # already known and cannot become a fresh hit or a later miss.
            seen.update((case, event["finding"]) for event in findings)
            coverage["unverifiable_misses"] += len({e["finding"] for e in kinds["cr_miss"]})
            continue
        # Replayed receipts (e.g. a completed Standard checkpoint) do not
        # measure the wall time of the original review.
        if start.get("timed", True) and end["at"] >= start["at"]:
            wall_ms += end["at"] - start["at"]
            coverage["timed_rounds"] += 1
        reported = {e["slot"] for e in findings}
        for slot, route in valid.items():
            for target in (team, models[route]):
                target.cases.add(case)
                target.counts["completed"] += 1
                target.counts["zero_findings"] += slot not in reported

        roots = defaultdict(list)
        for event in findings:
            roots[event["finding"]].append(event)
        for finding, records in roots.items():
            key = case, finding
            if key in seen or any(e.get("reopened") and e["outcome"] == "confirmed" for e in records):
                team.counts["rechecks"] += 1
                for route in {valid[e["slot"]] for e in records}:
                    models[route].counts["rechecks"] += 1
                seen.add(key)
                continue
            seen.add(key)
            history = revisions.get(key)
            final = _latest(history) if history else None
            if history and not final:
                coverage["ambiguous_revisions"] += 1
                continue
            _root(records, final, impacts.get(key, set()), start, valid, complete, team, models)
        _misses(kinds["cr_miss"], valid, complete, models, team, coverage, seen)

    groups = []
    identified = sorted(route for route in models if route[0])
    for route in identified[:LIMIT]:
        provider, model, effort, scope, purpose, risk, verified, version, problem = route
        # Requested and verified effort describe different facts. Only
        # unequal, known values of the same kind can exclude an attempt.
        missing = unmatched_efforts.get((provider, model, scope), ())
        if any(verified != checked or not effort or not other or effort == other
               for other, checked in missing):
            models[route].cost_gaps.add("missing_start")
        groups.append(dict(provider=provider[:16], model=model[:16], effort=effort,
                           scope=scope, purpose=purpose, risk=risk, problem=problem, verified=verified,
                           version=version[:16] or None, **models[route].result()))
    timed = coverage["timed_rounds"] and coverage["timed_rounds"] == coverage["rounds"]
    team_result = dict(team.result(), round_wall_ms=wall_ms if timed else None)
    return dict(coverage=dict(coverage), team=team_result,
                including_rework=_with_rework(team_result, coverage, rework),
                models=groups, omitted_groups=len(identified) - len(groups))
