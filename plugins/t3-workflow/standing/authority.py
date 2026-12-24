"""The single authority that matches standing rules and authorizes one typed action (SR-I-1).

match() is read-only and is never permission. Authorization happens in ReleaseGuard.authorize(), under the
exclusive rules lock, by making an audit receipt durable. Git and evaluator work must be finished before that.
"""
from contextlib import ExitStack, contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass
import json
import os
import subprocess

from communication import store as flow_store
from communication.contracts import ROOT, require
from communication.group_store import now_iso

from . import context, registry, store
from .dossier import Refused, action_digest, normalize_action, select_action
from .location import MissingLocation, open_directory
from .workflow_subject import advance_subject

RISK_LEVELS = ("low", "medium", "high")
_SCOPE_LABELS = {"project": "项目", "global": "全局"}


@dataclass(frozen=True)
class Authorization:
    audit_id: str
    category: str
    rule_id: str
    rule_scope: str
    rule_revision: int
    risk_level: object      # "low", "medium", "high" or None; the original level when deduplicated
    deduplicated: bool

    @property
    def note(self):
        return note(self.category, self.rule_scope, self.audit_id)


def note(category, scope, audit_id):
    """The one-line note for the user. Needs no store, so a committed permit can always produce it."""
    return f"已按{_SCOPE_LABELS[scope]}长期授权采用推荐方案（{registry.label(category)}，记录 {audit_id}）"


def match(ctx, category):
    """Return the live store.Match, or None. Never writes. Raises when the store is unsafe or damaged."""
    return store.read_rules(ctx).effective(ctx.project_key, category)


def require_match(ctx, category):
    found = match(ctx, category)
    if not found:
        raise Refused(f"no standing rule for {category[:64]!r}")
    return found


def evaluate_risk(dossier):
    """Ask the existing evaluator, through its stateless operation, for the risk level of the dossier's facts."""
    script = ROOT / "scripts/t3-autonomous-state.sh"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    proc = subprocess.run(["bash", str(script), "evaluate-facts"], input=json.dumps(dossier.evaluator_payload()),
                          capture_output=True, text=True, timeout=30, env=env)
    lines = proc.stdout.splitlines()
    level = lines[0].partition("=")[2] if len(lines) == 1 and lines[0].startswith("RISK_LEVEL=") else ""
    if proc.returncode or level not in RISK_LEVELS:
        raise Refused("the risk evaluator rejected the dossier facts")
    return level


def _require_risk(category, level):
    if category in registry.LOW_RISK_ONLY and level != "low":
        raise Refused(f"{category} needs a computed risk level of low")


def _receipt(ctx, dossier, path, identity, risk_level, rule):
    action, data = dossier.action, dossier.data
    copied = ("category", "threadId", "threadLink", "summary", "availableOptions", "recommendedChoice",
              "rationale", "evidence", "effects")
    return {
        **{key: data[key] for key in copied},
        "schemaVersion": 1, "auditId": store.audit_id(path, identity), "at": now_iso(),
        "projectKey": ctx.project_key, "path": path, "identity": identity, "kind": action["kind"],
        "action": action, "actionSource": "agent-declared" if action["kind"] == "choice" else "engine-checked",
        "riskLevel": risk_level,
        "rule": {"ruleId": rule.rule_id, "scope": rule.scope, "revision": rule.revision},
    }


def _same_operation(old, new):
    def labels(receipt):
        return [option["label"] for option in receipt["availableOptions"]]
    return (all(old[key] == new[key] for key in ("projectKey", "category", "recommendedChoice", "rule"))
            and normalize_action(old["action"]) == normalize_action(new["action"]) and labels(old) == labels(new))


class ReleaseGuard:
    """Holds the task and rules locks until the caller has committed. Create it with release_guard()."""

    def __init__(self, ctx, held):
        self._ctx, self._held, self._rules_dir = ctx, held, None

    def hold_task(self, group_scope_id, task_id):
        """Take the task's exclusive lock and return a copy of its flow record.

        No receipt of this task can be published until the guard exits. Take it before authorize().
        """
        record = self._held.enter_context(flow_store.transaction(self._ctx.repo, group_scope_id, task_id))
        return deepcopy(record)

    def authorize(self, dossier, *, path, identity, risk_level, kinds):
        """Match the live rule, then publish or reuse the receipt and make it durable. No subprocess runs here.

        Raises Refused when the decision must go to the user. Other ValueErrors and OSErrors mean that a lock was
        busy or the store is unsafe or damaged, so nothing was decided.
        """
        action = select_action(dossier, kinds)
        _require_risk(dossier.category, risk_level)
        store.check_audit_destination(self._ctx)
        if self._rules_dir is None:
            try:
                self._rules_dir = self._held.enter_context(store.rules_lock(self._ctx))
            except MissingLocation:
                raise Refused("no standing rule exists") from None
        rule = store.load_rules(self._rules_dir).effective(self._ctx.project_key, dossier.category)
        if not rule:
            raise Refused(f"no standing rule for {dossier.category}")
        receipt = _receipt(self._ctx, dossier, path, identity, risk_level, rule)
        with open_directory(self._ctx, self._ctx.project_key, store.AUDIT_DIR, create=True) as directory:
            existing = store.load_receipt(directory, receipt["auditId"])
            if existing is None:
                store.publish_receipt(directory, receipt)
            elif not _same_operation(existing, receipt):
                raise Refused("this operation already has a receipt for a different decision or rule")
            # Reuse needs the barrier too: a receipt left by an interrupted process may not be durable (SR-I-4).
            directory.sync_to_root()
            if action["kind"] == "workflow.advance":
                # The approval is used later, by other processes. They must not act on an interrupted one (SR-I-4).
                store.confirm_receipt(directory, receipt["auditId"])
        used = existing or receipt
        return Authorization(receipt["auditId"], dossier.category, rule.rule_id, rule.scope, rule.revision,
                             used["riskLevel"], existing is not None)


