#!/usr/bin/env python3
"""Check one Coordinator and return its retirement one action at a time (references/coordinator-cleanup.md)."""
import argparse
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from retirement import execute, gitfacts


def text(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return value


def sha256(value):
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise argparse.ArgumentTypeError("must be a SHA-256 digest")
    return value


def acceptance(value):
    code, separator, subject = value.partition(":")
    if not (separator and re.fullmatch("[a-z][a-z_]*", code) and subject.strip()):
        raise argparse.ArgumentTypeError("must be CODE:SUBJECT")
    return value


def parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = p.add_subparsers(dest="op", required=True)

    def command(name, *required):
        c = commands.add_parser(name, allow_abbrev=False)
        for option in required:
            c.add_argument(option, required=True, type=text)
        return c

    command("scope", "--thread")
    command("collect", "--thread", "--dir")
    command("preflight", "--thread", "--evidence").add_argument(
        "--accept", type=acceptance, action="append", default=[], metavar="CODE:SUBJECT")
    c = command("confirm", "--thread", "--evidence")
    c.add_argument("--plan", type=sha256, required=True)
    c.add_argument("--accept", type=acceptance, action="append", default=[], metavar="CODE:SUBJECT")
    command("next", "--thread", "--evidence").add_argument("--result", choices=("ok", "refused"))
    command("status", "--thread")
    command("check-inputs").add_argument("--expect", type=sha256, required=True)
    return p


def run(args):
    cwd = Path.cwd()
    if args.op == "scope":
        return execute.scope(cwd, args.thread)
    if args.op == "collect":
        return execute.collect(cwd, args.thread, args.dir)
    if args.op == "preflight":
        return execute.run_preflight(cwd, args.thread, args.evidence, args.accept)
    if args.op == "confirm":
        return execute.confirm(cwd, args.thread, args.plan, args.evidence, args.accept)
    if args.op == "next":
        return execute.next_step(cwd, args.thread, args.evidence, args.result)
    if args.op == "status":
        return execute.status(cwd, args.thread)
    return gitfacts.check_inputs(cwd, args.expect)


def main():
    args = parser().parse_args()
    gitfacts.isolate_environment()
    try:
        result = run(args)
    except Exception as exc:
        # The text of an unexpected error can hold evidence. Without an answer nothing is allowed.
        print(f"t3-coordinator-cleanup: unexpected {type(exc).__name__}, nothing was decided", file=sys.stderr)
        return 1
    try:
        output = json.dumps(result, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        # A file name need not be valid UTF-8.
        output = json.dumps(result).encode()
    sys.stdout.buffer.write(output + b"\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
