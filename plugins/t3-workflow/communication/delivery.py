"""Transport state machine. Caller holds store.transaction for each operation."""
from pathlib import Path
from uuid import uuid4

from visualgate import contract, gate, waiver

from . import state
from .cards import message
from .contracts import digest, require, schema, validate

# Live stages from which recover() resumes without check_transition(), by running stage or execution path.
RECOVERABLE = {"standard": {"stage2-implementing", "stage2-calibrated", "completed"},
               "direct": {"stage2-implementing"}, 1: {"stage1-planning"},
               2: {"stage2-implementing", "stage2-calibrated"}, 3: {"stage3-cr-pr", "stage2-calibrated"}}
PRECEDING = {2: "stage1-planning", 3: "stage2-calibrated"}


def recoverable(record, stage):
    path = "standard" if "standard" in record else "direct" if record["direct"] and stage == 1 else stage
    return RECOVERABLE[path] - {None if path == "standard" else PRECEDING.get(stage)}


def expected_root(repo, workspace):
    if workspace == "worktree":
        return None
    require(isinstance(workspace, dict) and workspace.get("type") in ("existing_worktree", "root"),
            "use worktree or an explicit existing_worktree/root with worktreePath")
    path = Path(workspace["worktreePath"])
    require(path.is_absolute() and state.common(path) == state.common(repo), "wrong workspace")
    return str(path.resolve(strict=True))


def recover(record, stage, *, activating=False):
    root = record["worker"]
    head = state.git(root, "rev-parse", "HEAD")
    state.check_checkout(root, record, head)
    require(head == record["receivedHead"], "HEAD changed during hold")
    if stage == 1 and "EXISTS=0" in state.workflow(root, "path").splitlines():
        require(head == record["base"] and not record.get("activating"), "missing state")
        return head
    live, current = state.snapshot(root)
    require(live == head, "workspace changed during recovery")
    state.check_owner(root, record, current, recovering=True)
    require(not activating or current["stage"] in recoverable(record, stage),
            "visual_gate_stage: the live stage does not belong to the running stage")
    if current["stage"] == PRECEDING.get(stage):
        state.check_transition(record, stage)
        return head
    require(current["stage"] in recoverable(record, stage),
            "invalid Standard recovery" if "standard" in record else "wrong stage during recovery")
    return head


def check_plan(record, *, expected_plan_guard=None, legacy_confirmed=False):
    root = record["worker"]
    head, current = state.snapshot(root)
    state.check_checkout(root, record, head)
    state.check_owner(root, record, current, recovering=True)
    guard = record.get("planGuard")
    live_guard = state.plan_guard(root, current)
    if record.get("version") == 2:
        require(bool(guard) and bool(live_guard), "missing persisted or live planGuard")
        pk = record.get("pauseKind")
        require(pk == "plan-approval" or (pk is None and legacy_confirmed),
                "paused decision is not a plan-approval pause")
        if expected_plan_guard is not None:
            require(expected_plan_guard == guard, "expectedPlanGuard does not match paused planGuard")
    require(current["stage"] == "stage1-planning" and head == record["receivedHead"]
            and guard == live_guard,
            "plan changed while paused or no recorded plan")
    return head


