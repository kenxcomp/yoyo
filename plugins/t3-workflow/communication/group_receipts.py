"""Single-owner worker sidecar receipts (Standard, result, cleanup) and remote-legacy state (I-2, I-9, I-12, I-15)."""
from contextlib import contextmanager
from uuid import uuid4

from .contracts import digest, require, validate
from .group_store import (
    atomic_write_json,
    file_lock,
    find_group,
    group_transaction,
    now_iso,
    read_private_json,
    receipts_dir,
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


def freeze_cleanup_intent(repo, *, group_id, command_id, task_id, worker_thread,
                          expected_worktree, dispatcher_thread, epoch,
                          environment_id=None):
    """Persist immutable cleanupIntent BEFORE calling t3_thread_send (I-12, I-15)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        require(group.get("activeDispatcherThreadId") == dispatcher_thread and group["epoch"] == epoch,
                "stale or unauthorized dispatcher epoch")
        task = group.setdefault("tasks", {}).setdefault(task_id, {"taskId": task_id, "transportMode": "local-v2"})
        intent = task.get("cleanupIntent")
        if intent and intent["commandId"] == command_id:
            return {"frozen": True, "idempotent": True, "cleanupIntent": intent}
        marker = f"[t3-cleanup:{group_id}:{command_id}]"
        body = (
            f"{marker}\n"
            f"Run /t3-task-cleanup for task {task_id} (group {group_id}, command {command_id}).\n"
            f"Worktree: {expected_worktree}. Transport: {task['transportMode']}."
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
            "expectedWorktree": expected_worktree,
            "transportMode": task["transportMode"],
            "settled": False,
            "frozenAt": now_iso(),
        }
        task["cleanupIntent"] = intent
        return {"frozen": True, "idempotent": False, "cleanupIntent": intent}


def bind_cleanup_run(repo, *, group_id, command_id, task_id, dispatcher_thread, epoch,
                     cleanup_run_id=None, observed_messages=None):
    """Bind cleanupRunId directly or via unique correlationMarker scan on t3_thread_read (I-12)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        require(group.get("activeDispatcherThreadId") == dispatcher_thread and group["epoch"] == epoch,
                "stale or unauthorized dispatcher epoch")
        task = (group.get("tasks") or {}).get(task_id)
        require(task and task.get("cleanupIntent") and task["cleanupIntent"]["commandId"] == command_id,
                "missing frozen cleanupIntent")
        intent = task["cleanupIntent"]
        resolved_run = cleanup_run_id
        if resolved_run is None:
            require(isinstance(observed_messages, list), "provide cleanup_run_id or observed_messages")
            marker = intent["correlationMarker"]
            matches = [
                m for m in observed_messages
                if isinstance(m, dict) and marker in (m.get("text") or m.get("message") or "")
                and m.get("runId")
            ]
            if len(matches) != 1:
                cmd = (group.get("commands") or {}).get(command_id)
                if cmd is not None:
                    cmd["status"] = "reconcile_required"
                return {"bound": False, "status": "reconcile_required", "matchCount": len(matches)}
            resolved_run = matches[0]["runId"]
        if intent.get("cleanupRunId") is not None:
            require(intent["cleanupRunId"] == resolved_run, "conflicting cleanupRunId")
        else:
            intent["cleanupRunId"] = resolved_run
            intent["boundAt"] = now_iso()
        return {"bound": True, "cleanupRunId": resolved_run, "cleanupIntent": intent}


def write_cleanup_receipt(repo, *, group_id, command_id, worker_thread, receipt_data,
                          from_dispatcher=False, dispatcher_thread=None, epoch=None):
    """Publish single-owner cleanup sidecar receipt. Local worker path is strictly read-only on group (I-12)."""
    group = find_group(repo, group_id=group_id, strict=True)
    require(group is not None, "unknown project group")
    if from_dispatcher:
        require(group.get("activeDispatcherThreadId") == dispatcher_thread and group["epoch"] == epoch,
                "stale or unauthorized dispatcher epoch")
    else:
        matched = any(
            (t.get("cleanupIntent") or {}).get("commandId") == command_id
            and (t.get("cleanupIntent") or {}).get("workerThreadId") == worker_thread
            for t in (group.get("tasks") or {}).values()
        )
        require(matched, "worker cleanup-receipt does not match any frozen cleanupIntent")
    receipt = dict(receipt_data)
    receipt.update({
        "version": 1,
        "groupId": group_id,
        "commandId": command_id,
        "workerThreadId": worker_thread,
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
                   run_id, run_status, run_idle):
    """Verify exact terminal cleanupRunId + Step 5 sidecar before single t3_thread_organize (I-12)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        require(group.get("activeDispatcherThreadId") == dispatcher_thread and group["epoch"] == epoch,
                "stale or unauthorized dispatcher epoch")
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
                and receipt["gitStatusClean"] is True,
                "cleanup receipt verification failed")
        intent["settled"] = True
        intent["settledAt"] = now_iso()
        task["status"] = "settled"
        return {"action": "organize_once", "organizeRequired": True,
                "workerThreadId": intent["workerThreadId"], "receipt": receipt}


def set_remote_task_state(repo, *, group_id, task_id, dispatcher_thread, epoch,
                          environment_id, remote_thread_id, active_remote_run_id=None,
                          awaiting_remote_recheck=False, status=None):
    """Persist remote-legacy run bindings & honest degraded wait state (I-15)."""
    existing = find_group(repo, group_id=group_id, strict=True)
    require(existing is not None, "unknown project group")
    with group_transaction(repo, existing["targetRef"], write=True) as group:
        require(group.get("activeDispatcherThreadId") == dispatcher_thread and group["epoch"] == epoch,
                "stale or unauthorized dispatcher epoch")
        task = (group.get("tasks") or {}).get(task_id)
        require(task is not None and task.get("transportMode") == "remote-legacy",
                "remote state applies only to remote-legacy tasks")
        task.update({
            "environmentId": environment_id,
            "remoteThreadId": remote_thread_id,
            "activeRemoteRunId": active_remote_run_id,
            "awaitingRemoteRecheck": bool(awaiting_remote_recheck),
            "status": status or ("awaiting_remote_recheck" if awaiting_remote_recheck else task.get("status", "running")),
        })
        return {"task": task}
