"""Single-owner worker sidecar receipts (Standard, result, cleanup) and remote-legacy state (I-2, I-9, I-12, I-15)."""
from contextlib import contextmanager
from uuid import uuid4

from .contracts import digest, require, validate
from .group_store import (
    atomic_write_json,
    file_lock,
    find_group,
    group_transaction,
    load_frozen_command,
    normalize_target_ref,
    normalize_worktree_path,
    now_iso,
    read_private_json,
    receipts_dir,
    require_active_dispatcher,
    verify_frozen_launch_payload,
)
from .groups import wake


def _result_sidecar_path(repo, group_id, task_id, request_id):
    task_dig = digest([task_id])[:12]
    return receipts_dir(repo) / f"result-{group_id}-{task_dig}-{request_id}.json"


def _cleanup_sidecar_path(repo, group_id, command_id):
    return receipts_dir(repo) / f"cleanup-{group_id}-{command_id}.json"


def standard_evidence_path(repo, group_id, task_id):
    task_dig = digest([task_id])[:16]
    rdir = receipts_dir(repo)
    return rdir / f"standard-{group_id}-{task_dig}.json", rdir / f"standard-{group_id}-{task_dig}.lock"


@contextmanager
def standard_evidence_transaction(repo, group_id, task_id, *, write=False):
    """Lock-ordered (rank 4: standard_evidence) atomic access to grouped Standard evidence (I-9)."""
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
    require(data.get("version") == 1 and data.get("groupId") == group_id
            and data.get("taskId") == task_id and data.get("request") == request_id,
            "corrupt worker result sidecar")
    validate("event", data["event"])
    return data


def _authoritative_task_binding(repo, group, task_id):
    """Resolve authoritative bound (workerThreadId, worktreePath) from group task or local-v2 flow (C4)."""
    task = (group.get("tasks") or {}).get(task_id) or {}
    bound_worker = task.get("workerThreadId") or task.get("remoteThreadId")
    bound_wt = task.get("worktreePath")
    if task.get("transportMode") == "local-v2" or (not bound_worker and not bound_wt):
        from . import store as flow_store
        try:
            with flow_store.transaction(repo, group["groupScopeId"], task_id, write=False) as rec:
                if rec:
                    bound_worker = bound_worker or rec.get("thread")
                    bound_wt = bound_wt or rec.get("worker")
        except Exception:
            pass
    return bound_worker, bound_wt


