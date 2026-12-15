#!/usr/bin/env python3
"""Optional local adapter for native review/planning events and verified follow-ups."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from communication.contracts import require
from communication.groups import verify_task_identity
from communication.state import project_key
from observability.contribution import ANNOTATIONS, annotate, record
from observability.store import collection_enabled, decode


def binding(repo, project):
    path = os.environ.get("T3_MODEL_WORKFLOW")
    if not path:
        return "standalone"
    with Path(path).open("rb") as stream:
        meta = decode(stream.read(4 * 1024 * 1024))["taskMeta"]
    route = meta["modelConfig"]["_routing"]
    require(isinstance(route.get("task"), str) and route["task"].strip(), "wrong binding")
    verify_task_identity(repo, meta, route["task"], require_host=False)
    require(route["project"] == project, "wrong binding")
    return "bound"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "annotate"))
    parser.add_argument("--repo", required=True, type=Path)
    args = parser.parse_args()
    if not collection_enabled():
        print('{"disabled":true}')
        return int(args.action == "annotate")
    repo = args.repo.expanduser().resolve(strict=True)
    project = project_key(repo)
    scope = binding(repo, project) if args.action == "capture" else None
    accepted = rejected = 0
    stream = sys.stdin.buffer
    while True:
        line = stream.readline(16385)
        if not line:
            break
        if len(line) > 16384:
            while line and not line.endswith(b"\n"):
                line = stream.readline(16385)
            rejected += 1
            continue
        try:
            event = decode(line)
            if scope:
                require(event["kind"] not in ANNOTATIONS, "use annotate")
                saved = record(project, scope, event)
            else:
                saved = annotate(project, event, repo=repo)
            if saved:
                accepted += 1
            else:
                rejected += 1
        except (KeyError, TypeError, ValueError, OSError, RecursionError):
            rejected += 1
    print(json.dumps(dict(accepted=accepted, rejected=rejected)))
    return int(bool(rejected) or not accepted)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, TypeError, KeyError, ValueError, RecursionError):
        sys.exit("t3-contribution: unavailable project or observation scope")
