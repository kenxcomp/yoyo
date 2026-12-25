#!/usr/bin/env python3
"""Check one Coordinator and return its retirement one action at a time (references/coordinator-cleanup.md)."""
import argparse
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Contract stub. Every command answers in its documented shape and proves nothing.
STUB = ["not_implemented"]
STUBS = {
    "scope": {"status": "refused", "threadId": None, "reasons": STUB, "collection": None,
              "owned": {"groups": [], "workers": [], "dispatchers": []}, "unproven": [], "requests": []},
    "collect": {"collection": None, "written": [], "missing": []},
    "preflight": {"verdict": "refused", "reasons": STUB, "digest": None, "code": None, "blockers": [], "accepted": [],
                  "dryRun": {"threads": [], "actions": [], "stays": [], "notChecked": ["other_repositories"]}},
    "confirm": {"confirmed": False, "reasons": STUB, "confirmationId": None, "digest": None},
    "next": {"state": "halt", "phase": None, "reason": "not_implemented", "final": False, "subject": None,
             "message": "", "changes": [], "action": None, "summary": None},
    "status": {"state": "not_implemented", "phase": None, "confirmationId": None, "outstanding": None, "halt": None},
    "check-inputs": {"unchanged": False, "digest": None, "reason": "not_implemented"},
}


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


def main():
    args = parser().parse_args()
    result = dict(STUBS[args.op])
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
