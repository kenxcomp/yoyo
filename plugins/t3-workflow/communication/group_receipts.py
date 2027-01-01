"""Single-owner worker sidecar receipts (Standard, result, cleanup) and remote-legacy state (I-2, I-9, I-12, I-15)."""
from contextlib import contextmanager
from uuid import uuid4

from . import cleanup_correction, settlement
from .contracts import digest, require, validate
from .group_store import (
    TERMINAL_COMMAND_STATUSES,
    atomic_write_json,
    authorize_command,
    file_lock,
    find_group,
    group_transaction,
    normalize_target_ref,
    normalize_worktree_path,
    now_iso,
    read_private_json,
    receipts_dir,
    require_active_dispatcher,
    require_active_group,
    verify_frozen_launch_payload,
)
from .groups import wake


def _result_sidecar_path(repo, group_id, task_id, request_id):
    task_dig = digest([task_id])[:12]
    return receipts_dir(repo) / f"result-{group_id}-{task_dig}-{request_id}.json"


def standard_evidence_path(repo, group_id, task_id):
    task_dig = digest([task_id])[:16]
    rdir = receipts_dir(repo)
    return rdir / f"standard-{group_id}-{task_dig}.json", rdir / f"standard-{group_id}-{task_dig}.lock"


@contextmanager
def standard_evidence_transaction(repo, group_id, task_id, *, write=False):
    """Lock-ordered (rank 7: standard_evidence) atomic access to grouped Standard evidence (I-9)."""
    path, lock_path = standard_evidence_path(repo, group_id, task_id)
    if not write and not lock_path.exists():
        if not path.exists():
            yield {"version": 1, "groupId": group_id, "task": task_id,
                   "reviews": {}, "review": {}, "reviewObservation": {}}
            return
    with file_lock(lock_path, "standard_evidence", write=write):
        if path.exists():
            data = read_private_json(path)
            require(data.get("version") == 1 and data.get("groupId") == group_id
                    and data.get("task") == task_id, "corrupt standard evidence sidecar")
        else:
            data = {"version": 1, "groupId": group_id, "task": task_id,
                    "reviews": {}, "review": {}, "reviewObservation": {}}
        before = digest(data)
        yield data
        if write and before != digest(data):
            data["updatedAt"] = now_iso()
            atomic_write_json(path, data)


def load_standard_evidence(repo, record):
    """Single authoritative Standard evidence reader shared across all 4 consumers (I-9)."""
    if record.get("version") != 2 or not record.get("groupId"):
        return record
    with standard_evidence_transaction(repo, record["groupId"], record["task"], write=False) as ev:
        return dict(ev)


def write_result_sidecar(repo, *, group_id, task_id, request_id, event, worker_thread):
    """Atomic single-owner worker result sidecar (I-2). Never mutates group or flow files."""
    validate("event", event)
    path = _result_sidecar_path(repo, group_id, task_id, request_id)
    data = {
        "version": 1,
        "groupId": group_id,
        "taskId": task_id,
        "request": request_id,
        "workerThreadId": worker_thread,
        "event": event,
        "recordedAt": now_iso(),
    }
    atomic_write_json(path, data)
    return str(path)


def read_result_sidecar(repo, *, group_id, task_id, request_id):
    path = _result_sidecar_path(repo, group_id, task_id, request_id)
    if not path.exists():
        return None
    data = read_private_json(path)
    require(data.get("version") in (1, 2) and data.get("groupId") == group_id
            and data.get("taskId") == task_id and data.get("request") == request_id,
            "corrupt worker result sidecar")
    validate("event", data["event"])
    return data


