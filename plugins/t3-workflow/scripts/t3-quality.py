#!/usr/bin/env python3
"""Import structured observations, record explicit feedback or expire old local task records."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from communication.contracts import decode, require
from communication.groups import verify_task_identity
from communication.state import project_key
from observability import cleanup
from observability.quality import contracts, record_quality, submit_quality
from observability.retention import prune
from observability.scope import GROUP_PREFIX, Refusal, verify
from observability.store import collection_enabled

FIRST_INCIDENT = "delivery-feedback:initial"


def scope(args, project, repo):
    coordinator, task = args.coordinator, args.task
    args.grouped = getattr(args, "group", None) is not None
    if args.workflow:
        require(task is None, "do not combine task and workflow")
        meta = decode(args.workflow.read_bytes())["taskMeta"]
        route = meta["modelConfig"]["_routing"]
        task = route["task"]
        info = verify_task_identity(repo, meta, task, require_host=False)
        coordinator, args.grouped = info["scopeThread"], info["grouped"]
        require(route["project"] == project, "wrong workflow scope")
    require(all(type(x) is str and x.strip() for x in (coordinator, task)), "missing scope")
    return dict(project=project, coordinator=coordinator, task=task)


def delivery_feedback(args):
    """Record the operator's outcome for one launched task. The operator states that it was delivered."""
    if not collection_enabled():
        raise Refusal("collection-disabled", "metrics are off, so nothing was recorded")
    try:
        if args.group is not None:
            require(args.group.strip(), "missing group")
            args.coordinator = GROUP_PREFIX + args.group
        repo = args.repo.expanduser().resolve(strict=True)
        project = project_key(repo)
        target = scope(args, project, repo)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, subprocess.SubprocessError) as exc:
        raise Refusal("unverified-scope", "the repository, scope or workflow file cannot be verified") from exc
    evidence, gate = verify(repo, project, target["coordinator"], target["task"], grouped=args.grouped)
    event = dict(v=1, event_id=args.event_id, kind="feedback", outcome=args.outcome)
    try:
        outcome = submit_quality(**target, event=event)
    except (OSError, ValueError) as exc:
        raise Refusal("storage-unavailable", "the observation store is unsafe, busy or cannot be written") from exc
    print(json.dumps(dict(result=outcome, event_id=args.event_id, outcome=args.outcome, evidence=evidence,
                          final_gate_observed=gate), sort_keys=True))
    return int(outcome == "conflict")


def import_events(target):
    accepted = rejected = 0
    stream = sys.stdin.buffer
    while True:
        line = stream.readline(8193)
        if not line:
            break
        if len(line) > 8192:
            while line and not line.endswith(b"\n"):
                line = stream.readline(8193)
            rejected += 1
            continue
        try:
            saved = record_quality(**target, event=decode(line))
        except (ValueError, RecursionError):
            saved = False
        if saved:
            accepted += 1
        else:
            rejected += 1
    return dict(accepted=accepted, rejected=rejected)


def project_digest(text):
    if not re.fullmatch("[a-f0-9]{64}", text):
        raise argparse.ArgumentTypeError("expected the full 64-character directory name")
    return text