def freeze_cleanup_intent(repo, *, group_id, command_id, task_id, worker_thread,
                          expected_worktree, dispatcher_thread, epoch,
                          environment_id=None):
    """Persist immutable cleanupIntent BEFORE calling t3_thread_send (I-12, I-15, C3/C4/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    norm_wt = normalize_worktree_path(expected_worktree)
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        cmd = (group.get("commands") or {}).get(command_id)
        require(cmd is not None and cmd.get("op") == "task.settle" and cmd.get("claimedEpoch") == epoch,
                "cleanup requires a claimed task.settle command in current epoch")
        if cmd.get("authSource") == "autonomous-policy":
            require(bool(cmd.get("permitCommittedAt")) and cmd.get("permitEpoch") == epoch
                    and cmd.get("status") in ("permit_committed", "held"),
                    "autonomous task.settle requires committed permit in current epoch")
        else:
            require(cmd.get("status") in ("claimed", "permit_committed"),
                    "task.settle command must be claimed before freezing cleanupIntent")
        if cmd.get("taskId") is not None:
            require(cmd["taskId"] == task_id, "task.settle command taskId mismatch")
        frozen = load_frozen_command(repo, group_id, command_id)
        fcmd = (frozen.get("command") or {}) if frozen else {}
        fpay = (frozen.get("payload") or {}) if frozen else {}
        if fcmd.get("taskId"):
            require(fcmd["taskId"] == task_id, "frozen task.settle taskId mismatch")
        if fcmd.get("workerThreadId"):
            require(fcmd["workerThreadId"] == worker_thread, "frozen task.settle workerThreadId mismatch")
        if isinstance(fpay, dict) and fpay.get("worktreePath"):
            require(normalize_worktree_path(fpay["worktreePath"]) == norm_wt,
                    "frozen task.settle worktreePath mismatch")
        # Bind strictly to authoritative task runtime record OR frozen command/payload (C4).
        bound_worker, bound_wt = _authoritative_task_binding(repo, group, task_id)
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
        task = group.setdefault("tasks", {}).setdefault(task_id, {"taskId": task_id, "transportMode": "local-v2"})
        intent = task.get("cleanupIntent")
        if intent and intent["commandId"] == command_id:
            require(intent["taskId"] == task_id and intent["workerThreadId"] == worker_thread
                    and normalize_worktree_path(intent["expectedWorktree"]) == norm_wt,
                    "conflicting cleanupIntent parameters")
            return {"frozen": True, "idempotent": True, "cleanupIntent": intent}
        marker = f"[t3-cleanup:{group_id}:{command_id}]"
        body = (
            f"{marker}\n"
            f"Run /t3-task-cleanup for task {task_id} (group {group_id}, command {command_id}).\n"
            f"Worktree: {norm_wt}. Transport: {task['transportMode']}."
        )
        intent = {
            "commandId": command_id,
            "taskId": task_id,
            "workerThreadId": worker_thread,
            "environmentId": environment_id or group.get("environment", "local"),
            "cleanupClientRequestId": str(uuid4()),
            "correlationMarker": marker,
            "frozenMessageBody": body,
            "cleanupRunId": None,
            "expectedWorktree": norm_wt,
            "transportMode": task["transportMode"],
            "organizePending": False,
            "organizePendingRunId": None,
            "organizeClientRequestId": None,
            "settled": False,
            "frozenAt": now_iso(),
        }
        task["cleanupIntent"] = intent
        return {"frozen": True, "idempotent": False, "cleanupIntent": intent}


def bind_cleanup_run(repo, *, group_id, command_id, task_id, dispatcher_thread, epoch,
                     cleanup_run_id=None, observed_messages=None):
    """Bind cleanupRunId directly or via unique-runId correlationMarker scan (I-12, C8/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        task = (group.get("tasks") or {}).get(task_id)
        require(task and task.get("cleanupIntent") and task["cleanupIntent"]["commandId"] == command_id,
                "missing frozen cleanupIntent")
        intent = task["cleanupIntent"]
        resolved_run = cleanup_run_id
        if resolved_run is None:
            require(isinstance(observed_messages, list), "provide cleanup_run_id or observed_messages")
            marker = intent["correlationMarker"]
            unique_runs = []
            for m in observed_messages:
                if (isinstance(m, dict) and marker in (m.get("text") or m.get("message") or "")
                        and isinstance(m.get("runId"), str) and m["runId"].strip()):
                    rid = m["runId"].strip()
                    if rid not in unique_runs:
                        unique_runs.append(rid)
            if len(unique_runs) != 1:
                cmd = (group.get("commands") or {}).get(command_id)
                if cmd is not None:
                    cmd["status"] = "reconcile_required"
                return {"bound": False, "status": "reconcile_required", "matchCount": len(unique_runs)}
            resolved_run = unique_runs[0]
        if intent.get("cleanupRunId") is not None:
            require(intent["cleanupRunId"] == resolved_run, "conflicting cleanupRunId")
        else:
            intent["cleanupRunId"] = resolved_run
            intent["boundAt"] = now_iso()
        return {"bound": True, "cleanupRunId": resolved_run, "cleanupIntent": intent}


def write_cleanup_receipt(repo, *, group_id, command_id, worker_thread, receipt_data,
                          from_dispatcher=False, dispatcher_thread=None, epoch=None):
    """Publish single-owner cleanup sidecar receipt under group lock; verified requires bound runId match (I-12, C8/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=False) as group:
        require(group and group.get("groupId") == group_id and group.get("status", "active") == "active",
                "unknown or closed project group")
        if from_dispatcher:
            require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        matched_intent = None
        for t in (group.get("tasks") or {}).values():
            ci = t.get("cleanupIntent") or {}
            if ci.get("commandId") == command_id and ci.get("workerThreadId") == worker_thread:
                matched_intent = ci
                break
        require(matched_intent is not None, "cleanup-receipt does not match any frozen cleanupIntent/workerThreadId")
        require(normalize_worktree_path(receipt_data.get("worktreePath", "")) ==
                normalize_worktree_path(matched_intent["expectedWorktree"]),
                "cleanup receipt worktreePath does not match frozen cleanupIntent")
        bound_run = matched_intent.get("cleanupRunId")
        rcpt_run = receipt_data.get("cleanupRunId")
        if from_dispatcher:
            # C8: Dispatcher may publish 'verified' ONLY when cleanupRunId is already bound and matches receipt!
            require(bool(bound_run) and rcpt_run == bound_run,
                    "dispatcher verified cleanup-receipt requires bound cleanupRunId matching receipt")
        elif bound_run and rcpt_run is not None:
            require(rcpt_run == bound_run, "cleanup receipt cleanupRunId does not match bound cleanupRunId")
        receipt = dict(receipt_data)
        receipt.update({
            "version": 1,
            "groupId": group_id,
            "commandId": command_id,
            "workerThreadId": worker_thread,
            "worktreePath": normalize_worktree_path(receipt["worktreePath"]),
            "status": "verified" if from_dispatcher else "pending_run_verification",
            "source": "dispatcher" if from_dispatcher else "worker",
            "correlationMarker": f"[t3-cleanup:{group_id}:{command_id}]",
            "recordedAt": now_iso(),
        })
        validate("group-cleanup-receipt", receipt)
        path = _cleanup_sidecar_path(repo, group_id, command_id)
        atomic_write_json(path, receipt)
    wake_args = None if from_dispatcher else wake(repo, group_id=group_id, kind="cleanup", command_id=command_id)
    return {"receiptPath": str(path), "receipt": receipt, "wake": wake_args}


def settle_cleanup(repo, *, group_id, command_id, task_id, dispatcher_thread, epoch,
                   run_id, run_status, run_idle, confirm_organized=False):
    """Two-step cleanup settlement: persist organizePending first, finalize settled only after host confirm (I-12, C7/C8/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
        task = (group.get("tasks") or {}).get(task_id)
        require(task and task.get("cleanupIntent") and task["cleanupIntent"]["commandId"] == command_id,
                "missing cleanupIntent")
        intent = task["cleanupIntent"]
        if intent.get("settled"):
            return {"action": "already_settled", "organizeRequired": False,
                    "workerThreadId": intent["workerThreadId"]}
        require(intent.get("cleanupRunId") == run_id, "cleanupRunId mismatch")
        if run_status != "completed" or not run_idle:
            return {"action": "await_run_completion", "organizeRequired": False,
                    "cleanupRunId": run_id, "workerThreadId": intent["workerThreadId"]}
        rpath = _cleanup_sidecar_path(repo, group_id, command_id)
        require(rpath.exists(), "missing cleanup sidecar receipt")
        receipt = read_private_json(rpath)
        validate("group-cleanup-receipt", receipt)
        require(receipt["groupId"] == group_id and receipt["commandId"] == command_id
                and receipt["workerThreadId"] == intent["workerThreadId"]
                and normalize_worktree_path(receipt["worktreePath"]) == normalize_worktree_path(intent["expectedWorktree"])
                and receipt["gitStatusClean"] is True,
                "cleanup receipt verification failed")
        if receipt.get("status") == "verified" or receipt.get("cleanupRunId"):
            require(receipt.get("cleanupRunId") == run_id, "cleanup receipt cleanupRunId mismatch")
        if not confirm_organized:
            intent["organizePending"] = True
            intent["organizePendingRunId"] = run_id
            if not intent.get("organizeClientRequestId"):
                intent["organizeClientRequestId"] = str(uuid4())
            return {
                "action": "organize_once", "organizeRequired": True,
                "organizeClientRequestId": intent["organizeClientRequestId"],
                "workerThreadId": intent["workerThreadId"], "receipt": receipt,
            }
        # C7: Confirmation strictly requires an existing organizePending recorded for this exact run_id!
        require(intent.get("organizePending") is True and intent.get("organizePendingRunId") == run_id,
                "cannot confirm organize before organizePending is persisted for this cleanupRunId")
        intent["organizePending"] = False
        intent["settled"] = True
        intent["settledAt"] = now_iso()
        task["status"] = "settled"
        return {"action": "settled", "organizeRequired": False,
                "workerThreadId": intent["workerThreadId"], "receipt": receipt}


def set_remote_task_state(repo, *, group_id, task_id, dispatcher_thread, epoch,
                          environment_id, remote_thread_id, active_remote_run_id=None,
                          awaiting_remote_recheck=False, status=None,
                          worktree_path=None, launch_client_request_id=None):
    """Persist runtime bindings for remote-legacy & local-direct-legacy tasks (I-15, C12/C19)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=True) as group:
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
        task.update(update)
        return {"task": task}


def check_flow_write_fence(group, record, *, op, dispatcher_thread, epoch,
                           command_id=None, stage=None, launch=None, retry=None,
                           approve=False, resolution=None, request_id=None,
                           worker_thread=None, run_id=None, task_id=None,
                           launch_obj=None, resolution_text=None, repo=None,
                           event=None, channel=None):
    """Pure disk dual-track write fence for grouped t3-flow-v1 v2 writes (I-10, C3/C4/C15/C19)."""
    require_active_dispatcher(group, group["groupId"] if group else None, dispatcher_thread, epoch)
    commands = group.get("commands") or {}

    def _require_claimed_command(allowed_ops, expected_task=None):
        require(command_id and command_id in commands,
                f"command-driven {op} requires an active claimed --command-id")
        cmd = commands[command_id]
        require(cmd.get("claimedEpoch") == epoch and cmd.get("op") in allowed_ops,
                "command is not claimed for this epoch and op")
        if cmd.get("authSource") == "autonomous-policy":
            require(bool(cmd.get("permitCommittedAt")) and cmd.get("permitEpoch") == epoch
                    and cmd.get("status") in ("permit_committed", "held"),
                    "autonomous command requires committed permit in current epoch")
        else:
            require(cmd.get("status") in ("claimed", "permit_committed"),
                    "command must be claimed before execution")
        if expected_task is not None:
            require(cmd.get("taskId") == expected_task, "command taskId mismatch")
        return cmd

    if op == "prepare":
        if launch is not None and not retry:
            cmd = _require_claimed_command(("task.launch",), expected_task=task_id)
            require(cmd.get("transportMode") == "local-v2",
                    "local-v2 flow prepare requires a task.launch command with transportMode=local-v2")
            lmeta = (launch_obj.get("meta") or {}) if isinstance(launch_obj, dict) else {}
            if lmeta.get("targetBranch"):
                require(normalize_target_ref(lmeta["targetBranch"]) == group["targetRef"],
                        "launch targetBranch does not match project group targetRef")
            if repo is not None:
                frozen = load_frozen_command(repo, group["groupId"], command_id)
                verify_frozen_launch_payload((frozen or {}).get("payload"), launch_obj)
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
            if repo is not None:
                frozen = load_frozen_command(repo, group["groupId"], command_id)
                fcmd = (frozen or {}).get("command") or {}
                expected_txt = fcmd.get("choice") if cmd["op"] == "task.resolve" else fcmd.get("summary")
                if expected_txt:
                    require(isinstance(resolution_text, str) and resolution_text.strip() == expected_txt.strip(),
                            f"resolution text must exactly match frozen {cmd['op']} content")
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
        if record and record.get("thread") == worker_thread and event is not None and channel is not None:
            token = digest([run_id, channel, event])
            if any(h.get("run") == run_id and h.get("receipt") == token for h in (record.get("history") or [])):
                return "event-track"
        raise ValueError("consume requires an existing matching bound run")
    raise ValueError(f"unsupported fenced op: {op}")
