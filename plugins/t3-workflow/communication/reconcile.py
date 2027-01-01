"""Dispatcher bounded reconciliation engine for human-direct & PR receipts (I-21, I-23, I-27..I-30, I-32)."""
from uuid import uuid4

from visualgate import gate

from . import continuation, delivery, settlement, state
from . import store as flow_store
from .contracts import digest, require, validate
from .group_outbox import format_delivery, is_pending_outbox
from .group_store import (
    OPEN_COMMAND_STATUSES,
    RECOVERABLE_COMMAND_STATUSES,
    TERMINAL_COMMAND_STATUSES,
    authorize_command,
    command_matches_convergence_targets,
    extract_convergence_targets,
    find_group,
    group_transaction,
    now_iso,
    read_private_json,
    receipts_dir,
    require_active_dispatcher,
    upsert_or_transition_decision,
)


def _is_already_settled_pub(rec, receipt_id, payload_digest, observed_run_id):
    for item in rec.get("settledPublications") or []:
        if not isinstance(item, dict):
            continue
        if item.get("receiptId") == receipt_id:
            if item.get("payloadDigest") == payload_digest and item.get("observedRunId") == observed_run_id:
                return "exact", item
            return "conflict", item
    return None, None


def _is_already_consumed_event(rec, receipt_id, payload_digest, observed_run_id, *, event=None):
    if receipt_id and (rec.get("receipt") == receipt_id or rec.get("sidecarReceiptId") == receipt_id):
        if rec.get("run") == observed_run_id and rec.get("receiptPayloadDigest") in (None, payload_digest):
            return "exact", rec
        return "conflict", rec
    if rec.get("run") == observed_run_id and rec.get("receipt"):
        if isinstance(event, dict) and not rec.get("sidecarReceiptId"):
            cmd = rec.get("command") or {}
            if digest([observed_run_id, cmd.get("channel", "message"), event]) == rec["receipt"]:
                return "exact", rec
        return "conflict", rec
    for h in rec.get("history") or []:
        if not isinstance(h, dict):
            continue
        if receipt_id and (h.get("receipt") == receipt_id or h.get("sidecarReceiptId") == receipt_id):
            if h.get("run") == observed_run_id and h.get("payloadDigest") in (None, payload_digest):
                return "exact", h
            return "conflict", h
        if h.get("run") == observed_run_id and h.get("receipt"):
            if isinstance(event, dict) and not h.get("sidecarReceiptId"):
                for ch in ("message", "output"):
                    if digest([observed_run_id, ch, event]) == h["receipt"]:
                        return "exact", h
            return "conflict", h
    return None, None


def list_candidates(repo, *, group_id, thread_observations=None):
    """Strictly read-only enumeration of unconsumed continuation/publication/result receipts and of runtime diagnostics.

    An actionable diagnostic has a `notification` for `group notify`. Nothing is sent or recorded here.
    """
    from . import drift, run_diagnostics, worker_observations
    group = find_group(repo, group_id=group_id, strict=True)
    require(group is not None, "unknown project group")
    scan = run_diagnostics.Scan(worker_observations.load(thread_observations))
    found = drift.compute_group_drift(repo, group, scan=scan)["taskDrifts"]
    diagnostics = [item for _, result in sorted(found.items()) for item in result["drifts"]
                   if item["code"] in run_diagnostics.CODES]
    notices = [run_diagnostics.notification(group, item) for item in diagnostics]
    errors = scan.evidence.unattached_errors()
    return {**candidates_of(repo, group),
            "diagnostics": [{**item, "notification": notice} if notice else item
                            for item, notice in zip(diagnostics, notices)],
            **({"observationErrors": errors} if errors else {})}


def _published_state(worktree):
    """(published PR URL, HEAD) of a worktree, or two times None when it cannot be read."""
    try:
        head, current = state.snapshot(worktree)
        return continuation.published_pr_url(current), head
    except Exception:
        return None, None


def candidates_of(repo, group, *, flows=None):
    """The receipts of `list_candidates` for a group record that the caller has read, also under its lock.

    `flows` holds the flow records that the caller has read already. Without it each one is read here.
    A worktree is probed only for a publication that nothing else settles.
    """
    group_id = group["groupId"]
    rdir = receipts_dir(repo)
    candidates, pending_convs, errors = [], [], []
    tasks = group.get("tasks") or {}
    scope_id = group["groupScopeId"]
    known, flows, published = flows, {}, {}
    for tid, t_entry in tasks.items():
        if isinstance(t_entry, dict) and t_entry.get("transportMode") == "local-v2":
            try:
                if known is not None:
                    flows[tid] = known.get(tid) or {}
                else:
                    with flow_store.transaction(repo, scope_id, tid, write=False) as rec:
                        flows[tid] = dict(rec) if rec else {}
                if flows[tid].get("pendingGroupConvergence") is not None:
                    pending_convs.append({"taskId": tid, "convergence": flows[tid]["pendingGroupConvergence"]})
            except Exception as exc:
                errors.append({"taskId": tid, "error": str(exc)})
    if rdir.exists():
        for entry in sorted(rdir.iterdir(), key=lambda p: p.name):
            if not entry.name.endswith(".json"):
                continue
            if not any(entry.name.startswith(f"{p}-{group_id}-") for p in ("cont", "pub", "result")):
                continue
            kind_hint = (
                "continuation" if entry.name.startswith(f"cont-{group_id}-")
                else ("pr.published" if entry.name.startswith(f"pub-{group_id}-") else "result")
            )
            try:
                data = continuation.validate_receipt_shape(read_private_json(entry), kind_hint=kind_hint)
                tid = data.get("taskId")
                rec = flows.get(tid) or {}
                rid = data.get("receiptId") or entry.stem
                if data.get("kind") == "pr.published" or entry.name.startswith(f"pub-{group_id}-"):
                    if settlement.receipt_state(tasks.get(tid), data, rec, receipt_id=rid) != "actionable":
                        continue
                    if tid in flows and tid not in published:
                        wt = rec.get("worker") or tasks[tid].get("worktreePath")
                        published[tid] = _published_state(wt) if wt else (None, None)
                    cur_pr, cur_hd = published.get(tid, (None, None))
                    if settlement.receipt_state(
                        tasks.get(tid), data, rec, receipt_id=rid, current_pr_url=cur_pr, current_head=cur_hd,
                    ) != "actionable":
                        continue
                    candidates.append({"kind": "publication", "taskId": tid, "receiptId": rid, "file": entry.name, "receipt": data})
                else:
                    if continuation.classify_receipt_state(data, rec, receipt_id=rid) != "actionable":
                        continue
                    candidates.append({"kind": data.get("kind") or "result", "taskId": tid, "receiptId": rid, "file": entry.name, "receipt": data})
            except Exception as exc:
                # A damaged flow record breaks only the receipts of its own task (I-31).
                errors.append({"file": entry.name, "error": str(exc)})
    return {"groupId": group_id, "epoch": group["epoch"], "candidates": candidates,
            "pendingConvergences": pending_convs, "errors": errors}


