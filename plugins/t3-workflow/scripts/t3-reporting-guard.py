#!/usr/bin/env python3
"""Lightweight multi-harness Stop/bind hook runner & independent hook installer (I-25)."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from policy import hook_installer, stop_guard


def _read_stdin_json():
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _cmd_hook(args):
    payload = _read_stdin_json()
    cwd = args.cwd or payload.get("cwd") or os.getcwd()
    repo = Path(cwd).resolve()
    if args.event == "prompt-bind":
        out = stop_guard.handle_prompt_bind(repo, harness=args.harness, payload=payload)
    elif args.event == "lead-bind":
        out = stop_guard.handle_lead_bind(repo, harness=args.harness, payload=payload)
    else:
        out = stop_guard.handle_stop(repo, harness=args.harness, payload=payload)
    print(json.dumps(out, ensure_ascii=False))
    return 0


def _cmd_install_hooks(args):
    harnesses = []
    if args.all:
        harnesses = ["claude", "antigravity", "codex"]
    else:
        for h in ("claude", "antigravity", "codex"):
            if getattr(args, h, False):
                harnesses.append(h)
    if not harnesses:
        harnesses = ["claude", "antigravity", "codex"]
    mode = "check" if args.check else ("uninstall" if args.uninstall else "install")
    res = hook_installer.manage_reporting_hooks(
        harnesses=harnesses, mode=mode, project_root=args.project, home_dir=args.home,
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["ok"] else 1


def build_parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="op", required=True)

    c = sub.add_parser("hook", help="Handle one Stop/prompt-bind/lead-bind hook event from stdin")
    c.add_argument("--event", required=True, choices=("stop", "prompt-bind", "lead-bind"))
    c.add_argument("--harness", required=True, choices=("claude", "codex", "antigravity"))
    c.add_argument("--cwd", help="working directory override")

    c = sub.add_parser("install-hooks", help="Install, check, or uninstall multi-harness reporting hooks")
    c.add_argument("--claude", action="store_true")
    c.add_argument("--antigravity", action="store_true")
    c.add_argument("--codex", action="store_true")
    c.add_argument("--all", action="store_true")
    c.add_argument("--project", help="install into project-local configs")
    c.add_argument("--home", help="override home directory")
    grp = c.add_mutually_exclusive_group()
    grp.add_argument("--check", action="store_true")
    grp.add_argument("--uninstall", action="store_true")
    return p


if __name__ == "__main__":
    try:
        parsed = build_parser().parse_args()
        if parsed.op == "hook":
            sys.exit(_cmd_hook(parsed))
        sys.exit(_cmd_install_hooks(parsed))
    except Exception as exc:
        if len(sys.argv) > 1 and sys.argv[1] == "hook":
            print("{}")
            sys.exit(0)
        sys.exit("t3-reporting-guard: " + str(exc))
