#!/usr/bin/env python3
"""List test IDs for a change, a task, or a release. No commands are executed."""
import argparse
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from communication.contracts import decode, encode
from policy.test_scope import MODES, changed_files, select


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=MODES)
    cli.add_argument("--input", type=Path, required=True, help="JSON inventory from the project")
    cli.add_argument("--changed", action="append", default=[], help="changed module, repeat as needed")
    cli.add_argument("--base", help="map working tree changes since this commit via module paths")
    cli.add_argument("--failed", action="append", default=[], help="failed ID to rerun, repeat as needed")
    args = cli.parse_args()
    if args.base is not None and (not args.base.strip() or args.mode == "release"):
        cli.error("--base requires a commit and a patch or task selection")
    files = changed_files(Path.cwd(), args.base) if args.base else ()
    return select(decode(args.input.read_bytes()), args.mode, args.changed, args.failed, files=files)


if __name__ == "__main__":
    try:
        print(encode(main()))
    except (ValueError, OSError, RecursionError) as exc:
        sys.exit("t3-test-scope: " + (str(exc) if type(exc) is ValueError else type(exc).__name__))