def _check_pub_gate1_local(rec, receipt, publication=None):
    """Gate 1 (Phase 0): strictly zero-write pre-check of local worktree + any supplied publication (I-30)."""
    require(rec and rec.get("worker"), "missing local-v2 worker worktree")
    head, current = state.snapshot(rec["worker"])
    meta = current.get("taskMeta") or {}
    cr = current.get("crState") or {}
    require(meta.get("publishAuthorized") is True, "task is not publishAuthorized")
    require(cr.get("publishStatus") == "published", "local crState.publishStatus is not published")
    require(cr.get("prUrl") == receipt.get("prUrl"), "local crState.prUrl does not match publication receipt")
    require(head == receipt.get("head"), "local HEAD does not match publication receipt head")
    if isinstance(publication, dict) and not publication.get("unreachable"):
        require(publication.get("url") == receipt["prUrl"] == cr.get("prUrl"), "remote PR url mismatch")
        require(publication.get("branch") == rec.get("branch"), "remote PR branch mismatch")
        require(publication.get("base") == meta.get("targetBranch"), "remote PR base mismatch")
        require(publication.get("head") == receipt["head"], "remote PR head mismatch")
        require(publication.get("remoteHead") == receipt["head"], "remote PR remoteHead mismatch")
        if publication.get("targetHead"):
            tip = publication["targetHead"]
            require(state.git(rec["worker"], "rev-parse", "--verify", "--end-of-options", tip + "^{commit}") == tip,
                    "invalid remote targetHead")
    gate.require_open(rec["worker"], head, "publish", rec)
    return current


def _check_pub_gate2_remote(rec, receipt, publication):
    """Gate 2: mandatory authoritative remote PR verification before committing pub-* (I-30)."""
    if not isinstance(publication, dict) or publication.get("unreachable") is True:
        return False, "pending_remote_pr_verification"
    req_keys = ("url", "branch", "base", "head", "remoteHead")
    if not all(isinstance(publication.get(k), str) and publication[k].strip() for k in req_keys):
        return False, "pending_remote_pr_verification"
    _check_pub_gate1_local(rec, receipt, publication)
    return True, "ok"


def _classify_reconcile_entry(rec, *, receipt, p_dig, observed_run_id, is_pub, confirm_command_id=None):
    """Single pure SSOT disposition helper for pendingGroupConvergence / exact duplicate / conflict / proceed (C1)."""
    pending_conv = rec.get("pendingGroupConvergence") if isinstance(rec, dict) else None
    if isinstance(pending_conv, dict):
        same_pending = (
            pending_conv.get("receiptId") == receipt["receiptId"]
            and pending_conv.get("payloadDigest") == p_dig
            and pending_conv.get("observedRunId") == observed_run_id
        )
        require(
            same_pending,
            "reconcile_required: unfinished pendingGroupConvergence for another receipt must be resumed first",
        )
        if confirm_command_id:
            cs = pending_conv.get("confirmSettlement") or {}
            require(
                cs.get("confirmCommandId") == confirm_command_id,
                "reconcile.confirm commandId does not match frozen pendingGroupConvergence",
            )
        return "resume", pending_conv
    if continuation.is_receipt_rejected(rec, receipt_id=receipt["receiptId"]):
        return "duplicate", {
            "action": "duplicate", "kind": "rejected_receipt",
            "receiptId": receipt["receiptId"], "rejected": True, "outbox": None,
        }
    if is_pub:
        dup_kind, dup_item = _is_already_settled_pub(rec, receipt["receiptId"], p_dig, observed_run_id)
        if dup_kind == "exact":
            return "duplicate", {
                "action": "duplicate", "kind": "publication", "settled": dup_item,
                "notificationId": dup_item.get("notificationId"), "outbox": None,
            }
        require(dup_kind != "conflict", "publication receipt already settled under different runId or digest")
    else:
        dup_kind, _dup_item = _is_already_consumed_event(
            rec, receipt["receiptId"], p_dig, observed_run_id, event=receipt.get("event"),
        )
        if dup_kind == "exact":
            return "duplicate", {
                "action": "duplicate", "kind": "event", "receiptId": receipt["receiptId"],
                "observedRunId": observed_run_id, "outbox": None,
            }
        require(dup_kind != "conflict", "event receipt already consumed under different runId or digest")
    return "proceed", None


