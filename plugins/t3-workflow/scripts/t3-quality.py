#!/usr/bin/env python3
"""Import structured observations, record explicit feedback or expire old local task records."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from communication.contracts import decode, require
from communication.state import project_key
from observability.quality import contracts, record_quality
from observability.retention import prune
from observability.store import collection_enabled


def scope(args, project):
    coordinator, task = args.coordinator, args.task
    if args.workflow:
        require(task is None, "do not combine task and workflow")
        meta = decode(args.workflow.read_bytes())["taskMeta"]
        route = meta["modelConfig"]["_routing"]
        coordinator, task = route["thread"], route["task"]
        require(type(route["version"]) is int and route["version"] == 1
                and route["project"] == project and meta["coordinatorThreadId"] == coordinator,
                "wrong workflow scope")
    require(all(type(x) is str and x.strip() for x in (coordinator, task)), "missing scope")
    return dict(project=project, coordinator=coordinator, task=task)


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


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    for name in ("import", "feedback", "prune"):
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
    args = cli.parse_args()
    project = project_key(args.repo.expanduser().resolve(strict=True))
    if args.action == "prune":
        result = prune(project, args.keep_days, apply=args.apply)
        print(json.dumps(result, sort_keys=True))
        return int(bool(result["scan"].get("unreadable_or_busy_tasks")))
    if not collection_enabled():
        cli.error("collection disabled")
    target = scope(args, project)
    if args.action == "feedback":
        event = dict(v=1, event_id=args.event_id, kind="feedback", outcome=args.outcome)
        saved = record_quality(**target, event=event)
        result = dict(accepted=int(saved), rejected=int(not saved))
    else:
        result = import_events(target)
    print(json.dumps(result, sort_keys=True))
    return int(result["rejected"] > 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
        sys.exit("t3-quality: cannot process scope or private observations (" + type(exc).__name__ + ")")
