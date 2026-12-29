"""Project-group command gate, outbox reconciliation, Autonomous permit/merge gates, and dual-track write fence."""
from contextlib import nullcontext
from uuid import uuid4

from .contracts import digest, encode, require, validate
from .group_receipts import (
    authoritative_task_binding,
    bind_cleanup_run,
    check_flow_write_fence,
    freeze_cleanup_intent,
    load_standard_evidence,
    read_result_sidecar,
    set_remote_task_state,
    settle_cleanup,
    standard_evidence_path,
    standard_evidence_transaction,
    write_cleanup_receipt,
    write_result_sidecar,
)
from .group_store import (
    OPEN_COMMAND_STATUSES, RECOVERABLE_COMMAND_STATUSES, SETTLED_HOLD, STANDING_BASIS, TERMINAL_COMMAND_STATUSES,
    VALID_TRANSPORT_MODES, authorize_command, autonomous_group_paths,
    autonomous_project_key, command_file_path, command_matches_convergence_targets,
    enqueue_refresh_outbox, ensure_queued_command_wakes, extract_convergence_targets,
    file_lock, find_group, format_delivery,
    group_transaction, is_pending_outbox, is_settled_hold, load_verified_frozen_command,
    make_command_wake_outbox, normalize_target_ref, normalize_worktree_path,
    now_iso, publish_immutable_json, read_private_json, rebind_lead_outbox,
    refresh_threshold, refuse_settled_hold, require_active_dispatcher, require_active_group,
    transfer_permit, upsert_or_transition_decision,
)

__all__ = [
    "autonomous_group_paths", "autonomous_project_key", "bind_cleanup_run",
    "check_flow_write_fence", "claim", "complete", "freeze_cleanup_intent",
    "load_standard_evidence", "notify", "pending_deliveries", "permit",
    "read_result_sidecar", "set_remote_task_state", "settle_cleanup",
    "standard_evidence_path", "standard_evidence_transaction", "submit", "submit_decision",
    "verify_merge_gate", "write_cleanup_receipt", "write_result_sidecar",
]


def _mark_rejected_launch_task(group, cmd):
    """Ensure a rejected task.launch never leaves a queued placeholder task blocking close_group (C19)."""
    if cmd.get("op") != "task.launch" or not cmd.get("taskId"):
        return
    task = (group.get("tasks") or {}).get(cmd["taskId"])
    if (isinstance(task, dict) and task.get("launchCommandId") == cmd.get("commandId")
            and task.get("status") == "queued"):
        task["status"] = "rejected"
        task["rejectedAt"] = now_iso()


def submit_decision(repo, dossier, *, lead_thread=None):
    """Submit the recommended action of a parsed standing dossier, the only standing form (SR-I-2)."""
    from standing.dossier import select_action
    action = select_action(dossier, ("group.command",))
    return submit(repo, action["command"], payload=action["payload"], lead_thread=lead_thread, dossier=dossier)


