#!/usr/bin/env python3
"""Ask one other coordinator one bounded question, and answer one (references/peer-inquiry.md)."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"t3-peer-inquiry: {' '.join(message.split())}\n")


def _command(commands, name, *required, files=(), optional=()):
    command = commands.add_parser(name)
    for option in required:
        command.add_argument(option, required=True)
    for option in optional:
        command.add_argument(option)
    for option in files:
        command.add_argument(option, action="append", default=[], metavar="KEY=FILE")
    return command


def parser():
    root = Parser(prog="t3-peer-inquiry", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    side = "--lead", "--group"
    discover = _command(commands, "discover", *side, "--projects", files=("--read", "--linked-projects"),
                        optional=("--environment-links", "--branch", "--stream", "--environment"))
    which = discover.add_mutually_exclusive_group(required=True)
    which.add_argument("--resource")
    which.add_argument("--target-project")
    discover.add_argument("--scope", choices=("same-repo",))
    ask = _command(commands, "ask", *side, "--projects", "--candidate", files=("--read",), optional=("--wait-seconds",))
    for names in (("--resource", "--question"), ("--event", "--decision")):
        which = ask.add_mutually_exclusive_group(required=True)
        for option in names:
            which.add_argument(option)
    collect = _command(commands, "collect", *side, "--event", files=("--read",))
    which = collect.add_mutually_exclusive_group()
    which.add_argument("--run-id")
    which.add_argument("--send-failed", choices=("expired", "refused"))
    _command(commands, "answer", *side, "--projects", "--own-read", files=("--read", "--listing", "--pr"),
             optional=("--fact",))
    register = _command(commands, "register", "--kind", "--id", optional=("--reason",))
    register.add_argument("--lifetime", required=True, choices=("task", "keep"))
    _command(commands, "status", optional=(*side, "--inquiry"))
    _command(commands, "audit", *side)
    return root


def run(args):
    from inquiry import answering, asking, commands, peers
    return {"discover": peers.discover, "ask": asking.ask, "collect": asking.collect, "answer": answering.answer,
            "register": commands.register, "status": commands.status, "audit": commands.audit}[args.command](args)


if __name__ == "__main__":
    try:
        print(json.dumps(run(parser().parse_args()), ensure_ascii=False))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError,
            subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        print("t3-peer-inquiry: " + (" ".join(reason.split()) or type(exc).__name__), file=sys.stderr)
        sys.exit(2)
