#!/usr/bin/env python3
"""Manage dual-dimensional breakpoints, isolated batch model retries and the local Retry Panel."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from retry.panel import launch_panel, open_external, panel_url, serve_panel
from retry.store import EFFORT_KEYS, VALID_MODES, VALID_OUTCOMES, RetryStore, comparison_enums


def _parse_route(spec):
    if not spec:
        return None
    parts = spec.split("@", 1)
    if "/" not in parts[0]:
        raise ValueError("route must be provider/model[@effort]")
    provider, model = parts[0].split("/", 1)
    effort = parts[1] if len(parts) == 2 else ""
    effort_key = EFFORT_KEYS.get(provider, "") if effort else ""
    return dict(provider=provider, model=model, effort=effort, effortKey=effort_key)


def _load_json(path):
    return json.load(sys.stdin) if path == "-" else json.loads(Path(path).read_text(encoding="utf-8"))


def _source_point(args):
    if getattr(args, "checkpoint_id", None):
        return dict(type="checkpoint", checkpointId=args.checkpoint_id)
    if getattr(args, "run_id", None):
        return dict(type="run", runId=args.run_id)
    return None


def parse_args():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    enums = comparison_enums()

    sub.add_parser("open-external", help="Open an existing retry panel from private launch JSON on stdin")

    def add_common(cmd):
        cmd.add_argument("--repo", default=os.getcwd())
        cmd.add_argument("--thread", required=True)

    snap = sub.add_parser("snapshot", help="Capture a dual-dimensional breakpoint (context anchor + Git tree ref)")
    add_common(snap)
    snap.add_argument("--label", default="")
    anchor = snap.add_mutually_exclusive_group(required=True)
    anchor.add_argument("--run-id", help="Concrete T3 runId to anchor")
    anchor.add_argument("--checkpoint-id", help="Concrete T3 checkpointId to anchor")
    snap.add_argument("--origin", help="provider/model[@effort]")
    snap.add_argument("--prompt", default="", help="Original user request for reproducible replay/export")
    snap.add_argument("--note", default="")
    snap.add_argument("--eval-candidate", action="store_true")

    ls = sub.add_parser("list", help="List snapshots and retry sessions for a thread")
    add_common(ls)

    plan = sub.add_parser("plan-session", help="Create a batch retry session and allocate worktrees if needed")
    add_common(plan)
    plan_anchor = plan.add_mutually_exclusive_group(required=True)
    plan_anchor.add_argument("--snapshot-id")
    plan_anchor.add_argument("--run-id")
    plan_anchor.add_argument("--checkpoint-id")
    plan.add_argument("--mode", choices=VALID_MODES, default="worktree")
    plan.add_argument("--candidate", action="append", required=True, help="provider/model[@effort], repeatable")
    plan.add_argument("--origin", help="provider/model[@effort]")
    plan.add_argument("--role", choices=enums["roles"], default="HOST")
    plan.add_argument("--problem", choices=enums["problems"], default="implementation")
    plan.add_argument("--reason", choices=enums["reasons"], default="other")
    plan.add_argument("--blind", action="store_true")
    plan.add_argument("--origin-prompt", default="", help="Original user request when snapshot lacks one")
    plan.add_argument("--prompt", default="")
    plan.add_argument("--replace-prompt", action="store_true", help="Replace snapshot originPrompt instead of appending")
    plan.add_argument("--attempt-round", type=int, default=1)
    plan.add_argument("--prior-turns", type=int, default=0)
    plan.add_argument("--eval-candidate", action="store_true")

    bind = sub.add_parser("bind-candidate", help="Bind a forked/launched T3 thread ID, status or timing to a candidate slot")
    add_common(bind)
    bind.add_argument("--session-id", required=True)
    bind.add_argument("--candidate-id", required=True)
    bind.add_argument("--thread-id")
    bind.add_argument("--thread-link")
    bind.add_argument("--status", choices=("pending", "running", "completed", "failed", "cancelled"))
    bind.add_argument("--elapsed-ms", type=int)
    bind.add_argument("--summary")

    diff = sub.add_parser("diff", help="Show worktree diff summary for every candidate in a session")
    add_common(diff)
    diff.add_argument("--session-id", required=True)

    res = sub.add_parser("resolve", help="Select winner, optionally adopt patch, clean up worktrees and record metrics")
    add_common(res)
    res.add_argument("--session-id", required=True)
    res.add_argument("--outcome", choices=VALID_OUTCOMES, required=True)
    res.add_argument("--winner-id", default="")
    res.add_argument("--adopt", action="store_true")
    res.add_argument("--keep-worktrees", action="store_true")
    res.add_argument("--no-metrics", action="store_true")
    res.add_argument("--eval-candidate", action="store_true")
    res.add_argument("--confirm-pending", choices=("", "finalize", "abandon"), default="",
                     help="Explicitly recover an uncertain pendingResolution ('finalize' or 'abandon')")

    clean = sub.add_parser("cleanup-worktrees", help="Snapshot and remove retained temporary worktrees for a resolved session")
    add_common(clean)
    clean.add_argument("--session-id", required=True)

    exp = sub.add_parser("export-eval", help="Export a Phase 2 private benchmark case JSON for a session")
    add_common(exp)
    exp.add_argument("--session-id", required=True)

    op = sub.add_parser("open", help="Open the interactive local Retry Panel")
    add_common(op)
    op.add_argument("--capabilities", required=True)
    op.add_argument("--runs", help="Optional JSON file of recentRuns from t3_thread_read")
    op.add_argument("--origin", help="Verified provider/model[@effort] from --origin-run-id (omit @effort unless confirmed for that exact run)")
    op.add_argument("--origin-run-id", default="", help="Verified runId matching --origin so effort is only applied to that exact run")
    op.add_argument("--idle", type=int, default=1800)
    browser = op.add_mutually_exclusive_group()
    browser.add_argument("--t3-preview", action="store_true")
    browser.add_argument("--no-browser", action="store_true")

    srv = sub.add_parser("serve", help="Run the loopback Retry Panel server")
    add_common(srv)
    srv.add_argument("--payload", required=True)
    srv.add_argument("--idle", type=int, default=1800)

    return cli.parse_args()


def main():
    args = parse_args()
    if args.command == "open-external":
        payload = json.load(sys.stdin)
        open_external(panel_url(payload.get("url") if isinstance(payload, dict) else None))
        return 0
    if args.command == "serve":
        if not 30 <= args.idle <= 86400:
            raise ValueError("idle timeout must be between 30 and 86400 seconds")
        payload = _load_json(args.payload)
        serve_panel(args.repo, args.thread, payload["capabilities"],
                    runs=payload.get("runs"), origin=payload.get("origin"),
                    origin_run_id=payload.get("originRunId", ""), idle=args.idle)
        return 0
    if args.command == "open":
        if not 30 <= args.idle <= 86400:
            raise ValueError("idle timeout must be between 30 and 86400 seconds")
        caps = _load_json(args.capabilities)
        raw_runs = _load_json(args.runs) if args.runs else []
        runs = raw_runs.get("recentRuns", []) if isinstance(raw_runs, dict) else raw_runs
        origin = _parse_route(args.origin) if args.origin else None
        launch_panel(Path(__file__).resolve(), args.repo, args.thread, caps,
                     runs=runs, origin=origin, origin_run_id=args.origin_run_id, idle=args.idle,
                     t3_preview=args.t3_preview, no_browser=args.no_browser)
        return 0

    store = RetryStore(args.repo, args.thread)
    if args.command == "snapshot":
        out = store.create_snapshot(
            label=args.label,
            source_point=_source_point(args),
            origin=_parse_route(args.origin) if args.origin else None,
            note=args.note,
            prompt=args.prompt,
            eval_candidate=args.eval_candidate,
        )
    elif args.command == "list":
        out = store.load()
    elif args.command == "plan-session":
        out = store.plan_session(
            snapshot_id=args.snapshot_id,
            source_point=_source_point(args),
            mode=args.mode,
            candidates=[_parse_route(c) for c in args.candidate],
            role=args.role,
            problem=args.problem,
            reason=args.reason,
            blind=args.blind,
            origin=_parse_route(args.origin) if args.origin else None,
            origin_prompt=args.origin_prompt,
            prompt=args.prompt,
            replace_prompt=args.replace_prompt,
            attempt_round=args.attempt_round,
            prior_turns=args.prior_turns,
            eval_candidate=args.eval_candidate,
        )
    elif args.command == "bind-candidate":
        out = store.bind_candidate(
            args.session_id,
            args.candidate_id,
            thread_id=args.thread_id,
            thread_link=args.thread_link,
            status=args.status,
            elapsed_ms=args.elapsed_ms,
            summary=args.summary,
        )
    elif args.command == "diff":
        out = store.session_diffs(args.session_id)
    elif args.command == "resolve":
        cleanup = (not args.keep_worktrees) and (args.outcome != "merged")
        out = store.resolve_session(
            args.session_id,
            outcome=args.outcome,
            winner_id=args.winner_id,
            adopt=args.adopt,
            cleanup=cleanup,
            eval_candidate=True if args.eval_candidate else None,
            record_metrics=not args.no_metrics,
            confirm_pending=args.confirm_pending,
        )
    elif args.command == "cleanup-worktrees":
        out = store.cleanup_session_worktrees(args.session_id)
    elif args.command == "export-eval":
        out = store.export_eval_case(args.session_id)
    else:
        raise ValueError(f"unknown command: {args.command}")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    import subprocess
    try:
        sys.exit(main())
    except (ValueError, KeyError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"t3-retry: {exc}", file=sys.stderr)
        sys.exit(2)
