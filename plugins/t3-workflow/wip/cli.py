"""Commands of `t3-flow.py wip`. Contract stub: every command answers `not_implemented`."""
import argparse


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


def main(argv):
    parser().parse_args(argv)
    return {"outcome": "not_implemented"}
