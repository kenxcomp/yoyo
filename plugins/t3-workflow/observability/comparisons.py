"""Aggregate subjective comparison outcomes (retry forks, UI A/B, blind judging)."""
from collections import Counter, defaultdict
from statistics import median
import time

from .store import digest

GROUP_LIMIT = 40
ASSIGNABLE_GROUPS = {"DESIGNERS": 3, "PLAN_COUNCIL": 3, "CR_COUNCIL": 3}
ASSIGNABLE_SINGLES = ("HOST", "UI_A", "UI_B", "JUDGE", "PLAN_REVIEWER",
                      "BLUE", "RED", "RED_LOGIC", "ARBITER", "CR_REVIEWER")
UI_ROLES = {"UI", "UI_A", "UI_B"}
EFFORT_KEYS = {"codex": "reasoningEffort", "claudeAgent": "effort", "antigravity": "thought_level"}


def _route_tuple(route):
    return route["provider"], route["model"], route.get("effort", "")


def _format_route(provider, model, effort, resolver=None):
    if resolver is not None:
        resolved = resolver.get((provider, model))
        if resolved:
            return dict(provider=resolved[0], model=resolved[1], effort=effort, resolved=True)
        return dict(provider=provider[:16], model=model[:16], effort=effort, resolved=False)
    return dict(provider=provider[:16], model=model[:16], effort=effort)


def _rank_score(wins, participations, abandoned=0):
    return (wins + 0.5) / (participations + abandoned + 1.0)


class ComparisonReport:
    def __init__(self):
        self.total = 0
        self.blind = 0
        self.eval_candidates = 0
        self.by_source = Counter()
        self.by_outcome = Counter()
        self.by_reason = Counter()
        self.by_role = Counter()
        self.decisive_events = []
        self.attempt_rounds = []
        self.elapsed_samples = []
        self.routes = defaultdict(lambda: dict(
            participations=0, wins=0, merged_wins=0, rescues=0, abandoned=0,
            ui_participations=0, ui_wins=0, elapsed=[]
        ))
        self.transitions = defaultdict(lambda: dict(count=0, reasons=Counter()))

    def add(self, rows):
        events = [row["data"] for row in rows if row["kind"] == "quality" and row["data"]["kind"] == "comparison"]
        for event in events:
            self.total += 1
            source = event["source"]
            role = event["role"]
            problem = event.get("problem", "unspecified")
            outcome = event["outcome"]
            reason = event.get("reason")
            self.by_source[source] += 1
            self.by_outcome[outcome] += 1
            self.by_role[role] += 1
            if reason:
                self.by_reason[reason] += 1
            if event.get("blind"):
                self.blind += 1
            if event.get("eval_candidate"):
                self.eval_candidates += 1
            if "attempt_round" in event:
                self.attempt_rounds.append(event["attempt_round"])
            if "elapsed_ms" in event:
                self.elapsed_samples.append(event["elapsed_ms"])

            if outcome == "cancelled":
                continue

            origin = event.get("origin")
            winner = event.get("winner")
            origin_key = _route_tuple(origin) if origin else None
            winner_key = _route_tuple(winner) if winner else None

            seen_candidates = set()
            for cand in event["candidates"]:
                ckey = _route_tuple(cand)
                if ckey in seen_candidates:
                    continue
                seen_candidates.add(ckey)
                bucket = self.routes[(role, problem, *ckey)]
                bucket["participations"] += 1
                if source == "ui_gate":
                    bucket["ui_participations"] += 1
                if "elapsed_ms" in cand:
                    bucket["elapsed"].append(cand["elapsed_ms"])

            if outcome in ("selected", "merged"):
                self.decisive_events.append((role, [(c["provider"], c["model"]) for c in event["candidates"]]))

            def _same_route(a, b):
                if not a or not b:
                    return False
                # If origin effort is unknown (""), match on (provider, model) so unknown effort never fabricates a rescue.
                if not a[2] or not b[2]:
                    return a[:2] == b[:2]
                return a == b

            if origin_key:
                replaced = (outcome == "all_rejected") or (winner_key is not None and not _same_route(origin_key, winner_key))
                if replaced:
                    self.routes[(role, problem, *origin_key)]["abandoned"] += 1

            if winner_key and outcome in ("selected", "merged"):
                wbucket = self.routes[(role, problem, *winner_key)]
                wbucket["wins"] += 1
                if outcome == "merged":
                    wbucket["merged_wins"] += 1
                if source == "ui_gate":
                    wbucket["ui_wins"] += 1
                if source == "retry_fork" and origin_key and not _same_route(origin_key, winner_key):
                    wbucket["rescues"] += 1
                    tkey = (role, problem, *origin_key, *winner_key)
                    self.transitions[tkey]["count"] += 1
                    if reason:
                        self.transitions[tkey]["reasons"][reason] += 1

    def result(self, resolver=None):
        route_rows = []
        for (role, problem, prov, mod, effort), stats in self.routes.items():
            part = stats["participations"]
            wins = stats["wins"]
            item = _format_route(prov, mod, effort, resolver=resolver)
            item.update(
                role=role,
                problem=problem,
                participations=part,
                wins=wins,
                merged_wins=stats["merged_wins"],
                win_rate=round(wins / part, 4) if part else None,
                rescues=stats["rescues"],
                abandoned=stats["abandoned"],
                ui_participations=stats["ui_participations"],
                ui_wins=stats["ui_wins"],
                median_elapsed_ms=int(median(stats["elapsed"])) if stats["elapsed"] else None,
            )
            route_rows.append(item)
        route_rows.sort(key=lambda r: (
            -(r["win_rate"] if r["win_rate"] is not None else -1),
            -r["wins"], -r["rescues"], r["abandoned"], r["role"], r["provider"], r["model"], r["effort"]
        ))

        trans_rows = []
        for (role, problem, op, om, oe, wp, wm, we), stats in self.transitions.items():
            origin = _format_route(op, om, oe, resolver=resolver)
            winner = _format_route(wp, wm, we, resolver=resolver)
            top_reason = stats["reasons"].most_common(1)[0][0] if stats["reasons"] else None
            trans_rows.append(dict(
                role=role, problem=problem,
                origin_provider=origin["provider"], origin_model=origin["model"], origin_effort=origin["effort"],
                winner_provider=winner["provider"], winner_model=winner["model"], winner_effort=winner["effort"],
                count=stats["count"], top_reason=top_reason, reasons=dict(stats["reasons"]),
            ))
        trans_rows.sort(key=lambda t: (-t["count"], t["role"], t["origin_model"], t["winner_model"]))

        return dict(
            totals=dict(
                total=self.total,
                blind=self.blind,
                eval_candidates=self.eval_candidates,
                by_source=dict(self.by_source),
                by_outcome=dict(self.by_outcome),
                by_reason=dict(self.by_reason),
                by_role=dict(self.by_role),
                median_attempt_round=median(self.attempt_rounds) if self.attempt_rounds else None,
                median_elapsed_ms=int(median(self.elapsed_samples)) if self.elapsed_samples else None,
            ),
            routes=dict(groups=route_rows[:GROUP_LIMIT], omitted_groups=max(0, len(route_rows) - GROUP_LIMIT)),
            transitions=dict(groups=trans_rows[:GROUP_LIMIT], omitted_groups=max(0, len(trans_rows) - GROUP_LIMIT)),
        )