def submit(repo, command, *, payload=None, lead_thread=None, dossier=None):
    """Validate and submit a closed group command; publish immutable file only after admission (I-4, I-5, I-29)."""
    validate("group-command", command)
    require((command["authSource"] == STANDING_BASIS) == (dossier is not None),
            "a standing-rule command is submitted only with --decision")
    group_id = command["groupId"]
    target_ref = normalize_target_ref(command["targetRef"])
    require(target_ref == command["targetRef"], "unnormalized targetRef")
    cmd_id = command["commandId"]
    envelope = {"command": command, "payload": payload}
    standing = nullcontext()
    if dossier is not None:
        from standing import group_engine
        envelope["decision"] = dossier.data
        standing = group_engine.submission(repo, envelope)
    body_digest = digest(envelope)
    existing_group = find_group(repo, group_id=group_id, strict=True)
    require(existing_group is not None, "unknown project group")
    require(existing_group["targetRef"] == target_ref, "command targetRef does not match project group")
    from crossrepo import guard
    check_cross_repo = guard.before_submit(repo, existing_group, command, payload)
    with standing as check_standing, \
            group_transaction(repo, target_ref, stream=existing_group.get("stream"), write=True) as group:
        require_active_group(group, group_id)
        if lead_thread is not None:
            require(group.get("leadThreadId") == lead_thread, "submit --lead does not match active leadThreadId")
        else:
            # A former lead without the option would pass for the live one.
            require(not (group.get("leadContinuity") or {}).get("identityRequired"),
                    "this group had a lead rotation, so submit needs --lead with the live leadThreadId")
        commands = group.setdefault("commands", {})
        if cmd_id in commands:
            existing = commands[cmd_id]
            require(existing["digest"] == body_digest, "commandId conflict with different payload digest")
            # Return ONLY a live pending outbox entry (including threshold-created refresh for dispatcher.refresh, C9).
            outbox = next((o for o in group.get("outbox", [])
                           if o.get("commandId") == cmd_id and is_pending_outbox(o)), None)
            if (outbox is None and command["op"] == "dispatcher.refresh"
                    and existing.get("status") in OPEN_COMMAND_STATUSES):
                outbox = next((o for o in group.get("outbox", [])
                               if o.get("kind") == "dispatcher.refresh"
                               and o.get("epoch") == group["epoch"]
                               and o.get("state") == "pending" and is_pending_outbox(o)), None)
            return {"submitted": True, "idempotent": True, "command": existing,
                    "outbox": format_delivery(outbox)}
        check_cross_repo(group)
        op = command["op"]
        from inquiry import journal
        journal.check_continuation(repo, command)
        if op in ("task.resolve", "plan.approve", "reconcile.confirm"):
            conv_targets = _collect_convergence_targets(repo, group)
            if command_matches_convergence_targets(cmd_id, command, conv_targets):
                require(
                    False,
                    f"reconcile_required: {op} target is scheduled to close by unfinished pendingGroupConvergence; run resume-convergence first",
                )
        if op == "task.resolve":
            dec = (group.get("decisions") or {}).get(command["decisionId"])
            require(dec is not None and dec.get("status") == "open",
                    "decision missing, expired or already resolved")
            require(dec.get("originKind", "worker-pause") != "dispatcher-gate",
                    "dispatcher-gate confirmation decision cannot be resolved via task.resolve; use reconcile.confirm")
            if dec.get("taskId") and command.get("taskId"):
                require(dec["taskId"] == command["taskId"], "decisionId does not belong to taskId")
            if command.get("originReceiptId") and dec.get("originReceiptId"):
                require(command["originReceiptId"] == dec["originReceiptId"],
                        "task.resolve originReceiptId does not match decision")
        elif op == "plan.approve":
            if command.get("decisionId"):
                dec = (group.get("decisions") or {}).get(command["decisionId"])
                require(dec is not None and dec.get("status") == "open",
                        "plan.approve decision missing or not open")
                require(dec.get("originKind", "worker-pause") != "dispatcher-gate",
                        "dispatcher-gate confirmation decision cannot be approved via plan.approve; use reconcile.confirm")
                if dec.get("taskId") and command.get("taskId"):
                    require(dec["taskId"] == command["taskId"], "plan.approve decisionId does not belong to taskId")
                if dec.get("pauseKind") and dec["pauseKind"] != "plan-approval":
                    from .group_receipts import is_legacy_plan_approval_decision
                    require(
                        is_legacy_plan_approval_decision(repo, group, dec),
                        "decision is not a plan-approval pause",
                    )
                    require(
                        command.get("expectedPlanGuard") == dec.get("expectedPlanGuard"),
                        "plan.approve expectedPlanGuard does not match legacy planning decision",
                    )
                if command.get("originReceiptId") and dec.get("originReceiptId"):
                    require(command["originReceiptId"] == dec["originReceiptId"],
                            "plan.approve originReceiptId does not match decision")
                if command.get("expectedPlanGuard") and dec.get("expectedPlanGuard"):
                    require(command["expectedPlanGuard"] == dec["expectedPlanGuard"],
                            "plan.approve expectedPlanGuard does not match decision")
        elif op == "reconcile.confirm":
            dec = (group.get("decisions") or {}).get(command["confirmDecisionId"])
            require(dec is not None and dec.get("status") == "open",
                    "confirmDecisionId missing, expired or already resolved")
            if dec.get("taskId") and command.get("taskId"):
                require(dec["taskId"] == command["taskId"], "confirmDecisionId does not belong to taskId")
            require(dec.get("originKind") == "dispatcher-gate",
                    "confirmDecisionId must reference a dispatcher-gate confirmation decision")
            require(dec.get("originReceiptId") == command.get("receiptId"),
                    "confirmDecisionId originReceiptId does not match command receiptId")
            require(dec.get("originRunId") == command.get("observedRunId"),
                    "confirmDecisionId originRunId does not match command observedRunId")
            if dec.get("expectedHeadSha") and command.get("expectedHeadSha"):
                require(dec["expectedHeadSha"] == command["expectedHeadSha"],
                        "confirmDecisionId expectedHeadSha does not match command expectedHeadSha")
            sup_did = command.get("supersededWorkerDecisionId")
            if sup_did:
                sup_dec = (group.get("decisions") or {}).get(sup_did)
                require(
                    isinstance(sup_dec, dict)
                    and sup_dec.get("status") == "open"
                    and sup_dec.get("taskId") == command.get("taskId")
                    and sup_dec.get("originKind", "worker-pause") == "worker-pause",
                    "supersededWorkerDecisionId must reference an open worker-pause decision for the same taskId",
                )
        elif op == "task.launch":
            mode = command["transportMode"]
            require(mode in VALID_TRANSPORT_MODES, "invalid transportMode")
            tasks = group.setdefault("tasks", {})
            t_entry = tasks.get(command["taskId"])
            if t_entry is not None:
                require(t_entry["transportMode"] == mode, "cannot change frozen task transportMode")
            if mode == "local-v2":
                from .delivery import validate_launch_payload
                validate_launch_payload(repo, payload, expected_target_ref=target_ref)
        elif op == "task.settle":
            bound_worker, bound_wt, _bound_env = authoritative_task_binding(repo, group, command["taskId"])
            cmd_worker = command.get("workerThreadId")
            pay_wt = payload.get("worktreePath") if isinstance(payload, dict) else None
            require(bool(bound_worker or cmd_worker),
                    "task.settle requires a bound task worker or explicit workerThreadId")
            require(bool(bound_wt or pay_wt),
                    "task.settle requires a bound task worktreePath or payload.worktreePath")
            if bound_worker and cmd_worker:
                require(bound_worker == cmd_worker, "task.settle workerThreadId conflicts with bound task")
            if bound_wt and pay_wt:
                require(normalize_worktree_path(bound_wt) == normalize_worktree_path(pay_wt),
                        "task.settle worktreePath conflicts with bound task")
        from visualgate import gate
        visual = gate.entry_fields(repo, group, command, payload)
        if check_standing:
            check_standing(group)
        # All admission checks passed — publish immutable command file create-only before mutating group state (C13).
        published_digest = publish_immutable_json(command_file_path(repo, group_id, cmd_id), envelope)
        require(published_digest == body_digest, "command digest mismatch")
        if op == "task.launch":
            tasks = group.setdefault("tasks", {})
            tid = command["taskId"]
            if tid not in tasks:
                tasks[tid] = {
                    "taskId": tid, "transportMode": command["transportMode"],
                    "status": "queued", "launchCommandId": cmd_id, "createdAt": now_iso(),
                }
            elif tasks[tid].get("status") == "rejected":
                # Re-launching a previously rejected task transfers launch ownership & re-opens lifecycle (C19).
                tasks[tid].pop("rejectedAt", None)
                tasks[tid].update(status="queued", launchCommandId=cmd_id, relaunchedAt=now_iso())
        entry = {
            "commandId": cmd_id, "op": op, "taskId": command.get("taskId"),
            "stage": command.get("stage"), "decisionId": command.get("decisionId"),
            "expectedHeadSha": command.get("expectedHeadSha"),
            "transportMode": command.get("transportMode"),
            "authSource": "autonomous-policy" if dossier is not None else command["authSource"],
            "autonomousSessionId": command.get("autonomousSessionId"),
            "decisionAuditId": command.get("decisionAuditId"),
            "evidenceRef": command["evidenceRef"], "digest": body_digest,
            "status": "queued", "claimedEpoch": None, "permitCommittedAt": None,
            "createdAt": now_iso(),
        }
        for opt_k in ("confirmDecisionId", "supersededWorkerDecisionId", "receiptId",
                      "payloadDigest", "observedRunId", "decision", "originReceiptId", "expectedPlanGuard"):
            if opt_k in command:
                entry[opt_k] = command[opt_k]
        entry.update(visual)
        if dossier is not None:
            entry["authBasis"] = STANDING_BASIS
        commands[cmd_id] = entry
        dispatcher = group.get("activeDispatcherThreadId")
        if not dispatcher:
            return {"submitted": True, "idempotent": False, "command": entry,
                    "outbox": None, "awaitingDispatcherBind": True}
        if op == "dispatcher.refresh":
            outbox_item = enqueue_refresh_outbox(group, reason="explicit-command", command_id=cmd_id)
        else:
            outbox_item = make_command_wake_outbox(group, cmd_id, op)
            group.setdefault("outbox", []).append(outbox_item)
        return {"submitted": True, "idempotent": False, "command": entry,
                "outbox": format_delivery(outbox_item)}


