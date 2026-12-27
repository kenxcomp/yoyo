"""Evaluate supplied evidence. A recommendation is never authority to dispatch."""
from collections import Counter
import re

from communication.contracts import require, validate
from .preferences import TIERS

VERSION = 1
CRITICAL = {"data-loss", "irreversible-migration"}
DEEP = {"authorization", "subscription-entitlement", "concurrency", "full-design", "full-tdd"}
RED = {"contract-change", "independent-test", "regression", "persistent-state", "cross-device", "core-path"}
SLOT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./:@+-]{0,255}")


def assess(risk):
    validate("risk", risk)
    signals = set(risk["signals"])
    critical = sorted(CRITICAL & signals)
    deep = sorted(DEEP & signals)
    standard = sorted(signals)
    if risk["impact"] == "critical":
        critical.append("critical-impact")
    if risk["impact"] == "high":
        deep.append("high-impact")
    if risk["recoverability"] == "low":
        deep.append("difficult-recovery")
    if {"cross-device", "persistent-state"} <= signals:
        deep.append("shared-persistent-state")
    if risk["uncertainty"] == "high":
        deep.append("unresolved-cause")
    if risk["complexity"] == "high" and risk["exposure"] == "high":
        deep.append("broad-complex-change")
    for field in ("complexity", "impact", "uncertainty", "exposure"):
        if risk[field] != "low":
            standard.append(risk[field] + "-" + field)
    if risk["recoverability"] != "high":
        standard.append("limited-recovery")
    if critical:
        return "critical", critical + deep
    if deep:
        return "deep", deep
    if standard:
        return "standard", standard
    return "direct", ["bounded-low-risk"]


# One source of truth for generated strategies and the public validation CLI.
LAYOUTS = {
    "direct": ("host", "host", "self"),
    "standard": ("brief", "host", "independent"),
    "deep": ("tri-plan", "blue", "council"),
    "critical": ("tri-plan", "blue", "strict-council"),
}


def validate_strategy(plan):
    validate("strategy", plan)
    tier = plan["tier"]
    require((plan["design"], plan["implementation"], plan["review"]) == LAYOUTS[tier],
            "strategy does not match execution tier")
    if tier in ("deep", "critical"):
        require(plan["testing"] == "independent-red", "full strategy requires independent tests")
    else:
        require(not plan["recoveryTest"], "recovery verification requires full strategy")
        require(tier != "direct" or plan["testing"] == "host", "invalid Direct tests")
    return plan


def strategy(tier, risk, reasons):
    require(tier in TIERS, "unknown execution tier")
    design, implementation, review = LAYOUTS[tier]
    signals = set(risk["signals"])
    red = tier in ("deep", "critical") or (
        tier == "standard" and (bool(RED & signals) or risk["uncertainty"] != "low"))
    plan = dict(v=VERSION, tier=tier, reasons=reasons, arbitration="on-demand",
                design=design, implementation=implementation, review=review,
                testing="independent-red" if red else "host",
                recoveryTest=bool(signals & CRITICAL) or risk["recoverability"] == "low")
    return validate_strategy(plan)


def check_slots(reviewers):
    require(isinstance(reviewers, (list, tuple)) and len(reviewers) <= 32 and
            all(isinstance(s, str) and SLOT.fullmatch(s) for s in reviewers)
            and len(set(reviewers)) == len(reviewers), "invalid ordered reviewer slots")


def check_evidence(risk, reviewers):
    """The contract of the coordinator's inputs, without a recommendation."""
    check_slots(reviewers)
    validate("risk", risk)