def _supports(spec, role, effort):
    if not spec or spec.get("access") in ("unauthorized", "temporary"):
        return False
    if role in spec.get("unauthorizedRoles", []):
        return False
    if "roles" in spec and role not in spec["roles"]:
        return False
    efforts = spec.get("efforts") or [""]
    if effort:
        return effort in efforts
    return True


def _effective_effort(spec, observed_effort):
    efforts = spec.get("efforts") or []
    if observed_effort and observed_effort in efforts:
        return observed_effort
    return spec.get("defaultEffort") or (efforts[0] if efforts else "")


def _setting_entry(spec, effort):
    chosen = _effective_effort(spec, effort)
    key = spec.get("effortKey") or (EFFORT_KEYS.get(spec["provider"], "") if chosen else "")
    return dict(provider=spec["provider"], model=spec["model"], effort=chosen, effortKey=key if chosen else "")


def _folder_has_comparison(folder):
    """Fast O_NOFOLLOW pre-check so non-comparison tasks skip full JSON parsing and schema validation."""
    import os
    import stat as stat_mod
    for path in folder.iterdir():
        if path.suffix != ".json":
            continue
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            info = os.fstat(fd)
            if not stat_mod.S_ISREG(info.st_mode) or info.st_size > 1_048_576:
                continue
            raw = os.read(fd, info.st_size or 4096)
            if b'"comparison"' in raw:
                return True
        except OSError:
            continue
        finally:
            os.close(fd)
    return False