def _finalize_command_completion(group, cmd, *, status="completed", result_ref=None, error=None):
    """Shared first-completion transition & idempotent terminal handling for complete() and verify-merge (C15/C19)."""
    prev_status = cmd.get("status")
    if prev_status in TERMINAL_COMMAND_STATUSES:
        require(status == prev_status,
                f"cannot overwrite terminal command status {prev_status} with {status}")
        if result_ref is not None and cmd.get("resultRef") is None:
            cmd["resultRef"] = result_ref
        return True, None
    cmd.update(status=status, completedAt=now_iso())
    if result_ref is not None:
        cmd["resultRef"] = result_ref
    if error is not None:
        cmd["error"] = error
    if status == "rejected":
        _mark_rejected_launch_task(group, cmd)
    if cmd["op"] in ("task.resolve", "plan.approve") and status == "completed" and cmd.get("decisionId"):
        upsert_or_transition_decision(group, decision_id=cmd["decisionId"], action="resolved",
                                      command_id=cmd["commandId"], command_op=cmd["op"])
    if cmd["op"] == "reconcile.confirm" and status == "completed" and cmd.get("confirmDecisionId"):
        upsert_or_transition_decision(group, decision_id=cmd["confirmDecisionId"], action="resolved",
                                      command_id=cmd["commandId"], command_op=cmd["op"])
    refresh_item = None
    if status == "completed" and not cmd.get("completionCounted") and cmd["op"] != "dispatcher.refresh":
        cmd["completionCounted"] = True
        group["completedOpsSinceRefresh"] = int(group.get("completedOpsSinceRefresh", 0)) + 1
        if group["completedOpsSinceRefresh"] >= refresh_threshold(group):
            refresh_item = enqueue_refresh_outbox(group, reason="threshold")
    return False, refresh_item