def parse_route(spec):
    """Parse provider/model[@effort] into a comparison route dict."""
    parts = spec.split("@", 1)
    head = parts[0]
    require("/" in head, "route must be provider/model[@effort]")
    provider, model = head.split("/", 1)
    route = dict(provider=provider, model=model)
    if len(parts) == 2 and parts[1]:
        route["effort"] = parts[1]
    return route


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    comp_props = contracts()["comparison"][1]
    for name in ("import", "feedback", "comparison", "prune"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--repo", type=Path, required=True)
        if name == "prune":
            cmd.add_argument("--keep-days", type=int, required=True)
            cmd.add_argument("--apply", action="store_true", help="remove eligible task records")
            continue
        group = cmd.add_mutually_exclusive_group(required=True)
        group.add_argument("--workflow", type=Path, help="workflow state JSON file")
        group.add_argument("--coordinator")
        cmd.add_argument("--task", help="required with --coordinator")
        if name == "feedback":
            cmd.add_argument("--event-id", required=True)
            cmd.add_argument("--outcome", choices=contracts()["feedback"][1]["outcome"]["enum"], required=True)
        elif name == "comparison":
            cmd.add_argument("--event-id", required=True)
            cmd.add_argument("--source", choices=comp_props["source"]["enum"], required=True)
            cmd.add_argument("--role", choices=comp_props["role"]["enum"], required=True)
            cmd.add_argument("--outcome", choices=comp_props["outcome"]["enum"], required=True)
            cmd.add_argument("--candidate", action="append", required=True,
                             help="candidate route provider/model[@effort], repeatable")
            cmd.add_argument("--origin", help="origin route provider/model[@effort] for retry_fork")
            cmd.add_argument("--winner", help="winner route provider/model[@effort]")
            cmd.add_argument("--problem", choices=comp_props["problem"]["enum"])
            cmd.add_argument("--reason", choices=comp_props["reason"]["enum"])
            cmd.add_argument("--stage", type=int, choices=(0, 1, 2, 3))
            cmd.add_argument("--blind", action="store_true")
            cmd.add_argument("--attempt-round", type=int)
            cmd.add_argument("--prior-turns", type=int)
            cmd.add_argument("--elapsed-ms", type=int)
            cmd.add_argument("--eval-candidate", action="store_true")
    cmd = commands.add_parser("delivery-feedback", help="record the outcome of one delivered task")
    cmd.add_argument("--repo", type=Path, required=True)
    group = cmd.add_mutually_exclusive_group(required=True)
    group.add_argument("--group", metavar="ID", help="project group ID of the task")
    group.add_argument("--coordinator", metavar="SCOPE", help="exact coordinator scope of an ungrouped task")
    group.add_argument("--workflow", type=Path, metavar="FILE", help="workflow state JSON file, names its own task")
    cmd.add_argument("--task", help="required with --group and --coordinator")
    cmd.add_argument("--outcome", choices=contracts()["feedback"][1]["outcome"]["enum"], required=True,
                     help="the operator's explicit answer, there is no default")
    cmd.add_argument("--event-id", default=FIRST_INCIDENT,
                     help="name a later, separate incident (default: the first report of this task)")
    cmd = commands.add_parser("cleanup-phantoms", help="preview or remove observations of the plugin's own tests",
                              epilog=cleanup.PREREQUISITE + " " + cleanup.LIMITS)
    cmd.add_argument("--repo", type=Path, required=True, help="protected repository")
    cmd.add_argument("--protect-repo", type=Path, action="append", default=[], metavar="REPO",
                     help="protect another repository, repeatable")
    cmd.add_argument("--project", type=project_digest, action="append", default=[], metavar="DIGEST",
                     help="examine only this store directory and waive its signature and known-repository protection")
    cmd.add_argument("--apply", action="store_true",
                     help="delete the candidates for good, and confirm the prerequisite below")
    args = cli.parse_args()
    if args.action == "cleanup-phantoms":
        result = cleanup.run(args.repo, protect=args.protect_repo, named=args.project, apply=args.apply)
        print(json.dumps(result, sort_keys=True))
        # An entry that another run still holds is no failure. Any other one needs the operator.
        return int(args.apply and any(entry["reason"] != "busy" for entry in result["leftovers"]))
    if args.action == "delivery-feedback":
        if (args.workflow is None) == (args.task is None):
            cli.error("--group and --coordinator need --task, and --workflow excludes it")
        if not re.fullmatch(contracts()["feedback"][1]["event_id"]["pattern"], args.event_id):
            cli.error("invalid event ID")
        return delivery_feedback(args)
    repo = args.repo.expanduser().resolve(strict=True)
    project = project_key(repo)
    if args.action == "prune":
        result = prune(project, args.keep_days, apply=args.apply)
        print(json.dumps(result, sort_keys=True))
        return int(bool(result["scan"].get("unreadable_or_busy_tasks")))
    if not collection_enabled():
        cli.error("collection disabled")
    target = scope(args, project, repo)
    if args.action == "feedback":
        event = dict(v=1, event_id=args.event_id, kind="feedback", outcome=args.outcome)
        saved = record_quality(**target, event=event)
        result = dict(accepted=int(saved), rejected=int(not saved))
    elif args.action == "comparison":
        event = dict(v=1, event_id=args.event_id, kind="comparison", source=args.source,
                     role=args.role, outcome=args.outcome,
                     candidates=[parse_route(c) for c in args.candidate])
        if args.origin:
            event["origin"] = parse_route(args.origin)
        if args.winner:
            event["winner"] = parse_route(args.winner)
        if args.problem:
            event["problem"] = args.problem
        if args.reason:
            event["reason"] = args.reason
        if args.stage is not None:
            event["stage"] = args.stage
        if args.blind:
            event["blind"] = True
        if args.attempt_round is not None:
            event["attempt_round"] = args.attempt_round
        if args.prior_turns is not None:
            event["prior_turns"] = args.prior_turns
        if args.elapsed_ms is not None:
            event["elapsed_ms"] = args.elapsed_ms
        if args.eval_candidate:
            event["eval_candidate"] = True
        saved = record_quality(**target, event=event)
        result = dict(accepted=int(saved), rejected=int(not saved))
    else:
        result = import_events(target)
    print(json.dumps(result, sort_keys=True))
    return int(result["rejected"] > 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Refusal as exc:
        sys.exit(f"t3-quality: {exc}")
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
        sys.exit("t3-quality: cannot process scope or private observations (" + type(exc).__name__ + ")")
