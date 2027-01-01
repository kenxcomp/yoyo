"""The commands that change nothing in the workflow: scope, evidence, preflight, confirmation and status."""
from uuid import uuid4

from cleanup_targets import choice

from . import evidence, ledger as ledgers, listings, messages, plan as plans, scope as ownership, targets
from .facts import Local, Unit, keeps_wide_listing


def _ledger(local):
    """The ledger for reading. A damaged one offers no proof and stops only `confirm` and `next`."""
    try:
        return ledgers.load(local.common, local.thread) if local.common else None
    except ledgers.Damaged:
        return None


def _open(cwd, thread, option):
    """(the unit, its targets or None, the code of a refused choice). A refused choice refuses the whole unit."""
    local = Local(cwd, thread)
    if option is None or local.scope.status == "refused":
        return local, None, None
    try:
        return local, targets.Selection(option, local), None
    except choice.Refused as exc:
        local.scope = ownership.Scope(thread, status="refused", reasons=[exc.code], repository=local.scope.repository)
        return local, None, exc.code


def scope(cwd, thread, option=None):
    """`option` is a `targets.Option` for a cleanup that also deletes worktrees and branches of the Workers."""
    local, selection, _code = _open(cwd, thread, option)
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
        "unproven": found.unproven,
        "requests": local.requests(_ledger(local)) + (selection.requests() if selection else [])}


def freshness(ledger):
    if not ledger:
        return {}
    step = ledger["outstanding"]
    return {"used": ledger["usedCollections"], "after": step and step["issuedAt"]}


def collect(cwd, thread, directory, option=None):
    local, selection, _code = _open(cwd, thread, option)
    if local.scope.status == "refused":
        return {"collection": None, "written": [], "missing": []}
    ledger = _ledger(local)
    found = evidence.collect(directory, local.requests(ledger), thread, local.origin,
                             fixed_totals=keeps_wide_listing(ledger), **freshness(ledger))
    if selection:
        more = selection.collect(directory)
        found.update({name: found[name] + more[name] for name in ("written", "missing")})
    return found


def load_unit(local, directory, command, ledger, **limits):
    found = evidence.load(directory, local.requests(ledger), command, local.thread, local.origin,
                          fixed_totals=keeps_wide_listing(ledger), **limits)
    return Unit(local, found, ledger["proofs"] if ledger else {})


def run_preflight(cwd, thread, directory, acceptances, option=None):
    local, selection, _code = _open(cwd, thread, option)
    if local.scope.status == "refused":
        return {"verdict": "refused", "reasons": local.scope.reasons, "digest": None, "code": None, "blockers": [],
                "accepted": [], "mustInclude": [],
                "dryRun": {"threads": [], "actions": [], "stays": [], "notChecked": ["other_repositories"],
                           **({"targets": []} if option else {})},
                **({"evidenceNeeded": []} if option else {})}
    return plans.Plan(load_unit(local, directory, "preflight", _ledger(local)), acceptances,
                      selection and selection.planner(directory)).report()


def _confirmation_problem(unit, plan, wanted):
    codes = [row["code"] for row in plan.blockers if row["code"].startswith("evidence_")]
    codes += [code for code, _request, _text in unit.evidence.problems]
    if codes:
        return list(dict.fromkeys(codes))
    if not plan.clean:
        return ["not_clean"]
    return [] if plan.digest == wanted else ["plan_changed"]


def confirm(cwd, thread, wanted, directory, acceptances, option=None):
    def refused(*reasons):
        return {"confirmed": False, "reasons": list(reasons), "confirmationId": None, "digest": None}

    local, selection, code = _open(cwd, thread, option)
    if local.scope.status == "refused":
        return refused(code or "not_clean")
    try:
        stored = ledgers.load(local.common, thread)
    except ledgers.Damaged:
        return refused("ledger_damaged")
    if ledgers.is_active(stored) and stored["outstanding"]:
        return refused("run_outstanding")
    unit = load_unit(local, directory, "confirm", stored)
    plan = plans.Plan(unit, acceptances, selection and selection.planner(directory))
    problem = _confirmation_problem(unit, plan, wanted)
    if problem:
        return refused(*problem)
    own = unit.coordinator
    read = unit.evidence.get("messages", thread).after(stored and stored["usedMessage"])
    item, reason = messages.consent(read, plan.code, plan.must_include, own["activeRunId"] or own["latestRunId"])
    if reason:
        return refused(reason)
    data = ledgers.new(local.common, thread, stored)
    data["usedMessage"] = item["position"]
    data["confirmation"] = {"id": uuid4().hex, "digest": plan.digest, "phase": "A", "messageId": item["messageId"],
                            "runId": item["runId"], "confirmedAt": evidence.iso(evidence.now())}
    data["plan"] = {
        # The Dry-Run named these limits. `keeps_wide_listing` needs to know it.
        "disclosed": [listings.IDLE_CHILDREN],
        "facts": plan.facts, "accepted": plans.without_receipts(plan.decision.names),
        "retained": sorted(plan.decision.retained),
        "open": [step.action for step in plan.steps], "stays": plan.stays,
        "links": {ownership.subject((row["environmentId"], row["threadId"])): row["link"]
                  for row in plan.threads},
        **({"targets": plan.targets.stored} if plan.targets else {})}
    try:
        ledgers.save(local.common, thread, data, expected=data["revision"])
    except ledgers.Conflict:
        return refused("run_outstanding")
    return {"confirmed": True, "reasons": [], "confirmationId": data["confirmation"]["id"], "digest": plan.digest}


def status(cwd, thread):
    return ledgers.status(Local(cwd, thread).common, thread)
