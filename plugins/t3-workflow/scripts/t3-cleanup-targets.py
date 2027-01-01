#!/usr/bin/env python3
"""Ask for, plan and delete the worktree and branches of a finished task (references/cleanup-targets.md)."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cleanup_targets import choice, commands, prompts, remote
from cleanup_targets.entries import Refused
from communication.contracts import decode
from retirement import gitfacts


def text(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return value


def parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    ops = p.add_subparsers(dest="op", required=True)

    def command(name, *required, optional=(), **settings):
        c = ops.add_parser(name, allow_abbrev=False, **settings)
        for option in required:
            c.add_argument(option, required=True, type=text)
        for option in optional:
            c.add_argument(option, type=text)
        return c

    c = command("prompt", "--thread", optional=("--group", "--worktree"), help="the question, or the saved choice")
    c.add_argument("--workflow", required=True, choices=(choice.TASK, choice.COORDINATOR))
    c.add_argument("--task", action="append", default=[], type=text)
    c.add_argument("--retirement", action="store_true")
    command("choose", "--prompt", "--thread", "--answer", help="check an answer and seal its selection")
    command("observe", "--evidence", optional=("--group", "--task", "--command", "--worktree", "--thread",
                                               "--target-branch", "--operation", "--retirement", "--action"),
            help="collect evidence")
    command("plan", "--group", "--task", "--choice", "--evidence", help="the rows of a group task before its settlement")
    command("prepare", "--worktree", "--thread", "--choice", "--evidence", optional=("--target-branch",),
            help="the operation of a directly invoked cleanup")
    command("audited", "--operation", help="record the end of the task cleanup before the run of a prepared operation")
    command("run", "--evidence", optional=("--group", "--command", "--operation", "--retirement", "--action"),
            help="delete, or report why not")
    command("resume", "--operation", "--evidence", help="finish an open operation")
    return p


# The accepted combinations of the options that name what a command is about.
FORMS = {
    "prompt": ({"group", "task"}, {"retirement"}, {"worktree"}),
    "observe": ({"group", "task"}, {"group", "command"}, {"worktree", "thread"},
                {"worktree", "thread", "target_branch"}, {"operation"}, {"retirement", "action"}),
    "run": ({"group", "command"}, {"operation"}, {"retirement", "action"}),
}


def check_form(p, args):
    names = {"group", "task", "command", "worktree", "operation", "retirement", "action", "target_branch"}
    if args.op == "observe":
        names.add("thread")
    given = {name for name in names if getattr(args, name, None)}
    if args.op in FORMS and given not in FORMS[args.op]:
        p.error(f"{args.op} needs exactly one of its forms")
    if args.op == "prompt" and (args.workflow == choice.COORDINATOR) != args.retirement:
        p.error("--retirement belongs to coordinatorCleanup, and the other forms to taskCleanup")


def answer_of(path):
    try:
        return decode(Path(path).read_bytes())
    except (OSError, ValueError, RecursionError):
        return None


def run(args, network):
    context = commands.Context(Path.cwd(), network)
    if args.op == "prompt":
        return commands.prompt(context, args.workflow, args.thread, group=args.group, tasks=args.task,
                               worktree=args.worktree)
    if args.op == "choose":
        return prompts.seal(context.store, args.prompt, args.thread, answer_of(args.answer))
    if args.op == "observe":
        return commands.collect(context, args.evidence, group=args.group, task=args.task, command=args.command,
                                worktree=args.worktree, thread=args.thread, target=args.target_branch,
                                operation=args.operation, retirement=args.retirement, action=args.action)
    if args.op == "plan":
        return commands.plan(context, args.group, args.task, choice.load(args.choice, choice.TASK), args.evidence)
    if args.op == "prepare":
        return commands.prepare(context, args.worktree, args.thread, choice.load(args.choice, choice.TASK), args.evidence,
                                args.target_branch)
    if args.op == "audited":
        return commands.audited(context, args.operation)
    if args.op == "resume":
        return commands.run(context, args.evidence, operation=args.operation)
    return commands.run(context, args.evidence, group=args.group, command=args.command, operation=args.operation,
                        retirement=args.retirement, action=args.action)


def main():
    # Network Git needs the transport settings that the isolation removes.
    network = remote.Network(os.environ)
    p = parser()
    args = p.parse_args()
    check_form(p, args)
    gitfacts.isolate_environment()
    try:
        result = run(args, network)
    except (Refused, choice.Refused) as exc:
        result = commands.refused(str(exc))
    except Exception as exc:
        # The text of an unexpected error can hold evidence.
        print(f"t3-cleanup-targets: unexpected {type(exc).__name__}, nothing was decided", file=sys.stderr)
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
