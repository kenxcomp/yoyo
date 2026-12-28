"""Commands of `t3-flow.py wip`. They need no repository and always answer one JSON object."""
import argparse
from pathlib import Path

from communication.contracts import decode

from . import allocator, delivery, projection, recovery, repair, storage


def parser():
    root = argparse.ArgumentParser(prog="t3-flow.py wip", description=__doc__)
    commands = root.add_subparsers(dest="wip_op", required=True)
    observe = commands.add_parser("observe")
    observe.add_argument("--admission", required=True)
    observe.add_argument("--file", required=True)
    recover = commands.add_parser("recover")
    recover.add_argument("--arm")
    recover.add_argument("--json", action="store_true")
    arm = commands.add_parser("arm")
    choice = arm.add_mutually_exclusive_group(required=True)
    choice.add_argument("--arm")
    choice.add_argument("--unavailable", action="store_true")
    commands.add_parser("repair").add_argument("--accept-lost-registry", action="store_true")
    commands.add_parser("inspect").add_argument("--json", action="store_true")
    ack = commands.add_parser("ack-wake")
    ack.add_argument("--wake", required=True)
    ack.add_argument("--target", required=True)
    return root


def _observe(args):
    # Loaded here: they need the retirement package, which `t3-flow.py` must not load at its start.
    from . import evidence, marked
    observation, note = evidence.check_observation(decode(Path(args.file).read_bytes())), delivery.Note()
    return note.attach(marked.observe(args.admission, observation, note=note))


def _arm(args):
    with storage.transaction() as registry:
        now = storage.now()
        if registry is None:
            outcome = "foreign_arm" if args.arm else "idle"
        elif args.arm:
            outcome = "armed" if allocator.confirm_arm(registry, args.arm, now) else "foreign_arm"
        else:
            allocator.ensure_arm(registry, now)
            registry["recovery"]["unavailable"] = True
            outcome = "unavailable"
        return {"outcome": outcome, "recovery": delivery.recovery(registry, now)}


def main(argv):
    args = parser().parse_args(argv)
    if args.wip_op == "observe":
        return _observe(args)
    if args.wip_op == "recover":
        return recovery.recover(args.arm)
    if args.wip_op == "arm":
        return _arm(args)
    if args.wip_op == "repair":
        return repair.repair(accept_loss=args.accept_lost_registry)
    if args.wip_op == "ack-wake":
        delivery.acknowledge(args.wake, args.target)
        return {"acked": True}
    return projection.read()
