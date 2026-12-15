"""Project-group command gate, outbox reconciliation, Autonomous permit/merge gates, and dual-track write fence."""
from uuid import uuid4

from .contracts import digest, require, validate
from .group_receipts import (
    bind_cleanup_run,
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
    VALID_TRANSPORT_MODES, autonomous_group_paths, autonomous_project_key,
    command_file_path, file_lock, find_group, group_transaction,
    is_pending_outbox, load_frozen_command, normalize_target_ref, now_iso,
    publish_immutable_json, read_private_json, rebind_lead_outbox, refresh_threshold,
)

__all__ = [
    "autonomous_group_paths", "autonomous_project_key", "bind_cleanup_run",
    "check_flow_write_fence", "claim", "complete", "freeze_cleanup_intent",
    "load_standard_evidence", "notify", "pending_deliveries", "permit",
    "read_result_sidecar", "set_remote_task_state", "settle_cleanup",
    "standard_evidence_path", "standard_evidence_transaction", "submit",
    "verify_merge_gate", "write_cleanup_receipt", "write_result_sidecar",
]


def _enqueue_refresh_outbox(group, *, reason="threshold", command_id=None):
    dispatcher = group.get("activeDispatcherThreadId")
    epoch = group["epoch"]
    outbox = group.setdefault("outbox", [])
    existing = next(
        (x for x in outbox
         if x.get("kind") == "dispatcher.refresh" and x.get("epoch") == epoch
         and x.get("targetThreadId") == dispatcher and x.get("state") == "pending"),
        None,
    )
    if existing is not None:
        return existing
    seq = int(group.get("refreshSeq", 0)) + 1
    group["refreshSeq"] = seq
    item = {
        "outboxId": "ob-" + uuid4().hex[:12], "kind": "dispatcher.refresh",
        "businessKey": f"dispatcher.refresh:{group['groupId']}:e{epoch}:s{seq}",
        "targetThreadId": dispatcher, "epoch": epoch, "refreshSeq": seq,
        "state": "pending", "freshContext": True, "deliveryClientRequestId": str(uuid4()),
        "frozenPayload": {
            "kind": "dispatcher.refresh", "groupId": group["groupId"],
            "epoch": epoch, "refreshSeq": seq, "reason": reason,
        },
        "commandId": command_id, "acked": False, "createdAt": now_iso(),
    }
    outbox.append(item)
    return item


