#!/usr/bin/env python3
"""Offline recommendation evidence validation, preview and atomic activation."""
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "model-settings")]

from recommendations import cache, panel
from recommendations.evidence import PROBLEMS, decode, validate
from profiles import checked_catalog, demote_stale_profiles
from settings import Settings, catalog, read as read_settings


def read(path):
    with Path(path).open("rb") as stream:
        return decode(stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("versions")
    actions.add_parser("validate").add_argument("file")
    preview = actions.add_parser("preview")
    preview.add_argument("--capabilities", required=True)
    preview.add_argument("--problem", choices=PROBLEMS, default="routine")
    source = preview.add_mutually_exclusive_group()
    source.add_argument("--version")
    source.add_argument("--evidence")
    activate = actions.add_parser("activate")
    activate.add_argument("file")
    activate.add_argument("--capabilities", required=True)
    activate.add_argument("--reviewed", required=True, help="Require this candidate version from preview --evidence")
    rollback = actions.add_parser("rollback")
    rollback.add_argument("version")
    for command in (activate, rollback):
        command.add_argument("--expected", required=True, help="Active version or 'none' on first use")
    args = parser.parse_args()
    if args.action == "versions":
        return cache.snapshot()
    if args.action == "validate":
        evidence = validate(read(args.file))
        return dict(valid=True, cases=len(evidence["cases"]), asOf=evidence["asOf"])
    if args.action == "rollback":
        return dict(active=cache.rollback(args.version, args.expected))
    models = catalog(read(args.capabilities))
    if args.action == "activate":
        version = cache.activate(read(args.file), models, args.expected, args.reviewed)
        demoted = demote_stale_profiles(Settings(Path.cwd(), scope="global"), version)
        return dict(active=version, demotedProfiles=len(demoted))
    data = read_settings(Path.home() / ".config/t3-workflow/model-settings.json", {})
    models = checked_catalog(models, data)
    if args.evidence:
        record = dict(catalog=cache.fingerprint(models), evidence=validate(read(args.evidence)))
        return panel.report(record, models, args.problem, cache.digest(record))
    return panel.preview(models, args.version, args.problem)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False, allow_nan=False))
    except (OSError, KeyError, TypeError, AttributeError, RecursionError, ValueError) as exc:
        message = str(exc) if type(exc) is ValueError else "Invalid input or inaccessible cache"
        sys.exit("t3-recommend: " + message)
