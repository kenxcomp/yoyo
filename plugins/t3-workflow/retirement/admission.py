"""The commands that change nothing in the workflow: scope, evidence, preflight, confirmation and status."""
from uuid import uuid4

from . import evidence, ledger as ledgers, messages, plan as plans, scope as ownership
from .facts import Local, Unit


def _ledger(local):
    """The ledger for reading. A damaged one offers no proof and stops only `confirm` and `next`."""
    try:
        return ledgers.load(local.common, local.thread) if local.common else None
    except ledgers.Damaged:
        return None


def scope(cwd, thread):
    local = Local(cwd, thread)
    found = local.scope
    known = found.status != "refused"
    return {
        "status": found.status, "threadId": thread, "reasons": found.reasons,
        "collection": evidence.new_collection(thread) if known else None,
        "owned": {
            "groups": [{"groupId": g["groupId"], "status": g.get("status", "active")} for g in found.groups],
            "workers": [{"threadId": w.key[1], "environmentId": w.key[0], "tasks": [i.name for i in w.items],
                         "worktree": w.worktree} for _key, w in sorted(found.workers.items())],
            "dispatchers": [{"threadId": d.thread, "groupId": d.group_id, "active": d.active}
                            for d in found.dispatchers]},
        "unproven": found.unproven, "requests": local.requests(_ledger(local))}


def freshness(ledger):
    if not ledger:
        return {}
    step = ledger["outstanding"]
    return {"used": ledger["usedCollections"], "after": step and step["issuedAt"]}


def collect(cwd, thread, directory):
    local = Local(cwd, thread)
    if local.scope.status == "refused":
        return {"collection": None, "written": [], "missing": []}
    ledger = _ledger(local)
    return evidence.collect(directory, local.requests(ledger), thread, local.origin, **freshness(ledger))


def load_unit(local, directory, command, ledger, **limits):
    found = evidence.load(directory, local.requests(ledger), command, local.thread, local.origin, **limits)
    return Unit(local, found, ledger["proofs"] if ledger else {})


def run_preflight(cwd, thread, directory, acceptances):
    local = Local(cwd, thread)
    if local.scope.status == "refused":
        return {"verdict": "refused", "reasons": local.scope.reasons, "digest": None, "code": None, "blockers": [],
                "accepted": [], "mustInclude": [],
                "dryRun": {"threads": [], "actions": [], "stays": [], "notChecked": ["other_repositories"]}}
    return plans.Plan(load_unit(local, directory, "preflight", _ledger(local)), acceptances).report()


def _confirmation_problem(unit, plan, wanted):
    codes = [row["code"] for row in plan.blockers if row["code"].startswith("evidence_")]
    codes += [code for code, _request, _text in unit.evidence.problems]
    if codes:
        return list(dict.fromkeys(codes))
    if not plan.clean:
        return ["not_clean"]
    return [] if plan.digest == wanted else ["plan_changed"]


def confirm(cwd, thread, wanted, directory, acceptances):
    def refused(*reasons):
        return {"confirmed": False, "reasons": list(reasons), "confirmationId": None, "digest": None}

    local = Local(cwd, thread)
    if local.scope.status == "refused":
        return refused("not_clean")
    try:
        stored = ledgers.load(local.common, thread)
    except ledgers.Damaged:
        return refused("ledger_damaged")
    if ledgers.is_active(stored) and stored["outstanding"]:
        return refused("run_outstanding")
    unit = load_unit(local, directory, "confirm", stored)
    plan = plans.Plan(unit, acceptances)
    problem = _confirmation_problem(unit, plan, wanted)
    if problem:
        return refused(*problem)
    own = unit.coordinator
    item, reason = messages.confirmation(unit.evidence.get("messages", thread), plan.code,
                                         own["activeRunId"] or own["latestRunId"], stored and stored["usedMessage"])
    reason = reason or messages.display_failure(unit.evidence.get("messages", thread), item, plan.code,
                                                plan.must_include)
    if reason:
        return refused(reason)
    data = ledgers.new(local.common, thread, stored)
    data["usedMessage"] = item["position"]
    data["confirmation"] = {"id": uuid4().hex, "digest": plan.digest, "phase": "A", "messageId": item["messageId"],
                            "runId": item["runId"], "confirmedAt": evidence.iso(evidence.now())}
    data["plan"] = {
        "facts": plan.facts, "accepted": plan.decision.names, "retained": sorted(plan.decision.retained),
        "stays": plan.stays,
        "links": {ownership.subject((row["environmentId"], row["threadId"])): row["link"]
                  for row in plan.threads}}
    try:
        ledgers.save(local.common, thread, data, expected=data["revision"])
    except ledgers.Conflict:
        return refused("run_outstanding")
    return {"confirmed": True, "reasons": [], "confirmationId": data["confirmation"]["id"], "digest": plan.digest}


def status(cwd, thread):
    return ledgers.status(Local(cwd, thread).common, thread)