def submit(repo, command, *, payload=None):
    """Validate and submit a closed group command; publish immutable file only after admission (I-4, I-5, C13)."""
    validate("group-command", command)
    group_id = command["groupId"]
    target_ref = normalize_target_ref(command["targetRef"])
    require(target_ref == command["targetRef"], "unnormalized targetRef")
    cmd_id = command["commandId"]
    envelope = {"command": command, "payload": payload}
    body_digest = digest(envelope)
    with group_transaction(repo, target_ref, write=True) as group:
        require(group and group["groupId"] == group_id, "group not found or mismatched")
        require(group.get("status", "active") == "active", "project group is closed")
        commands = group.setdefault("commands", {})
        if cmd_id in commands:
            existing = commands[cmd_id]
            require(existing["digest"] == body_digest, "commandId conflict with different payload digest")
            outbox = next((o for o in group.get("outbox", [])
                           if o.get("commandId") == cmd_id and is_pending_outbox(o)), None)
            if outbox is None:
                outbox = next((o for o in group.get("outbox", []) if o.get("commandId") == cmd_id), None)
            return {"submitted": True, "idempotent": True, "command": existing, "outbox": outbox}
        op = command["op"]
        if op == "task.resolve":
            dec = (group.get("decisions") or {}).get(command["decisionId"])
            require(dec is not None and dec.get("status") == "open",
                    "decision missing, expired or already resolved")
            if dec.get("taskId") and command.get("taskId"):
                require(dec["taskId"] == command["taskId"], "decisionId does not belong to taskId")
        if op == "task.launch":
            mode = command["transportMode"]
            require(mode in VALID_TRANSPORT_MODES, "invalid transportMode")
            tasks = group.setdefault("tasks", {})
            t_entry = tasks.get(command["taskId"])
            if t_entry is not None:
                require(t_entry["transportMode"] == mode, "cannot change frozen task transportMode")
        # All admission checks passed — publish immutable command file create-only before mutating group state (C13).
        published_digest = publish_immutable_json(command_file_path(repo, group_id, cmd_id), envelope)
        require(published_digest == body_digest, "command digest mismatch")
        if op == "task.launch" and command["taskId"] not in group.setdefault("tasks", {}):
            group["tasks"][command["taskId"]] = {
                "taskId": command["taskId"], "transportMode": command["transportMode"],
                "status": "queued", "launchCommandId": cmd_id, "createdAt": now_iso(),
            }
        entry = {
            "commandId": cmd_id, "op": op, "taskId": command.get("taskId"),
            "stage": command.get("stage"), "decisionId": command.get("decisionId"),
            "expectedHeadSha": command.get("expectedHeadSha"),
            "transportMode": command.get("transportMode"),
            "authSource": command["authSource"],
            "autonomousSessionId": command.get("autonomousSessionId"),
            "decisionAuditId": command.get("decisionAuditId"),
            "evidenceRef": command["evidenceRef"], "digest": body_digest,
            "status": "queued", "claimedEpoch": None, "permitCommittedAt": None,
            "createdAt": now_iso(),
        }
        commands[cmd_id] = entry
        if op == "dispatcher.refresh":
            outbox_item = _enqueue_refresh_outbox(group, reason="explicit-command", command_id=cmd_id)
        else:
            outbox_item = {
                "outboxId": "ob-" + uuid4().hex[:12], "kind": "command.wake",
                "businessKey": f"command.wake:{group_id}:{cmd_id}:e{group['epoch']}",
                "targetThreadId": group.get("activeDispatcherThreadId"),
                "epoch": group["epoch"], "commandId": cmd_id,
                "deliveryClientRequestId": str(uuid4()),
                "frozenPayload": {
                    "kind": "command.wake", "groupId": group_id,
                    "commandId": cmd_id, "op": op, "epoch": group["epoch"],
                },
                "acked": False, "createdAt": now_iso(),
            }
            group.setdefault("outbox", []).append(outbox_item)
        return {"submitted": True, "idempotent": False, "command": entry, "outbox": outbox_item}


