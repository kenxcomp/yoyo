"""Local round cohorts. Do not mix native observations with task-level Host summaries."""
from collections import Counter, defaultdict
import json
import time

from . import review_stats
from .contribution import OWNER, current_reveals
from .review_evidence import close_time
from .insights import DAY, GROUP_LIMIT, folders
from .store import digest, read_existing


def rounds(project, since, now, health, min_followup_days):
    for folder in folders(project, health):
        if folder.parent.name != digest(OWNER):
            continue
        try:
            rows, status = read_existing(folder)
        except OSError:
            health["busy_or_unreadable"] += 1
            continue
        health.update(status)
        # Only linked records have been published. A killed writer can leave
        # an unlinked temp file, reported in scan.interrupted. Validate each
        # round independently so that earlier complete receipts stay usable.
        if status["malformed"] or status["conflicts"]:
            health["excluded_cases"] += 1
            if health["excluded_cases"] <= 10:
                health.setdefault("excluded_case_refs", []).append(folder.name[:16])
            continue
        grouped = defaultdict(list)
        for row in rows:
            if row["kind"] == "contribution" and row["timestamp_ms"] <= now:
                data = row["data"]
                grouped[data["round"]].append(dict(data, at=row["timestamp_ms"], scope=row["scope"]))
        for events in grouped.values():
            groups = {e["kind"].split("_")[0] for e in events} - {"context"}
            if len(groups) != 1 or len({e["scope"] for e in events}) != 1:
                health["ambiguous_rounds"] += 1
                continue
            context_only = min(e["at"] for e in events) < since
            if context_only:
                health["before_window"] += 1
                if "plan" in groups:
                    continue
            elif min_followup_days and "cr" in groups:
                end = next((e for e in events if e["kind"] == "cr_end"), None)
                # Old open rounds are missing evidence, not recent completions.
                anchor = close_time(end) if end else min(e["at"] for e in events)
                if not anchor:
                    health["unknown_followup"] += 1
                    context_only = True
                elif anchor > now - min_followup_days * DAY:
                    health["insufficient_followup"] += 1
                    context_only = True
            if context_only:
                # A window excludes participation, never prior knowledge or a later adjudication.
                events = [e for e in events if e["kind"] in ("cr_start", "cr_revision", "cr_impact", "cr_finding")]
                if not events:
                    continue
                for event in events:
                    event["context_only"] = True
            context = next((e for e in events if e["kind"] == "context"), {})
            for event in events:
                if event["kind"] in ("cr_start", "plan_result"):
                    for attr in ("risk", "problem"):
                        if attr in context:
                            event[attr] = context[attr]
            yield groups.pop(), events


def apply_receipt(route, receipt):
    if receipt:
        route.update(verified=True, effort=receipt["effort"])
        for key in ("version", "tokens", "cost_micros", "elapsed_ms"):
            if key in receipt:
                route[key] = receipt[key]


def enrich_review(events):
    checks = {(e["slot"], e["finding"]): e for e in events if e["kind"] == "cr_check"}
    for event in events:
        if event["kind"] == "cr_finding":
            check = checks.get((event["slot"], event["finding"]))
            if check:
                event.update(check=check["result"], evidence=check["evidence"])
    return events


def labels(route):
    return dict(provider=route["provider"][:16], model=route["model"][:16],
                effort=route["effort"], version=route.get("version", "")[:16] or None,
                verified=route.get("verified", False))