def validate_launch_payload(repo, launch, *, expected_target_ref=None):
    """Single source of truth for local-v2 launch payload validation shared by submit() and start() (C4)."""
    require(isinstance(launch, dict), "launch payload must be a JSON object")
    meta = launch.get("meta")
    require(isinstance(meta, dict), "missing launch meta object")
    require(all(isinstance(meta.get(k), str) and meta[k].strip()
                for k in ("taskTitle", "baseRef", "targetBranch", "expectedBaseSha")),
            "missing task or branch")
    require(state.git(repo, "check-ref-format", "--branch", meta["targetBranch"]) == meta["targetBranch"],
            "invalid target branch")
    require(isinstance(launch.get("goal"), str) and launch["goal"].strip()
            and isinstance(launch.get("dirty"), str) and launch["dirty"].strip()
            and isinstance(launch.get("branch"), str) and launch["branch"]
            and launch["branch"] != meta["targetBranch"],
            "missing launch constraints or unsafe branch")
    evidence = meta.get("completionEvidence")
    require(meta["baseRef"] and isinstance(evidence, list) and evidence and
            all(isinstance(x, str) and x.strip() for x in evidence), "missing evidence or baseline")
    require(state.git(repo, "rev-parse", "--verify", "--end-of-options",
                      meta["baseRef"] + "^{commit}") == meta["expectedBaseSha"], "base moved")
    require(state.git(repo, "check-ref-format", "--branch", launch["branch"]) == launch["branch"],
            "invalid task branch")
    require(meta.get("workflowTier") in ("tdd", "single-track", "small-direct"), "invalid workflow")
    require(meta["workflowTier"] != "single-track" or (isinstance(meta.get("tddExemptReason"), str)
            and meta.get("tddExemptReason", "").strip()), "missing TDD exemption")
    require("taskThreadId" not in meta, "task thread is assigned only after launch")
    for key in ("uiMockupRef", "uiConstraints", "testCommand", "tddExemptReason"):
        require(isinstance(meta.get(key, ""), str), "invalid " + key)
    ids = meta.get("expectedTestIds", [])
    require(isinstance(ids, list) and all(isinstance(i, str) and i.strip() for i in ids),
            "invalid test IDs")
    for key in ("publishAuthorized", "implementationAuthorized", "hasTrellis"):
        require(type(meta.get(key)) is bool, "expected boolean " + key)
    direct = meta["workflowTier"] == "small-direct"
    require(not direct or meta["implementationAuthorized"], "direct requires authorization")
    require("workspace" in launch, "missing workspace")
    expected_root(repo, launch["workspace"])
    if expected_target_ref is not None:
        from .group_store import normalize_target_ref
        require(normalize_target_ref(meta["targetBranch"]) == expected_target_ref,
                "task targetBranch does not match project group targetRef")
    return meta


def start(repo, coordinator, task, launch, tier, record, *, group=None):
    meta = validate_launch_payload(repo, launch, expected_target_ref=group["targetRef"] if group is not None else None)
    state.identity(repo, meta, task, coordinator)
    direct = meta["workflowTier"] == "small-direct"
    record.update(version=2 if group is not None else 1, task=task, coordinator=coordinator, branch=launch["branch"],
                  scope=state.scope_hash(meta), authorized=meta["implementationAuthorized"],
                  base=meta["expectedBaseSha"], expectedRoot=expected_root(repo, launch["workspace"]),
                  keepContext=True, direct=direct, workflowTier=meta["workflowTier"], tier=tier, history=[], project=state.project_key(repo))
    if group is not None:
        record.update(groupId=group["groupId"], groupScopeId=group["groupScopeId"],
                      targetRef=group["targetRef"], writerRole="dispatcher")
        if group.get("stream"):
            record["stream"] = group["stream"]
        if group.get("prPrefix"):
            record["prPrefix"] = group["prPrefix"]
    return meta["expectedBaseSha"]


def selection_hash(actual):
    require(isinstance(actual, dict), "supply the observed modelSelection with --selection")
    options = actual.get("options")
    if options is None:
        options = {}
    if isinstance(options, list):
        pairs = {x["id"]: x["value"] for x in options}
        require(len(pairs) == len(options), "ambiguous model options")
        options = pairs
    require(isinstance(options, dict), "invalid model options")
    effort = {k: options[k] for k in ("reasoningEffort", "thought_level", "effort") if k in options}
    return digest(dict(instanceId=actual["instanceId"], model=actual["model"], options=effort))


