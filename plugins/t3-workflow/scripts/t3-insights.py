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
from observability.store import ROLES


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_subparsers(dest="mode", required=True)
    for mode in ("project", "overview", "optimize", "models"):
        command = modes.add_parser(mode)
        command.add_argument("--days", type=int, default=30, help="task starts in trailing days (default 30)")
        if mode != "overview":
            command.add_argument("--repo", type=Path, required=True, help="target project checkout")
        if mode == "models":
            command.add_argument("--role", choices=sorted(ROLES))
            command.add_argument("--model", help="exact local model ID to match by hash")
    args = cli.parse_args()
    if args.days < 1:
        cli.error("--days must be positive")
    project = None if args.mode == "overview" else project_key(args.repo.expanduser().resolve(strict=True))
    result = report(project, args.mode, args.days, role=getattr(args, "role", None),
                    model=getattr(args, "model", None))
    result["collection_in_this_process"] = os.getenv("T3_WORKFLOW_METRICS") == "1"
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        sys.exit("t3-insights: cannot inspect project or private observation store (" +
                 type(exc).__name__ + ")")