@contextmanager
def release_guard(ctx):
    """Enter inside the session slot lock and outside the group transaction.

    The group transaction then commits and releases its lock first; the rules lock and the task lock follow.
    """
    with ExitStack() as held:
        yield ReleaseGuard(ctx, held)


def _prepare(ctx, dossier, kinds):
    """Everything that can refuse before a lock or a new file: eligibility, a live rule and the risk level."""
    action = select_action(dossier, kinds)
    require_match(ctx, dossier.category)
    risk_level = evaluate_risk(dossier)
    _require_risk(dossier.category, risk_level)
    return action, risk_level


def authorize_ungrouped(repo, dossier, *, dedupe_key, group_id=None, target_ref=None, expected_project_key=None):
    """Authorize a local choice or an ungrouped workflow advance. Raises ValueError or OSError on refusal."""
    kinds = ("choice", "workflow.advance")
    select_action(dossier, kinds)
    ctx = context.resolve(repo, expected_project_key=expected_project_key)
    action, risk_level = _prepare(ctx, dossier, kinds)
    advance, git_dirs = action["kind"] == "workflow.advance", ()
    if advance:
        require(advance_subject(ctx, action["transition"], action["worktree"]) == action,
                "the workflow changed since this action was prepared")
        git_dirs = (context.git_dir_of(action["worktree"]),)
    identity = {"projectKey": ctx.project_key, "threadId": dossier.thread_id, "dedupeKey": dedupe_key}
    with context.project_enable(ctx):
        group = context.require_inactive_owner(ctx, group_id=group_id, target_ref=target_ref, git_dirs=git_dirs)
        require(group is None or (not advance and dossier.category in registry.CR_CATEGORIES),
                "this decision belongs to the project group; submit it as a group command")
        alone = context.outside_every_group(ctx, thread_id=dossier.thread_id, worktree=action["worktree"],
                                            target_ref=action["targetRef"]) if advance else nullcontext()
        with alone, release_guard(ctx) as guard:
            return guard.authorize(dossier, path="ungrouped", identity=identity, risk_level=risk_level, kinds=kinds)


def require_cr_action(dossier, *, command, fingerprint):
    """Return the recommended CR action after checking that it is this command for this fingerprint."""
    action = select_action(dossier, ("cr.command",))
    require(action["command"] == command, "the recommended option runs a different command")
    require(action["fingerprint"] == fingerprint, "the recommended option names a different fingerprint")
    return action


def authorize_cr(repo, dossier, *, command, fingerprint, branch, review_nonce, round_number, head, base):
    """Authorize one CR command. The CR engine has already validated it against its pending state."""
    action = require_cr_action(dossier, command=command, fingerprint=fingerprint)
    ctx = context.resolve(repo)
    _action, risk_level = _prepare(ctx, dossier, ("cr.command",))
    identity = {"projectKey": ctx.project_key, "branch": branch, "reviewNonce": review_nonce,
                "round": round_number, "head": head, "base": base, "actionDigest": action_digest(action)}
    with context.project_enable(ctx):
        context.require_inactive_owner(ctx)
        with release_guard(ctx) as guard:
            return guard.authorize(dossier, path="cr", identity=identity, risk_level=risk_level,
                                   kinds=("cr.command",))


def check_advance(ctx, audit_id):
    """Raise ValueError unless the task still is exactly what this workflow receipt approved."""
    receipt = store.read_receipt(ctx, audit_id)
    require(receipt is not None, "unknown audit ID")
    require(receipt["kind"] == "workflow.advance", "this receipt does not approve a workflow step")
    require(store.is_confirmed(ctx, audit_id), "this authorization did not finish; run it again")
    action = receipt["action"]
    require(advance_subject(ctx, action["transition"], action["worktree"]) == action,
            "the task changed after it was approved")
    return action
