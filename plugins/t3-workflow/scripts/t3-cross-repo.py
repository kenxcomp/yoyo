#!/usr/bin/env python3
"""Plan cross-repo coordinator routes from group records and saved host results (references/cross-repo.md)."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"t3-cross-repo: {message}\n")


def _selection(command, *, required=True):
    command.add_argument("--projects", required=required)
    which = command.add_mutually_exclusive_group(required=required)
    which.add_argument("--project")
    which.add_argument("--path")
    which.add_argument("--name")
    command.add_argument("--environment")
    command.add_argument("--environment-links")
    command.add_argument("--linked-projects", action="append", default=[], metavar="ENV=FILE")


def _source(command):
    command.add_argument("--group", required=True)
    command.add_argument("--request-id", required=True)
    command.add_argument("--user-trigger")


def parser():
    root = Parser(prog="t3-cross-repo", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    _selection(commands.add_parser("resolve"))
    discover = commands.add_parser("discover")
    _selection(discover)
    discover.add_argument("--branch")
    discover.add_argument("--stream")
    discover.add_argument("--read", action="append", default=[], metavar="THREAD=FILE")
    handoff = commands.add_parser("handoff")
    _selection(handoff, required=False)
    handoff.add_argument("--candidate")
    handoff.add_argument("--named-thread")
    handoff.add_argument("--read", action="append", default=[], metavar="THREAD=FILE")
    handoff.add_argument("--brief", required=True)
    _source(handoff)
    _selection(commands.add_parser("default-branch"))
    launch = commands.add_parser("launch")
    _selection(launch)
    launch.add_argument("--branch", required=True)
    launch.add_argument("--stream", default="")
    launch.add_argument("--shown-group", action="append", default=[])
    launch.add_argument("--brief", required=True)
    _source(launch)
    dispatch = commands.add_parser("dispatch")
    _selection(dispatch)
    dispatch.add_argument("--branch", required=True)
    dispatch.add_argument("--task", required=True)
    dispatch.add_argument("--card", required=True)
    dispatch.add_argument("--model-selection")
    _source(dispatch)
    for name in ("worker-launch", "worker-send"):
        worker = commands.add_parser(name)
        worker.add_argument("--group", required=True)
        worker.add_argument("--command", required=True, dest="command_id")
        worker.add_argument("--dispatcher", required=True)
        worker.add_argument("--epoch", required=True, type=int)
    return root


def run(args):
    from crossrepo import routes
    return routes.COMMANDS[args.command](args)


if __name__ == "__main__":
    try:
        print(json.dumps(run(parser().parse_args()), ensure_ascii=False))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError,
            subprocess.SubprocessError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        print("t3-cross-repo: " + " ".join(reason.split()), file=sys.stderr)
        sys.exit(2)
