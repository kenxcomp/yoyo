#!/usr/bin/env python3
"""Review autonomous sessions and manage standing rules (references/standing-rules.md, section 6)."""
import argparse
from pathlib import Path
import signal
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SNAPSHOT_SECONDS = 10


def cmd_snapshot(args):
    # `disable` waits for this command. The default action ends the process even when Git or a slow disk blocks it.
    signal.alarm(SNAPSHOT_SECONDS)
    from autonomous_audit import archive, sessions
    from standing import context
    ctx = sessions.scope_context(context.resolve(args.repo), args.scope)
    data = sessions.find(ctx, _selector(args)).load()
    print(f"HTML_REPORT_FILE={archive.write(ctx, data, args.output)}")


def _selector(args):
    from autonomous_audit.sessions import Selector
    return Selector(args.session or "", args.group, args.target_ref, args.coordinator)


def _parser():
    parser = argparse.ArgumentParser(prog="t3-autonomous-panel.py", description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="name", required=True)
    selectors = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    selectors.add_argument("--repo", default=".")
    for name in ("--group", "--target-ref", "--coordinator", "--scope"):
        selectors.add_argument(name, default="")

    item = commands.add_parser("snapshot", parents=[selectors], allow_abbrev=False, help="write the offline page")
    item.add_argument("--session", required=True)
    item.add_argument("--output")
    item.set_defaults(handler=cmd_snapshot)
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = _parser().parse_args(argv)
    try:
        args.handler(args)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"t3-autonomous-panel: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