def claim(repo, *, group_id, dispatcher_thread, epoch, command_id=None, claim_refresh_seq=None):
    """Disk-first Dispatcher claim & refresh-claim before scanning receipts (I-11, I-17)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        require(group.get("activeDispatcherThreadId") == dispatcher_thread and group["epoch"] == epoch,
                "stale or unauthorized dispatcher epoch")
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
        commands = group.get("commands") or {}
        claimed = []
        if command_id is not None:
            cmd = commands.get(command_id)
            require(cmd is not None, "unknown commandId")
            if cmd["status"] == "queued":
                cmd.update(status="claimed", claimedEpoch=epoch, claimedBy=dispatcher_thread, claimedAt=now_iso())
            elif cmd["status"] in ("claimed", "permit_committed") and cmd.get("claimedEpoch", 0) <= epoch:
                cmd["claimedEpoch"] = epoch
                cmd["claimedBy"] = dispatcher_thread
            else:
                raise ValueError(f"command {command_id} cannot be claimed in status {cmd['status']}")
            claimed.append(cmd)
        else:
            for cid in sorted(commands.keys(), key=lambda k: commands[k].get("createdAt", "")):
                cmd = commands[cid]
                if cmd["status"] == "queued":
                    cmd.update(status="claimed", claimedEpoch=epoch, claimedBy=dispatcher_thread, claimedAt=now_iso())
                    claimed.append(cmd)
        open_cmds = [c for c in commands.values()
                     if c["status"] in ("claimed", "permit_committed", "dispatched", "reconcile_required")]
        return {
            "groupId": group_id, "epoch": epoch, "claimedRefresh": claimed_refresh,
            "claimed": claimed, "openCommands": open_cmds, "tasks": group.get("tasks") or {},
        }


def permit(repo, *, group_id, command_id, dispatcher_thread, epoch, session_id=None):
    """Serialize Autonomous execution permit with disable under autonomous_session -> group (I-6, I-8)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    target_ref = existing["targetRef"]
    sess_file, sess_lock = autonomous_group_paths(repo, group_id, target_ref)
    if not sess_lock.parent.exists():
        sess_lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with file_lock(sess_lock, "autonomous_session", write=True):
        with group_transaction(repo, target_ref, write=True) as group:
            require(group.get("activeDispatcherThreadId") == dispatcher_thread and group["epoch"] == epoch,
                    "stale or unauthorized dispatcher epoch")
            cmd = (group.get("commands") or {}).get(command_id)
            require(cmd is not None, "unknown commandId")
            require(cmd["authSource"] == "autonomous-policy", "permit applies only to autonomous commands")
            # Bind strictly to the frozen command's autonomousSessionId; never borrow a later session (C3).
            frozen = load_frozen_command(repo, group_id, command_id)
            cmd_session = (frozen.get("command") or {}).get("autonomousSessionId") if frozen else cmd.get("autonomousSessionId")
            require(cmd_session, "missing autonomousSessionId on command")
            if session_id is not None:
                require(session_id == cmd_session, "explicit --session does not match command autonomousSessionId")
            want_session = cmd_session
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
            if cmd["status"] == "permit_committed" and cmd.get("permitSessionId") == want_session:
                return {"permitted": True, "idempotent": True, "status": "permit_committed",
                        "commandId": command_id, "sessionId": want_session}
            if not active:
                if cmd["status"] in ("queued", "claimed"):
                    cmd.update(status="rejected", rejectedReason=reason, rejectedAt=now_iso())
                return {"permitted": False, "status": cmd["status"], "reason": reason,
                        "commandId": command_id, "ACTIVE": 0}
            require(cmd["status"] == "claimed" and cmd.get("claimedEpoch") == epoch,
                    "command must be claimed in current epoch before permit")
            cmd.update(status="permit_committed", permitCommittedAt=now_iso(),
                       permitEpoch=epoch, permitSessionId=want_session)
            return {"permitted": True, "idempotent": False, "status": "permit_committed",
                    "commandId": command_id, "sessionId": want_session, "ACTIVE": 1}


