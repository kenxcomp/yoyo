#!/usr/bin/env python3
"""Summarize local Yoyo observations without reading conversations or changing settings."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from communication.state import project_key
from observability.insights import report
from observability.store import ROLES, collection_enabled


def markdown(result):
    # Only report data, never CLI arguments, paths or raw events.
    if result["mode"] == "contributions":
        lines = [f"# Yoyo contributions · {result['days']} days", "",
                 "Revealed verdicts do not establish adoption. Unverified routes describe requests. "
                 "Missing follow-up is unknown. No ranking or automatic policy changes.", ""]
        for section, columns in (
                ("plans", ("participations", "wins", "win_rate", "picked_rounds", "picks", "delivered")),
                ("reviews", ("purpose", "completed", "zero_findings", "p0", "p1", "shared_p0_p1",
                             "unique_p0_p1", "known_misses", "false_positive_rate"))):
            data = result[section]
            keys = ("model", "version", "effort", "verified", "scope", "risk", "problem") + columns
            lines.extend(["## " + section, "", json.dumps(data["coverage"], sort_keys=True), "",
                          "| " + " | ".join(keys) + " |", "| --- " * len(keys) + "|"])
            for group in data["models"]:
                row = [str(group[k]) if group.get(k) not in (None, "") else "unknown" for k in keys]
                lines.append("| " + " | ".join(row) + " |")
            lines.append("")
        lines.extend(["## Report data", "", "```json", json.dumps(result, sort_keys=True, indent=2), "```"])
        return "\n".join(lines)
    quality = result["quality"]
    coverage, shadow = quality["coverage"], quality["shadow"]
    def omitted(key):
        return shadow[key] if shadow["with_omitted_reports"] else "unknown"

    lines = [f"# Yoyo {result['mode']} · {result['days']} days", "",
             f"Scope `{result['scope']}` · Tasks observed {coverage['tasks']} · "
             f"Successful final gates {result['counts']['delivered']} · "
             f"Tasks with quality evidence {coverage['with_quality']} · "
             f"Tasks with feedback {coverage['with_feedback']}", "",
             f"Delivered without feedback {coverage['delivered_without_feedback']} · "
             f"Feedback without an observed gate {coverage['feedback_without_gate']} · "
             f"Tasks without feedback {coverage['tasks_without_feedback']}", "",
             "Tasks per feedback outcome: " + " · ".join(
                 f"{outcome} {quality['feedback_tasks'].get(outcome, 0)}"
                 for outcome in ("clean", "regression", "reopen", "rollback")) + ". "
             "\"Delivered\" means an observed final gate. A task without feedback is unknown, not clean.", "",
             f"Policy comparisons {shadow['compared']} · "
             f"Missing omission lists {shadow['unknown_omissions']} · "
             f"Unmatched reviewer lists {shadow['unmatched_reports']} · "
             f"Incomplete tasks excluded {coverage['incomplete_policy_tasks']}", "",
             f"Derived floors {shadow['derived']} · With a frozen reviewer order {shadow['derived_with_order']}. "
             "A derived floor follows from launch facts. It is not a recommendation and not a comparison.", "",
             f"Tasks with omitted reviewer reports {shadow['with_omitted_reports']} · "
             f"Partial {shadow['partial_omitted_reports']} · "
             f"No omitted reviewer reports {shadow['without_omitted_reports']}", "",
             "Confirmed P0/P1 classes reported exclusively by reviewers the proposed policy would omit", "",
             f"- Single reporter {omitted('omitted_unique_p0_p1')}",
             f"- Multiple reporters {omitted('omitted_shared_p0_p1')}", "",
             "Missing feedback and missing reviewer evidence are unknown. "
             "Shadow comparisons cannot establish delivery safety.", ""]
    rows = [{"kind": kind, "outcome": label, "events": count}
            for kind in ("test", "rework", "feedback") for label, count in sorted(quality[kind].items())]
    floors = [{"actual": label.split("->")[0], "floor": label.split("->")[1], "tasks": count}
              for label, count in sorted(shadow["derived_floors"].items())]
    tg = quality.get("test_gate") or {}
    tg_rows = []
    if any(tg.get(k, 0) for k in ("blocked", "overrides", "full_runs", "full_failed", "full_duration_ms")) or tg.get("failure_causes"):
        tg_rows.append({
            "blocked": tg.get("blocked", 0),
            "overrides": tg.get("overrides", 0),
            "full_runs": tg.get("full_runs", 0),
            "full_failed": tg.get("full_failed", 0),
            "full_duration_ms": tg.get("full_duration_ms", 0),
            "failure_causes": tg.get("failure_causes", {}),
        })
    comp = result.get("comparisons") or {}
    comp_routes = comp.get("routes")
    comp_trans = comp.get("transitions")
    for title, group in (("Observed outcomes", {"groups": rows}),
                         ("Test gate", {"groups": tg_rows}),
                         ("Reviewer contributions", quality["reviewers"]),
                         ("Subjective comparisons", comp_routes),
                         ("Model replacement flows", comp_trans),
                         ("Policy comparisons", shadow["comparisons"]),
                         ("Derived floors, not recommendations", {"groups": floors}),
                         ("Reviewers omitted in shadow", shadow["omitted_reviewers"]),
                         ("Usage", result.get("usage"))):
        if not group or not group["groups"]:
            continue
        columns = list(dict.fromkeys(k for row in group["groups"] for k in row))
        lines.extend(["## " + title, "", "| " + " | ".join(columns) + " |", "| --- " * len(columns) + "|"])
        for row in group["groups"]:
            values = (json.dumps(row.get(k), sort_keys=True) if isinstance(row.get(k), dict)
                      else "unknown" if row.get(k, "") is None else str(row.get(k, "")) for k in columns)
            lines.append("| " + " | ".join(values) + " |")
        lines.append("")
    lines.extend(["## Report data", "", "```json", json.dumps(result, sort_keys=True, indent=2), "```"])
    return "\n".join(lines)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_subparsers(dest="mode", required=True)
    for mode in ("project", "overview", "optimize", "models", "quality", "comparisons", "contributions"):
        command = modes.add_parser(mode)
        command.add_argument("--days", type=int, default=30, help="task starts in trailing days (default 30)")
        command.add_argument("--format", choices=("json", "markdown"), default="json")
        command.add_argument("--export", type=Path, help="write a new private report instead of stdout")
        if mode != "overview":
            command.add_argument("--repo", type=Path, required=True, help="target project checkout")
        if mode == "contributions":
            command.add_argument("--min-followup-days", type=int, default=0,
                                 help="exclude CR rounds closed less than this many days ago")
            command.add_argument("--identify", action="append", default=[], metavar="MODEL",
                                 help="label a known model ID locally (repeatable, no export)")
        if mode == "models":
            command.add_argument("--role", choices=sorted(ROLES))
            command.add_argument("--model", help="exact local model ID to match by hash")
    args = cli.parse_args()
    if args.days < 1:
        cli.error("--days must be positive")
    repo = None if args.mode == "overview" else args.repo.expanduser().resolve(strict=True)
    project = project_key(repo) if repo else None
    if args.mode == "contributions":
        from observability.contribution_report import report as contributions
        if args.export and args.identify:
            cli.error("local model names cannot be exported")
        result = contributions(project, args.days, args.identify, args.min_followup_days, repo=repo)
    else:
        result = report(project, args.mode, args.days, role=getattr(args, "role", None),
                        model=getattr(args, "model", None))
    result["collection_in_this_process"] = collection_enabled()
    content = (markdown(result) if args.format == "markdown" else
               json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    if args.export:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
        with os.fdopen(os.open(args.export.expanduser(), flags, 0o600), "w", encoding="utf-8") as out:
            print(content, file=out)
    else:
        print(content)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        sys.exit("t3-insights: cannot inspect project or private observation store (" +
                 type(exc).__name__ + ")")