def _evaluate_run_observation(group_id, rec, receipt, run_obs, *, confirm_cmd=None, conflicting_siblings=None, repo=None):
    """Evaluate 4-branch early-wake, unified RunEvidence attribution, and sibling conflict arbitration (I-23, I-27, C14)."""
    require(isinstance(run_obs, dict) and isinstance(run_obs.get("runId"), str) and run_obs["runId"].strip(),
            "runObservation requires non-empty runId")
    run_id = run_obs["runId"].strip()
    status = (run_obs.get("status") or "").strip().lower()
    idle = bool(run_obs.get("idle"))
    if status in ("failed", "canceled", "cancelled", "error", "aborted"):
        return "terminal_error", {"runId": run_id, "status": status}
    if status != "completed" or not idle:
        wait_outcome = run_obs.get("waitOutcome")
        if wait_outcome == "timeout_no_next":
            return "wait_timeout_no_next", {"runId": run_id, "status": status}
        if run_obs.get("hostSupportsWait") is False or wait_outcome == "unsupported":
            return "host_wait_unsupported", {"runId": run_id, "status": status}
        return "await_run_completion", {"runId": run_id, "status": status}
    is_pub = receipt.get("kind") == "pr.published"
    if is_pub and not receipt.get("humanDirect") and run_id == rec.get("run"):
        return "verified", {"runId": run_id, "provenance": "bound-run"}
    # Human-direct continuation or human-direct pub-*
    trigger = (run_obs.get("triggerSource") or run_obs.get("createdBy") or run_obs.get("creationSource") or "").lower()
    if trigger == "mcp" and run_obs.get("sourceThreadId") and run_obs.get("sourceThreadId") != rec.get("thread"):
        if confirm_cmd is None:
            return "confirm_required", {"runId": run_id, "reason": "cross_thread_mcp_trigger"}
    rid = receipt.get("receiptId") or ""
    p_dig = receipt.get("payloadDigest") or continuation.canonical_payload_digest(receipt.get("event") or receipt)
    att = continuation.format_report_attestation(group_id, rid, p_dig)
    raw_msgs = run_obs.get("assistantMessages")
    non_empty_msgs = [m for m in raw_msgs if isinstance(m, str) and m.strip()] if isinstance(raw_msgs, list) else []
    att_in_msgs = any(att in m for m in non_empty_msgs)
    human_ok = trigger in ("user", "human")
    siblings = list(conflicting_siblings or [])

    if confirm_cmd is not None:
        return "verified", {"runId": run_id, "provenance": "reconcile-confirm"}

    # Unified RunEvidence arbitration when conflicting same-logicalKey siblings exist (C14):
    # NEVER accept boolean-only reportAttestationFound or empty assistantMessages=[] to bypass sibling conflict!
    if siblings:
        if not non_empty_msgs:
            return "confirm_required", {"runId": run_id, "reason": "sibling_conflict_requires_messages_or_confirm", "expectedAttestation": att}
        for sib_stem, sib_data in siblings:
            sib_rid = sib_data.get("receiptId") or sib_stem
            sib_dig = sib_data.get("payloadDigest") or ""
            if isinstance(sib_rid, str) and isinstance(sib_dig, str) and sib_dig:
                sib_att = continuation.format_report_attestation(group_id, sib_rid, sib_dig)
                if any(sib_att in m for m in non_empty_msgs):
                    if repo is not None and sib_data.get("logicalKey"):
                        continuation.record_conflict_marker(
                            repo, group_id=group_id, task_id=rec["task"], logical_key=sib_data["logicalKey"],
                            existing_receipt_id=sib_rid, existing_digest=sib_dig,
                            incoming_receipt_id=rid, incoming_digest=p_dig,
                            reason="same_run_conflicting_candidates",
                        )
                    return "confirm_required", {"runId": run_id, "reason": "same_run_conflicting_candidates", "expectedAttestation": att}
        if human_ok and att_in_msgs:
            return "verified", {"runId": run_id, "provenance": "human-attested"}
        reason = "missing_report_attestation" if human_ok else "unverified_run_origin"
        return "confirm_required", {"runId": run_id, "reason": reason, "expectedAttestation": att}

    att_ok = bool(run_obs.get("reportAttestationFound")) or att_in_msgs
    if human_ok and att_ok:
        return "verified", {"runId": run_id, "provenance": "human-attested"}
    reason = "missing_report_attestation" if human_ok else "unverified_run_origin"
    return "confirm_required", {"runId": run_id, "reason": reason, "expectedAttestation": att}


def _emit_group_alert_or_confirm(group, *, kind, task_id, epoch, summary, notification_id,
                                 decision_id=None, options=None, recommendation=None,
                                 expected_head=None, extra=None):
    notes = group.setdefault("notifications", {})
    if notification_id in notes:
        ob = next((o for o in reversed(group.get("outbox") or [])
                   if o.get("businessKey", "").startswith(f"notification:{group['groupId']}:{notification_id}")
                   and is_pending_outbox(o)), None)
        return notes[notification_id], ob
    payload = {
        "version": 1, "groupId": group["groupId"], "notificationId": notification_id,
        "kind": kind, "terminal": kind != "decision.required", "epoch": epoch,
        "summary": summary, "taskId": task_id,
    }
    if expected_head:
        payload["expectedHeadSha"] = expected_head
    if kind == "decision.required":
        payload.update(decisionId=decision_id, options=options, recommendation=recommendation)
    if extra:
        payload.update(extra)
    validate("group-notification", payload)
    if kind == "decision.required":
        upsert_or_transition_decision(group, decision_id=decision_id, action="open", notification=payload)
    notes[notification_id] = payload
    ob = {
        "outboxId": "ob-" + uuid4().hex[:12], "kind": "notification.deliver",
        "businessKey": f"notification:{group['groupId']}:{notification_id}",
        "targetThreadId": group["leadThreadId"], "epoch": epoch, "ownerRole": "dispatcher",
        "deliveryClientRequestId": str(uuid4()), "frozenPayload": payload,
        "acked": False, "createdAt": now_iso(),
    }
    group.setdefault("outbox", []).append(ob)
    return payload, ob


def _find_superseded_decisions_and_commands(group, task_id, *, target_status):
    """Identify open worker-pause decisions to close & guard task.resolve/plan.approve including held (I-29)."""
    open_pause_ids = [
        did for did, d in (group.get("decisions") or {}).items()
        if isinstance(d, dict) and d.get("status") == "open"
        and d.get("taskId") == task_id
        and d.get("originKind", "worker-pause") == "worker-pause"
    ]
    reject_queued, blocking_recoverable = [], []
    for cid, cmd in (group.get("commands") or {}).items():
        if not isinstance(cmd, dict) or cmd.get("taskId") != task_id:
            continue
        if cmd.get("op") not in ("task.resolve", "plan.approve"):
            continue
        st = cmd.get("status")
        if st in TERMINAL_COMMAND_STATUSES:
            continue
        linked_did = cmd.get("decisionId")
        matches_task_pause = (linked_did in open_pause_ids) or (cmd.get("op") == "plan.approve" and linked_did is None)
        if not matches_task_pause:
            continue
        if st == "queued":
            reject_queued.append(cid)
        elif st in RECOVERABLE_COMMAND_STATUSES or st in OPEN_COMMAND_STATUSES:
            blocking_recoverable.append({"commandId": cid, "op": cmd["op"], "status": st})
    return open_pause_ids, target_status, reject_queued, blocking_recoverable