def verify_merge_gate(repo, *, group_id, command_id, pr_observation,
                      dispatcher_thread=None, epoch=None):
    """Just-in-time live PR/CI/Codex/PR-identity verification fenced by active Dispatcher epoch (I-16, C3/C4)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        require(dispatcher_thread and epoch is not None
                and group.get("activeDispatcherThreadId") == dispatcher_thread
                and group["epoch"] == epoch,
                "stale or unauthorized dispatcher epoch for verify-merge")
        cmd = (group.get("commands") or {}).get(command_id)
        require(cmd is not None and cmd["op"] == "pr.merge", "unknown pr.merge command")
        expected_head = cmd["expectedHeadSha"]
        if cmd["status"] == "completed" and cmd.get("reconciledMergedAt"):
            return {"allowed": False, "action": "reconciled_merged",
                    "expectedHeadSha": expected_head, "commandId": command_id}
        if cmd["status"] not in ("claimed", "permit_committed", "held") or cmd.get("claimedEpoch") != epoch:
            return {"allowed": False, "action": "hold",
                    "reasons": [f"command_not_executable_in_status:{cmd['status']}"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        if cmd["authSource"] == "autonomous-policy" and (
                not cmd.get("permitCommittedAt") or cmd.get("permitEpoch") != epoch):
            return {"allowed": False, "action": "hold",
                    "reasons": ["autonomous_permit_not_committed"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        # Verify PR identity against frozen command/payload when recorded (C4).
        frozen = load_frozen_command(repo, group_id, command_id)
        fcmd = (frozen.get("command") or {}) if frozen else {}
        fpay = (frozen.get("payload") or {}) if frozen else {}
        want_pr_num = fcmd.get("prNumber") if fcmd.get("prNumber") is not None else (fpay.get("prNumber") if isinstance(fpay, dict) else None)
        want_pr_url = fcmd.get("prUrl") or (fpay.get("prUrl") if isinstance(fpay, dict) else None)
        want_repo = fpay.get("repository") if isinstance(fpay, dict) else None
        if want_pr_num is not None and pr_observation.get("prNumber") != want_pr_num:
            return {"allowed": False, "action": "hold", "reasons": ["pr_number_mismatch"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        if want_pr_url and pr_observation.get("prUrl") != want_pr_url:
            return {"allowed": False, "action": "hold", "reasons": ["pr_url_mismatch"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        if want_repo and pr_observation.get("repository") != want_repo:
            return {"allowed": False, "action": "hold", "reasons": ["pr_repository_mismatch"],
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        if pr_observation.get("prState") == "merged" and pr_observation.get("mergedHeadSha") == expected_head:
            cmd.update(status="completed", reconciledMergedAt=now_iso())
            return {"allowed": False, "action": "reconciled_merged",
                    "expectedHeadSha": expected_head, "commandId": command_id}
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
        if reasons:
            cmd.update(status="held", holdReasons=reasons, heldAt=now_iso())
            return {"allowed": False, "action": "hold", "reasons": reasons,
                    "expectedHeadSha": expected_head, "decisionAuditId": cmd.get("decisionAuditId")}
        return {"allowed": True, "action": "merge", "expectedHeadSha": expected_head, "commandId": command_id}


def complete(repo, *, group_id, command_id, dispatcher_thread, epoch,
             status="completed", result_ref=None, error=None):
    require(status in ("completed", "rejected", "held", "reconcile_required", "dispatched"),
            "invalid command status")
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        require(group.get("activeDispatcherThreadId") == dispatcher_thread and group["epoch"] == epoch,
                "stale or unauthorized dispatcher epoch")
        cmd = (group.get("commands") or {}).get(command_id)
        require(cmd is not None, "unknown commandId")
        prev_status = cmd.get("status")
        if prev_status in ("completed", "rejected"):
            require(status == prev_status,
                    f"cannot overwrite terminal command status {prev_status} with {status}")
            return {
                "command": cmd, "idempotent": True,
                "completedOpsSinceRefresh": group.get("completedOpsSinceRefresh", 0),
                "refreshOutbox": None,
            }
        cmd.update(status=status, completedAt=now_iso())
        if result_ref is not None:
            cmd["resultRef"] = result_ref
        if error is not None:
            cmd["error"] = error
        if cmd["op"] == "task.resolve" and status == "completed" and cmd.get("decisionId"):
            dec = (group.get("decisions") or {}).get(cmd["decisionId"])
            if dec is not None:
                dec.update(status="resolved", resolvedByCommandId=command_id, resolvedAt=now_iso())
        refresh_item = None
        if status == "completed" and cmd["op"] != "dispatcher.refresh":
            group["completedOpsSinceRefresh"] = int(group.get("completedOpsSinceRefresh", 0)) + 1
            if group["completedOpsSinceRefresh"] >= refresh_threshold(group):
                refresh_item = _enqueue_refresh_outbox(group, reason="threshold")
        return {
            "command": cmd, "idempotent": False,
            "completedOpsSinceRefresh": group.get("completedOpsSinceRefresh", 0),
            "refreshOutbox": refresh_item,
        }


def notify(repo, notification, *, dispatcher_thread):
    validate("group-notification", notification)
    existing = find_group(repo, group_id=notification["groupId"], strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        require(group.get("activeDispatcherThreadId") == dispatcher_thread
                and group["epoch"] == notification["epoch"],
                "stale or unauthorized dispatcher epoch")
        nid = notification["notificationId"]
        notes = group.setdefault("notifications", {})
        if nid in notes:
            require(digest(notes[nid]) == digest(notification), "conflicting notificationId")
            prefix = f"notification:{group['groupId']}:{nid}"
            ob = next((o for o in reversed(group.get("outbox", []))
                       if (o.get("businessKey") == prefix or (o.get("businessKey") or "").startswith(prefix + ":"))
                       and is_pending_outbox(o)), None)
            if ob is None:
                ob = next((o for o in reversed(group.get("outbox", []))
                           if o.get("businessKey") == prefix or (o.get("businessKey") or "").startswith(prefix + ":")), None)
            return {"notified": True, "idempotent": True, "notification": notes[nid], "outbox": ob}
        notes[nid] = notification
        if notification["kind"] == "decision.required":
            did = notification["decisionId"]
            group.setdefault("decisions", {})[did] = {
                "decisionId": did, "notificationId": nid, "taskId": notification.get("taskId"),
                "status": "open", "options": notification["options"],
                "recommendation": notification["recommendation"],
                "expectedHeadSha": notification.get("expectedHeadSha"), "createdAt": now_iso(),
            }
        ob = {
            "outboxId": "ob-" + uuid4().hex[:12], "kind": "notification.deliver",
            "businessKey": f"notification:{group['groupId']}:{nid}",
            "targetThreadId": group["leadThreadId"], "epoch": group["epoch"],
            "deliveryClientRequestId": str(uuid4()), "frozenPayload": notification,
            "acked": False, "createdAt": now_iso(),
        }
        group.setdefault("outbox", []).append(ob)
        return {"notified": True, "idempotent": False, "notification": notification, "outbox": ob}


def pending_deliveries(repo, *, group_id, ack_outbox_id=None, rebind_for_current=False):
    """Unified outbox query, ack, and post-rotation/takeover rebind (I-11, C1)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    if ack_outbox_id is None and not rebind_for_current:
        pending = [o for o in (existing.get("outbox") or []) if is_pending_outbox(o)]
        return {"groupId": group_id, "epoch": existing["epoch"], "pending": pending}
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        outbox = group.setdefault("outbox", [])
        if ack_outbox_id is not None:
            matched = [o for o in outbox if o["outboxId"] == ack_outbox_id]
            require(len(matched) == 1, "unknown outboxId")
            matched[0].update(acked=True, ackedAt=now_iso())
        if rebind_for_current:
            rebind_lead_outbox(group)
            for o in list(outbox):
                if o.get("acked"):
                    continue
                if (o["kind"] == "command.wake"
                        and o.get("targetThreadId") != group.get("activeDispatcherThreadId")
                        and "supersededByEpoch" in o):
                    cid = o.get("commandId")
                    cmd = (group.get("commands") or {}).get(cid)
                    if cmd and cmd.get("status") == "queued" and not o.get("rebound"):
                        o["rebound"] = True
                        outbox.append({
                            "outboxId": "ob-" + uuid4().hex[:12], "kind": "command.wake",
                            "businessKey": f"command.wake:{group_id}:{cid}:e{group['epoch']}",
                            "targetThreadId": group.get("activeDispatcherThreadId"),
                            "epoch": group["epoch"], "commandId": cid,
                            "deliveryClientRequestId": str(uuid4()),
                            "frozenPayload": {
                                "kind": "command.wake", "groupId": group_id,
                                "commandId": cid, "op": cmd["op"], "epoch": group["epoch"],
                            },
                            "acked": False, "createdAt": now_iso(),
                        })
        pending = [o for o in outbox if is_pending_outbox(o)]
        return {"groupId": group_id, "epoch": group["epoch"], "pending": pending}