def _build_calibration(comp, project, models, *, days=90, min_samples=3):
    resolver = {(digest(pid), digest(mid)): (pid, mid) for (pid, mid) in (models or {})}
    raw = comp.result(resolver=resolver)

    # Aggregate route stats per assignable target role across problems.
    role_pools = defaultdict(lambda: defaultdict(lambda: dict(
        participations=0, wins=0, rescues=0, abandoned=0, ui_wins=0, elapsed=[]
    )))
    # Count readiness strictly from decisive comparisons (selected/merged) with at least one resolved live candidate.
    role_samples = Counter()
    for role_name, cand_pairs in comp.decisive_events:
        if not any(pair in resolver for pair in cand_pairs):
            continue
        if role_name in UI_ROLES:
            role_samples["UI_A"] += 1
            role_samples["UI_B"] += 1
        elif role_name == "GENERAL":
            role_samples["HOST"] += 1
        elif role_name in ASSIGNABLE_SINGLES or role_name in ASSIGNABLE_GROUPS:
            role_samples[role_name] += 1

    unknown_abandoned = Counter()
    for (role_name, _problem, prov, mod, effort), stats in comp.routes.items():
        resolved = resolver.get((prov, mod))
        if not resolved:
            continue
        targets = (("UI_A", "UI_B") if role_name in UI_ROLES
                   else ("HOST",) if role_name == "GENERAL"
                   else (role_name,) if (role_name in ASSIGNABLE_SINGLES or role_name in ASSIGNABLE_GROUPS)
                   else ())
        for target in targets:
            if effort == "":
                if stats["abandoned"] > 0:
                    # Aggregate all unknown-effort abandonments once per (role, provider, model).
                    unknown_abandoned[(target, resolved[0], resolved[1])] += stats["abandoned"]
                if stats["participations"] == 0:
                    continue
            bucket = role_pools[target][(resolved[0], resolved[1], effort)]
            bucket["participations"] += stats["participations"]
            bucket["wins"] += stats["wins"]
            bucket["rescues"] += stats["rescues"]
            if effort != "":
                bucket["abandoned"] += stats["abandoned"]
            bucket["ui_wins"] += stats["ui_wins"]
            bucket["elapsed"].extend(stats["elapsed"])

    for (target, pid, mid), count in unknown_abandoned.items():
        matched = [key for key in role_pools[target] if key[0] == pid and key[1] == mid]
        if matched:
            for key in matched:
                role_pools[target][key]["abandoned"] += count
        else:
            role_pools[target][(pid, mid, "")]["abandoned"] += count

    role_trans = defaultdict(list)
    for item in raw["transitions"]["groups"]:
        rname = item["role"]
        targets = (("UI_A", "UI_B") if rname in UI_ROLES else ("HOST",) if rname == "GENERAL" else (rname,))
        for target in targets:
            role_trans[target].append(item)

    roles_out = {}
    all_roles = (*ASSIGNABLE_SINGLES, *ASSIGNABLE_GROUPS)
    ranked_by_role = {}
    for role in all_roles:
        cands = []
        for (pid, mid, effort), stats in role_pools[role].items():
            part = stats["participations"]
            wins = stats["wins"]
            spec = (models or {}).get((pid, mid))
            usable = _supports(spec, role, effort) if spec else False
            cands.append(dict(
                provider=pid,
                model=mid,
                # Keep observed effort distinct ("" when unknown) so unknown-effort wins are never mislabeled as default effort.
                effort=effort,
                effectiveEffort=_effective_effort(spec, effort) if spec else effort,
                effortKey=(spec.get("effortKey", "") if spec else ""),
                observedEffort=effort,
                effortSource="observed" if effort else "default_fallback",
                participations=part,
                wins=wins,
                winRate=round(100.0 * wins / part, 1) if part else 0.0,
                score=round(_rank_score(wins, part, stats["abandoned"]), 4),
                rescues=stats["rescues"],
                abandoned=stats["abandoned"],
                uiWins=stats["ui_wins"],
                medianElapsedMs=int(median(stats["elapsed"])) if stats["elapsed"] else None,
                supported=usable,
            ))
        cands.sort(key=lambda c: (-int(c["supported"]), -int(c["participations"] > 0), -c["score"], -c["wins"],
                                  -c["rescues"], c["abandoned"], c["provider"], c["model"], c["effort"]))
        ranked_by_role[role] = cands

    for role in all_roles:
        samples = role_samples[role]
        status = "ready" if samples >= min_samples else "collecting" if samples > 0 else "empty"
        cands = ranked_by_role[role]
        # Only candidates with actual positive participation and wins may become actionable recommendations.
        usable = [c for c in cands if c["supported"] and c["participations"] > 0 and c["wins"] > 0]
        selection = None
        selection_effort_source = None
        if status == "ready" and usable:
            if role in ASSIGNABLE_GROUPS:
                limit = ASSIGNABLE_GROUPS[role]
                chosen, seen, sources = [], set(), []
                for c in usable:
                    pair = (c["provider"], c["model"])
                    if pair in seen:
                        continue
                    seen.add(pair)
                    chosen.append(_setting_entry(models[pair], c["observedEffort"]))
                    sources.append(c["effortSource"])
                    if len(chosen) == limit:
                        break
                if (role == "DESIGNERS" and len(chosen) == 3) or (role != "DESIGNERS" and chosen):
                    selection = chosen
                    selection_effort_source = "default_fallback" if "default_fallback" in sources else "observed"
            elif role == "UI_B":
                # Require a distinct runner-up model relative to UI_A; NEVER collapse UI_B onto UI_A's model.
                ui_a_sel = roles_out.get("UI_A", {}).get("selection")
                runner = next((c for c in usable
                               if not ui_a_sel or (c["provider"], c["model"]) != (ui_a_sel["provider"], ui_a_sel["model"])),
                              None)
                if runner is not None:
                    selection = _setting_entry(models[(runner["provider"], runner["model"])], runner["observedEffort"])
                    selection_effort_source = runner["effortSource"]
            else:
                top = usable[0]
                selection = _setting_entry(models[(top["provider"], top["model"])], top["observedEffort"])
                selection_effort_source = top["effortSource"]
        roles_out[role] = dict(
            role=role,
            samples=samples,
            minSamples=min_samples,
            status=status,
            candidates=cands[:8],
            transitions=role_trans[role][:5],
            selection=selection,
            selectionEffortSource=selection_effort_source,
        )

    return dict(
        scope="global" if project is None else "project",
        days=days,
        minSamples=min_samples,
        totalComparisons=comp.total,
        uiComparisons=comp.by_source.get("ui_gate", 0),
        retryComparisons=comp.by_source.get("retry_fork", 0),
        planComparisons=comp.by_source.get("plan_judge", 0),
        evalCandidates=comp.eval_candidates,
        byReason=dict(comp.by_reason),
        roles=roles_out,
        transitions=raw["transitions"]["groups"][:10],
    )