def prepare(repo, record, *, coordinator, task, channel, stage, host, batch,
            config, selection, observed=None, tier=None,
            launch=None, retry=None, approve=False, resolution=None, fresh_context=False,
            group=None, authorized_by=None, legacy_plan_confirmed=False, command_id=None,
            activate=False, approval=None, admit=None):
    """`admit(record, command)` counts the checked request or leaves by an exception. Nothing outside `record` changes
    before it."""
    require(not fresh_context or (stage in (2, 3) and resolution is None and not approve),
            "fresh context requires a stage handoff")
    require(all(host) and batch, "missing environment, project or batch")
    require(not launch or not (approve or resolution), "unexpected initial card")
    if record and tier is not None and tier != record["tier"]:
        # A coordinator may withdraw the shortcut at a boundary, never add it
        # to a running task or rewrite a request already sent.
        require(record.get("routine") and tier == "high-risk" and not retry
                and not launch and not approve and resolution is None
                and record.get("event") == "stage.completed"
                and stage == record["command"]["stage"] + 1, "CR tier changed")
        record.update(routine=False, tier=tier)
    if launch is not None:
        require(not launch.get("routine") or (tier or record.get("tier")) in ("standard", "ui-light"),
                "routine review needs standard or ui-light CR")
        meta = launch["meta"]
        require(meta.get("modelConfig", config) == config, "launch does not match HOST batch")
        meta["modelConfig"] = config
    else:
        require(selection_hash(observed) == digest(selection), "idle HOST differs from panel batch")
    if record:
        require(digest(config["_routing"]) == record["routing"], "task scope or explicit pins changed")
    resolving, mark = resolution is not None, None
    if resolving:
        require(resolution.strip() and len(resolution) <= 3000, "invalid resolution")
    if record:
        require(host == record["host"] and coordinator == record["coordinator"] and
                task == record["task"], "wrong coordinator scope")
        previous = record["command"]
        if retry:
            require(retry == previous["request"] and not record.get("run") and
                    batch == record["batch"] and stage == previous["stage"] and
                    previous["channel"] == channel, "not an outstanding transport retry")
            cmd = previous
            if cmd["op"] == "task.start":
                require(launch and start(repo, coordinator, task, launch, record["tier"], {}, group=group) == cmd["head"],
                        "launch baseline changed")
            elif cmd["op"] == "stage.resume":
                state.check_transition(record, stage)
            elif cmd["op"] == "decision.resolved":
                if resolving:
                    recover(record, stage)
                else:
                    require(approve, "retry must repeat --approve-plan")
                    auth_guard = (record.get("authorizedBy") or {}).get("expectedPlanGuard")
                    eff_legacy = (
                        bool((record.get("authorizedBy") or {}).get("legacyConfirmed"))
                        or bool(legacy_plan_confirmed)
                    )
                    check_plan(record, expected_plan_guard=auth_guard, legacy_confirmed=eff_legacy)
        else:
            require(record.get("event"), "request in flight, reconcile before retry")
            if resolving:
                require(stage == previous["stage"] and
                        record["event"] in ("decision.required", "failed", "blocked"),
                        "resolution requires a held stage")
                head = recover(record, stage, activating=activate)
                waiver.approve(repo, record, resolution, group=group, command=command_id, **(approval or {}))
            elif approve:
                require(stage == previous["stage"] == 1 and not record["authorized"] and
                        record["event"] == "decision.required", "not awaiting planning approval")
                exp_pg = (authorized_by or {}).get("expectedPlanGuard")
                head = check_plan(record, expected_plan_guard=exp_pg, legacy_confirmed=legacy_plan_confirmed)
                record.update(authorized=True, activating=True)
            else:
                require(record["event"] == "stage.completed" and stage == previous["stage"] + 1,
                        "not eligible for a new stage")
                state.check_transition(record, stage)
                head = record["readyHead"]
            require(batch != record["batch"] and all(h["batch"] != batch for h in record["history"]),
                    "new stage needs a new batch")
            hist_entry = dict(request=previous["request"], run=record["run"],
                              receipt=record["receipt"], batch=record["batch"])
            if record.get("sidecarReceiptId"):
                hist_entry["sidecarReceiptId"] = record["sidecarReceiptId"]
            if record.get("receiptPayloadDigest"):
                hist_entry["payloadDigest"] = record["receiptPayloadDigest"]
            if isinstance(record.get("authorizedBy"), dict) and record["authorizedBy"].get("commandId"):
                hist_entry["authorizedCommandId"] = record["authorizedBy"]["commandId"]
            record["history"].append(hist_entry)
            for key in ("event", "run", "receipt", "sidecarReceiptId", "receiptPayloadDigest"):
                record.pop(key, None)
            if authorized_by is not None:
                record["authorizedBy"] = dict(authorized_by, legacyConfirmed=bool(legacy_plan_confirmed))
            else:
                record.pop("authorizedBy", None)
            mark = gate.activate_late if activate else gate.withdraw
            if activate:
                record.setdefault("visualGate", {"v": 1, "source": "late"})
    else:
        require(stage == 1 and launch and not approve and not retry and not resolving, "missing initial task")
        head = start(repo, coordinator, task, launch, tier, record, group=group)
        record["host"] = host
        record["routing"] = digest(config["_routing"])
        # A launch that was submitted before the upgrade has no version in its group entry and stays ungated.
        source = gate.launch_source(launch["meta"])
        entry = ((group or {}).get("commands") or {}).get(command_id) or {}
        if source and (group is None or entry.get("visualGateVersion") == 1):
            if group is None:  # group submit already checked it.
                contract.check_mockup(launch["meta"].get("uiMockupRef", ""))
            record["visualGate"] = {"v": 1, "source": source}
            if record["expectedRoot"]:
                def mark(record):
                    gate.write_marker(gate.git_dir(record["expectedRoot"]), record)
    if not retry:
        op = "decision.resolved" if approve or resolving else ("task.start" if stage == 1 else "stage.resume")
        cmd = dict(v=1, task=task, op=op, stage=stage, channel=channel, request=str(uuid4()),
                   head=head, tier=record["tier"])
    validate("command", cmd)
    require((launch is not None) == (cmd["op"] == "task.start"), "wrong launch card")
    render_ver = record.get("dispatchRenderVersion", 1) if retry else (3 if record.get("version") == 2 else 1)
    # Recorded per dispatch like the render version, so a retry repeats the text that was sent.
    facts_card = bool(record.get("standingFactsCard")) if retry else record.get("version") == 2
    bind_header = ""
    if render_ver >= 2 and record.get("groupId"):
        from policy.stop_guard import format_worker_bind_header
        bind_header = format_worker_bind_header(
            repo, group_id=record["groupId"], task_id=task, request_id=cmd["request"]
        )
    msg_text = message(cmd, launch, resolution, group_id=record.get("groupId"),
                       pr_prefix=record.get("prPrefix", ""), render_version=render_ver, standing_facts=facts_card,
                       visual=bool(record.get("visualGate")))
    if bind_header:
        msg_text = bind_header + "\n" + msg_text
    payload = dict(clientRequestId=cmd["request"], message=msg_text)
    if cmd["channel"] == "output":
        ev_schema = schema("event")
        if render_ver < 2 and isinstance(ev_schema.get("properties"), dict):
            ev_schema = dict(ev_schema, properties={k: v for k, v in ev_schema["properties"].items() if k != "decisionKind"})
        payload["outputSchema"] = ev_schema
    if cmd["op"] != "task.start":
        # Older dispatches always reset. Freeze the decision before sending so a
        # transport retry cannot silently alter which conversation is resumed.
        resume = cmd["op"] == "stage.resume"
        if retry:
            reset = record.get("freshContext", resume)
            require(not fresh_context or reset, "changed context on retry")
        else:
            reset = resume and (fresh_context or not record.get("keepContext")
                                or record["selection"] != digest(selection))
            record["freshContext"] = reset
        payload.update(threadId=record["thread"], mode="queue", freshContext=reset)
    else:
        payload["modelSelection"] = selection
    if retry:
        require(digest(selection) == record["selection"], "batch selection changed on retry")
        require(digest(payload) == record["payload"], "payload changed on retry")
    else:
        if admit:
            admit(record, cmd)
        if mark:
            mark(record)
        record.update(command=cmd, batch=batch, payload=digest(payload),
                      selection=digest(selection), dispatchRenderVersion=render_ver)
        if facts_card:
            record["standingFactsCard"] = True
    return payload


