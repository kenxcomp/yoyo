#!/usr/bin/env python3
"""Plan T3 sidebar calls from Project Group records and saved host results (references/sidebar.md)."""
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sidebar import archive, layout, observations, placement, records, tidy

NOTES = {
    "already_placed": "Nothing to do.",
    "listing_unavailable": "No usable thread listing, so a sidebar group was not left.",
    "thread_not_listed": "The listing does not show this thread.",
    "listing_conflict": "The listing has two different rows for this thread.",
    "not_recorded": "The thread has no matching role in this Project Group.",
    "recorded_coordinator": "The thread is a recorded Coordinator.",
    "recorded_background_role": "The thread is a recorded Dispatcher or Worker.",
    "not_active_lead": "The thread does not lead an active Project Group, so it is not pinned.",
    "cannot_leave_group": "The thread stays in its present sidebar group. Tidy can move it after confirmation.",
    "confirmation_invalid": "The confirmed sidebar group changed or its evidence is incomplete. Confirm it again.",
    "role_conflict": "The records give this thread conflicting roles.",
    "records_unreadable": "A Project Group record in this repository is unreadable.",
    "unknown_group": "No such Project Group in this repository.",
    "open_work": "The Dispatcher has open work and stays active.",
    "not_active_dispatcher": "The thread is not the active Dispatcher.",
    "stale_epoch": "The Dispatcher epoch is not the current one.",
    "group_closed": "The Project Group is closed.",
    "archive_deferred": "The Coordinator archives this Worker itself. Complete the command and do not archive.",
    "already_archived": "The Worker is already archived.",
    "new_run": "A message arrived during the archive. After unarchive, tell the user that it must be sent again.",
    "not_archived": "The thread is not archived.",
    "thread_mismatch": "The saved read shows another thread.",
    "incomplete_evidence": "The saved evidence is incomplete.",
}
ARCHIVED_WITH_NEWER_WORK = (
    "The Worker is already archived, and it got work after its cleanup run: a newer run, or a queued message that "
    "the archive cancelled. Nothing was restored. Tell the user, who can unarchive it and send the message again.")
FOREIGN_DAMAGE = "Some records of another repository are unreadable and were not checked."


def text(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return value


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = p.add_subparsers(dest="op", required=True)

    def command(name, *required):
        c = commands.add_parser(name, allow_abbrev=False)
        for option in required:
            c.add_argument(option, required=True, type=text)
        return c

    def files(c, *names, required=False):
        for name in names:
            c.add_argument(name, nargs="+", action="extend", default=[], required=required, metavar="PATH")

    place = command("place", "--thread")
    place.add_argument("--environment", type=text, default=layout.LOCAL)
    place.add_argument("--launched-by", type=text)
    for c in (place, command("pin", "--thread")):
        c.add_argument("--group", type=text)
        files(c, "--listing", "--repo", "--inventory")
        c.add_argument("--confirm-group", type=text)
        c.add_argument("--plan", type=text)
    command("stage", "--thread")
    command("idle", "--group", "--dispatcher").add_argument("--epoch", type=int, required=True)
    c = command("archive-worker", "--group", "--task", "--thread", "--read")
    files(c, "--listing", required=True)
    files(c, "--repo")
    c = command("archive-check", "--thread", "--before", "--after")
    c.add_argument("--environment", type=text, default=layout.LOCAL)
    command("envelope", "--environment", "--project")
    c = command("tidy")
    files(c, "--inventory", "--threads", required=True)
    files(c, "--done")
    c.add_argument("--limit", type=positive, default=tidy.DEFAULT_LIMIT)
    return p


def other_repositories(own, roots):
    return [r for r in tidy.load_repositories(roots) if r.common is None or r.common != own.common]


def layout_command(p, args):
    """`place` and `pin`."""
    confirm = (args.confirm_group is not None, args.plan is not None, bool(args.inventory))
    if any(confirm) and not all(confirm):
        p.error("--confirm-group, --plan and --inventory are required together")
    own = records.load_repository(Path.cwd())
    environment = getattr(args, "environment", layout.LOCAL)
    group = own.find(args.group) if args.group else None
    environment = records.environment_of(environment, {group.get("environment")} if group else own.environments)
    listings = observations.Listings()
    for path in args.listing:
        listings.add(path, environment)
    confirmation, roots = None, list(args.repo)
    if any(confirm):
        inventories = observations.load_inventories(args.inventory)
        try:
            plan = placement.parse_plan(observations.load(args.plan))
        except ValueError:
            plan = None
        confirmation = placement.Confirmation(args.confirm_group, plan, inventories)
        roots += observations.workspace_roots(inventories)
    context = placement.Context(own, other_repositories(own, roots), listings, confirmation)
    if args.op == "pin":
        return placement.pin(context, args.thread, args.group), context.others
    return placement.place(context, (environment, args.thread), args.group, args.launched_by), context.others


def tidy_command(p, args):
    done = []
    for path in args.done:
        try:
            done.append(placement.parse_plan(observations.load(path)))
        except ValueError:
            # Without it the run could repeat failed calls for ever.
            p.error("--done needs the saved output of an earlier tidy command")
    inventories = observations.load_inventories(args.inventory)
    listings = observations.Listings()
    for path in args.threads:
        listings.add_envelope(path)
    repositories = tidy.load_repositories(observations.workspace_roots(inventories))
    planner = tidy.Planner(repositories, listings, observations.coverage(inventories, listings))
    return planner.plan(tidy.done_items(done), args.limit)


def with_note(result, others=()):
    reasons = result["reasons"]
    note = NOTES.get(reasons[0], "The Worker cannot be archived now: " + ", ".join(reasons) + ".") if reasons else None
    if "already_archived" in reasons:
        note = ARCHIVED_WITH_NEWER_WORK if "newer_run" in reasons else NOTES["already_archived"]
    if any(repository.unreadable for repository in others):
        note = f"{note} {FOREIGN_DAMAGE}" if note else FOREIGN_DAMAGE
    return {**result, "note": note}


def run(p, args):
    if args.op in ("place", "pin"):
        return with_note(*layout_command(p, args))
    if args.op == "stage":
        return with_note(placement.stage(args.thread))
    if args.op == "idle":
        return with_note(records.idle(records.load_repository(Path.cwd()), args.group, args.dispatcher, args.epoch))
    if args.op == "archive-worker":
        own = records.load_repository(Path.cwd())
        others = other_repositories(own, args.repo)
        return with_note(archive.archive_worker(
            own, others, group_id=args.group, task_id=args.task, thread=args.thread,
            read=observations.read_thread(args.read), listing_paths=args.listing), others)
    if args.op == "archive-check":
        return with_note(archive.archive_check(args.thread, args.environment, observations.read_thread(args.before),
                                               observations.read_thread(args.after)))
    if args.op == "envelope":
        result, error = observations.make_envelope(sys.stdin.buffer.read(), args.environment, args.project)
        if error:
            print("t3-sidebar: the listing is not usable: " + error, file=sys.stderr)
        return result
    return tidy_command(p, args)


def main():
    p = parser()
    result = run(p, p.parse_args())
    try:
        output = json.dumps(result, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        # A host title may be cut in the middle of a surrogate pair.
        output = json.dumps(result).encode()
    sys.stdout.buffer.write(output + b"\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