def _build_convergence_plan(group, rec, *, receipt, observed_run_id, is_pub, epoch,
                            confirm_settlement=None, pause_kind=None, plan_guard=None):
    """Construct validated groupActions BEFORE writing t3-flow-v1 (I-23, I-29, I-30, I-32)."""
    gid = group["groupId"]
    tid = rec["task"]
    rid = receipt["receiptId"]
    p_dig = receipt["payloadDigest"]
    conv_id = digest([gid, tid, rid, observed_run_id, p_dig])[:16]
    nid = f"conv-{conv_id}"
    close_dids, close_action, reject_queued = [], None, []
    if is_pub:
        notif = {
            "version": 1, "groupId": gid, "notificationId": nid, "kind": "milestone",
            "terminal": True, "epoch": epoch, "taskId": tid, "prUrl": receipt["prUrl"],
            "state": "pr.published", "summary": f"Task {tid} published PR: {receipt['prUrl']}",
            "expectedHeadSha": receipt["head"], "originKind": "dispatcher-gate",
            "originRequest": receipt.get("priorRequest") or (rec.get("command") or {}).get("request"),
            "originRunId": observed_run_id, "originReceiptId": rid,
        }
    else:
        ev = receipt["event"]
        ev_type = ev["event"]
        advancing = ev_type in ("stage.completed", "task.completed")
        target_status = "resolved-externally" if advancing else "superseded"
        close_dids, close_action, reject_queued, blocking = _find_superseded_decisions_and_commands(
            group, tid, target_status=target_status
        )
        if blocking:
            raise ValueError(
                f"reconcile_required: in-flight {blocking[0]['op']} command {blocking[0]['commandId']} "
                f"in status {blocking[0]['status']} blocks supersession"
            )
        if ev_type == "decision.required":
            notif = {
                "version": 1, "groupId": gid, "notificationId": nid,
                "kind": "decision.required", "terminal": False, "epoch": epoch,
                "taskId": tid, "decisionId": f"dec-{conv_id}",
                "summary": ev["summary"], "options": ev["options"],
                "recommendation": ev["recommendation"], "expectedHeadSha": ev["head"],
                "originKind": "worker-pause", "originRequest": ev["request"],
                "originEvent": ev_type, "originRunId": observed_run_id,
                "originReceiptId": rid,
            }
            if pause_kind is not None:
                notif["pauseKind"] = pause_kind
            elif not plan_guard:
                notif["pauseKind"] = "product-decision"
            if plan_guard:
                notif["expectedPlanGuard"] = plan_guard
        elif advancing:
            notif = {
                "version": 1, "groupId": gid, "notificationId": nid, "kind": "milestone",
                "terminal": True, "epoch": epoch, "taskId": tid, "stage": ev["stage"],
                "state": ev_type, "summary": f"Task {tid} {ev_type} (stage {ev['stage']})",
                "expectedHeadSha": ev["head"], "originRequest": ev["request"],
                "originRunId": observed_run_id, "originReceiptId": rid,
            }
        else:
            notif = {
                "version": 1, "groupId": gid, "notificationId": nid, "kind": "milestone",
                "terminal": True, "epoch": epoch, "taskId": tid, "stage": ev["stage"],
                "state": ev_type, "summary": ev.get("summary") or f"Task {tid} {ev_type}",
                "expectedHeadSha": ev["head"], "originKind": "worker-pause",
                "originRequest": ev["request"], "originEvent": ev_type,
                "originRunId": observed_run_id, "originReceiptId": rid,
            }
    # Pre-flow contract validation (I-32): invalid notification (e.g. duplicate options) aborts with ZERO writes!
    validate("group-notification", notif)
    return {
        "convergenceId": conv_id,
        "notificationId": nid,
        "receiptId": rid,
        "observedRunId": observed_run_id,
        "payloadDigest": p_dig,
        "closesTaskPause": not is_pub,
        "confirmSettlement": confirm_settlement,
        "groupActions": {
            "closeDecisions": [{"decisionId": d, "action": close_action} for d in close_dids],
            "rejectQueuedCommands": reject_queued,
            "notification": notif,
        },
        "recordedAt": now_iso(),
    }