def bind(repo, record, *, host, request, thread, run, worker, observed):
    require(request == record["command"]["request"] and host == record["host"],
            "wrong request or host")
    if record["command"]["op"] == "task.start" or observed is not None:
        require(selection_hash(observed) == record["selection"], "launched HOST differs from panel batch")
    root = Path(worker).resolve(strict=True)
    require(thread and run and state.common(root) == state.common(repo), "wrong task workspace")
    state.check_checkout(root, record, "HEAD")
    require(thread == record.get("thread", thread) and str(root) == record.get("worker", str(root))
            and run == record.get("run", run) and not any(h["run"] == run for h in record["history"]),
            "conflicting run binding")
    record.update(thread=thread, run=run, worker=str(root))
    gate.bind_marker(record)
    return {"bound": True}


def apply_event_transition(record, event, *, publication=None):
    """Shared state transition & validation used by BOTH normal consume() and reconcile.py (I-32)."""
    cmd = record["command"]
    action = "hold"
    if event["event"] in ("stage.completed", "task.completed"):
        checked = {}
        state_obj = state.verify_success(record, event, out=checked)
        record.pop("activating", None)
        record.pop("pauseKind", None)
        if event["event"] == "stage.completed":
            record.update(guard=state.fingerprint(state_obj), readyHead=event["head"])
            action = "ready"
        else:
            if state_obj["taskMeta"]["publishAuthorized"]:
                expected = dict(url=state_obj["crState"]["prUrl"], head=event["head"],
                                remoteHead=event["head"], branch=record["branch"],
                                base=state_obj["taskMeta"]["targetBranch"])
                require(isinstance(publication, dict), "missing remote PR observation")
                tip = publication["targetHead"]
                require(state.git(record["worker"], "rev-parse", "--verify", "--end-of-options",
                                  tip + "^{commit}") == tip, "invalid target tip")
                state.git(record["worker"], "merge-base", "--is-ancestor", tip, event["head"])
                if not record["direct"]:
                    require(state_obj["crState"]["reviewedBaseSha"] == tip, "stale review base")
                require(publication == dict(expected, targetHead=tip), "mismatched remote PR observation")
                record["completedPublication"] = {"prUrl": expected["url"], "head": event["head"], **checked}
            else:
                require(publication is None, "unexpected remote delivery")
                record.pop("completedPublication", None)
            action = "delivered"
    elif event["event"] == "decision.required":
        offered = waiver.check_pause(event["options"])
        if record.get("visualGate"):
            record["visualGate"]["offered"] = offered
        if record.get("version") == 2:
            record.pop("planGuard", None)
            ev_dk = event.get("decisionKind")
            is_legacy_dispatch = int(record.get("dispatchRenderVersion", 1)) < 2
            if cmd["stage"] == 1 and not record["authorized"] and ev_dk == "plan-approval":
                root = record["worker"]
                require("EXISTS=1" in state.workflow(root, "path").splitlines(),
                        "plan-approval decision requires initialized workflow state")
                head, current = state.snapshot(root)
                require(head == event["head"], "decision does not match HEAD")
                guard = state.plan_guard(root, current)
                require(bool(guard), "plan-approval decision requires non-empty planGuard")
                record["planGuard"] = guard
                record["pauseKind"] = "plan-approval"
            elif cmd["stage"] == 1 and not record["authorized"] and ev_dk is None and is_legacy_dispatch:
                # Pre-upgrade grouped Stage 1 dispatch (dispatchRenderVersion < 2) predates decisionKind (C25):
                # preserve legacy planGuard with pauseKind=None so plan.approve requires matching expectedPlanGuard.
                record.pop("pauseKind", None)
                root = record["worker"]
                if "EXISTS=1" in state.workflow(root, "path").splitlines():
                    head, current = state.snapshot(root)
                    require(head == event["head"], "decision does not match HEAD")
                    guard = state.plan_guard(root, current)
                    if guard:
                        record["planGuard"] = guard
            else:
                record["pauseKind"] = "product-decision"
        elif cmd["stage"] == 1 and not record["authorized"]:
            # Preserved non-group v1 behavior (test_flow.py:304-329).
            record.pop("planGuard", None)
            root = record["worker"]
            if "EXISTS=1" in state.workflow(root, "path").splitlines():
                head, current = state.snapshot(root)
                require(head == event["head"], "decision does not match HEAD")
                guard = state.plan_guard(root, current)
                if guard:
                    record["planGuard"] = guard
    elif event["event"] in ("blocked", "failed"):
        record.pop("pauseKind", None)
    return action