def authoritative_task_binding(repo, group, task_id, *, strict=False):
    """Resolve authoritative bound (workerThreadId, worktreePath, environmentId) from group task or local-v2 flow (C4).

    strict raises when an existing flow record cannot be read.
    """
    task = (group.get("tasks") or {}).get(task_id) or {}
    bound_worker = task.get("workerThreadId") or task.get("remoteThreadId")
    bound_wt = task.get("worktreePath")
    bound_env = task.get("environmentId")
    if task.get("transportMode") == "local-v2" or (not bound_worker and not bound_wt):
        from . import store as flow_store
        try:
            with flow_store.transaction(repo, group["groupScopeId"], task_id, write=False) as rec:
                if rec:
                    bound_worker = bound_worker or rec.get("thread")
                    bound_wt = bound_wt or rec.get("worker")
                    if not bound_env and isinstance(rec.get("host"), list) and rec["host"]:
                        bound_env = rec["host"][0]
        except Exception as exc:
            if strict and not flow_store.is_absent(repo, group["groupScopeId"], task_id):
                raise ValueError(f"unreadable task binding for {task_id}") from exc
    return bound_worker, bound_wt, bound_env


def freeze_cleanup_intent(repo, *, group_id, **values):
    """Persist immutable cleanupIntent BEFORE calling t3_thread_send (I-12, I-15, C3/C4/C19)."""
    answer = _freeze_cleanup_intent(repo, group_id=group_id, **values)
    group = find_group(repo, group_id=group_id, strict=True)
    cleanup_correction.mark_started(repo, group, answer["cleanupIntent"])
    return answer


def _freeze_cleanup_intent(repo, *, group_id, command_id, task_id, worker_thread, expected_worktree, dispatcher_thread,
                           epoch, environment_id=None):
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    norm_wt = normalize_worktree_path(expected_worktree)
    from crossrepo import guard
    check_cross_repo = guard.before_freeze(repo, existing, task_id)
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
        _cmd, frozen = authorize_command(
            repo, group, group_id, command_id, allowed_ops=("task.settle",),
            dispatcher_thread=dispatcher_thread, epoch=epoch, expected_task=task_id,
        )
        fcmd = frozen["command"]
        fpay = frozen.get("payload") or {}
        if fcmd.get("taskId"):
            require(fcmd["taskId"] == task_id, "frozen task.settle taskId mismatch")
        if fcmd.get("workerThreadId"):
            require(fcmd["workerThreadId"] == worker_thread, "frozen task.settle workerThreadId mismatch")
        if isinstance(fpay, dict) and fpay.get("worktreePath"):
            require(normalize_worktree_path(fpay["worktreePath"]) == norm_wt,
                    "frozen task.settle worktreePath mismatch")
        environment_id = check_cross_repo(group, environment_id)
        # Bind strictly to authoritative task runtime record (worker, worktree, environment) OR frozen payload (C4).
        bound_worker, bound_wt, bound_env = authoritative_task_binding(repo, group, task_id)
        if bound_worker:
            require(worker_thread == bound_worker, "cleanup workerThreadId does not match bound task worker")
        else:
            require(bool(fcmd.get("workerThreadId")),
                    "task.settle requires a bound task worker or explicit workerThreadId on frozen command")
        frozen_wt = fpay.get("worktreePath") if isinstance(fpay, dict) else None
        if bound_wt:
            require(norm_wt == normalize_worktree_path(bound_wt),
                    "cleanup worktreePath does not match bound task worktree")
        else:
            require(bool(frozen_wt),
                    "task.settle requires a bound task worktreePath or explicit worktreePath in frozen payload")
        frozen_env = fpay.get("environmentId") if isinstance(fpay, dict) else None
        auth_env = bound_env or frozen_env
        if auth_env and environment_id:
            require(environment_id == auth_env, "cleanup environmentId conflicts with bound task environmentId")
        resolved_env = auth_env or environment_id or group.get("environment", "local")
        task = group.setdefault("tasks", {}).setdefault(task_id, {"taskId": task_id, "transportMode": "local-v2"})
        intent = task.get("cleanupIntent")
        def _auth_cleanup_msg(ci):
            if ci.get("dispatchRenderVersion", 1) >= 2:
                from policy.stop_guard import format_cleanup_bind_header
                hdr = format_cleanup_bind_header(repo, group_id=group_id, task_id=task_id, command_id=command_id)
                return hdr + "\n" + ci["frozenMessageBody"]
            return ci["frozenMessageBody"]
        if intent and intent["commandId"] == command_id:
            require(intent["taskId"] == task_id and intent["workerThreadId"] == worker_thread
                    and intent["environmentId"] == resolved_env
                    and normalize_worktree_path(intent["expectedWorktree"]) == norm_wt,
                    "conflicting cleanupIntent parameters")
            return {"frozen": True, "idempotent": True, "cleanupIntent": intent,
                    "authorizedMessage": _auth_cleanup_msg(intent)}
        settlement.check_replaceable(repo, group, task_id)
        marker = f"[t3-cleanup:{group_id}:{command_id}]"
        body = (
            f"{marker}\n"
            f"Run /t3-task-cleanup for task {task_id} (group {group_id}, command {command_id}).\n"
            f"Worktree: {norm_wt}. Transport: {task['transportMode']}."
        )
        intent = {
            "commandId": command_id, "taskId": task_id, "workerThreadId": worker_thread,
            "environmentId": resolved_env, "cleanupClientRequestId": str(uuid4()),
            "correlationMarker": marker, "frozenMessageBody": body,
            "dispatchRenderVersion": 2, "cleanupRunId": None, "expectedWorktree": norm_wt,
            "transportMode": task["transportMode"], "organizePending": False,
            "organizePendingRunId": None, "organizeClientRequestId": None,
            "settled": False, "frozenAt": now_iso(),
        }
        task["cleanupIntent"] = intent
        return {"frozen": True, "idempotent": False, "cleanupIntent": intent,
                "authorizedMessage": _auth_cleanup_msg(intent)}


