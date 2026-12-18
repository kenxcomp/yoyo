"""Pure ranking and read-only snapshots for model settings and CLI previews."""
from fractions import Fraction
from itertools import combinations

from . import cache
from .evidence import GROUPS, PROBLEMS, ROLES, check


def access(spec, role, item):
    if not spec:
        return "unavailable"
    if role in spec.get("unauthorizedRoles", []):
        return "unauthorized"
    if role not in spec.get("roles", ROLES):
        return "unsupported"
    if item["version"] != (spec.get("version") or spec["model"]):
        return "unsupported"
    if item["effortKey"] != spec["effortKey"]:
        return "unsupported"
    status = spec.get("access")
    if status in ("unsubscribed", "temporary", "unauthorized"):
        return status
    return "" if status == "subscribed" else "unknown"


def cost(trial):
    return Fraction(trial["workMicros"] + trial["retryMicros"], trial["accepted"])


def preferred(trials):
    return min(trials, key=lambda t: (cost(t), -t["accepted"], -t["firstPass"],
                                     t["elapsedSeconds"], t["effort"]))


def candidate(item, case, models):
    spec = models.get((item["provider"], item["model"]))
    reason = access(spec, case["role"], item)
    trials = item["trials"]
    eligible = [t for t in trials if t["accepted"] >= case["minAccepted"]]
    supported = [t for t in eligible if spec and t["effort"] in (spec["efforts"] or [""])]
    if not eligible:
        reason = "insufficient"
    elif not supported and not reason:
        reason = "unsupported"
    adjustable = bool(item["effortKey"])
    provisional = adjustable and len(trials) < 2
    default = (spec or {}).get("verifiedDefault", "")
    if provisional and supported and supported[0]["effort"] != default and not reason:
        reason = "insufficient"

    # Show global evidence even when the local provider only supports
    # more expensive or less capable levels. Rank usable levels separately.
    peak = max(t["accepted"] for t in trials)
    local_peak = max(t["accepted"] for t in supported) if not reason else peak
    global_trial = preferred(eligible) if eligible else None
    trial = preferred(supported) if not reason else global_trial
    effort = trial["effort"] if trial else ""
    return dict(item, quality=100 * local_peak / case["runs"],
                globalQuality=100 * peak / case["runs"],
                selectedQuality=100 * trial["accepted"] / case["runs"] if trial and not reason else None,
                cost=cost(trial) / 10**6 if trial else None,
                globalCost=cost(global_trial) / 10**6 if global_trial else None,
                globalSelectedQuality=100 * global_trial["accepted"] / case["runs"] if global_trial else None,
                effort=default if provisional else effort, reason=reason,
                provisional=provisional, defaultEffort=default)


def select(role, usable):
    def setting(item):
        return {key: item[key] for key in ("model", "provider", "effortKey", "effort")}

    if role not in GROUPS:
        return setting(usable[0]) if usable else None
    # A version label can be shared by different families. Taking the
    # first slot greedily can leave no valid trio despite an alternative.
    sizes = (3,) if role == "DESIGNERS" else (3, 2)
    for size in sizes:
        for members in combinations(usable, size):
            if (len({m["family"].casefold() for m in members}) == size
                    and len({m["version"].casefold() for m in members}) == size):
                return [setting(m) for m in members]
    return None


def preferred_rating(ratings, mode):
    if mode == "best":
        return min(ratings, key=lambda r: (-r["score"], r["costMicros"], r["elapsedSeconds"], r["effort"]))
    return min(ratings, key=lambda r: (r["costMicros"], -r["score"], r["elapsedSeconds"], r["effort"]))


