"""Separate the user's chosen execution path from a local shadow assessment."""
from communication.contracts import digest, require
from . import routing
from .preferences import TIERS
from .routing import assess, evaluate, strategy


def configure(launch, prefs, *, retry=None):
    """Strip coordinator-only data before generating the worker message.

    Freeze the inputs at prepare so a panel change cannot reroute a retry.
    """
    risk = launch.pop("risk", None)
    slots = launch.pop("reviewers", [])
    requested = launch.pop("strategy", None)
    routine = launch.get("routine", False)
    require(type(routine) is bool, "routine must be boolean")
    inputs = digest([risk, slots, requested])
    meta = launch["meta"]
    legacy = "direct" if meta["workflowTier"] == "small-direct" else "deep"
    if retry is not None:
        require(routine == retry.get("routine", False), "changed review policy on retry")
        require(inputs == retry.get("policyInputs", digest([None, [], None])), "changed strategy on retry")
        if "standard" in retry:
            launch["standard"] = retry["standard"]
        if retry.get("strategy") == "critical":
            launch["critical"] = True
        return None
    require("standard" not in launch and "critical" not in launch, "reserved launch field")
    selected = requested if requested is not None else prefs["tier"]
    require(selected in (None, "auto", *TIERS), "invalid strategy")
    # With no configured strategy, older launch inputs remain valid. Auto never
    # turns a recommendation into a different run or blocks for missing evidence.
    actual = selected if selected in TIERS else legacy
    if actual == "standard":
        require(meta["workflowTier"] == "single-track" and meta["implementationAuthorized"] is True,
                "Standard requires authorized single-track execution")
    else:
        require((actual == "direct") == (legacy == "direct"), "strategy and execution path disagree")
    route = dict(strategy=actual, policyInputs=inputs)
    if routine:
        # Full design/TDD set the execution floor, not the severity of a defect.
        # The coordinator requests this explicitly, never from a shadow prediction.
        require(actual == "deep" and meta["workflowTier"] == "tdd",
                "routine review requires a full TDD task")
        floor, reasons = assess(risk)
        require("user-required-review" not in risk["signals"],
                "explicit review requirements preclude routine review")
        require(floor != "critical" and not (
            floor == "deep" and set(reasons) - {"full-design", "full-tdd"}
        ), "routine review cannot weaken high-risk safeguards")
        route["routine"] = True
    if selected not in TIERS:
        if selected is None and not prefs["shadow"]:
            return route, None
        if risk is None:
            return dict(route, assessmentStatus="missing"), None
        try:
            routing.check_evidence(risk, slots)
        except Exception:
            # Observational inputs never govern the established execution route.
            return dict(route, assessmentStatus="invalid"), None
        # The recommendation is an observation. It is built after the commit, and only if collection is on.
        return route, None

    require(risk is not None, "explicit execution strategy requires a risk assessment")
    comparison = evaluate(risk, actual, slots)
    floor = comparison["recommended"]
    if actual in ("direct", "standard"):
        require(TIERS.index(actual) >= TIERS.index(floor), "insufficient safeguards for assessed risk")
    if floor == "critical":
        require(actual == "critical", "critical risk requires Critical safeguards")
    if actual in ("critical", "deep"):
        route["highRisk"] = actual == "critical" or (floor in ("deep", "critical") and not routine)
        route["recoveryTest"] = comparison["candidate"]["recoveryTest"]
        require(meta["workflowTier"] == "tdd", "risk requires full TDD")
    if actual == "standard":
        require(slots in ([], ["slot1"]), "Standard uses a single slot1 reviewer")
        comparison = evaluate(risk, actual, ["slot1"])
        plan = launch.get("plan")
        require(isinstance(plan, list) and 1 <= len(plan) <= 12 and
                all(type(s) is str and 0 < len(s.strip()) <= 500 for s in plan), "missing short plan")
        # Keep any pre-approved Trellis references and the reason for skipping
        # full TDD bound to this launch, even before the first checkpoint.
        route["standardInputs"] = {key: digest(meta[key]) for key in
                                   ("taskDir", "planCommitSha", "tddExemptReason") if meta.get(key)}
        standard = strategy(actual, risk, ["user-selected"])
        launch["standard"] = route["standard"] = dict(
            independentTest=standard["testing"] == "independent-red", planDigest=digest(plan))
    if actual == "critical":
        launch["critical"] = True
    return route, comparison
