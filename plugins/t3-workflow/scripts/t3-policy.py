#!/usr/bin/env python3
"""Read strategy preferences, manage the saved cleanup targets, preview a recommendation or replay historical inputs."""
import argparse
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "model-settings")]
from communication.contracts import decode, encode, require, validate
from communication.state import project_key
from policy import cleanup_preferences
from policy.preferences import read_preferences, read_wip, save_wip, TIERS
from policy.routing import evaluate, record, replay, validate_strategy
from settings import Settings
from wip.delivery import Note


def project_or_empty(repo):
    """The project key, or empty outside of a repository."""
    try:
        return project_key(repo)
    except (ValueError, OSError, subprocess.SubprocessError):
        return ""


def cleanup(args):
    """The saved targets of the cleanup workflows. A write names every scope that it touched."""
    project = project_or_empty(args.repo)
    if args.cleanup_op == "read":
        view = cleanup_preferences.read(project)
        if args.profile:
            view["profiles"] = {args.profile: view["profiles"][args.profile]}
        return view
    if args.cleanup_op == "reset":
        scopes = [scope for scope in cleanup_preferences.SCOPES if scope == "global" or project]
    else:
        scopes = [args.scope]
    value = None
    if args.cleanup_op == "set":
        value = decode(args.value)
        require(cleanup_preferences.is_profile(value), "a cleanup profile needs exactly its four true or false values")
    data = cleanup_preferences.change(project, args.profile, scopes, value, args.revision)
    return {**cleanup_preferences.view(data, project), "affected": scopes}


def wip(args):
    """The ceilings of the coding cap. A write can make room, so an allocation pass follows it."""
    project = project_or_empty(args.repo)
    require(project or args.scope == "global", "the project scope needs a Git repository")
    if args.set is None and not args.clear:
        require(args.revision is None, "--revision belongs to --set or --clear")
        return read_wip(args.scope, project)
    require(args.revision, "a write needs the --revision of the last answer")
    result, note = save_wip(args.scope, project, args.set, args.revision), Note()
    note.attempt(note.update, lambda _registry, _now: True)
    return note.attach(result)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cmds = cli.add_subparsers(dest="op", required=True)
    for op in ("preferences", "evaluate"):
        c = cmds.add_parser(op)
        c.add_argument("--repo", type=Path, default=Path.cwd())
        c.add_argument("--coordinator", required=True)
        c.add_argument("--task", required=True)
        if op == "evaluate":
            c.add_argument("--risk", type=Path, required=True)
            c.add_argument("--actual", choices=TIERS, required=True)
            c.add_argument("--reviewer", action="append", default=[])
            c.add_argument("--record", action="store_true", help="save one opt-in comparison for legacy tasks")
    c = cmds.add_parser("wip")
    c.add_argument("--scope", choices=("global", "project"), required=True)
    c.add_argument("--repo", type=Path, default=Path.cwd())
    change = c.add_mutually_exclusive_group()
    change.add_argument("--set", type=int, metavar="N")
    change.add_argument("--clear", action="store_true")
    c.add_argument("--revision")
    c = cmds.add_parser("cleanup", help="saved targets of the task cleanup and the coordinator retirement")
    ops = c.add_subparsers(dest="cleanup_op", required=True)
    for op in ("read", "set", "clear", "reset"):
        c = ops.add_parser(op)
        c.add_argument("--repo", type=Path, default=Path.cwd())
        c.add_argument("--profile", choices=cleanup_preferences.WORKFLOWS, required=op != "read")
        if op != "read":
            c.add_argument("--revision", required=True, help="revision of the last answer")
        if op in ("set", "clear"):
            c.add_argument("--scope", choices=cleanup_preferences.SCOPES, required=True)
        if op == "set":
            c.add_argument("--value", required=True, help="JSON object with the four true or false values")
    c = cmds.add_parser("replay")
    source = c.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo", type=Path)
    source.add_argument("--file", type=Path, help="JSONL of actual and assessment objects")
    c.add_argument("--days", type=int, default=30)
    c = cmds.add_parser("validate")
    c.add_argument("kind", choices=("risk", "strategy", "disposition", "test-policy"))
    c.add_argument("file", type=Path)
    c = cmds.add_parser("test-gate")
    c.add_argument("--repo", type=Path, default=Path.cwd())
    args = cli.parse_args()
    if args.op == "wip":
        return wip(args)
    if args.op == "cleanup":
        return cleanup(args)
    if args.op == "test-gate":
        from policy import test_gate
        repo = args.repo.expanduser().resolve()
        ctx = test_gate.discover_context(repo)
        if ctx is not None:
            tg = ctx["state"]["testGate"]
            lease_ok, lease = test_gate._lease_valid(tg, ctx["info"]["head"])
            return {
                "governed": True,
                "role": ctx["role"],
                "stage": ctx["state"]["stage"],
                "head": ctx["info"]["head"],
                "effectiveScope": "focused-only" if ctx["role"] == "child-delegate" else ("final-gate" if lease_ok else "focused-only"),
                "lease": lease if lease_ok else None,
                "pendingFailureDiagnosis": tg["pendingFailureDiagnosis"],
                "policy": ctx["policy"],
                "policySources": ctx["policySources"],
            }
        pid = project_key(repo) if (repo / ".git").exists() else None
        policy, sources = test_gate.load_policy(repo, pid)
        return {"governed": False, "policy": policy, "policySources": sources}
    if args.op == "validate":
        data = decode(args.file.read_bytes())
        if args.kind == "disposition":
            from policy.standard import validate_disposition
            validate_disposition(data)
        elif args.kind == "strategy":
            validate_strategy(data)
        elif args.kind == "test-policy":
            from policy.test_gate import validate_policy
            validate_policy(data)
        else:
            validate(args.kind, data)
        return {"valid": True}
    if args.op == "replay":
        if args.file:
            with args.file.open("rb") as rows:
                return replay(decode(line) for line in rows if line.strip())
        from observability.insights import policies
        require(args.days > 0, "invalid window")
        events, health = policies(project_key(args.repo), args.days)
        return dict(replay(events, saved=True), scan=health)
    require(args.coordinator.strip() and args.task.strip(), "missing scope")
    project = project_key(args.repo)
    keys = Settings(args.repo, args.coordinator, args.task).keys
    prefs = read_preferences(keys)
    if args.op == "preferences":
        return prefs["effective"]
    result = evaluate(decode(args.risk.read_bytes()), args.actual, args.reviewer)
    if args.record:
        result["recorded"] = record(project, args.coordinator, args.task, result)
    return result


if __name__ == "__main__":
    try:
        print(encode(main()))
    except (ValueError, TypeError, KeyError, OSError, AttributeError, RecursionError,
            subprocess.TimeoutExpired) as exc:
        sys.exit("t3-policy: " + (str(exc) if type(exc) is ValueError else type(exc).__name__))
