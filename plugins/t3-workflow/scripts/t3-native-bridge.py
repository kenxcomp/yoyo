#!/usr/bin/env python3
"""Local Native UI Bridge for an embedded Yoyo UI. See references/native-ui-bridge.md."""
import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "model-settings")]
ORIGIN = re.compile(r"https?://(?:[a-z0-9.-]+|\[[0-9a-f:]+\])(?::[1-9][0-9]{0,4})?")
# Outcomes that need another attempt or a person. For `status`, `draining` is an answer.
MARKED = {"busy", "draining", "failed", "unavailable"}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"t3-native-bridge: {message}\n")


def origin(value):
    if not ORIGIN.fullmatch(value):
        raise argparse.ArgumentTypeError("an exact http or https origin is needed, for example http://127.0.0.1:5173")
    return value


def parse():
    parser = Parser(prog="t3-native-bridge.py", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "serve"):
        commands.add_parser(name).add_argument("--dev-origin", type=origin)
    for name in ("status", "stop", "capability", "register-context"):
        commands.add_parser(name)
    preview = commands.add_parser("settle-preview")
    for name in ("--repo", "--group", "--task"):
        preview.add_argument(name, required=True)
    return parser.parse_args()


def run(args):
    import settings
    if Path(settings.__file__).resolve() != ROOT / "model-settings/settings.py":
        raise ValueError("another module hides the model settings of this plugin")
    from nativebridge import capability, lifecycle, project_groups
    if args.command == "capability":
        return capability.command()
    if args.command in ("start", "serve"):
        return getattr(lifecycle, args.command)([args.dev_origin] if args.dev_origin else [])
    if args.command == "register-context":
        return lifecycle.register(sys.stdin.buffer.read(lifecycle.INPUT_LIMIT + 1))
    if args.command == "settle-preview":
        from retirement import gitfacts
        gitfacts.isolate_environment()      # Otherwise `git status` may refresh the index of a worktree.
        return project_groups.settle_preview(args.repo, args.group, args.task)
    return getattr(lifecycle, args.command)()


if __name__ == "__main__":
    given = parse()
    try:
        result = run(given)
    except (ValueError, OSError, RecursionError) as exc:
        # One line, without the paths that an operating system error holds.
        text = " ".join(str(exc).split()) if type(exc) is ValueError else type(exc).__name__
        Parser().error(text)
    print(json.dumps(result, ensure_ascii=False))
    case = given.command, result["outcome"]
    sys.exit(int(case[1] in MARKED and case != ("status", "draining") or case == ("register-context", "not_running")))