def _transfer_claim_and_permit(cmd, dispatcher_thread, epoch):
    """Claim queued or take over ANY recoverable command (including dispatched) onto active epoch (C3)."""
    if cmd["status"] == "queued":
        cmd.update(status="claimed", claimedEpoch=epoch, claimedBy=dispatcher_thread, claimedAt=now_iso())
        return
    if cmd["status"] in RECOVERABLE_COMMAND_STATUSES and (cmd.get("claimedEpoch") or 0) <= epoch:
        cmd["claimedEpoch"] = epoch
        cmd["claimedBy"] = dispatcher_thread
        # Only transfer permitEpoch when an irreversible permit was ALREADY committed (never mint new permit!).
        transfer_permit(cmd, epoch)
        return
    raise ValueError(f"command {cmd.get('commandId')} cannot be claimed in status {cmd['status']}")


def _collect_convergence_targets(repo, group):
    """Aggregate convergence targets across all active local-v2 tasks via group_store SSOT (C1, C8)."""
    merged = {
        "rejectCmds": set(), "closingWorkerDids": set(),
        "closingConfirmDids": set(), "closingPlanTasks": set(),
        "activeConfirmCmds": set(),
    }
    scope_id = group.get("groupScopeId")
    if not scope_id:
        return merged
    from . import store as flow_store
    for tid, t_entry in (group.get("tasks") or {}).items():
        if not isinstance(t_entry, dict) or t_entry.get("transportMode") != "local-v2":
            continue
        try:
            with flow_store.transaction(repo, scope_id, tid, write=False) as rec:
                conv = rec.get("pendingGroupConvergence") if rec else None
                if isinstance(conv, dict):
                    sub = extract_convergence_targets(conv, tid)
                    for k in merged:
                        merged[k].update(sub[k])
        except Exception:
            continue
    return merged