def consume(record, event, *, host, thread, run, channel, idle, status, publication=None, repo=None):
    require(host == record["host"] and thread == record.get("thread") and run and idle
            and status == "completed", "unbound, busy or non-completed run")
    token = digest([run, channel, event])
    p_dig = None
    sidecar_rid = None
    if repo is not None and record.get("groupId"):
        from .continuation import canonical_payload_digest, resolve_normal_result_receipt_id
        p_dig = canonical_payload_digest(event)
        sidecar_rid = resolve_normal_result_receipt_id(
            repo, record["groupId"], record["task"], event["request"], p_dig, record,
        )
    if any(
        h.get("run") == run and (
            h.get("receipt") == token
            or (sidecar_rid and h.get("sidecarReceiptId") == sidecar_rid and h.get("payloadDigest") in (None, p_dig))
            or (p_dig and h.get("payloadDigest") == p_dig and h.get("request") == event.get("request"))
        )
        for h in record["history"]
    ):
        return {"action": "duplicate"}
    cmd = record["command"]
    require(run == record.get("run") and channel == cmd["channel"] and
            all(event[k] == cmd[k] for k in ("task", "request", "stage")), "stale result")
    if record.get("receipt"):
        same_via_reconcile = (
            p_dig is not None
            and record.get("receiptPayloadDigest") == p_dig
            and (record.get("receipt") == sidecar_rid or record.get("sidecarReceiptId") == sidecar_rid)
        )
        require(token == record["receipt"] or same_via_reconcile, "conflicting receipt")
        # Backfill sidecarReceiptId & receiptPayloadDigest on pre-upgrade duplicate replay (C5).
        if sidecar_rid is not None and not record.get("sidecarReceiptId"):
            record["sidecarReceiptId"] = sidecar_rid
        if p_dig is not None and not record.get("receiptPayloadDigest"):
            record["receiptPayloadDigest"] = p_dig
        return {"action": "duplicate"}
    if repo is not None and record.get("groupId"):
        from .continuation import assert_no_receipt_conflict, compute_logical_key, is_receipt_rejected
        require(
            not is_receipt_rejected(record, receipt_id=sidecar_rid, payload_digest=p_dig),
            f"receipt {sidecar_rid} was explicitly rejected via reconcile.confirm",
        )
        lkey = compute_logical_key(
            record.get("groupScopeId", ""), record["task"], cmd["request"],
            record.get("run") or "", "", event["event"], event["head"],
        )
        assert_no_receipt_conflict(
            repo, group_id=record["groupId"], task_id=record["task"], request_id=cmd["request"],
            logical_key=lkey, payload_digest=p_dig,
            prior_receipt="", observed_run_id=run, record=record,
        )
    action = apply_event_transition(record, event, publication=publication)
    record.update(event=event["event"], receivedHead=event["head"], receipt=token)
    if sidecar_rid is not None:
        record["sidecarReceiptId"] = sidecar_rid
    if p_dig is not None:
        record["receiptPayloadDigest"] = p_dig
    res = dict(action=action, stage=cmd["stage"], head=event["head"])
    if record.get("version") == 2:
        res["receiptId"] = sidecar_rid or token
        res["receiptToken"] = token
        if record.get("pauseKind"):
            res["pauseKind"] = record["pauseKind"]
        if record.get("planGuard"):
            res["planGuard"] = record["planGuard"]
    return res
