#!/usr/bin/env python3
"""Standing rules CLI (references/standing-rules.md). Prints one JSON object; 0 success, 1 refused, 2 wrong usage.

There is deliberately no command that creates or widens a rule: only the user does that, in the panel.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from standing import audit, authority, context, dossier as dossiers, registry, store  # noqa: E402
from standing.workflow_subject import TRANSITIONS, advance_subject  # noqa: E402


class Refusal(Exception):
    def __init__(self, reason, **fields):
        super().__init__(reason)
        self.fields = fields


def _load_dossier(name):
    path = Path(name)
    if name != "-" and path.is_symlink():
        raise ValueError("the dossier file is a symlink")
    with (sys.stdin.buffer if name == "-" else path.open("rb")) as handle:
        return dossiers.parse(handle.read(dossiers.MAX_BYTES + 1))


def cmd_match(args):
    try:
        ctx = context.resolve(args.repo, expected_project_key=args.project_key)
        found = authority.match(ctx, args.category)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise Refusal(str(exc), matched=False) from exc
    if not found:
        reason = registry.ineligible_reason(args.category) or "no standing rule for this category"
        raise Refusal(reason, matched=False)
    return {"matched": True, "category": found.category, "ruleId": found.rule_id, "ruleScope": found.scope,
            "ruleRevision": found.revision}


def _authorize_cr(args, dossier):
    if args.inspect:
        # For the CR adapter: the validated action and its digest, without a lookup, a lock or a write.
        action = authority.require_cr_action(dossier, command=args.command, fingerprint=args.fingerprint)
        return {"ok": True, "category": dossier.category, "action": dossiers.normalize_action(action),
                "actionDigest": dossiers.action_digest(action)}
    result = authority.authorize_cr(
        args.repo, dossier, command=args.command, fingerprint=args.fingerprint, branch=args.branch,
        review_nonce=args.review_nonce, round_number=args.round, head=args.head, base=args.base)
    return {**_authorization(result), "actionDigest": dossiers.action_digest(dossier.action)}


def _authorization(result):
    return {"ok": True, "auditId": result.audit_id, "category": result.category, "ruleId": result.rule_id,
            "ruleScope": result.rule_scope, "ruleRevision": result.rule_revision, "riskLevel": result.risk_level,
            "deduplicated": result.deduplicated, "note": result.note}


def cmd_authorize(args):
    dossier = _load_dossier(args.file)
    if args.path == "cr":
        return _authorize_cr(args, dossier)
    return _authorization(authority.authorize_ungrouped(
        args.repo, dossier, dedupe_key=args.dedupe_key, group_id=args.group, target_ref=args.target_ref,
        expected_project_key=args.project_key))


def cmd_advance_subject(args):
    return advance_subject(context.resolve(args.repo), args.transition, args.worktree)


def cmd_advance_check(args):
    action = authority.check_advance(context.resolve(args.repo), args.audit_id)
    return {"ok": True, "auditId": args.audit_id, "transition": action["transition"], "worktree": action["worktree"]}


def cmd_rules_list(args):
    ctx = context.resolve(args.repo)
    rules = store.read_rules(ctx)
    return {"projectKey": ctx.project_key, "digest": rules.digest, "rules": rules.rows(ctx.project_key)}


def cmd_rules_revoke(args):
    result = store.revoke_rule(context.resolve(args.repo), args.category, args.scope, args.digest)
    return {"ok": True, "digest": result.rules.digest, "effective": result.effective}


def cmd_audit_list(args):
    page = audit.page(context.resolve(args.repo), limit=args.limit, offset=args.offset)
    if page.unreadable:
        print(f"t3-standing: {page.unreadable} damaged audit receipts were skipped", file=sys.stderr)
    return {"total": page.total, "receipts": page.receipts}


def cmd_audit_show(args):
    return audit.show(context.resolve(args.repo), args.audit_id)


def _shell_lines(args, result, code):
    """KEY=VALUE form of match and ungrouped authorize for t3-standing-lib.sh."""
    if args.name == "match":
        return [] if code else ["STANDING_MATCH=1", f"STANDING_RULE_SCOPE={result['ruleScope']}"]
    if code:
        return ["ALLOWED=0", "DECISION=manual-required", "REASON=" + " ".join(result["reason"].split())]
    return ["ACTIVE=0", "ALLOWED=1", "DECISION=standing-allow", f"RISK_LEVEL={result['riskLevel']}",
            f"STANDING_AUDIT_ID={result['auditId']}", f"STANDING_RULE_SCOPE={result['ruleScope']}",
            f"DEDUPLICATED={int(result['deduplicated'])}", f"STANDING_NOTE={result['note']}"]


def _count(raw):
    value = int(raw)
    if value < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return value


def _parser():
    parser = argparse.ArgumentParser(prog="t3-standing.py", allow_abbrev=False)
    commands = parser.add_subparsers(dest="name", required=True)

    def add(target, name, handler, **kwargs):
        item = target.add_parser(name, allow_abbrev=False, **kwargs)
        item.add_argument("--repo", default=".")
        item.set_defaults(handler=handler)
        return item

    item = add(commands, "match", cmd_match, help="read-only rule lookup; a match is not permission")
    item.add_argument("--category", required=True)
    item.add_argument("--project-key", help=argparse.SUPPRESS)
    item.add_argument("--shell", action="store_true", help=argparse.SUPPRESS)

    item = add(commands, "authorize", cmd_authorize, help="private to the engines")
    item.add_argument("--path", choices=("ungrouped", "cr"), required=True)
    item.add_argument("--file", required=True)
    for name in ("--dedupe-key", "--group", "--target-ref", "--project-key", "--command", "--fingerprint",
                 "--branch", "--review-nonce", "--head", "--base"):
        item.add_argument(name)
    item.add_argument("--round", type=_count)
    item.add_argument("--inspect", action="store_true")
    item.add_argument("--shell", action="store_true", help=argparse.SUPPRESS)

    item = add(commands, "advance-subject", cmd_advance_subject)
    item.add_argument("--transition", choices=tuple(TRANSITIONS), required=True)
    item.add_argument("--worktree", required=True)
    item = add(commands, "advance-check", cmd_advance_check)
    item.add_argument("--audit-id", required=True)

    rules = commands.add_parser("rules", allow_abbrev=False).add_subparsers(dest="action", required=True)
    add(rules, "list", cmd_rules_list)
    item = add(rules, "revoke", cmd_rules_revoke)
    item.add_argument("--scope", choices=store.SCOPES, required=True)
    item.add_argument("--category", required=True)
    item.add_argument("--digest", required=True)

    audits = commands.add_parser("audit", allow_abbrev=False).add_subparsers(dest="action", required=True)
    item = add(audits, "list", cmd_audit_list)
    item.add_argument("--limit", type=_count, default=50)
    item.add_argument("--offset", type=_count, default=0)
    add(audits, "show", cmd_audit_show).add_argument("--audit-id", required=True)
    return parser


_AUTHORIZE_ARGS = {
    "ungrouped": ({"dedupe_key"}, {"group", "target_ref", "project_key"}),
    "cr": ({"command", "fingerprint", "branch", "review_nonce", "round", "head", "base"}, set()),
    "inspect": ({"command", "fingerprint"}, set()),
}


def _check_authorize_args(parser, args):
    form = "inspect" if args.inspect else args.path
    if args.shell and args.path != "ungrouped":
        parser.error("--shell applies only to --path ungrouped")
    if args.inspect and args.path != "cr":
        parser.error("--inspect applies only to --path cr")
    required, optional = _AUTHORIZE_ARGS[form]
    given = {name for names in _AUTHORIZE_ARGS.values() for part in names for name in part
             if getattr(args, name) is not None}
    if required - given or given - required - optional:
        parser.error(f"--path {args.path} takes exactly: {', '.join(sorted(required | optional))}")
    if form == "ungrouped" and not 1 <= len(args.dedupe_key.strip()) <= len(args.dedupe_key) <= 256:
        parser.error("--dedupe-key must have 1 to 256 characters")


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    if args.name == "authorize":
        _check_authorize_args(parser, args)
    try:
        result, code = args.handler(args), 0
    except Refusal as exc:
        result, code = {**exc.fields, "reason": str(exc)}, 1
    except Exception as exc:  # Fail closed: whatever went wrong, the caller must fall back to asking the user.
        result, code = {"ok": False, "reason": str(exc) or type(exc).__name__}, 1
    if getattr(args, "shell", False):
        print("\n".join(_shell_lines(args, result, code)))
    else:
        print(json.dumps(result, ensure_ascii=False))
    return code


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
