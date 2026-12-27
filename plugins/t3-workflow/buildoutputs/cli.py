"""Commands build-root, build-outputs and disk-audit of t3-flow.py."""
import argparse
import os
from pathlib import Path
import sys

from communication.contracts import decode, require, validate
from communication.state import git, workflow

COMMANDS = ("build-root", "build-outputs", "disk-audit")


def _parser():
    parser = argparse.ArgumentParser(prog="t3-flow.py")
    commands = parser.add_subparsers(dest="op", required=True)
    command = commands.add_parser("build-root", help="create, register and print the folder for one kind of build")
    command.add_argument("--platform", required=True)
    command.add_argument("--role", required=True)
    command.add_argument("--kind", choices=("derived-data", "test-output", "other"), help="default: derived-data")
    command.add_argument("--class", dest="klass", choices=("cache", "evidence"), help="default: cache")
    command.add_argument("--renew", action="store_true", help="start a new root and keep the old one registered")
    command = commands.add_parser("build-outputs", help="compare the registered outputs with the disk and a receipt")
    command.add_argument("--receipt", help="cleanup receipt JSON file")
    command = commands.add_parser("disk-audit", help="show what tasks and other tools left on this disk")
    command.add_argument("--json", action="store_true")
    command.add_argument("--system-root", default="/", help="folder to read instead of / (for tests)")
    return parser


def _context():
    # The only place of this package that knows the test gate. The rest gets its result.
    from policy.test_gate import discover_context
    from . import register
    context = register.output_context(discover_context(os.getcwd()), os.getcwd())
    require(context is not None, "no workflow task accepts build outputs in this folder")
    return context


def _build_root(args):
    from . import register
    path, warning = register.build_root(_context(), args.platform, args.role, kind=args.kind, klass=args.klass,
                                        renew=args.renew)
    if warning:
        print(f"[T3_BUILD_OUTPUT] {warning}", file=sys.stderr)
    return path


def _build_outputs(args):
    from . import reconcile, scan
    receipt = None
    if args.receipt:
        given = decode(Path(args.receipt).read_bytes())
        require(isinstance(given, dict), "the receipt must be a JSON object")
        # `cleanup-receipt` fills in these fields itself, so its input is also valid here without them.
        receipt = {"version": 1, "groupId": "draft", "commandId": "draft", "workerThreadId": "draft",
                   "status": "pending_run_verification", **given}
        validate("group-cleanup-receipt", receipt)
    top = git(os.getcwd(), "rev-parse", "--show-toplevel")
    state = decode(workflow(top, "show", "--allow-branch-mismatch"))
    git_dir = os.path.realpath(git(top, "rev-parse", "--absolute-git-dir"))
    with scan.Scanner() as scanner:
        return reconcile.report(scanner, state, git_dir, receipt)


def _disk_audit(args):
    from . import audit, audit_text
    report = audit.run(os.getcwd(), args.system_root)
    return report if args.json else audit_text.render(report)


def main(argv):
    """Return the output of one command: a JSON value or plain text."""
    args = _parser().parse_args(argv)
    return {"build-root": _build_root, "build-outputs": _build_outputs, "disk-audit": _disk_audit}[args.op](args)