def apply_group_convergence_actions(group, task_id, conv, *, epoch):
    """Apply pendingGroupConvergence atomically and idempotently to groups/*.json (I-21, I-23, I-29)."""
    actions = conv["groupActions"]
    for item in actions.get("closeDecisions") or []:
        upsert_or_transition_decision(group, decision_id=item["decisionId"], action=item["action"],
                                      reason=f"reconcile:{conv['convergenceId']}")
    cs = conv.get("confirmSettlement")
    sup_did = cs.get("supersededWorkerDecisionId") if isinstance(cs, dict) else None
    if isinstance(cs, dict) and cs.get("confirmCommandId"):
        ccmd = (group.get("commands") or {}).get(cs["confirmCommandId"])
        if ccmd is not None and ccmd.get("status") not in TERMINAL_COMMAND_STATUSES:
            ccmd.update(status="completed", completedAt=now_iso(),
                        resultRef=cs.get("resultRef") or conv["convergenceId"])
        if cs.get("confirmDecisionId"):
            upsert_or_transition_decision(group, decision_id=cs["confirmDecisionId"],
                                          action="resolved", command_id=cs["confirmCommandId"],
                                          command_op="reconcile.confirm", reason=cs.get("reason"))
    if sup_did:
        upsert_or_transition_decision(group, decision_id=sup_did, action="resolved-externally",
                                      reason=f"confirmed-reconcile:{conv['convergenceId']}")
    targets = extract_convergence_targets(conv, task_id)
    for cid, cmd in (group.get("commands") or {}).items():
        if not isinstance(cmd, dict):
            continue
        if command_matches_convergence_targets(cid, cmd, targets) and cmd.get("status") in ("queued", "claimed"):
            cmd.update(status="rejected", rejectedReason="superseded_by_reconcile", rejectedAt=now_iso())
            for o in group.get("outbox") or []:
                if o.get("commandId") == cid and is_pending_outbox(o):
                    o["state"] = "superseded"
    if actions.get("notification") is None:
        task = (group.get("tasks") or {}).get(task_id)
        if isinstance(task, dict):
            task.pop("pendingContinuationCheck", None)
        return None, None
    notif = dict(actions["notification"])
    nid = notif["notificationId"]
    notes = group.setdefault("notifications", {})
    if nid in notes:
        ob = next((o for o in reversed(group.get("outbox") or [])
                   if o.get("businessKey", "").startswith(f"notification:{group['groupId']}:{nid}")
                   and is_pending_outbox(o)), None)
    else:
        notif["epoch"] = epoch
        # Heal pre-fix frozen legacy Stage 1 planning notifications carrying both expectedPlanGuard and mislabeled pauseKind (C25).
        if (notif.get("kind") == "decision.required"
                and notif.get("pauseKind") == "product-decision"
                and notif.get("expectedPlanGuard")):
            notif.pop("pauseKind", None)
        validate("group-notification", notif)
        if notif["kind"] == "decision.required":
            upsert_or_transition_decision(group, decision_id=notif["decisionId"],
                                          action="open", notification=notif)
        notes[nid] = notif
        ob = {
            "outboxId": "ob-" + uuid4().hex[:12], "kind": "notification.deliver",
            "businessKey": f"notification:{group['groupId']}:{nid}",
            "targetThreadId": group["leadThreadId"], "epoch": epoch, "ownerRole": "dispatcher",
            "deliveryClientRequestId": str(uuid4()), "frozenPayload": notif,
            "acked": False, "createdAt": now_iso(),
        }
        group.setdefault("outbox", []).append(ob)
    task = (group.get("tasks") or {}).get(task_id)
    if isinstance(task, dict):
        task.pop("pendingContinuationCheck", None)
    return notif, ob