def check_flow_write_fence(group, record, *, op, dispatcher_thread, epoch,
                           command_id=None, stage=None, launch=None, retry=None,
                           approve=False, resolution=None, request_id=None,
                           worker_thread=None, run_id=None, task_id=None,
                           launch_meta=None, event=None, channel=None):
    """Pure disk dual-track write fence for grouped t3-flow-v1 v2 writes (I-10, C3/C4/C15)."""
    require(group is not None, "missing authoritative project group")
    require(group.get("activeDispatcherThreadId") == dispatcher_thread and group["epoch"] == epoch,
            "writer is not the active Dispatcher for current epoch")
    commands = group.get("commands") or {}

    def _require_claimed_command(allowed_ops, expected_task=None):
        require(command_id and command_id in commands,
                f"command-driven {op} requires an active claimed --command-id")
        cmd = commands[command_id]
        require(cmd.get("claimedEpoch") == epoch and cmd.get("op") in allowed_ops,
                "command is not claimed for this epoch and op")
        if cmd.get("authSource") == "autonomous-policy":
            require(cmd.get("status") == "permit_committed" and cmd.get("permitEpoch") == epoch,
                    "autonomous command requires committed permit in current epoch")
        else:
            require(cmd.get("status") in ("claimed", "permit_committed"),
                    "command must be claimed before execution")
        if expected_task is not None:
            require(cmd.get("taskId") == expected_task, "command taskId mismatch")
        return cmd

    if op == "prepare":
        require(group.get("status", "active") == "active", "project group is closed")
        if launch is not None and not retry:
            cmd = _require_claimed_command(("task.launch",), expected_task=task_id)
            require(cmd.get("transportMode") == "local-v2",
                    "local-v2 flow prepare requires a task.launch command with transportMode=local-v2")
            if isinstance(launch_meta, dict) and launch_meta.get("targetBranch"):
                require(normalize_target_ref(launch_meta["targetBranch"]) == group["targetRef"],
                        "launch targetBranch does not match project group targetRef")
            return "command-track"
        if approve:
            cmd = _require_claimed_command(("plan.approve",), expected_task=record.get("task"))
            require(cmd.get("expectedHeadSha") == record.get("receivedHead"),
                    "plan.approve expectedHeadSha does not match paused receivedHead")
            return "command-track"
        if resolution is not None:
            cmd = _require_claimed_command(("task.resolve", "task.steer"), expected_task=record.get("task"))
            if cmd["op"] == "task.resolve" and cmd.get("decisionId"):
                dec = (group.get("decisions") or {}).get(cmd["decisionId"])
                if dec and dec.get("taskId"):
                    require(dec["taskId"] == record.get("task"), "resolved decision belongs to another task")
            return "command-track"
        if retry:
            require(record and not record.get("run"), "retry fence requires an unbound in-flight record")
            return "event-track"
        if command_id:
            cmd = _require_claimed_command(("stage.advance",), expected_task=record.get("task"))
            require(cmd.get("stage") == stage, "stage.advance stage mismatch")
            return "command-track"
        require(record and record.get("authorized") is True
                and record.get("event") == "stage.completed" and stage in (2, 3),
                "silent stage prepare requires authorized stage.completed record")
        return "event-track"
    if op == "bind":
        require(record and record.get("command") and record["command"]["request"] == request_id,
                "bind requires matching in-flight request")
        if record.get("run"):
            require(record["run"] == run_id and record.get("thread") == worker_thread,
                    "conflicting run binding on already-bound request")
        return "event-track"
    if op == "consume":
        if record and record.get("run") == run_id and record.get("thread") == worker_thread:
            return "event-track"
        # Allow idempotent replay of an already-recorded historical receipt (C15).
        if record and record.get("thread") == worker_thread and event is not None and channel is not None:
            token = digest([run_id, channel, event])
            if any(h.get("run") == run_id and h.get("receipt") == token for h in (record.get("history") or [])):
                return "event-track"
        raise ValueError("consume requires an existing matching bound run")
    raise ValueError(f"unsupported fenced op: {op}")
