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
PREFIX = "t3-autonomous-panel: "


def cmd_snapshot(args):
    # `disable` waits for this command. The default action ends the process even when Git or a slow disk blocks it.
    signal.alarm(SNAPSHOT_SECONDS)
    from autonomous_audit import archive, sessions
    from standing import context
    ctx = sessions.scope_context(context.resolve(args.repo), args.scope)
    data = sessions.find(ctx, _selector(args)).load()
    print(f"HTML_REPORT_FILE={archive.write(ctx, data, args.output)}")


def cmd_serve(args):
    from autonomous_audit import panel
    panel.serve(args.repo, _selector(args), scope=args.scope, rules_only=args.rules_only, idle=args.idle)


def cmd_open(args):
    from autonomous_audit import panel
    try:
        panel.launch(Path(__file__).resolve(), Path(args.repo).resolve(), _selector(args), scope=args.scope,
                     rules_only=args.rules_only, idle=args.idle, t3_preview=args.t3_preview)
    except ValueError as exc:
        # A failed server reports its reason on its first line, with the prefix that main() adds again.
        raise ValueError(str(exc).removeprefix(PREFIX)) from exc


def cmd_open_external(args):
    from autonomous_audit.panel import NAME
    from webpanel import loopback
    if args.url is None:
        loopback.open_external_payload(sys.stdin, NAME)
    else:
        loopback.open_external(loopback.panel_url(args.url, NAME))


def _idle(raw):
    value = int(raw)
    if not 1 <= value <= 86400:
        raise argparse.ArgumentTypeError("must be between 1 and 86400 seconds")
    return value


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

    target = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    group = target.add_mutually_exclusive_group()
    group.add_argument("--session")
    group.add_argument("--rules-only", action="store_true")
    target.add_argument("--idle", type=_idle, default=1800)
    item = commands.add_parser("serve", parents=[selectors, target], allow_abbrev=False,
                               help="run the panel in the foreground and print its URL")
    item.set_defaults(handler=cmd_serve)
    item = commands.add_parser("open", parents=[selectors, target], allow_abbrev=False,
                               help="start the panel in the background; used by t3-autonomous-state.sh panel")
    item.add_argument("--t3-preview", action="store_true", help="print JSON for T3's built-in Browser")
    item.set_defaults(handler=cmd_open)
    item = commands.add_parser("open-external", allow_abbrev=False,
                               help="open a running panel in the system browser from its launch JSON on stdin")
    item.add_argument("--url", help="open this panel URL instead of reading stdin; process lists then show its token")
    item.set_defaults(handler=cmd_open_external)
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = _parser().parse_args(argv)
    try:
        args.handler(args)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"{PREFIX}{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