def claim(repo, *, group_id, dispatcher_thread, epoch, command_id=None, claim_refresh_seq=None):
    """Disk-first Dispatcher claim & refresh-claim before scanning receipts (I-11, I-17, C1/C3/C8/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        refuse_settled_hold(group, (group.get("commands") or {}).get(command_id) or {})
        claimed_refresh = None
        if claim_refresh_seq is not None:
            matched = [
                o for o in group.get("outbox", [])
                if o.get("kind") == "dispatcher.refresh" and o.get("epoch") == epoch
                and o.get("refreshSeq") == claim_refresh_seq
            ]
            require(len(matched) == 1, "unknown refreshSeq for current epoch")
            item = matched[0]
            require(item.get("state") in ("pending", "claimed"), "refresh item superseded")
            if item["state"] == "pending":
                item["state"] = "claimed"
                item["claimedAt"] = now_iso()
                group["completedOpsSinceRefresh"] = 0
            claimed_refresh = item
        conv_targets = _collect_convergence_targets(repo, group)
        commands = group.get("commands") or {}
        claimed = []
        if command_id is not None:
            cmd = commands.get(command_id)
            require(cmd is not None, "unknown commandId")
            require(
                not command_matches_convergence_targets(command_id, cmd, conv_targets),
                f"command {command_id} is reserved for cancellation by unfinished pendingGroupConvergence; run resume-convergence first",
            )
            _transfer_claim_and_permit(cmd, dispatcher_thread, epoch)
            claimed.append(cmd)
        else:
            for cid in sorted(commands.keys(), key=lambda k: commands[k].get("createdAt", "")):
                cmd = commands[cid]
                if command_matches_convergence_targets(cid, cmd, conv_targets) or is_settled_hold(group, cmd):
                    continue
                if cmd["status"] == "queued":
                    _transfer_claim_and_permit(cmd, dispatcher_thread, epoch)
                    claimed.append(cmd)
                elif cmd["status"] in RECOVERABLE_COMMAND_STATUSES and (cmd.get("claimedEpoch") or 0) < epoch:
                    _transfer_claim_and_permit(cmd, dispatcher_thread, epoch)
                    claimed.append(cmd)
        open_cmds = [c for c in commands.values() if c.get("status") in OPEN_COMMAND_STATUSES and c.get("status") != "queued"]
        return {
            "groupId": group_id, "epoch": epoch, "claimedRefresh": claimed_refresh,
            "claimed": claimed, "openCommands": open_cmds, "tasks": group.get("tasks") or {},
        }


def permit(repo, *, group_id, command_id, dispatcher_thread, epoch, session_id=None):
    """Serialize Autonomous execution permit with disable under autonomous_session -> group (I-6, I-8, C3/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    known = (existing.get("commands") or {}).get(command_id) or {}
    # Again under the lock. This one comes before any lock folder or rule check of either form.
    refuse_settled_hold(existing, known)
    if known.get("authBasis") == STANDING_BASIS:
        from standing import group_engine
        return group_engine.permit(repo, existing, command_id=command_id, dispatcher_thread=dispatcher_thread,
                                   epoch=epoch, session_id=session_id)
    target_ref = existing["targetRef"]
    sess_file, sess_lock = autonomous_group_paths(repo, group_id, target_ref)
    if not sess_lock.parent.exists():
        sess_lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with file_lock(sess_lock, "autonomous_session", write=True):
        with group_transaction(repo, target_ref, stream=existing.get("stream"), write=True) as group:
            require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
            cmd = (group.get("commands") or {}).get(command_id)
            require(cmd is not None, "unknown commandId")
            refuse_settled_hold(group, cmd)
            require(cmd["authSource"] == "autonomous-policy", "permit applies only to autonomous commands")
            frozen = load_verified_frozen_command(repo, group_id, command_id, cmd["digest"])
            cmd_session = (frozen.get("command") or {}).get("autonomousSessionId")
            require(cmd_session, "missing autonomousSessionId on command")
            if session_id is not None:
                require(session_id == cmd_session, "explicit --session does not match command autonomousSessionId")
            want_session = cmd_session
            # Already-committed permit replays cleanly across all recoverable statuses (including dispatched, C3).
            if (cmd.get("permitCommittedAt") and cmd.get("permitSessionId") == want_session
                    and cmd["status"] in RECOVERABLE_COMMAND_STATUSES):
                require(cmd.get("claimedEpoch") == epoch, "re-claim command in current epoch before permit recovery")
                cmd["permitEpoch"] = epoch
                return {"permitted": True, "idempotent": True, "status": cmd["status"],
                        "commandId": command_id, "sessionId": want_session, "permitEpoch": epoch}
            active, reason = False, "autonomous_session_missing"
            if sess_file.exists() and not sess_file.is_symlink():
                try:
                    sdata = read_private_json(sess_file)
                    if (sdata.get("enabled") is True and sdata.get("sessionId") == want_session
                            and sdata.get("groupId") == group_id and sdata.get("targetRef") == target_ref):
                        active, reason = True, "ok"
                    else:
                        reason = "autonomous_disabled_or_mismatch"
                except ValueError:
                    reason = "autonomous_state_corrupt"
            if not active:
                if cmd["status"] in ("queued", "claimed"):
                    cmd.update(status="rejected", rejectedReason=reason, rejectedAt=now_iso())
                    _mark_rejected_launch_task(group, cmd)
                return {"permitted": False, "status": cmd["status"], "reason": reason,
                        "commandId": command_id, "ACTIVE": 0}
            require(cmd["status"] == "claimed" and cmd.get("claimedEpoch") == epoch,
                    "command must be claimed in current epoch before permit")
            cmd.update(status="permit_committed", permitCommittedAt=now_iso(),
                       permitEpoch=epoch, permitSessionId=want_session)
            return {"permitted": True, "idempotent": False, "status": "permit_committed",
                    "commandId": command_id, "sessionId": want_session, "permitEpoch": epoch, "ACTIVE": 1}


def verify_merge_gate(repo, *, group_id, command_id, pr_observation,
                      dispatcher_thread=None, epoch=None):
    """Just-in-time live PR/CI/Codex/full-PR-identity verification fenced by active Dispatcher epoch (I-16, C3/C4/C15/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        cmd = (group.get("commands") or {}).get(command_id)
        require(cmd is not None and cmd["op"] == "pr.merge", "unknown pr.merge command")
        expected_head = cmd["expectedHeadSha"]
        if cmd["status"] == "completed" and cmd.get("reconciledMergedAt"):
            return {"allowed": False, "action": "reconciled_merged",
                    "expectedHeadSha": expected_head, "commandId": command_id}
        if is_settled_hold(group, cmd):
            return {"allowed": False, "action": "hold", "reasons": [SETTLED_HOLD],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        if cmd["status"] not in RECOVERABLE_COMMAND_STATUSES or cmd.get("claimedEpoch") != epoch:
            return {"allowed": False, "action": "hold",
                    "reasons": [f"command_not_executable_in_status:{cmd['status']}"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        if cmd["authSource"] == "autonomous-policy" and (
                not cmd.get("permitCommittedAt") or cmd.get("permitEpoch") != epoch):
            return {"allowed": False, "action": "hold",
                    "reasons": ["autonomous_permit_not_committed"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        # Fail-closed digest-verified frozen command + full PR identity & approved base ref binding (C4).
        frozen = load_verified_frozen_command(repo, group_id, command_id, cmd["digest"])
        fcmd = frozen["command"]
        fpay = frozen.get("payload") or {}
        want_pr_num = fcmd.get("prNumber") if fcmd.get("prNumber") is not None else (fpay.get("prNumber") if isinstance(fpay, dict) else None)
        want_pr_url = fcmd.get("prUrl") or (fpay.get("prUrl") if isinstance(fpay, dict) else None)
        want_repo = fpay.get("repository") if isinstance(fpay, dict) else None
        if not (bool(want_pr_url) or (want_pr_num is not None and bool(want_repo))):
            return {"allowed": False, "action": "hold", "reasons": ["missing_full_pr_identity_on_command"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        if want_pr_num is not None and pr_observation.get("prNumber") != want_pr_num:
            return {"allowed": False, "action": "hold", "reasons": ["pr_number_mismatch"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        if want_pr_url and pr_observation.get("prUrl") != want_pr_url:
            return {"allowed": False, "action": "hold", "reasons": ["pr_url_mismatch"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        if want_repo and pr_observation.get("repository") != want_repo:
            return {"allowed": False, "action": "hold", "reasons": ["pr_repository_mismatch"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        # Common target-branch binding applies BEFORE BOTH first-merge AND already-merged reconciliation (C4).
        obs_base_raw = pr_observation.get("baseRef") or pr_observation.get("baseBranch")
        try:
            base_matches = bool(obs_base_raw) and normalize_target_ref(obs_base_raw) == group["targetRef"]
        except ValueError:
            base_matches = False
        if not base_matches:
            cmd.update(status="held", holdReasons=["base_branch_mismatch"], heldAt=now_iso())
            return {"allowed": False, "action": "hold", "reasons": ["base_branch_mismatch"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        if pr_observation.get("prState") == "merged" and pr_observation.get("mergedHeadSha") == expected_head:
            cmd["reconciledMergedAt"] = now_iso()
            _idem, refresh_item = _finalize_command_completion(group, cmd, status="completed")
            return {"allowed": False, "action": "reconciled_merged",
                    "expectedHeadSha": expected_head, "commandId": command_id,
                    "completedOpsSinceRefresh": group.get("completedOpsSinceRefresh", 0),
                    "refreshOutbox": format_delivery(refresh_item)}
        checks = (
            (pr_observation.get("prState") != "open", f"prState={pr_observation.get('prState')}"),
            (pr_observation.get("isDraft") is not False, "pr_is_draft"),
            (pr_observation.get("hasMergeConflicts") is not False, "merge_conflicts_or_unknown"),
            (pr_observation.get("targetBranchAllowed") is not True, "target_branch_not_whitelisted"),
            (pr_observation.get("headSha") != expected_head, "head_sha_changed"),
            (pr_observation.get("codexReviewClean") is not True, "codex_review_not_clean"),
            (pr_observation.get("unresolvedThreads") != 0, "unresolved_review_threads"),
            (pr_observation.get("blockingCommentsCount") != 0, "blocking_comments_present"),
            (pr_observation.get("ciAllRequiredPassed") is not True, "required_ci_not_passed"),
        )
        reasons = [msg for failed, msg in checks if failed]
        from visualgate import gate
        visual = gate.merge_hold(repo, group, cmd, pr_observation)
        if visual:
            reasons.append(visual[0])
        if reasons:
            cmd.update(status="held", holdReasons=reasons, heldAt=now_iso())
            return {"allowed": False, "action": "hold", "reasons": reasons,
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId"),
                    **({"visualGateNext": visual[1]} if visual else {})}
        return {"allowed": True, "action": "merge", "expectedHeadSha": expected_head, "commandId": command_id}


def complete(repo, *, group_id, command_id, dispatcher_thread, epoch,
             status="completed", result_ref=None, error=None, worker_read=None, no_send=False):
    """The transition with the coding cap around it. A new send can answer that it has to wait (wip-cap.md)."""
    from wip import Waiting, marked
    gate = marked.Gate(repo, command_id, dispatcher_thread, worker_read=worker_read, no_send=no_send)
    try:
        group, result = _complete(repo, gate, group_id=group_id, command_id=command_id, dispatcher_thread=dispatcher_thread,
                                  epoch=epoch, status=status, result_ref=result_ref, error=error, worker_read=worker_read)
    except Waiting as waiting:
        return gate.note.attach(waiting.answer)
    gate.finish(group, status)
    return gate.note.attach(result)


def _complete(repo, gate, *, group_id, command_id, dispatcher_thread, epoch, status, result_ref, error, worker_read):
    require(status in ("completed", "rejected", "held", "reconcile_required", "dispatched"),
            "invalid command status")
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    from crossrepo import guard
    check_cross_repo = guard.before_complete(
        repo, existing, command_id, status=status, dispatcher=dispatcher_thread, error=error, worker_read=worker_read,
        admit=gate.admit,
    )
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        cmd = (group.get("commands") or {}).get(command_id)
        require(cmd is not None, "unknown commandId")
        if cmd.get("status") not in TERMINAL_COMMAND_STATUSES:
            if cmd["op"] == "reconcile.confirm":
                # Exclusive convergence ownership: if an unfinished pendingGroupConvergence references this confirm
                # command, forbid ANY generic complete() transition (rejected/held/completed/etc.) until resumed (C1).
                tid = cmd.get("taskId")
                if tid:
                    from . import store as flow_store
                    with flow_store.transaction(repo, group["groupScopeId"], tid, write=False) as frec:
                        pconv = frec.get("pendingGroupConvergence") if isinstance(frec, dict) else None
                        if isinstance(pconv, dict) and (pconv.get("confirmSettlement") or {}).get("confirmCommandId") == command_id:
                            raise ValueError(
                                "reconcile_required: reconcile.confirm command is owned by unfinished pendingGroupConvergence; "
                                "resume convergence via group reconcile --resume-convergence"
                            )
                if status == "completed":
                    require(
                        False,
                        "reconcile.confirm must be completed via group reconcile --confirm-command-id, not direct group complete",
                    )
            settled_hold = is_settled_hold(group, cmd)
            if settled_hold and status != "rejected":
                refuse_settled_hold(group, cmd)
            elif status in ("completed", "dispatched"):
                authorize_command(
                    repo, group, group_id, command_id, allowed_ops=(cmd["op"],),
                    dispatcher_thread=dispatcher_thread, epoch=epoch,
                )
            elif status in ("held", "reconcile_required"):
                require(cmd.get("status") in RECOVERABLE_COMMAND_STATUSES and cmd.get("claimedEpoch") == epoch,
                        "command must be claimed in current epoch before holding or reconciling")
            elif status == "rejected":
                require(cmd.get("status") == "queued" or settled_hold or cmd.get("claimedEpoch") == epoch,
                        "re-claim command in current epoch before rejecting")
            if status == "completed":
                gate.check_dispatched(group, cmd)
            check_cross_repo(group)
        idem, refresh_item = _finalize_command_completion(
            group, cmd, status=status, result_ref=result_ref, error=error,
        )
        return group, {
            "command": cmd, "idempotent": idem,
            "completedOpsSinceRefresh": group.get("completedOpsSinceRefresh", 0),
            "refreshOutbox": format_delivery(refresh_item),
        }


def notify(repo, notification, *, dispatcher_thread):
    validate("group-notification", notification)
    existing = find_group(repo, group_id=notification["groupId"], strict=True)
    require(existing is not None, "unknown project group")
    from crossrepo import guard
    check_cross_repo = guard.before_notify(repo, existing, notification)
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
        require_active_dispatcher(group, notification["groupId"], dispatcher_thread, notification["epoch"])
        nid = notification["notificationId"]
        notes = group.setdefault("notifications", {})
        if nid in notes:
            require(digest(notes[nid]) == digest(notification), "conflicting notificationId")
            prefix = f"notification:{group['groupId']}:{nid}"
            # Return ONLY a live pending outbox entry on idempotent replay; never return acked/superseded (C9).
            ob = next((o for o in reversed(group.get("outbox", []))
                       if (o.get("businessKey") == prefix or (o.get("businessKey") or "").startswith(prefix + ":"))
                       and is_pending_outbox(o)), None)
            return {"notified": True, "idempotent": True, "notification": notes[nid],
                    "outbox": format_delivery(ob)}
        check_cross_repo(group)
        if notification["kind"] == "decision.required":
            upsert_or_transition_decision(group, decision_id=notification["decisionId"],
                                          action="open", notification=notification)
        notes[nid] = notification
        ob = {
            "outboxId": "ob-" + uuid4().hex[:12], "kind": "notification.deliver",
            "businessKey": f"notification:{group['groupId']}:{nid}",
            "targetThreadId": group["leadThreadId"], "epoch": group["epoch"],
            "ownerRole": "dispatcher",
            "deliveryClientRequestId": str(uuid4()), "frozenPayload": notification,
            "acked": False, "createdAt": now_iso(),
        }
        group.setdefault("outbox", []).append(ob)
        return {"notified": True, "idempotent": False, "notification": notification,
                "outbox": format_delivery(ob)}


def pending_deliveries(repo, *, group_id, ack_outbox_id=None, rebind_for_current=False):
    """Unified outbox query, ack, and post-rotation/takeover/pre-bind rebind (I-11, C1/C9/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    if ack_outbox_id is None and not rebind_for_current:
        pending = [format_delivery(o) for o in (existing.get("outbox") or []) if is_pending_outbox(o)]
        return {"groupId": group_id, "epoch": existing["epoch"], "pending": pending}
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
        require_active_group(group, group_id)
        outbox = group.setdefault("outbox", [])
        if ack_outbox_id is not None:
            matched = [o for o in outbox if o["outboxId"] == ack_outbox_id]
            require(len(matched) == 1, "unknown outboxId")
            matched[0].update(acked=True, ackedAt=now_iso())
        if rebind_for_current:
            rebind_lead_outbox(group)
            dispatcher = group.get("activeDispatcherThreadId")
            if dispatcher:
                for o in list(outbox):
                    if (not o.get("acked") and o["kind"] == "command.wake"
                            and o.get("targetThreadId") != dispatcher and "supersededByEpoch" in o):
                        o["rebound"] = True
                ensure_queued_command_wakes(group)
        pending = [format_delivery(o) for o in outbox if is_pending_outbox(o)]
        return {"groupId": group_id, "epoch": group["epoch"], "pending": pending}
