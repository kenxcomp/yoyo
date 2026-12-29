#!/usr/bin/env python3
"""One optional front desk for all local coordinators (references/kerrigan.md)."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"t3-kerrigan: {' '.join(message.split())}\n")


def _command(commands, name, *required, files=(), optional=(), flags=(), numbers=()):
    command = commands.add_parser(name)
    for option in required:
        command.add_argument(option, required=True)
    for option in optional:
        command.add_argument(option)
    for option in numbers:
        command.add_argument(option, type=int)
    for option in flags:
        command.add_argument(option, action="store_true")
    for option in files:
        command.add_argument(option, action="append", default=[], metavar="KEY=FILE")
    return command


def parser():
    root = Parser(prog="t3-kerrigan", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    hub, lead = ("--thread", "--epoch"), ("--lead", "--group")
    _command(commands, "start", "--thread", "--projects", files=("--read",), optional=("--takeover",),
             flags=("--recover",))
    _command(commands, "retire", *hub)
    _command(commands, "turn", *hub, optional=("--item", "--refresh", "--own-read"), numbers=("--shown",))
    _command(commands, "reply", *hub, "--item", "--quotes", files=("--read",), optional=("--own-read",),
             numbers=("--option",))
    request = _command(commands, "request", *hub, "--quotes", "--projects", files=("--read", "--linked-projects"),
                       optional=("--own-read", "--context", "--environment", "--environment-links", "--group",
                                 "--branch", "--stream"), numbers=("--choose",))
    request.add_argument("--continue", dest="continued", metavar="LABEL")
    which = request.add_mutually_exclusive_group()
    for option in ("--project", "--path", "--name"):
        which.add_argument(option)
    _command(commands, "dismiss", *hub, "--item", "--quotes", optional=("--own-read",))
    _command(commands, "route", *lead)
    _command(commands, "publish", *lead, "--envelope", files=("--read",), optional=("--source-id", "--update"),
             flags=("--strict",))
    accept = _command(commands, "accept", "--lead", optional=("--group", "--own-read", "--reason", "--answer"),
                      numbers=("--option",))
    which = accept.add_mutually_exclusive_group(required=True)
    for option in ("--reply", "--local", "--request", "--done", "--failed"):
        which.add_argument(option)
    return root


def run(args):
    from kerrigan import inbox, registry, replies, requests, store
    try:
        return {"start": registry.start, "retire": inbox.retire, "turn": replies.turn, "reply": replies.reply,
                "request": requests.request, "dismiss": requests.dismiss, "route": inbox.route,
                "publish": inbox.publish, "accept": requests.accept}[args.command](args)
    except store.Stop as exc:
        return exc.result


if __name__ == "__main__":
    try:
        print(json.dumps(run(parser().parse_args()), ensure_ascii=False))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError,
            subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        print("t3-kerrigan: " + (" ".join(reason.split()) or type(exc).__name__), file=sys.stderr)
        sys.exit(2)