def leaderboard_candidate(item, case, models, mode):
    spec = models.get((item["provider"], item["model"]))
    reason = access(spec, case["role"], item)
    ratings = item["ratings"]
    eligible = [r for r in ratings if r["score"] >= case["minScore"]]
    supported = [r for r in eligible if spec and r["effort"] in (spec["efforts"] or [""])]
    if not eligible:
        reason = "insufficient"
    elif not supported and not reason:
        reason = "unsupported"
    peak = max(r["score"] for r in ratings)
    local_peak = max(r["score"] for r in supported) if not reason else peak
    global_pick = preferred_rating(eligible, mode) if eligible else None
    pick = preferred_rating(supported, mode) if not reason else global_pick
    effort = pick["effort"] if pick else ""
    default = (spec or {}).get("verifiedDefault", "")
    return dict(
        item,
        metricKind="leaderboard",
        unit=case.get("unit", "Elo"),
        quality=float(local_peak),
        globalQuality=float(peak),
        selectedQuality=float(pick["score"]) if pick and not reason else None,
        cost=Fraction(pick["costMicros"], 10**6) if pick else None,
        globalCost=Fraction(global_pick["costMicros"], 10**6) if global_pick else None,
        globalSelectedQuality=float(global_pick["score"]) if global_pick else None,
        effort=effort,
        reason=reason,
        provisional=bool(item.get("provisional", False)),
        defaultEffort=default,
    )


def rank(case, models, status):
    is_lb = case.get("kind") == "leaderboard"
    base_items = None if is_lb else [candidate(item, case, models) for item in case["candidates"]]
    result = {}
    for mode in ("best", "value"):
        items = [leaderboard_candidate(item, case, models, mode) for item in case["candidates"]] if is_lb else base_items

        def order(item, local=False):
            quality = -item["quality" if local else "globalQuality"]
            amount = item["cost" if local else "globalCost"]
            actual = item["selectedQuality" if local else "globalSelectedQuality"]
            # When costs tie, compare the outcome of buying that effort,
            # never a higher peak achievable at a different price.
            if mode == "best":
                metric = (quality, amount is None, amount or 0) if is_lb else (quality,)
            else:
                metric = (amount is None, amount, -(actual or 0))
            return (*metric, item["provider"], item["model"])

        ranking = [dict(item, rank=i, localRank=None)
                   for i, item in enumerate(sorted(items, key=order), 1)]
        usable = sorted((item for item in ranking if not item["reason"]),
                        key=lambda item: order(item, local=True))
        for i, item in enumerate(usable, 1):
            item["localRank"] = i
        selection = select(case["role"], usable) if status == "ok" else None
        for item in ranking:
            for key in ("cost", "globalCost"):
                if item[key] is not None:
                    item[key] = float(item[key])
        result[mode] = dict(ranking=ranking, selection=selection)
    return result


def report(record, models, problem, version="", versions=None):
    evidence = record["evidence"]
    status = cache.status(record, models)
    roles = {role: {"best": dict(ranking=[], selection=None), "value": dict(ranking=[], selection=None)}
             for role in sorted(ROLES)}
    for case in evidence["cases"]:
        if case["problem"] == problem:
            if case.get("kind") == "leaderboard":
                roles[case["role"]] = dict(
                    rank(case, models, status),
                    metricKind="leaderboard",
                    unit=case.get("unit", "Elo"),
                    minScore=case["minScore"],
                    criteria=case["criteria"],
                    harness=case["harness"],
                )
            else:
                roles[case["role"]] = dict(rank(case, models, status), runs=case["runs"],
                                           minAccepted=case["minAccepted"], criteria=case["criteria"],
                                           harness=case["harness"])
    return dict(status=status, version=version, versions=versions or [], asOf=evidence["asOf"],
                problems=list(PROBLEMS), problem=problem, roles=roles)


def preview(models, version=None, problem="routine"):
    check(problem in PROBLEMS, "Unknown problem")
    result = dict(status="invalid", version="", versions=[], asOf="", problems=list(PROBLEMS),
                  problem=problem, roles={})
    try:
        index = cache.snapshot()
        result["versions"] = index["versions"]
        if version is None:
            version = index["active"]
            if not version:
                return dict(result, status="missing")
        check(cache.checked(version) in result["versions"], "Unknown published version")
        result["version"] = version
        return report(cache.load(version), models, problem, version, result["versions"])
    except (OSError, ValueError, TypeError, RecursionError):
        return result