def personal_calibrations(project, models, *, days=90, min_samples=3, now=None):
    """Single-pass scan producing (project_calibration, global_calibration) reading each scope folder at most once."""
    from .insights import DAY, folders
    from .store import read_existing

    now = time.time_ns() // 1_000_000 if now is None else now
    since = now - days * DAY
    health = Counter()
    target_digest = digest(project) if project is not None else None
    proj_comp = ComparisonReport() if project is not None else None
    glob_comp = ComparisonReport()

    for folder in folders(None, health):
        if not _folder_has_comparison(folder):
            continue
        try:
            rows, _status = read_existing(folder)
        except OSError:
            continue
        rows = [r for r in rows if r["timestamp_ms"] <= now]
        if not rows:
            continue
        start = min((r["timestamp_ms"] for r in rows if r["kind"] == "start"), default=None)
        anchor = start if start is not None else min(r["timestamp_ms"] for r in rows)
        if anchor < since:
            continue
        glob_comp.add(rows)
        if proj_comp is not None and folder.parents[1].name == target_digest:
            proj_comp.add(rows)

    proj_cal = (_build_calibration(proj_comp, project, models, days=days, min_samples=min_samples)
                if proj_comp is not None else None)
    glob_cal = _build_calibration(glob_comp, None, models, days=days, min_samples=min_samples)
    return proj_cal, glob_cal


def personal_calibration(project, models, *, days=90, min_samples=3, now=None):
    """Build local personal comparison rankings matched against the live catalog."""
    from .insights import DAY, folders
    from .store import read_existing

    now = time.time_ns() // 1_000_000 if now is None else now
    since = now - days * DAY
    health = Counter()
    comp = ComparisonReport()
    for folder in folders(project, health):
        if not _folder_has_comparison(folder):
            continue
        try:
            rows, _status = read_existing(folder)
        except OSError:
            continue
        rows = [r for r in rows if r["timestamp_ms"] <= now]
        if not rows:
            continue
        start = min((r["timestamp_ms"] for r in rows if r["kind"] == "start"), default=None)
        anchor = start if start is not None else min(r["timestamp_ms"] for r in rows)
        if anchor < since:
            continue
        comp.add(rows)
    return _build_calibration(comp, project, models, days=days, min_samples=min_samples)
