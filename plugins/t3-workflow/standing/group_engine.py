"""Admit and permit standing group commands (design 5.5). group_store and group_commands call in here.

Lock order: session slot, group, task, rules. The release guard sits between the session slot and the group, so the
task and rules locks are released only after the group record has committed (SR-I-2, SR-I-5).
"""
from contextlib import contextmanager

from communication.contracts import digest, encode, require
from communication.group_store import (
    RECOVERABLE_COMMAND_STATUSES, STANDING_BASIS, group_transaction, load_verified_frozen_command, now_iso,
    refuse_settled_hold, require_active_dispatcher, transfer_permit,
)

from . import authority, context
from .dossier import DossierError, Refused, parse, select_action
from .worker_facts import load_decision_facts, needs

KINDS = ("group.command",)
# op: (pause kind, what the worker said its recommended option does)
DECISION_OPS = {"plan.approve": ("plan-approval", "approve-plan"), "task.resolve": ("product-decision", "other")}
# The decision goes to the user. Any other error decided nothing, so the command stays claimed.
_REJECTS = (Refused, DossierError, context.OwnerActive)


def checked_dossier(envelope):
    """Parse the envelope's dossier and prove that the envelope runs exactly its recommended action."""
    dossier = parse(encode(envelope.get("decision")).encode("utf-8", "surrogatepass"))
    action = select_action(dossier, KINDS)
    needs(digest([envelope["command"], envelope["payload"]]) == digest([action["command"], action["payload"]]),
          "the command is not the dossier's recommended action")
    return dossier


def stored_decision_matches(repo, record, decision, dossier):
    """Raise Refused unless the worker's own statement, the stored decision and the dossier agree."""
    command = dossier.action["command"]
    facts = load_decision_facts(repo, record, decision)
    needs(not facts.effects, "the worker listed an effect that always needs the user")
    needs(facts.category == dossier.category, "the worker stated a different category")
    needs(decision["options"] == dossier.labels and facts.selected == dossier.data["recommendedChoice"],
          "the dossier's options differ from the stored decision")
    needs((facts.pause_kind, facts.action) == DECISION_OPS[command["op"]],
          f"the recommended option cannot be run by {command['op']}")
    needs(command.get("expectedPlanGuard") in (None, record.get("planGuard")), "the plan differs from the paused one")
    if command["op"] == "task.resolve":
        needs(command["choice"] == facts.selected, "the command's choice is not the recommended option")
    else:
        needs(command["expectedHeadSha"] == record.get("receivedHead"), "the commit differs from the paused one")


def _check_decision(repo, group, guard, dossier):
    command = dossier.action["command"]
    if command["op"] not in DECISION_OPS:
        return
    decision = (group.get("decisions") or {}).get(command["decisionId"])
    needs(decision and decision.get("status") == "open" and decision.get("taskId") == command["taskId"],
          "the decision is missing, closed or belongs to another task")
    task = (group.get("tasks") or {}).get(command["taskId"]) or {}
    needs(task.get("transportMode") == "local-v2", "only a local task has verifiable worker receipts")
    record = guard.hold_task(group["groupScopeId"], command["taskId"])
    stored_decision_matches(repo, record, decision, dossier)


@contextmanager
def submission(repo, envelope):
    """Enter outside the group transaction. Yields check(group), which holds the task until after the commit."""
    dossier = checked_dossier(envelope)
    ctx = context.resolve(repo)
    with authority.release_guard(ctx) as guard:
        yield lambda group: _check_decision(repo, group, guard, dossier)


def _granted(cmd, dossier, *, idempotent):
    permit = cmd["standingPermit"]
    return {"permitted": True, "idempotent": idempotent, "status": "permit_committed", "commandId": cmd["commandId"],
            "permitEpoch": permit["epoch"], "auditId": permit["auditId"], "ruleScope": permit["ruleScope"],
            "category": dossier.category}


def _earlier_answer(cmd, frozen, epoch):
    """The answer that this command already has, or None. Reads nothing but the group record and frozen command."""
    if cmd["status"] == "rejected":
        return _refusal(cmd)
    if not cmd.get("standingPermit"):
        return None
    dossier = checked_dossier(frozen)
    require(cmd["status"] in RECOVERABLE_COMMAND_STATUSES, f"command is already {cmd['status']}")
    require(cmd.get("claimedEpoch") == epoch, "re-claim command in current epoch before permit recovery")
    transfer_permit(cmd, epoch)
    return _granted(cmd, dossier, idempotent=True)


def _refusal(cmd):
    return {"permitted": False, "status": "rejected", "commandId": cmd["commandId"],
            "reason": cmd.get("rejectedReason") or cmd.get("error") or "the command was rejected"}


def _evaluated(frozen):
    """Run the evaluator for this frozen command. A refusal is returned, because only the lock holder may reject."""
    try:
        return authority.evaluate_risk(checked_dossier(frozen)), None
    except (Refused, DossierError) as exc:
        return None, exc


def permit(repo, existing, *, command_id, dispatcher_thread, epoch, session_id=None):
    """Commit a standing permit, return the committed one, or reject the command. existing is the group record."""
    require(session_id is None, "a standing command takes no --session")
    group_id, target_ref, entry = existing["groupId"], existing["targetRef"], existing["commands"][command_id]

    def transaction():
        return group_transaction(repo, target_ref, stream=existing.get("stream"), write=True)

    def load(group):
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        cmd = (group.get("commands") or {}).get(command_id)
        require(cmd is not None and cmd.get("authBasis") == STANDING_BASIS, "unknown standing command")
        refuse_settled_hold(group, cmd)
        return cmd, load_verified_frozen_command(repo, group_id, command_id, cmd["digest"])

    if entry.get("standingPermit") or entry["status"] == "rejected":
        # Works even when the state root has become unsafe or another process holds the later locks (SR-I-5).
        with transaction() as group:
            cmd, frozen = load(group)
            return _earlier_answer(cmd, frozen, epoch)
    ctx = context.resolve(repo)
    risk_level, refusal = _evaluated(load_verified_frozen_command(repo, group_id, command_id, entry["digest"]))
    with context.session_slot_lock(ctx, group_id, target_ref), authority.release_guard(ctx) as guard, \
            transaction() as group:
        cmd, frozen = load(group)
        earlier = _earlier_answer(cmd, frozen, epoch)
        if earlier:
            return earlier
        require(cmd["status"] == "claimed" and cmd.get("claimedEpoch") == epoch,
                "command must be claimed in current epoch before permit")
        require(cmd["digest"] == entry["digest"], "the command changed while it was evaluated")
        try:
            context.require_group_slot_inactive(ctx, group_id, target_ref)
            if refusal:
                raise refusal
            dossier = checked_dossier(frozen)
            _check_decision(repo, group, guard, dossier)
            identity = {"groupId": group_id, "targetRef": target_ref, "commandId": command_id,
                        "commandDigest": cmd["digest"]}
            granted = guard.authorize(dossier, path="group", identity=identity, risk_level=risk_level, kinds=KINDS)
        except _REJECTS as exc:
            cmd.update(status="rejected", rejectedReason=str(exc), rejectedAt=now_iso())
            return _refusal(cmd)
        cmd.update(status="permit_committed", standingPermit={
            "committedAt": now_iso(), "epoch": epoch, "auditId": granted.audit_id, "ruleId": granted.rule_id,
            "ruleScope": granted.rule_scope, "ruleRevision": granted.rule_revision})
        return _granted(cmd, dossier, idempotent=False)
