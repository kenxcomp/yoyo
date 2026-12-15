"""CR attribution from frozen round receipts. No model ranking or dispatch decisions."""
from collections import Counter, defaultdict

from .review_evidence import Review, close_time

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

    def attempt(self, events):
        self.counts["attempts"] += 1
        # The claim, dispatch and terminal receipts can all refer to one billed run.
        for key in USAGE:
            values = {e[key] for e in events if e.get(key) is not None}
            if len(values) == 1:
                self.measured[key] += 1
                self.usage[key] += values.pop()

    def result(self, gaps, route=None):
        # Split retries and anonymous reporters can still have exact team usage.
        if route is None:
            reasons = {reason for reason, _ in gaps if reason not in {"split_retry", "unknown_model"}}
        else:
            reasons = {reason for reason, candidate in gaps if candidate.could_match(route)}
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
                      cost_gaps=sorted(reasons))
        usage = {key: self.usage[key] for key in USAGE if not reasons and counts["attempts"]
                 and self.measured[key] == counts["attempts"]}
        return _costs(result, usage, len(self.cases), severe)


def _account(review, models, team, coverage, gaps):
    """Charge a logical attempt once. Retain candidate identities even on rejected paths."""
    routes = defaultdict(set)
    numbers = defaultdict(set)
    for attempt in review.attempts:
        routes[attempt.slot].update(attempt.candidates)
        numbers[attempt.slot].add(attempt.number)
        if attempt.dispatched:
            coverage["dispatched_attempts"] += 1
        state = attempt.state
        receipts = attempt.team_receipts
        if receipts:
            team.attempt(receipts)
        if state == "ambiguous":
            coverage["ambiguous_attempts"] += 1
            gaps.update(("ambiguous_attempt", r) for r in attempt.candidates)
            continue
        route = attempt.route
        if state == "orphan_usage":
            coverage["orphan_usage"] += 1
            gaps.add(("missing_slot", route))
            continue
        if not review.start:
            continue
        if state == "incomplete":
            gaps.add(("incomplete_attempt", route))
            coverage["not_returned" if attempt.dispatched else "claim_only"] += 1
        if not route.provider or not route.model:
            coverage["unknown_models"] += 1
            gaps.add(("unknown_model", route))
            target = models["", attempt.slot]
        else:
            target = models[route]
        target.attempt(attempt.receipts)
        if state != "completed":
            for bucket in (team, target):
                bucket.counts[state + "_attempts"] += 1

    # A lost attempt has no trustworthy model, even if the retry has one.
    for slot, ids in numbers.items():
        if len(ids) != max(ids):
            coverage["attempt_gaps"] += 1
            gaps.add(("missing_attempt", review.route()))
        if len(routes[slot]) > 1 and len(ids) > 1:
            gaps.update(("split_retry", r) for r in routes[slot])
    if set(review.slots) - routes.keys():
        gaps.add(("missing_slot", review.route()))
    candidates = set().union(*routes.values()) or {review.route()}
    if not review.start:
        coverage["unmatched_rounds"] += 1
        gaps.update(("missing_start", r) for r in candidates)
        return
    if not review.complete:
        gaps.update(("incomplete_round", r) for r in candidates)
    if review.start["purpose"] == "standard":
        gaps.update(("checkpoint_only", r) for r in candidates)
    coverage["ambiguous_slots"] += review.ambiguous_slots
    coverage["missing_slots"] += len(review.slots) - len(review.valid)


def _costs(result, usage, cases, severe):
    for key in USAGE:
        total = usage.get(key)
        result[key] = total
        result[key + "_per_severe"] = total / severe if severe and total is not None else None
        result[key + "_per_case"] = total / cases if cases and total is not None else None
    return result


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
    usage = {key: team[key] + sum(interval[key] for interval in rework) for key in USAGE
             if complete and team[key] is not None and all(key in interval for interval in rework)}
    return _costs(result, usage, team["cases"], team["p0"] + team["p1"])


def summarize(rounds):
    """Group by actual model, effort and review context. Input order is immaterial."""
    coverage = Counter(rounds=0, complete_rounds=0, missing_slots=0, partial_rounds=0)
    models = defaultdict(Totals)
    team = Totals()
    revisions, impacts = defaultdict(list), defaultdict(set)
    ordered = []
    gaps = set()
    for events in rounds:
        review = Review(events)
        for event in review.rows["cr_revision"]:
            revisions[event["case"], event["finding"]].append(event)
        for event in review.rows["cr_impact"]:
            impacts[event["case"], event["finding"]].add((event["action"], event["evidence"]))
        if not events or not events[0].get("context_only"):
            _account(review, models, team, coverage, gaps)
        if events:
            # A lost start cannot establish participation but preserves prior knowledge.
            first = review.start or min(events, key=lambda e: e["at"])
            ordered.append((first, review))

    seen = set()
    wall_ms = 0
    rework = []
    for start, review in sorted(ordered, key=lambda pair: (pair[0]["at"], pair[0]["round"])):
        case = start["case"]
        kinds = review.rows
        if not review.start or start.get("context_only"):
            seen.update((case, event["finding"]) for event in kinds["cr_finding"])
            continue
        rework.extend(kinds["cr_rework"])
        coverage["rounds"] += 1
        valid, complete = review.valid, review.complete
        findings = kinds["cr_finding"]
        coverage["complete_rounds" if complete else "partial_rounds"] += 1
        if not review.intact:
            coverage["unknown_results"] += 1
            # Lost receipts prevent attribution, but a recorded problem was
            # already known and cannot become a fresh hit or a later miss.
            seen.update((case, event["finding"]) for event in findings)
            coverage["unverifiable_misses"] += len({e["finding"] for e in kinds["cr_miss"]})
            continue
        # Replayed receipts (e.g. a completed Standard checkpoint) do not
        # measure the wall time of the original review.
        closed = close_time(review.end)
        if start.get("timed", True) and closed and start["at"] <= closed:
            wall_ms += closed - start["at"]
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
        groups.append(dict(provider=provider[:16], model=model[:16], effort=effort,
                           scope=scope, purpose=purpose, risk=risk, problem=problem, verified=verified,
                           version=version[:16] or None, **models[route].result(gaps, route)))
    timed = coverage["timed_rounds"] and coverage["timed_rounds"] == coverage["rounds"]
    team_result = dict(team.result(gaps), round_wall_ms=wall_ms if timed else None)
    return dict(coverage=dict(coverage), team=team_result,
                including_rework=_with_rework(team_result, coverage, rework),
                models=groups, omitted_groups=len(identified) - len(groups))