def plans(cohorts, repo):
    totals = Counter(attempts=0, valid=0, incomplete=0, void=0, unknown_identity=0, current=0, unknown_current=0)
    live = current_reveals(repo, ((e["case"], e["round"], e["scope"]) for events in cohorts
                                  if not any(e["kind"] == "plan_void" for e in events)
                                  for e in events if e["kind"] == "plan_result"))
    groups = defaultdict(Counter)
    for events in cohorts:
        totals["attempts"] += 1
        by_kind = {e["kind"]: e for e in events}
        result = by_kind.get("plan_result")
        void = by_kind.get("plan_void")
        if "plan_start" not in by_kind:
            totals["missing_start"] += 1
        if void:
            totals["void"] += 1
            reason = void.get("reason", "unknown")
            totals["unknown_identity" if reason == "unknown" else reason] += 1
        if not result:
            totals["incomplete"] += not void
            continue
        # A later replacement invalidates adoption, never the fact of a past blind verdict.
        if void and void.get("reason") != "superseded":
            totals["inconsistent"] += 1
            continue
        totals["valid"] += 1
        current = (result["case"], result["round"], result["scope"]) in live
        if not void:
            totals["current" if current else "unknown_current"] += 1
        judge = result["judge"]
        candidates = result["candidates"]
        for receipt in events:
            if receipt["kind"] == "plan_execution":
                apply_receipt((candidates + [judge])[receipt["position"]], receipt)
        if not judge:
            totals["missing_judge"] += 1
        elif any(c["model"] == judge["model"] for c in candidates):
            totals["judge_in_roster"] += 1
        adoption = max((e for e in events if e["kind"] == "plan_adoption"),
                       key=lambda e: e["revision"], default=None)
        roster = sorted((labels(c) for c in candidates), key=lambda c: (c["provider"], c["model"]))
        # Canonical matchup labels contain only pseudonyms. Never export the slot order.
        matchup = json.dumps(dict(roster=roster, judge=labels(judge) if judge else None), sort_keys=True)
        for position, candidate in enumerate(candidates):
            dimensions = dict(labels(candidate), risk=result.get("risk", "unknown"),
                              problem=result.get("problem", "unknown"), scope=result["scope"])
            group = groups[matchup, tuple(dimensions.items())]
            group["participations"] += 1
            if position == result["winner"]:
                group["wins"] += 1
                if void:
                    group["superseded_wins"] += 1
                else:
                    group[adoption["status"] if current and adoption else "unknown_adoption"] += 1
            if candidate["picks"] is None:
                group["unknown_picks"] += 1
            else:
                group["picked_rounds"] += candidate["picks"] > 0
                group["picks"] += candidate["picks"]

    def stats(counts):
        for key in ("wins", "retained", "implemented", "delivered", "discarded", "unknown_adoption",
                    "superseded_wins", "picked_rounds", "picks", "unknown_picks"):
            counts.setdefault(key, 0)
        return dict(counts, win_rate=counts["wins"] / counts["participations"])

    models = []
    for matchup, dims in sorted(groups, key=str)[:GROUP_LIMIT]:
        group = groups[matchup, dims]
        models.append(dict(dims, **json.loads(matchup), **stats(group)))
    # Cross-matchup totals are descriptive only. Never collapse effort or verification.
    overall = defaultdict(Counter)
    for (_, dims), counts in groups.items():
        overall[dims] += counts
    by_model = []
    for dims, counts in sorted(overall.items(), key=str)[:GROUP_LIMIT]:
        by_model.append(dict(dims, **stats(counts)))
    return dict(coverage=dict(totals), models=by_model, matchups=models,
                omitted_groups=len(overall) - len(by_model), omitted_matchups=len(groups) - len(models))


def report(project, days, identify=(), min_followup_days=0, *, repo=None):
    if not project or days < 1 or min_followup_days < 0:
        raise ValueError("invalid project or window")
    now = time.time_ns() // 1_000_000
    health = Counter()
    reviews, designs = [], []
    for group, events in rounds(project, now - days * DAY, now, health, min_followup_days):
        if group == "plan":
            designs.append(events)
        else:
            reviews.append(enrich_review(events))
    result = dict(mode="contributions", schema=1, days=days, min_followup_days=min_followup_days,
                  scope="one_project", scan=dict(health),
                  reviews=review_stats.summarize(reviews), plans=plans(designs, repo))
    if identify:
        keys = {group["model"] for section in ("reviews", "plans") for group in result[section]["models"]}
        keys.update(m["judge"]["model"] for m in result["plans"]["matchups"] if m["judge"])
        result["local_model_names"] = {digest(name)[:16]: name for name in identify if digest(name)[:16] in keys}
    return result