def bind_cleanup_run(repo, *, group_id, command_id, task_id, dispatcher_thread, epoch,
                     cleanup_run_id=None, observed_messages=None):
    """Bind cleanupRunId directly or via unique-runId correlationMarker scan (I-12, C8/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        task = (group.get("tasks") or {}).get(task_id)
        require(task and task.get("cleanupIntent") and task["cleanupIntent"]["commandId"] == command_id,
                "missing frozen cleanupIntent")
        intent = task["cleanupIntent"]
        cmd = (group.get("commands") or {}).get(command_id)
        if intent.get("settled") or (cmd is not None and cmd.get("status") in TERMINAL_COMMAND_STATUSES):
            if cleanup_run_id is not None and intent.get("cleanupRunId") is not None:
                require(intent["cleanupRunId"] == cleanup_run_id, "conflicting cleanupRunId on terminal cleanup")
            return {"bound": bool(intent.get("cleanupRunId")), "cleanupRunId": intent.get("cleanupRunId"),
                    "cleanupIntent": intent, "terminal": True}
        resolved_run = cleanup_run_id
        if resolved_run is None:
            require(isinstance(observed_messages, list), "provide cleanup_run_id or observed_messages")
            marker = cleanup_correction.marker_of(intent)
            unique_runs = []
            for m in observed_messages:
                if (isinstance(m, dict) and marker in (m.get("text") or m.get("message") or "")
                        and isinstance(m.get("runId"), str) and m["runId"].strip()):
                    rid = m["runId"].strip()
                    if rid not in unique_runs:
                        unique_runs.append(rid)
            if len(unique_runs) != 1:
                if cmd is not None and cmd.get("status") not in TERMINAL_COMMAND_STATUSES:
                    cmd["status"] = "reconcile_required"
                return {"bound": False, "status": "reconcile_required", "matchCount": len(unique_runs)}
            resolved_run = unique_runs[0]
        require(resolved_run not in cleanup_correction.history_runs(intent), "this cleanup run was refused before")
        if intent.get("cleanupRunId") is not None:
            require(intent["cleanupRunId"] == resolved_run, "conflicting cleanupRunId")
        else:
            intent["cleanupRunId"] = resolved_run
            intent["boundAt"] = now_iso()
        return {"bound": True, "cleanupRunId": resolved_run, "cleanupIntent": intent}


def write_cleanup_receipt(repo, *, group_id, command_id, worker_thread, receipt_data,
                          from_dispatcher=False, dispatcher_thread=None, epoch=None):
    """Publish exclusive monotonic cleanup sidecar receipt under group(SH) -> cleanup_receipt(EX) (I-12, C8/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    path = cleanup_correction.active_path(repo, group_id, command_id)
    findings = cleanup_correction.findings_of(repo, existing, command_id, receipt_data)
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=False) as group:
        require_active_group(group, group_id)
        if from_dispatcher:
            require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        matched_intent = None
        for t in (group.get("tasks") or {}).values():
            ci = t.get("cleanupIntent") or {}
            if ci.get("commandId") == command_id and ci.get("workerThreadId") == worker_thread:
                matched_intent = ci
                break
        require(matched_intent is not None, "cleanup-receipt does not match any frozen cleanupIntent/workerThreadId")
        if matched_intent.get("transportMode") == "remote-legacy":
            require(from_dispatcher, "remote-legacy cleanup receipt must be published by active dispatcher")
        if receipt_data.get("taskId") is not None:
            require(receipt_data["taskId"] == matched_intent["taskId"],
                    "cleanup receipt taskId does not match frozen cleanupIntent")
        require(normalize_worktree_path(receipt_data.get("worktreePath", "")) ==
                normalize_worktree_path(matched_intent["expectedWorktree"]),
                "cleanup receipt worktreePath does not match frozen cleanupIntent")
        cleanup_correction.check_receipt(repo, group_id, matched_intent, receipt_data)
        bound_run = matched_intent.get("cleanupRunId")
        rcpt_run = receipt_data.get("cleanupRunId")
        if from_dispatcher:
            require(bool(bound_run) and rcpt_run == bound_run,
                    "dispatcher verified cleanup-receipt requires bound cleanupRunId matching receipt")
        elif bound_run and rcpt_run is not None:
            require(rcpt_run == bound_run, "cleanup receipt cleanupRunId does not match bound cleanupRunId")
        candidate = dict(receipt_data)
        candidate.update({
            "version": 1, "groupId": group_id, "commandId": command_id,
            "taskId": matched_intent["taskId"], "workerThreadId": worker_thread,
            "worktreePath": normalize_worktree_path(candidate["worktreePath"]),
            "status": "verified" if from_dispatcher else "pending_run_verification",
            "source": "dispatcher" if from_dispatcher else "worker",
            "correlationMarker": cleanup_correction.marker_of(matched_intent),
        })
        idempotent = False
        if from_dispatcher:
            require(not matched_intent.get("settled") and not matched_intent.get("organizePending"),
                    "cannot overwrite cleanup receipt once settlement has started")
        with cleanup_correction.receipt_lock(repo, group_id, command_id):
            if path.exists():
                prev = read_private_json(path)
                prev_core = {k: v for k, v in prev.items() if k != "recordedAt"}
                cand_core = {k: v for k, v in candidate.items() if k != "recordedAt"}
                if not from_dispatcher and digest(prev_core) == digest(cand_core):
                    receipt, idempotent = prev, True
                else:
                    require(not matched_intent.get("settled") and not matched_intent.get("organizePending"),
                            "cannot overwrite cleanup receipt once settlement has started")
                    if prev.get("status") == "verified" and not from_dispatcher:
                        raise ValueError("cannot downgrade verified cleanup receipt with worker write")
                    if prev.get("cleanupRunId") and rcpt_run and prev["cleanupRunId"] != rcpt_run:
                        raise ValueError("conflicting cleanupRunId on existing cleanup receipt")
            else:
                require(not matched_intent.get("settled") and not matched_intent.get("organizePending"),
                        "cannot overwrite cleanup receipt once settlement has started")
            if not idempotent:
                receipt = dict(candidate, recordedAt=now_iso())
                validate("group-cleanup-receipt", receipt)
                atomic_write_json(path, receipt)
    wake_args = None if from_dispatcher else wake(repo, group_id=group_id, kind="cleanup", command_id=command_id)
    return {"receiptPath": str(path), "receipt": receipt, "idempotent": idempotent, "findings": findings,
            "wake": wake_args}