def evaluate(risk, actual, reviewers=()):
    require(actual in TIERS, "unknown actual tier")
    check_evidence(risk, reviewers)
    tier, reasons = assess(risk)
    candidate = strategy(tier, risk, reasons)
    # The counterfactual keeps the first predeclared slot for Standard. Never
    # select a convenient subset after seeing the reviewers' findings.
    omitted = reviewers[{"direct": 0, "standard": 1}.get(tier, len(reviewers)):]
    result = dict(v=VERSION, actual=actual, recommended=tier, candidate=candidate,
                  risk=risk["impact"], assessment=risk)
    if reviewers or actual == "direct":
        result.update(reviewers=list(reviewers), omitted_reviewers=list(omitted))
    return result


def quality_event(comparison, event_id):
    return dict(v=1, kind="policy", event_id=event_id, policy_version=VERSION,
                **{key: comparison[key] for key in ("actual", "recommended", "risk",
                                                    "reviewers", "omitted_reviewers", "assessment") if key in comparison})


def record(project, coordinator, task, comparison):
    # Quality storage must not decide whether preparation or delivery succeeded.
    from observability.quality import record_quality
    return record_quality(project=project, coordinator=coordinator, task=task,
                          event=quality_event(comparison, "initial-strategy"))


def replay(events, *, saved=False):
    """Compare historical decisions. `saved` rows hold digests, a plain JSONL event holds raw identifiers."""
    from observability.quality import normalize, validate as validate_quality
    from observability.quality_report import contributions
    coverage = Counter(with_order=0, with_reports=0, unknown_order=0, unmatched_reports=0,
                       with_omitted_reports=0, without_omitted_reports=0, partial_omitted_reports=0,
                       derived_with_order=0)
    derived = Counter()
    discoveries = Counter()
    transitions = Counter()
    previous = Counter()
    missing = 0
    for event in events:
        require(isinstance(event, dict) and event.get("actual") in TIERS, "invalid historical decision")
        findings = event.get("findings", [])
        require(type(findings) is list, "invalid finding history")
        seen = set()
        for item in findings:
            validate_quality(item)
            require(item["kind"] == "finding" and item["event_id"] not in seen,
                    "invalid or repeated finding event")
            seen.add(item["event_id"])
        if {"assessment_source", "reviewer_order_source"} & event.keys():
            normalize({key: value for key, value in event.items() if key != "findings"}, stored=saved)
        if event.get("assessment_source") == "derived":
            # A floor from launch facts is coverage. It never becomes downgrade or discovery evidence.
            derived[event["actual"] + "->" + event["recommended"]] += 1
            coverage["derived_with_order"] += 1
            continue
        if "assessment" not in event:
            missing += 1
            continue
        slots = event.get("reviewers", [])
        candidate = evaluate(event["assessment"], event["actual"], slots)
        require(event.get("risk", candidate["risk"]) == candidate["risk"], "inconsistent historical risk")
        if not slots and event["actual"] != "direct":
            coverage["unknown_order"] += 1
        else:
            coverage["with_order"] += 1
            reporters = {item["reviewer"] for item in findings}
            if reporters.difference(slots):
                coverage["unmatched_reports"] += 1
            else:
                coverage["with_reports"] += bool(findings)
                omitted = set(candidate["omitted_reviewers"])
                observed = reporters & omitted
                if observed:
                    coverage["with_omitted_reports"] += 1
                    coverage["partial_omitted_reports"] += observed != omitted
                    _, _, exclusive = contributions(findings, omitted)
                    discoveries.update(exclusive)
                elif omitted:
                    coverage["without_omitted_reports"] += 1
        transitions[event["actual"] + "->" + candidate["recommended"]] += 1
        if "recommended" in event:
            require(event["recommended"] in TIERS, "bad historical recommendation")
            previous[event["recommended"] + "->" + candidate["recommended"]] += 1
    return dict(policy_version=VERSION, compared=sum(transitions.values()),
                derived_assessments=sum(derived.values()), derived_floors=derived,
                missing_assessments=missing, actual_to_candidate=transitions,
                previous_to_candidate=previous, reviewer_coverage=coverage,
                observed_discoveries_by_omitted_reviewers=discoveries or None)