def resume_convergence(repo, *, group_id, task_id, dispatcher_thread, epoch):
    """Idempotently finish a crashed two-phase cross-file convergence (I-21)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    scope_id = existing["groupScopeId"]
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        with flow_store.transaction(repo, scope_id, task_id, write=False) as rec:
            conv = rec.get("pendingGroupConvergence") if rec else None
        if conv is None:
            return {"resumed": False, "status": "no_pending_convergence", "taskId": task_id, "outbox": None}
        notif, ob = apply_group_convergence_actions(group, task_id, conv, epoch=epoch)
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=False):
        with flow_store.transaction(repo, scope_id, task_id, write=True) as rec:
            if rec and (rec.get("pendingGroupConvergence") or {}).get("convergenceId") == conv["convergenceId"]:
                rec.pop("pendingGroupConvergence", None)
    return {"resumed": True, "convergenceId": conv["convergenceId"], "notification": notif,
            "outbox": format_delivery(ob)}


def _assess_generation(rec, receipt, run_observation, *, scope_id, task_id):
    """Single pure generation-staleness & ordinal assessment shared by pre-auth and write-tx (C1, C14)."""
    ev = receipt["event"]
    prior_req, prior_run, prior_rcpt = continuation.resolve_legacy_predecessor(receipt, rec)
    lkey = receipt.get("logicalKey") or continuation.compute_logical_key(
        scope_id, task_id, prior_req, prior_run, prior_rcpt, ev["event"], ev["head"]
    )
    cur_req = (rec.get("command") or {}).get("request")
    cur_run = rec.get("run") or ""
    cur_rcpt = rec.get("receipt") or ""
    obs_ord = run_observation.get("runOrdinal")
    cur_ord = run_observation.get("currentRecordRunOrdinal")
    if cur_ord is None:
        cur_ord = rec.get("lastRunOrdinal")
    stale = (prior_req != cur_req or prior_run != cur_run or prior_rcpt != cur_rcpt)
    if not stale and obs_ord is not None and cur_ord is not None and obs_ord <= cur_ord:
        stale = True
    return {
        "stale": stale, "logicalKey": lkey,
        "priorReq": prior_req, "priorRun": prior_run, "priorRcpt": prior_rcpt,
        "curReq": cur_req, "obsOrd": obs_ord, "curOrd": cur_ord,
    }


def reconcile_receipt(repo, *, group_id, task_id, dispatcher_thread, epoch,
                      receipt_id, run_observation, publication=None,
                      confirm_command_id=None, _simulate_crash_after_flow=False):
    """Bounded Dispatcher reconciliation of a continuation, AC-2 result, or publication receipt."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    scope_id = existing["groupScopeId"]
    rpath, receipt = continuation.find_receipt_by_id(repo, group_id, receipt_id)
    require(receipt is not None and rpath is not None, f"unknown receiptId: {receipt_id}")
    is_pub = receipt.get("kind") == "pr.published" or rpath.name.startswith(f"pub-{group_id}-")
    is_cont = receipt.get("kind") == "continuation" or rpath.name.startswith(f"cont-{group_id}-")
    khint = "pr.published" if is_pub else ("continuation" if is_cont else "result")
    receipt = continuation.validate_receipt_shape(receipt, kind_hint=khint)
    require(receipt.get("taskId") == task_id, "receiptId does not belong to taskId")
    p_dig = receipt.get("payloadDigest") or continuation.canonical_payload_digest(receipt.get("event") or receipt)
    stored = receipt  # `settlement` compares the file as it was read.
    receipt = dict(receipt, receiptId=receipt.get("receiptId") or receipt_id, payloadDigest=p_dig)
    observed_run_id = (run_observation or {}).get("runId")
    require(isinstance(observed_run_id, str) and observed_run_id.strip(), "runObservation.runId required")
    observed_run_id = observed_run_id.strip()

    def closed_by_settlement(group):
        """The answer for a publication that nobody needs any more. A late wake then writes and sends nothing."""
        if not is_pub or not settlement.is_superseded((group.get("tasks") or {}).get(task_id), stored,
                                                      receipt["receiptId"]):
            return None
        return {"action": "duplicate", "kind": settlement.COMMAND_REASON, "receiptId": receipt["receiptId"],
                "outbox": None}

    # Phase 0 (strictly read-only): single disposition check + pub-* Gate 1 zero-write pre-check for apply path (I-30, C1, C6).
    is_reject_confirm_hint = bool(
        confirm_command_id
        and ((existing.get("commands") or {}).get(confirm_command_id) or {}).get("op") == "reconcile.confirm"
        and ((existing.get("commands") or {}).get(confirm_command_id) or {}).get("decision") == "reject"
    )
    with flow_store.transaction(repo, scope_id, task_id, write=False) as ro_rec:
        require(ro_rec and ro_rec.get("version") == 2 and ro_rec.get("groupId") == group_id,
                "reconcile applies only to local-v2 grouped tasks")
        disp0, payload0 = _classify_reconcile_entry(
            ro_rec, receipt=receipt, p_dig=p_dig, observed_run_id=observed_run_id,
            is_pub=is_pub, confirm_command_id=confirm_command_id,
        )
        if disp0 == "duplicate":
            return payload0
        if disp0 == "proceed" and (closed := closed_by_settlement(existing)):
            return closed
        if disp0 == "proceed" and is_pub and not is_reject_confirm_hint:
            _check_pub_gate1_local(ro_rec, receipt, publication)

    # Lock order: group(EX, rank 3) -> task(EX, rank 4) -> slot_lock (continuation_receipt, rank 6) -> standard_evidence (SH, rank 7).
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        # Single unified disposition under group EX BEFORE authorize_command (C1).
        with flow_store.transaction(repo, scope_id, task_id, write=False) as pre_rec:
            disp_pre, payload_pre = _classify_reconcile_entry(
                pre_rec, receipt=receipt, p_dig=p_dig, observed_run_id=observed_run_id,
                is_pub=is_pub, confirm_command_id=confirm_command_id,
            )
            pre_snap = dict(pre_rec) if pre_rec else {}
        if disp_pre == "duplicate":
            return payload_pre
        if disp_pre == "proceed" and (closed := closed_by_settlement(group)):
            return closed
        if disp_pre == "resume":
            conv = payload_pre
            notif, ob = apply_group_convergence_actions(group, task_id, conv, epoch=epoch)
            action_out = "resumed_convergence"
        else:
            # Authorize reconcile.confirm BEFORE apply-only fences (Gate 1 & generation staleness) so explicit
            # user rejection always closes open confirmDecisionId even after HEAD/prUrl or predecessor advances (C6).
            confirm_cmd, confirm_settlement = None, None
            confirm_decision_action = "apply"
            confirm_reject_conv = None
            if confirm_command_id:
                ccmd, cfrozen = authorize_command(
                    repo, group, group_id, confirm_command_id, allowed_ops=("reconcile.confirm",),
                    dispatcher_thread=dispatcher_thread, epoch=epoch, expected_task=task_id,
                )
                fcmd = cfrozen["command"]
                require(fcmd.get("receiptId") == receipt["receiptId"]
                        and fcmd.get("payloadDigest") == p_dig
                        and fcmd.get("observedRunId") == observed_run_id,
                        "reconcile.confirm command does not match receiptId/payloadDigest/observedRunId")
                exp_head = receipt.get("head") if is_pub else (receipt.get("event") or {}).get("head")
                require(fcmd.get("expectedHeadSha") == exp_head, "reconcile.confirm expectedHeadSha mismatch")
                cdec = (group.get("decisions") or {}).get(fcmd["confirmDecisionId"])
                require(
                    isinstance(cdec, dict)
                    and cdec.get("originKind") == "dispatcher-gate"
                    and cdec.get("originReceiptId") == receipt["receiptId"]
                    and cdec.get("originRunId") == observed_run_id,
                    "reconcile.confirm decision does not match dispatcher-gate receipt/run",
                )
                if fcmd.get("supersededWorkerDecisionId"):
                    sdec = (group.get("decisions") or {}).get(fcmd["supersededWorkerDecisionId"])
                    require(
                        isinstance(sdec, dict)
                        and sdec.get("taskId") == task_id
                        and sdec.get("originKind", "worker-pause") == "worker-pause",
                        "supersededWorkerDecisionId must reference a worker-pause decision for this task",
                    )
                confirm_cmd = ccmd
                confirm_decision_action = fcmd.get("decision") or "apply"
                if confirm_decision_action == "reject":
                    # Explicit user rejection routed through crash-safe two-phase pendingGroupConvergence (C6):
                    # flow transaction records rejectedReceipts + pendingGroupConvergence; group phase completes
                    # confirmCommandId + closes confirmDecisionId; final phase clears pendingGroupConvergence.
                    conv_id = digest([group_id, task_id, receipt["receiptId"], observed_run_id, p_dig, "reject"])[:16]
                    confirm_reject_conv = {
                        "convergenceId": conv_id,
                        "kind": "reject_receipt",
                        "notificationId": None,
                        "receiptId": receipt["receiptId"],
                        "observedRunId": observed_run_id,
                        "payloadDigest": p_dig,
                        "closesTaskPause": False,
                        "confirmSettlement": {
                            "confirmCommandId": confirm_command_id,
                            "confirmCommandDigest": ccmd["digest"],
                            "confirmDecisionId": fcmd["confirmDecisionId"],
                            "resultRef": f"rejected:{receipt['receiptId']}",
                            "reason": f"user-rejected-receipt:{receipt['receiptId']}",
                        },
                        "groupActions": {
                            "closeDecisions": [],
                            "rejectQueuedCommands": [],
                            "notification": None,
                        },
                        "recordedAt": now_iso(),
                    }
                else:
                    confirm_settlement = {
                        "confirmCommandId": confirm_command_id,
                        "confirmCommandDigest": ccmd["digest"],
                        "confirmDecisionId": fcmd["confirmDecisionId"],
                        "supersededWorkerDecisionId": fcmd.get("supersededWorkerDecisionId"),
                    }

            if confirm_reject_conv is not None:
                conv = confirm_reject_conv
                action_out = "rejected_receipt"
                with flow_store.transaction(repo, scope_id, task_id, write=True) as rec:
                    disp_r, payload_r = _classify_reconcile_entry(
                        rec, receipt=receipt, p_dig=p_dig, observed_run_id=observed_run_id,
                        is_pub=is_pub, confirm_command_id=confirm_command_id,
                    )
                    if disp_r == "duplicate":
                        return payload_r
                    if disp_r == "resume":
                        conv = payload_r
                        action_out = "resumed_convergence"
                    else:
                        rejs = rec.setdefault("rejectedReceipts", [])
                        if not continuation.is_receipt_rejected(rec, receipt_id=receipt["receiptId"]):
                            rejs.append({
                                "receiptId": receipt["receiptId"], "payloadDigest": p_dig,
                                "observedRunId": observed_run_id, "confirmCommandId": confirm_command_id,
                                "rejectedAt": now_iso(),
                            })
                        rec["pendingGroupConvergence"] = conv
                if _simulate_crash_after_flow:
                    raise RuntimeError("simulated crash after flow commit before group convergence")
                notif, ob = apply_group_convergence_actions(group, task_id, conv, epoch=epoch)
            else:
                # Apply path fences: Gate 1 for pub-* (if skipped by hint), generation staleness BEFORE sibling check (C1, C14).
                if is_pub and is_reject_confirm_hint:
                    _check_pub_gate1_local(pre_snap, receipt, publication)
                conflicting_siblings = []
                if not is_pub:
                    gen0 = _assess_generation(pre_snap, receipt, run_observation, scope_id=scope_id, task_id=task_id)
                    if gen0["stale"]:
                        lp, _ = continuation.record_late_conflict(
                            repo, group_id=group_id, task_id=task_id, logical_key=gen0["logicalKey"],
                            receipt_id=receipt["receiptId"], payload_digest=p_dig,
                            reason="stale_predecessor_or_non_monotonic_ordinal",
                            observed_run_id=observed_run_id,
                        )
                        raise ValueError(f"late receipt rejected against current generation (audit: {lp.name})")
                    conflicting_siblings = continuation.list_conflicting_siblings(
                        repo, group_id=group_id, task_id=task_id,
                        logical_key=gen0["logicalKey"], payload_digest=p_dig, receipt_id=receipt["receiptId"],
                        record=pre_snap,
                    )
                obs_state, obs_meta = _evaluate_run_observation(
                    group_id, pre_snap, receipt, run_observation,
                    confirm_cmd=confirm_cmd, conflicting_siblings=conflicting_siblings, repo=repo,
                )
                task_entry = group.setdefault("tasks", {}).setdefault(task_id, {"taskId": task_id, "transportMode": "local-v2"})
                if obs_state == "await_run_completion":
                    task_entry["pendingContinuationCheck"] = {
                        "state": "waiting", "receiptId": receipt["receiptId"], "runId": observed_run_id,
                        "epoch": epoch, "updatedAt": now_iso(),
                    }
                    return {"action": "await_run_completion", "pendingContinuationCheck": task_entry["pendingContinuationCheck"], "outbox": None}
                if obs_state in ("terminal_error", "wait_timeout_no_next", "host_wait_unsupported"):
                    task_entry["pendingContinuationCheck"] = {
                        "state": obs_state, "receiptId": receipt["receiptId"], "runId": observed_run_id,
                        "epoch": epoch, "updatedAt": now_iso(),
                    }
                    nid = f"alert-{digest([group_id, task_id, receipt['receiptId'], observed_run_id, obs_state])[:14]}"
                    notif, ob = _emit_group_alert_or_confirm(
                        group, kind="milestone", task_id=task_id, epoch=epoch, notification_id=nid,
                        summary=f"Task {task_id} continuation {obs_state} on run {observed_run_id} ({obs_meta.get('status', '')})",
                        extra={"state": obs_state, "originKind": "dispatcher-gate",
                               "originRunId": observed_run_id, "originReceiptId": receipt["receiptId"]},
                    )
                    return {"action": obs_state, "notification": notif, "outbox": format_delivery(ob)}
                if obs_state == "confirm_required":
                    did = f"confirm-{digest([group_id, task_id, receipt['receiptId'], observed_run_id])[:12]}"
                    nid = f"confn-{digest([group_id, task_id, receipt['receiptId'], observed_run_id])[:12]}"
                    exp_head = receipt.get("head") if is_pub else (receipt.get("event") or {}).get("head")
                    notif, ob = _emit_group_alert_or_confirm(
                        group, kind="decision.required", task_id=task_id, epoch=epoch, notification_id=nid,
                        decision_id=did, options=["Confirm and apply receipt", "Reject receipt"],
                        recommendation="Confirm and apply receipt", expected_head=exp_head,
                        summary=f"Confirm human-direct receipt {receipt['receiptId']} on run {observed_run_id} ({obs_meta.get('reason')})",
                        extra={"originKind": "dispatcher-gate", "originRunId": observed_run_id, "originReceiptId": receipt["receiptId"]},
                    )
                    return {"action": "confirm_required", "confirmDecisionId": did, "reason": obs_meta.get("reason"),
                            "notification": notif, "outbox": format_delivery(ob)}

                # Verified provenance — enter flow write transaction with slot lock & generation fence (I-28, I-30, I-32).
                conv = None
                action_out = None
                with flow_store.transaction(repo, scope_id, task_id, write=True) as rec:
                    # Re-assert identical disposition helper inside write locks (C1).
                    disp_w, payload_w = _classify_reconcile_entry(
                        rec, receipt=receipt, p_dig=p_dig, observed_run_id=observed_run_id,
                        is_pub=is_pub, confirm_command_id=confirm_command_id,
                    )
                    if disp_w == "duplicate":
                        return payload_w
                    if disp_w == "resume":
                        conv = payload_w
                        action_out = "resumed_convergence"

                    if conv is None:
                        req_id = receipt.get("priorRequest") or receipt.get("request") or (rec.get("command") or {}).get("request")
                        with continuation.slot_lock(repo, group_id, task_id, req_id):
                            if is_pub:
                                require((rec.get("command") or {}).get("request") == req_id,
                                        "publication receipt request does not match active command request")
                                ok_g2, g2_reason = _check_pub_gate2_remote(rec, receipt, publication)
                                if not ok_g2:
                                    return {"action": g2_reason, "receiptId": receipt["receiptId"], "outbox": None}
                                conv = _build_convergence_plan(
                                    group, rec, receipt=receipt, observed_run_id=observed_run_id,
                                    is_pub=True, epoch=epoch, confirm_settlement=confirm_settlement,
                                )
                                settled_entry = {
                                    "receiptId": receipt["receiptId"], "payloadDigest": p_dig,
                                    "observedRunId": observed_run_id, "notificationId": conv["notificationId"],
                                    "prUrl": receipt["prUrl"], "head": receipt["head"],
                                    "recordedAt": now_iso(),
                                }
                                if rec.get("visualGate"):
                                    settled_entry["visual"] = gate.accepted(
                                        gate.require_open(rec["worker"], receipt["head"], "publish", rec))
                                rec.setdefault("settledPublications", []).append(settled_entry)
                                rec["reportedPublication"] = dict(settled_entry)
                                rec["pendingGroupConvergence"] = conv
                                action_out = "published"
                            else:
                                # Branch B generation fence FIRST, then sibling conflict check (I-28, C1, C14).
                                ev = receipt["event"]
                                gen = _assess_generation(rec, receipt, run_observation, scope_id=scope_id, task_id=task_id)
                                lkey = gen["logicalKey"]
                                cur_req = gen["curReq"]
                                prior_rcpt = gen["priorRcpt"]
                                obs_ord = gen["obsOrd"]
                                cur_ord = gen["curOrd"]
                                if gen["stale"]:
                                    lp, _ = continuation.record_late_conflict(
                                        repo, group_id=group_id, task_id=task_id, logical_key=lkey,
                                        receipt_id=receipt["receiptId"], payload_digest=p_dig,
                                        reason="stale_predecessor_or_non_monotonic_ordinal",
                                        observed_run_id=observed_run_id,
                                    )
                                    raise ValueError(f"late receipt rejected against current generation (audit: {lp.name})")
                                if obs_ord is not None and cur_ord is not None:
                                    require(obs_ord > cur_ord, "observedRunOrdinal must be strictly greater than currentRecordRunOrdinal")
                                continuation.assert_no_receipt_conflict(
                                    repo, group_id=group_id, task_id=task_id, request_id=req_id,
                                    logical_key=lkey, payload_digest=p_dig,
                                    receipt_id=receipt["receiptId"], prior_receipt=prior_rcpt,
                                    observed_run_id=observed_run_id,
                                    assistant_messages=run_observation.get("assistantMessages"),
                                    confirmed=(confirm_cmd is not None),
                                    locked=True,
                                    record=rec,
                                )
                                # Preview transition on a shallow copy to extract pauseKind/planGuard & validate notification BEFORE committing!
                                preview = dict(rec)
                                action_out = delivery.apply_event_transition(preview, ev, publication=publication)
                                conv = _build_convergence_plan(
                                    group, preview, receipt=receipt, observed_run_id=observed_run_id,
                                    is_pub=False, epoch=epoch, confirm_settlement=confirm_settlement,
                                    pause_kind=preview.get("pauseKind"), plan_guard=preview.get("planGuard"),
                                )
                                # Archive superseded bound run/receipt into history[] if already had a receipt.
                                if rec.get("run") and rec.get("receipt"):
                                    hist_sup = {
                                        "request": cur_req, "run": rec["run"], "receipt": rec["receipt"],
                                        "batch": rec.get("batch"), "payloadDigest": rec.get("receiptPayloadDigest"),
                                        "supersededByContinuation": receipt["receiptId"],
                                    }
                                    if rec.get("sidecarReceiptId"):
                                        hist_sup["sidecarReceiptId"] = rec["sidecarReceiptId"]
                                    rec.setdefault("history", []).append(hist_sup)
                                action_out = delivery.apply_event_transition(rec, ev, publication=publication)
                                rec["event"] = ev["event"]
                                rec["receivedHead"] = ev["head"]
                                rec["run"] = observed_run_id
                                rec["receipt"] = receipt["receiptId"]
                                rec["sidecarReceiptId"] = receipt["receiptId"]
                                rec["receiptPayloadDigest"] = p_dig
                                if obs_ord is not None:
                                    rec["lastRunOrdinal"] = obs_ord
                                rec.setdefault("continuationAudit", []).append({
                                    "receiptId": receipt["receiptId"], "observedRunId": observed_run_id,
                                    "provenance": obs_meta.get("provenance"), "recordedAt": now_iso(),
                                })
                                rec["pendingGroupConvergence"] = conv
                if _simulate_crash_after_flow:
                    raise RuntimeError("simulated crash after flow commit before group convergence")
                notif, ob = apply_group_convergence_actions(group, task_id, conv, epoch=epoch)

    # Clear pendingGroupConvergence after group commit succeeded.
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=False):
        with flow_store.transaction(repo, scope_id, task_id, write=True) as rec:
            if rec and (rec.get("pendingGroupConvergence") or {}).get("convergenceId") == conv["convergenceId"]:
                rec.pop("pendingGroupConvergence", None)
    res = {
        "action": action_out, "convergenceId": conv["convergenceId"],
        "receiptId": receipt["receiptId"], "observedRunId": observed_run_id,
        "notification": notif, "outbox": format_delivery(ob),
    }
    if isinstance(conv.get("confirmSettlement"), dict) and conv["confirmSettlement"].get("confirmDecisionId"):
        res["confirmDecisionId"] = conv["confirmSettlement"]["confirmDecisionId"]
    return res