def settle_cleanup(repo, *, group_id, command_id, task_id, dispatcher_thread, epoch,
                   run_id, run_status, run_idle, confirm_organized=False, extension_evidence=None):
    """Two-step cleanup settlement: persist organizePending first, finalize settled only after host confirm (I-12, C7/C8/C19).

    The first step compares the receipt with the registered build outputs and the disk, and can open a correction.
    """
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    from crossrepo import guard
    declared = guard.Declared(repo, existing, task_id)
    with cleanup_correction.FirstSettlement(
            repo, existing, declared, task_id=task_id, command_id=command_id, run_id=run_id, run_status=run_status,
            run_idle=run_idle, confirm=confirm_organized) as first:
        try:
            return _settle_under_locks(
                repo, existing, declared, first, group_id=group_id, command_id=command_id, task_id=task_id,
                dispatcher_thread=dispatcher_thread, epoch=epoch, run_id=run_id, run_status=run_status,
                run_idle=run_idle, confirm_organized=confirm_organized, extension_evidence=extension_evidence)
        except ValueError as exc:
            if first.check is not None and getattr(exc, "is_lock_busy", False):
                return first.retry(str(exc))
            raise


def _settle_under_locks(repo, existing, declared, first, *, group_id, command_id, task_id, dispatcher_thread, epoch,
                        run_id, run_status, run_idle, confirm_organized, extension_evidence):
    from crossrepo import guard
    with first.state_lock(), group_transaction(
            repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        task = (group.get("tasks") or {}).get(task_id)
        require(task and task.get("cleanupIntent") and task["cleanupIntent"]["commandId"] == command_id,
                "missing cleanupIntent")
        intent = task["cleanupIntent"]
        if intent.get("settled"):
            return {"action": "already_settled", "organizeRequired": False,
                    "workerThreadId": intent["workerThreadId"]}
        cross_repo = declared.current(group) is not None
        if cleanup_correction.is_replay(intent, run_id):
            return cleanup_correction.answer(repo, group_id, intent)
        require(intent.get("cleanupRunId") == run_id, "cleanupRunId mismatch")
        is_first = not confirm_organized and not intent.get("organizePending")
        is_correction = is_first and cleanup_correction.attempt_of(intent) > 0
        has_failed = is_correction and run_status in cleanup_correction.ENDED
        if (run_status != "completed" and not has_failed) or not run_idle:
            return {"action": "await_run_completion", "organizeRequired": False,
                    "cleanupRunId": run_id, "workerThreadId": intent["workerThreadId"]}
        rpath = cleanup_correction.active_path(repo, group_id, command_id)
        if has_failed or is_correction and not rpath.exists():
            return first.refuse(intent, read_private_json(rpath) if rpath.exists() else None,
                                evidence=extension_evidence)
        require(rpath.exists(), "missing cleanup sidecar receipt")
        receipt = read_private_json(rpath)
        validate("group-cleanup-receipt", receipt)
        require(receipt["groupId"] == group_id and receipt["commandId"] == command_id
                and receipt["workerThreadId"] == intent["workerThreadId"]
                and (receipt.get("taskId") is None or receipt["taskId"] == task_id)
                and normalize_worktree_path(receipt["worktreePath"]) == normalize_worktree_path(intent["expectedWorktree"])
                and receipt["gitStatusClean"] is True,
                "cleanup receipt verification failed")
        if intent.get("transportMode") == "remote-legacy":
            require(receipt.get("status") == "verified" and receipt.get("source") == "dispatcher",
                    "remote-legacy settlement requires dispatcher-verified cleanup receipt")
        if receipt.get("status") == "verified" or receipt.get("cleanupRunId"):
            require(receipt.get("cleanupRunId") == run_id, "cleanup receipt cleanupRunId mismatch")
        if is_first:
            refusal = first.refuse(intent, receipt, evidence=extension_evidence)
            if refusal is not None:
                return refusal
        if not confirm_organized:
            intent["organizePending"] = True
            intent["organizePendingRunId"] = run_id
            if not intent.get("organizeClientRequestId"):
                intent["organizeClientRequestId"] = str(uuid4())
            return {
                "action": "organize_once", "organizeRequired": True,
                "organizeClientRequestId": intent["organizeClientRequestId"],
                "workerThreadId": intent["workerThreadId"], "receipt": receipt,
                "buildOutputCheck": intent.get("buildOutputCheck"),
                **({"buildOutputDetails": first.check.details} if is_first and first.check.details else {}),
            }
        # C7: Confirmation strictly requires an existing organizePending recorded for this exact run_id!
        require(intent.get("organizePending") is True and intent.get("organizePendingRunId") == run_id,
                "cannot confirm organize before organizePending is persisted for this cleanupRunId")
        record = settlement.flow_record(repo, group, task_id)
        at = now_iso()
        intent["organizePending"] = False
        intent["settled"] = True
        intent["settledAt"] = at
        task["status"] = "settled"
        closed, deferred = settlement.close(repo, group, task_id, command_id, record, at)
        if cross_repo:
            guard.close_questions(group, task_id, command_id)
        from visualgate import gate
        gate.remove_marker(intent["expectedWorktree"], group["groupScopeId"], task_id)
        return {"action": "settled", "organizeRequired": False, "closed": closed, "deferred": deferred,
                "workerThreadId": intent["workerThreadId"], "receipt": receipt,
                "buildOutputCheck": intent.get("buildOutputCheck"),
                "refusedReceipts": [str(path) for path in cleanup_correction.refused_receipts(repo, group_id, intent)]}


def set_remote_task_state(repo, *, group_id, task_id, dispatcher_thread, epoch,
                          environment_id, remote_thread_id, active_remote_run_id=None,
                          awaiting_remote_recheck=False, status=None,
                          worktree_path=None, launch_client_request_id=None, worker_read=None):
    """Persist runtime bindings for remote-legacy & local-direct-legacy tasks (I-15, C12/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    from crossrepo import guard
    check_cross_repo = guard.before_state(
        repo, existing, task_id, worktree=worktree_path, worker_read=worker_read, status=status,
    )
    with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        task = (group.get("tasks") or {}).get(task_id)
        require(task is not None and task.get("transportMode") in ("remote-legacy", "local-direct-legacy"),
                "task runtime state applies only to remote-legacy or local-direct-legacy tasks")
        update = {
            "environmentId": environment_id,
            "workerThreadId": remote_thread_id,
            "remoteThreadId": remote_thread_id,
            "activeRemoteRunId": active_remote_run_id,
            "awaitingRemoteRecheck": bool(awaiting_remote_recheck),
            "status": status or ("awaiting_remote_recheck" if awaiting_remote_recheck else task.get("status", "running")),
        }
        if worktree_path:
            update["worktreePath"] = normalize_worktree_path(worktree_path)
        if launch_client_request_id:
            update["launchClientRequestId"] = launch_client_request_id
        check_cross_repo(group, update)
        task.update(update)
        return {"task": task}


def is_legacy_plan_approval_decision(repo, group, dec, *, record=None):
    """Recognize a legacy Stage 1 planning decision card (including pre-fix frozen/persisted mislabeled cards) (C25)."""
    if not isinstance(dec, dict):
        return False
    if dec.get("originKind", "worker-pause") != "worker-pause":
        return False
    dec_pg = dec.get("expectedPlanGuard")
    if not (isinstance(dec_pg, str) and dec_pg.strip()):
        return False
    tid = dec.get("taskId")
    if not (isinstance(tid, str) and tid.strip()):
        return False
    if record is None:
        if repo is None or not isinstance(group, dict) or not group.get("groupScopeId"):
            return False
        from . import store as flow_store
        try:
            with flow_store.transaction(repo, group["groupScopeId"], tid, write=False) as rec:
                record = dict(rec) if rec else None
        except Exception:
            return False
    if not isinstance(record, dict):
        return False
    # Explicit product-decision ALWAYS has pauseKind == "product-decision" and no planGuard;
    # legacy Stage 1 planning pause has pauseKind is None + matching planGuard + matching receipt.
    if record.get("pauseKind") is not None:
        return False
    if record.get("planGuard") != dec_pg:
        return False
    origin_rcpt = dec.get("originReceiptId")
    if origin_rcpt:
        from .continuation import matches_flow_receipt
        if not matches_flow_receipt(repo, record, origin_rcpt):
            return False
    return True


def check_flow_write_fence(group, record, *, op, dispatcher_thread, epoch,
                           group_id=None, command_id=None, stage=None, launch=None, retry=None,
                           approve=False, resolution=None, request_id=None,
                           worker_thread=None, run_id=None, task_id=None,
                           launch_obj=None, resolution_text=None, repo=None,
                           event=None, channel=None, out_meta=None):
    """Pure disk dual-track write fence for grouped t3-flow-v1 v2 writes (I-10, I-29, I-32, C1)."""
    expected_gid = group_id if group_id is not None else (group["groupId"] if group else None)
    require_active_dispatcher(group, expected_gid, dispatcher_thread, epoch)
    if isinstance(record, dict) and record.get("pendingGroupConvergence") is not None:
        raise ValueError(
            "reconcile_required: unfinished pendingGroupConvergence must be resumed before advancing flow state"
        )

    def _auth(allowed_ops, expected_task=None, cid=None):
        eff_cid = cid or command_id
        require(bool(eff_cid), f"command-driven {op} requires an active claimed --command-id")
        return authorize_command(
            repo, group, expected_gid, eff_cid, allowed_ops=allowed_ops,
            dispatcher_thread=dispatcher_thread, epoch=epoch, expected_task=expected_task,
        )

    def _check_res_text(cmd, frozen):
        if repo is not None:
            fcmd = frozen["command"]
            expected_txt = fcmd.get("choice") if cmd["op"] == "task.resolve" else fcmd.get("summary")
            if expected_txt:
                require(isinstance(resolution_text, str) and resolution_text.strip() == expected_txt.strip(),
                        f"resolution text must exactly match frozen {cmd['op']} content")

    if op == "prepare":
        if retry:
            require(record and not record.get("run") and record.get("command")
                    and record["command"].get("request") == retry,
                    "retry fence requires an unbound in-flight record")
            ab = record.get("authorizedBy") if isinstance(record.get("authorizedBy"), dict) else None
            if ab is not None:
                eff_cid = command_id or ab.get("commandId")
                require(eff_cid == ab.get("commandId"), "retry commandId does not match frozen authorizedBy")
                allowed = (ab["op"],) if ab.get("op") else (("plan.approve",) if approve else ("task.resolve", "task.steer"))
                cmd, frozen = _auth(allowed, expected_task=record.get("task"), cid=eff_cid)
                require(cmd["digest"] == ab.get("commandDigest"), "frozen command digest changed on retry")
                if ab.get("op") == "plan.approve" or approve:
                    require(approve and cmd["op"] == "plan.approve", "retry must repeat --approve-plan")
                    require(cmd.get("expectedHeadSha") == record.get("receivedHead"),
                            "plan.approve expectedHeadSha does not match paused receivedHead")
                else:
                    require(resolution is not None, "retry must repeat --resolution")
                    _check_res_text(cmd, frozen)
                if out_meta is not None:
                    out_meta["authorizedBy"] = ab
                    out_meta["legacyPlanConfirmed"] = bool(ab.get("legacyConfirmed"))
                return "command-track"
            if approve:
                cmd, _frozen = _auth(("plan.approve",), expected_task=record.get("task"))
                require(cmd.get("expectedHeadSha") == record.get("receivedHead"),
                        "plan.approve expectedHeadSha does not match paused receivedHead")
                if out_meta is not None and record.get("pauseKind") is None and record.get("planGuard"):
                    out_meta["legacyPlanConfirmed"] = True
                return "command-track"
            if resolution is not None:
                cmd, frozen = _auth(("task.resolve", "task.steer"), expected_task=record.get("task"))
                _check_res_text(cmd, frozen)
                return "command-track"
            return "event-track"
        if launch is not None:
            cmd, frozen = _auth(("task.launch",), expected_task=task_id)
            require(cmd.get("transportMode") == "local-v2",
                    "local-v2 flow prepare requires a task.launch command with transportMode=local-v2")
            lmeta = (launch_obj.get("meta") or {}) if isinstance(launch_obj, dict) else {}
            if lmeta.get("targetBranch"):
                require(normalize_target_ref(lmeta["targetBranch"]) == group["targetRef"],
                        "launch targetBranch does not match project group targetRef")
            if repo is not None:
                verify_frozen_launch_payload(frozen.get("payload"), launch_obj)
            return "command-track"
        if approve:
            cmd, frozen = _auth(("plan.approve",), expected_task=record.get("task"))
            require(cmd.get("expectedHeadSha") == record.get("receivedHead"),
                    "plan.approve expectedHeadSha does not match paused receivedHead")
            require(not any(h.get("authorizedCommandId") == command_id for h in (record.get("history") or [])),
                    "commandId was already used to authorize an earlier dispatch")
            require(record.get("pauseKind") != "product-decision",
                    "paused decision is a product-decision, not plan-approval")
            fcmd = frozen["command"]
            dec = None
            if fcmd.get("decisionId"):
                dec = (group.get("decisions") or {}).get(fcmd["decisionId"])
                require(dec is not None and dec.get("status") == "open",
                        "plan.approve decision missing or not open")
                if dec.get("taskId"):
                    require(dec["taskId"] == record.get("task"), "plan.approve decision belongs to another task")
                if dec.get("originReceiptId"):
                    from .continuation import matches_flow_receipt
                    require(matches_flow_receipt(repo, record, dec["originReceiptId"]),
                            "plan.approve decision originReceiptId does not match active paused receipt")
                if dec.get("pauseKind") and dec["pauseKind"] != "plan-approval":
                    require(
                        is_legacy_plan_approval_decision(repo, group, dec, record=record),
                        "decision is not a plan-approval pause",
                    )
            if fcmd.get("originReceiptId"):
                from .continuation import matches_flow_receipt
                require(matches_flow_receipt(repo, record, fcmd["originReceiptId"]),
                        "plan.approve originReceiptId does not match active paused receipt")
            exp_pg = fcmd.get("expectedPlanGuard") or (dec.get("expectedPlanGuard") if dec else None)
            legacy_confirmed = bool(record.get("pauseKind") is None and exp_pg and exp_pg == record.get("planGuard"))
            if out_meta is not None:
                out_meta["authorizedBy"] = {
                    "commandId": command_id, "commandDigest": cmd["digest"], "op": "plan.approve",
                    "decisionId": fcmd.get("decisionId"), "consumedPauseReceiptId": record.get("receipt"),
                    "expectedPlanGuard": exp_pg or record.get("planGuard"),
                }
                out_meta["legacyPlanConfirmed"] = legacy_confirmed
            return "command-track"
        if resolution is not None:
            cmd, frozen = _auth(("task.resolve", "task.steer"), expected_task=record.get("task"))
            require(not any(h.get("authorizedCommandId") == command_id for h in (record.get("history") or [])),
                    "commandId was already used to authorize an earlier dispatch")
            if cmd["op"] == "task.resolve" and cmd.get("decisionId"):
                dec = (group.get("decisions") or {}).get(cmd["decisionId"])
                require(dec is not None and dec.get("status") == "open",
                        "resolved decision missing or no longer open")
                if dec.get("taskId"):
                    require(dec["taskId"] == record.get("task"), "resolved decision belongs to another task")
                if dec.get("originReceiptId") and record.get("receipt"):
                    from .continuation import matches_flow_receipt
                    require(matches_flow_receipt(repo, record, dec["originReceiptId"]),
                            "resolved decision originReceiptId does not match active paused receipt")
            _check_res_text(cmd, frozen)
            if out_meta is not None:
                out_meta["authorizedBy"] = {
                    "commandId": command_id, "commandDigest": cmd["digest"], "op": cmd["op"],
                    "decisionId": cmd.get("decisionId"), "consumedPauseReceiptId": record.get("receipt"),
                }
            return "command-track"
        if command_id:
            cmd, _frozen = _auth(("stage.advance",), expected_task=record.get("task"))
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
        if record and record.get("thread") == worker_thread and event is not None and channel is not None:
            token = digest([run_id, channel, event])
            if any(h.get("run") == run_id and h.get("receipt") == token for h in (record.get("history") or [])):
                return "event-track"
        raise ValueError("consume requires an existing matching bound run")
    raise ValueError(f"unsupported fenced op: {op}")
