"""Freeze one observational policy event for each accepted grouped launch.

A coordinator assessment is evidence. A derived event is only a floor from facts of the launch: it omits nobody and
never supports a downgrade. The producer and the validator use the same order and omission rules.
"""
from communication.contracts import require
from observability.store import digest
from . import routing
from .preferences import TIERS

PROVENANCE = frozenset({"assessment_source", "reviewer_order_source"})
REQUIRED = PROVENANCE | {"risk", "reviewers", "omitted_reviewers"}
COUNCIL = ("slot1", "slot2", "slot3")
DEFAULT_ORDER = {"direct": (), "standard": COUNCIL[:1], "deep": COUNCIL, "critical": COUNCIL}
# The only tiers and risks that launch facts alone can support.
FLOORS = {"standard": "medium", "deep": "high", "critical": "critical"}


def permitted(actual, source, order, *, label=str):
    """The one rule for a frozen order. `label` maps a default slot name to the form that `order` uses."""
    if source == "default":
        return list(order) == [label(slot) for slot in DEFAULT_ORDER[actual]]
    # An empty declaration outside Direct says no more than an absent list.
    return source == "declared" and (bool(order) or actual == "direct")


def frozen_order(actual, slots):
    """Return (source, order). Missing or malformed slots use the documented convention."""
    try:
        routing.check_slots(slots)
    except ValueError:
        slots = None
    if slots is not None and permitted(actual, "declared", slots):
        return "declared", list(slots)
    return "default", list(DEFAULT_ORDER[actual])


def fact_floor(meta, tier, actual):
    if actual == "critical":
        return "critical"
    full = meta.get("workflowTier") == "tdd" or meta.get("hasTrellis") is True or tier == "high-risk"
    return max("deep" if full else "standard", actual, key=TIERS.index)


def policy_event(launch, tier, actual):
    """Build the event from the frozen launch brief and the accepted route."""
    require(actual in TIERS, "unknown actual tier")
    source, order = frozen_order(actual, launch.get("reviewers"))
    event = dict(v=1, kind="policy", event_id="initial-strategy", policy_version=routing.VERSION, actual=actual,
                 reviewers=order, reviewer_order_source=source)
    risk = launch.get("risk")
    try:
        routing.check_evidence(risk, order)
    except Exception:
        # The launch already treats evidence that cannot be checked as invalid. The event says the same.
        floor = fact_floor(launch["meta"], tier, actual)
        return dict(event, assessment_source="derived", recommended=floor, risk=FLOORS[floor], omitted_reviewers=[])
    result = routing.evaluate(risk, actual, order)
    return dict(event, assessment_source="coordinator", **{
        key: result[key] for key in ("recommended", "risk", "assessment", "omitted_reviewers")})


def publish(*, project, coordinator, task, launch, tier, actual):
    """Store the event of one initial prepare. The caller owns the fail-open boundary."""
    from observability.quality import record_quality
    return record_quality(project=project, coordinator=coordinator, task=task,
                          event=policy_event(launch, tier, actual))


def check(event):
    """Semantic rules for a policy event with provenance, in its saved form with hashed reviewers."""
    require(REQUIRED <= event.keys(), "incomplete policy provenance")
    # A later policy version has to state how it checks the marked rows of this one.
    require(event["policy_version"] == routing.VERSION, "unknown policy version")
    actual, order, omitted = event["actual"], event["reviewers"], set(event["omitted_reviewers"])
    require(permitted(actual, event["reviewer_order_source"], order, label=digest), "inconsistent reviewer order")
    if event["assessment_source"] == "derived":
        require("assessment" not in event and not omitted, "derived policy event claims evidence")
        require(FLOORS.get(event["recommended"]) == event["risk"]
                and TIERS.index(event["recommended"]) >= TIERS.index(actual), "invalid derived floor")
        return
    require("assessment" in event, "missing coordinator assessment")
    expected = routing.evaluate(event["assessment"], actual, order)
    # Saved omissions are sorted by digest, so they are compared as a set.
    require((expected["recommended"], expected["risk"], set(expected["omitted_reviewers"]))
            == (event["recommended"], event["risk"], omitted), "inconsistent policy evaluation")
