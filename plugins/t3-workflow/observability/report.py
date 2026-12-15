"""Summaries intentionally keep actual provider counters separate from text estimates."""
from collections import Counter, defaultdict

from .store import TOKENS


def _tokens(rows):
    # A provider may expose multiple snapshots of one run. Never mix delta and
    # cumulative measurements, or count a run twice across conflicting dimensions.
    runs = defaultdict(list)
    for row in rows:
        if row["kind"] == "usage":
            runs[row["source"], row["run"], row["tokenizer"]].append(row)
    totals = defaultdict(list)
    rejected = 0
    covered = set()
    dimensions = ("source", "provider", "model", "role", "stage", "tokenizer",
                  "cache_in_input", "reasoning_in_output", "effort", "problem")
    for (source, run, _), group in runs.items():
        labels = {tuple(r.get(k) for k in dimensions) for r in group}
        modes = {r["mode"] for r in group}
        batches = {r["batch"] for r in group if r["batch"]}
        if len(labels) != 1 or len(modes) != 1 or len(batches) > 1:
            rejected += 1
            continue
        values = [r["counters"] for r in sorted(group, key=lambda r: r["timestamp_ms"])]
        if modes == {"cumulative"}:
            # Snapshots can arrive out of order or share a collection timestamp.
            # Only a snapshot containing all maxima is unambiguous.
            maximum = {}
            for sample in values:
                for k, value in sample.items():
                    maximum[k] = max(maximum.get(k, value), value)
            if maximum not in values:
                rejected += 1
                continue
            values = [maximum]
        totals[labels.pop()].extend(values)
        if source == "actual":
            covered.add(run)
    usage = {"actual": [], "estimate": []}
    # Old and new exports can coexist. Only normalize absent labels for sorting.
    def sort_key(item):
        return tuple("" if field is None else field for field in item[0])

    for key, slices in sorted(totals.items(), key=sort_key):
        labels = dict(zip(dimensions, key))
        for field in ("effort", "problem"):
            if labels[field] is None:
                del labels[field]
        # Missing values remain unknown. Cache/reasoning inclusion varies across
        # providers, so expose only native subtotals and explicit provider totals.
        labels["tokens"] = {k: sum(s[k] for s in slices) if all(k in s for s in slices)
                            else None for k in sorted(TOKENS)}
        usage[labels.pop("source")].append(labels)
    return usage, covered, rejected


def summarize(rows):
    # Quality reports are separate from protocol, byte and provider counters.
    rows = sorted((row for row in rows if row["kind"] not in ("quality", "contribution")),
                  key=lambda r: (r["timestamp_ms"], r["event_id"]))
    usage, covered, rejected = _tokens(rows)
    runs = {r["run"] for r in rows if r["run"]}
    groups = defaultdict(Counter)
    byte_counts = Counter()
    returns = []
    measured = 0
    for row in rows:
        if row["kind"] == "usage":
            continue
        counts = groups[row["stage"], row["role"]]
        counts["events"] += 1
        if row["bytes"] is not None:
            measured += 1
            counts[row["direction"] + "_bytes"] += row["bytes"]
            byte_counts[row["kind"]] += row["bytes"]
            if row["direction"] == "in" and row["kind"] in {"script", "result", "receipt", "tool"}:
                returns.append(row["bytes"])
        if row["elapsed_ms"] is not None:
            counts["measured_samples"] += 1
            counts["sample_ms_sum"] += row["elapsed_ms"]
    starts = [r["timestamp_ms"] for r in rows if r["kind"] == "start"]
    gates = [r for r in rows if r["kind"] == "gate"]
    last = gates[-1] if gates else None
    elapsed = last["timestamp_ms"] - min(starts) if starts and last else None
    return {
        "bytes": sum(byte_counts.values()) if measured else None,
        "by_kind": dict(byte_counts),
        "by_stage_role": {f"{stage}/{role}": dict(counts)
                          for (stage, role), counts in sorted(groups.items())},
        "max_return_bytes": max(returns, default=None),
        "retries": sum(r["kind"] == "retry" or (r["kind"] in {"command", "prompt"}
                       and r["direction"] == "out" and r["attempt"] > 1) for r in rows),
        "invalid_receipts": sum(r["kind"] in {"receipt", "result"} and r["result"] == "invalid"
                                and r["direction"] == "in" for r in rows),
        "recoveries": sum(r["kind"] == "recovery" for r in rows),
        "failed_events": sum(r["result"] in {"failed", "timeout", "cancelled"} for r in rows),
        "final_gate": last["result"] if last else "unknown",
        "wall_ms": elapsed if elapsed is not None and elapsed >= 0 else None,
        "usage": usage,
        "coverage": {"runs": len(runs), "actual_runs": len(covered), "rejected_usage": rejected,
                     "byte_samples": measured,
                     "actual_run_fraction": len(covered) / len(runs) if runs else None},
    }
