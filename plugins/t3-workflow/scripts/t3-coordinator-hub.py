#!/usr/bin/env python3
"""Show the decisions and the progress of all Coordinators, read-only (references/coordinator-hub.md)."""
import argparse
import json
import os
from pathlib import Path
import signal
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PREFIX = "t3-coordinator-hub: "


class _Refused(Exception):
    """A failure whose message is safe to print."""


def _read_input(args):
    from coordinator_hub import inputs
    if args.input is None:
        return inputs.validate({"version": 1, "roots": [os.getcwd()], "texts": []})
    if args.input == "-":
        return inputs.read(sys.stdin.buffer)
    try:
        with open(args.input, "rb") as stream:
            return inputs.read(stream)
    except OSError:
        raise inputs.InputError("the input file cannot be read") from None


def _scan(value):
    from coordinator_hub.scan import Scanner

    scanner = Scanner(value["roots"])

    def stop(*_args):
        raise SystemExit(1)

    signal.signal(signal.SIGTERM, stop)
    try:
        return scanner.scan()
    finally:
        scanner.close()


def cmd_pending(args):
    from coordinator_hub import view
    print(json.dumps(view.pending_page(_scan(_read_input(args)), args.offset), ensure_ascii=False))


def cmd_digest(args):
    from coordinator_hub import markdown, view
    value = _read_input(args)
    print(markdown.render(view.build(_scan(value), value["texts"])), end="")


def cmd_open(args):
    from coordinator_hub import panel
    value = _read_input(args)
    try:
        panel.launch(value, idle=args.idle, t3_preview=args.t3_preview)
    except ValueError as exc:
        raise _Refused(str(exc)) from None


def cmd_open_external(_args):
    from coordinator_hub.panel import NAME
    from webpanel import loopback
    try:
        loopback.open_external_payload(sys.stdin, NAME)
    except ValueError as exc:
        raise _Refused(str(exc)) from None


def cmd_serve(args):
    from coordinator_hub import inputs, panel
    panel.serve(inputs.read(sys.stdin.buffer), args.idle)


def cmd_scan(_args):
    from coordinator_hub.scan import run_child
    run_child(sys.stdin, sys.stdout)


def _number(lowest, highest):
    def parse(raw):
        if not raw.isascii() or not raw.isdigit() or not lowest <= int(raw) <= highest:
            raise argparse.ArgumentTypeError("out of range")
        return int(raw)
    return parse


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # The normal message repeats the refused argument, which can be a path.
        self.exit(2, f"{PREFIX}invalid arguments, see --help\n")


def _parser():
    parser = _Parser(prog="t3-coordinator-hub.py", description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="name", required=True)
    source = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    source.add_argument("--input", metavar="FILE", help="JSON with roots and texts, or - for stdin; "
                                                        "default: the current directory is the only root")
    idle = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    idle.add_argument("--idle", type=_number(60, 86400), default=1800, help="seconds until an unused panel ends")

    item = commands.add_parser("pending", parents=[source], allow_abbrev=False,
                               help="print up to 20 pending decisions with their original texts as JSON")
    item.add_argument("--offset", type=_number(0, 10 ** 9), default=0)
    item.set_defaults(handler=cmd_pending)
    item = commands.add_parser("digest", parents=[source], allow_abbrev=False, help="print the Markdown digest")
    item.set_defaults(handler=cmd_digest)
    item = commands.add_parser("open", parents=[source, idle], allow_abbrev=False,
                               help="start the panel in the background")
    item.add_argument("--t3-preview", action="store_true", help="print JSON for T3's built-in Browser")
    item.set_defaults(handler=cmd_open)
    item = commands.add_parser("open-external", allow_abbrev=False,
                               help="open a running panel in the system browser from its launch JSON on stdin")
    item.set_defaults(handler=cmd_open_external)
    item = commands.add_parser("serve", parents=[idle], allow_abbrev=False, help="internal: run the panel")
    item.set_defaults(handler=cmd_serve)
    item = commands.add_parser("scan", allow_abbrev=False, help="internal: read one root")
    item.set_defaults(handler=cmd_scan)
    return parser


def main(argv=None):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="surrogatepass" if stream is sys.stdin else "backslashreplace")
    args = _parser().parse_args(argv)
    try:
        args.handler(args)
    except Exception as exc:
        from coordinator_hub.inputs import InputError
        is_input = isinstance(exc, InputError)
        reason = str(exc) if is_input or isinstance(exc, _Refused) else "the command failed"
        print(PREFIX + " ".join(reason.split()), file=sys.stderr)
        return 2 if is_input else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
