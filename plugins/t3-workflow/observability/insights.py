"""Read-only task cohorts across local coordinator scopes. No project source or chat reads."""
from collections import Counter, defaultdict
from pathlib import Path
import re
from statistics import median
import time

from .comparisons import ComparisonReport
from .contribution import OWNER
from .quality_report import QualityReport
from .report import summarize
from .store import check_directory, digest, read_existing

DAY = 86_400_000
IDENTIFIER = re.compile(r"[a-f0-9]{64}")
DETAIL_LIMIT = 10
GROUP_LIMIT = 40


def folders(project, health):
    root = Path.home() / ".t3-workflow-observations"
    try:
        check_directory(root)
    except FileNotFoundError:
        health["missing_store"] += 1
        return

    def children(path, selected=None):
        try:
            candidates = [path / selected] if selected else path.iterdir()
            for child in candidates:
                if not IDENTIFIER.fullmatch(child.name):
                    continue
                try:
                    check_directory(child)
                except FileNotFoundError:
                    if selected:
                        health["missing_project"] += 1
                    continue
                except OSError:
                    health["skipped_directories"] += 1
                    continue
                yield child
        except OSError:
            health["skipped_directories"] += 1

    for repo in children(root, digest(project) if project is not None else None):
        for owner in children(repo):
            yield from children(owner)


def cohorts(project, since, now, health):
    for folder in folders(project, health):
        if folder.parent.name == digest(OWNER):
            continue
        try:
            rows, status = read_existing(folder)
        except OSError:
            health["unreadable_or_busy_tasks"] += 1
            continue
        health.update(status)
        rows = [r for r in rows if r["timestamp_ms"] <= now]
        rows = [r for r in rows if r["kind"] != "contribution"]
        if not rows:
            continue
        # Keep a complete task together, particularly cumulative usage snapshots.
        start = min((r["timestamp_ms"] for r in rows if r["kind"] == "start"), default=None)
        anchor = start if start is not None else min(r["timestamp_ms"] for r in rows)
        if anchor < since:
            health["before_window"] += 1
            continue
        ident = digest("/".join(p.name for p in (folder.parents[1], folder.parent, folder)))
        yield ident[:16], rows, start, status


def policies(project, days=30):
    """Validated, pseudonymous task decisions for offline policy replay."""
    if not project or type(days) is not int or days < 1:
        raise ValueError("project and positive days required")
    now = time.time_ns() // 1_000_000
    health = Counter()
    events = []
    for _, rows, _, status in cohorts(project, now - days * DAY, now, health):
        decisions = [r["data"] for r in rows if r["kind"] == "quality" and r["data"]["kind"] == "policy"]
        if decisions and (status["malformed"] or status["interrupted"]):
            health["incomplete_policy_tasks"] += 1
        elif len(decisions) == 1:
            findings = [r["data"] for r in rows if r["kind"] == "quality" and r["data"]["kind"] == "finding"]
            events.append(dict(decisions[0], findings=findings))
        elif decisions:
            health["ambiguous_policy"] += 1
    return events, health


def add_usage(groups, usage, role, model):
    for source, measurements in usage.items():
        for measurement in measurements:
            if role and measurement["role"] != role:
                continue
            if model and measurement["model"] != digest(model):
                continue
            labels = {k: v for k, v in measurement.items() if k != "tokens"}
            key = (source, *sorted(labels.items()))
            groups[key].append(measurement["tokens"])


def model_report(groups):
    result = []
    for key, samples in sorted(groups.items(), key=lambda item: (-len(item[1]), str(item[0]))):
        data = dict(key[1:])
        for name in ("provider", "model", "tokenizer"):
            if data[name]:
                data[name] = data[name][:16]
        # Each slice is a task subtotal, not a model call. Preserve unknown counters.
        tokens = {k: sum(s[k] for s in samples) if all(s[k] is not None for s in samples) else None
                  for k in samples[0]}
        result.append(dict(data, source=key[0], tasks=len(samples), tokens=tokens))
    return dict(groups=result[:GROUP_LIMIT], omitted_groups=max(0, len(result) - GROUP_LIMIT))


def distribution(samples):
    return dict(n=len(samples), median=median(samples) if samples else None,
                maximum=max(samples, default=None))


def report(project, mode, days, *, role=None, model=None, now=None):
    if project is None and mode != "overview":
        raise ValueError("project required")
    now = time.time_ns() // 1_000_000 if now is None else now
    since = now - days * DAY
    health = Counter()
    counts = Counter(tasks=0, delivered=0, without_start=0, without_gate=0, usage_only=0)
    quality = QualityReport()
    comparisons = ComparisonReport()
    usage = defaultdict(list)
    totals = Counter()
    by_kind = Counter()
    by_stage_role = defaultdict(Counter)
    coverage = Counter(runs=0, actual_runs=0, rejected_usage=0, byte_samples=0)
    durations, volumes, anomalies = [], [], []
    for alias, rows, start, status in cohorts(project, since, now, health):
        comparisons.add(rows)
        # Standalone comparison-only cohorts (e.g. /t3-retry sessions) must not
        # inflate workflow task counts or missing start/gate diagnostics.
        if all(r["kind"] == "quality" and r["data"]["kind"] == "comparison" for r in rows):
            continue
        summary = summarize(rows)
        quality.add(rows, summary["final_gate"] == "ok", status)
        counts["tasks"] += 1
        counts["without_start"] += start is None
        counts["without_gate"] += summary["final_gate"] == "unknown"
        counts["usage_only"] += all(r["kind"] == "usage" for r in rows)
        for k in coverage:
            coverage[k] += summary["coverage"][k]
        by_kind.update(summary["by_kind"])
        for label, values in summary["by_stage_role"].items():
            by_stage_role[label].update(values)
        if summary["final_gate"] == "ok":
            counts["delivered"] += 1
            if summary["wall_ms"] is not None:
                durations.append(summary["wall_ms"])
                if summary["bytes"] is not None:
                    volumes.append(summary["bytes"])
        signals = {k: summary[k] for k in ("retries", "recoveries", "invalid_receipts", "failed_events")}
        signals["blocked_events"] = sum(r.get("result") == "blocked" for r in rows)
        totals.update(signals)
        if any(signals.values()) or status["conflicts"]:
            anomalies.append(dict(task=alias, conflicts=status["conflicts"], **signals))
        if mode == "models":
            add_usage(usage, summary["usage"], role, model)
    coverage["actual_run_fraction"] = (coverage["actual_runs"] / coverage["runs"]
                                       if coverage["runs"] else None)
    result = dict(mode=mode, days=days, since_ms=since, through_ms=now,
                  scope="all_projects" if project is None else "one_project",
                  counts=counts, coverage=coverage, scan=health, events=totals,
                  quality=quality.result(by_stage=mode == "quality"),
                  comparisons=comparisons.result(),
                  observed_bytes=sum(by_kind.values()) if coverage["byte_samples"] else None,
                  by_kind_bytes=by_kind, by_stage_role=dict(sorted(by_stage_role.items())),
                  delivered_with_start=dict(wall_ms=distribution(durations), observed_bytes=distribution(volumes)))
    if mode == "optimize":
        anomalies.sort(key=lambda a: (-a["failed_events"], -a["invalid_receipts"], -a["retries"], a["task"]))
        result.update(flagged_tasks=len(anomalies), examples=anomalies[:DETAIL_LIMIT])
    if mode == "models":
        result["usage"] = model_report(usage)
    return result
