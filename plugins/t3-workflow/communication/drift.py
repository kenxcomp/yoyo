"""Shared strictly read-only drift reconciliation engine for group board & watchdog (I-14, I-31)."""
import json
import os
from pathlib import Path
import subprocess

from . import continuation, transport
from .contracts import decode, digest
from .group_store import hook_state_dir, read_private_json, receipts_dir
from .state import common


def _read_flow_readonly(repo, scope_id, task_id):
    """Strictly read-only lock-free flow record reader (O_RDONLY, zero dir/lock creation, I-14)."""
    directory = common(repo) / "t3-flow-v1"
    if not directory.is_dir() or directory.is_symlink():
        return {}, None
    path = directory / (digest([scope_id, task_id]) + ".json")
    if not path.is_file() or path.is_symlink():
        return {}, None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as fh:
            data = decode(fh.read())
        return (data if isinstance(data, dict) else {}), None
    except Exception as exc:
        return {}, str(exc)


def _read_worktree_head_readonly(worktree_path):
    """Read worktree HEAD SHA strictly read-only with bounded timeout."""
    wt = Path(worktree_path)
    if not wt.is_dir():
        return None
    try:
        p = subprocess.run(
            ["git", "-C", str(wt), "rev-parse", "HEAD"],
            text=True, capture_output=True, timeout=3,
        )
        return p.stdout.strip() or None if p.returncode == 0 else None
    except Exception:
        return None


def _read_worktree_state_readonly(worktree_path):
    """Read worktree t3-workflow-state.json strictly read-only without creating locks or mutating Git."""
    wt = Path(worktree_path)
    if not wt.is_dir():
        return None, "worktree_missing"
    try:
        p = subprocess.run(
            ["git", "-C", str(wt), "rev-parse", "--git-path", "t3-workflow-state.json"],
            text=True, capture_output=True, timeout=3,
        )
        if p.returncode != 0:
            return None, "git_rev_parse_failed"
        raw_path = p.stdout.strip()
        spath = Path(raw_path) if Path(raw_path).is_absolute() else (wt / raw_path)
        if not spath.is_file() or spath.is_symlink():
            return None, None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(spath, flags)
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return (data if isinstance(data, dict) else None), None
    except Exception as exc:
        return None, str(exc)


def _scan_group_sidecars_failsoft(repo, group_id):
    """Per-item fail-soft scan of all group receipt sidecars (I-31)."""
    out = {
        "results": [], "continuations": [], "publications": [], "cleanups": [],
        "conflicts": [], "late_conflicts": [], "errors": [],
    }
    rdir = receipts_dir(repo)
    if not rdir.is_dir() or rdir.is_symlink():
        return out
    prefixes = (
        (f"result-{group_id}-", "results", "result"),
        (f"cont-{group_id}-", "continuations", "continuation"),
        (f"pub-{group_id}-", "publications", "pr.published"),
        (f"cleanup-{group_id}-", "cleanups", "cleanup"),
        (f"conflict-{group_id}-", "conflicts", None),
        (f"late-conflict-{group_id}-", "late_conflicts", None),
    )
    for entry in sorted(rdir.iterdir(), key=lambda p: p.name):
        if not entry.name.endswith(".json"):
            continue
        for pref, key, khint in prefixes:
            if entry.name.startswith(pref):
                try:
                    data = continuation.validate_receipt_shape(read_private_json(entry), kind_hint=khint)
                    out[key].append((entry.name, entry.stem, data))
                except Exception as exc:
                    out["errors"].append({"file": entry.name, "error": str(exc)})
                break
    return out


def compute_task_drift(repo, group, task_id, entry, *, sidecars=None, kenotex_ctx=None, skip_worktree=frozenset()):
    """Strictly read-only per-task drift computation for active local-v2 tasks (I-14, I-31).

    For a task in `skip_worktree` nothing is read at its worktree path. Receipts and records are still classified,
    and a receipt that only the worktree could settle stays actionable.
    """
    gid = group["groupId"]
    if group.get("status", "active") != "active":
        return {"taskId": task_id, "drifts": [], "worktreeProbeError": None, "kenotexHint": None}
    if not isinstance(entry, dict) or entry.get("transportMode") != "local-v2":
        return {"taskId": task_id, "drifts": [], "worktreeProbeError": None, "kenotexHint": None}
    if sidecars is None:
        sidecars = _scan_group_sidecars_failsoft(repo, gid)
    drifts = []
    wt_error = None
    rec, flow_err = _read_flow_readonly(repo, group["groupScopeId"], task_id)
    if flow_err:
        drifts.append({"code": "flow_read_error", "detail": flow_err})
        return {"taskId": task_id, "drifts": drifts, "worktreeProbeError": flow_err, "kenotexHint": None}

    epoch = group.get("epoch")
    dispatcher = group.get("activeDispatcherThreadId")
    if rec.get("pendingGroupConvergence") is not None:
        drifts.append({"code": "pending_group_convergence",
                       "convergenceId": rec["pendingGroupConvergence"].get("convergenceId")})

    pcc = entry.get("pendingContinuationCheck")
    if isinstance(pcc, dict) and pcc.get("state") in ("waiting", "wait_timeout_no_next", "host_wait_unsupported", "terminal_error"):
        drifts.append({"code": "pending_continuation_check", "state": pcc.get("state"), "runId": pcc.get("runId")})

    consumed_rids = {rec.get("receipt"), rec.get("sidecarReceiptId")} - {None, ""}
    for h in (rec.get("history") or []):
        if isinstance(h, dict):
            if h.get("receipt"):
                consumed_rids.add(h["receipt"])
            if h.get("sidecarReceiptId"):
                consumed_rids.add(h["sidecarReceiptId"])
    settled_pubs = {s.get("receiptId") for s in (rec.get("settledPublications") or []) if isinstance(s, dict) and s.get("receiptId")}
    active_req = (rec.get("command") or {}).get("request")

    wt_path = rec.get("worker") or entry.get("worktreePath")
    wf_state, wt_error = (None, None)
    wt_head, wt_pr_url = None, None
    is_closed_task = bool((entry.get("cleanupIntent") or {}).get("settled") or entry.get("status") in ("settled", "closed"))
    if task_id in skip_worktree:
        wt_path = None
    if wt_path and not is_closed_task:
        wf_state, wt_error = _read_worktree_state_readonly(wt_path)
        wt_head = _read_worktree_head_readonly(wt_path)
        if wf_state:
            wt_pr_url = continuation.published_pr_url(wf_state)

    unconsumed_wake_targets = []
    for _fn, stem, data in sidecars["continuations"]:
        if data.get("taskId") != task_id:
            continue
        rid = data.get("receiptId") or stem
        if continuation.classify_receipt_state(data, rec, receipt_id=rid) == "actionable":
            drifts.append({"code": "unconsumed_continuation_receipt", "receiptId": rid})
            unconsumed_wake_targets.append((rid, data, False))

    for _fn, stem, data in sidecars["publications"]:
        if data.get("taskId") != task_id:
            continue
        rid = data.get("receiptId") or stem
        if continuation.classify_receipt_state(
            data, rec, receipt_id=rid, current_pr_url=wt_pr_url, current_head=wt_head,
        ) == "actionable":
            drifts.append({"code": "unconsumed_publication_receipt", "receiptId": rid})
            unconsumed_wake_targets.append((rid, data, False))

    for _fn, stem, data in sidecars["results"]:
        if data.get("taskId") != task_id:
            continue
        rid = data.get("receiptId") or stem
        if continuation.classify_receipt_state(data, rec, receipt_id=rid) == "actionable" and data.get("request") == active_req:
            drifts.append({"code": "unconsumed_result_receipt", "receiptId": rid})
            unconsumed_wake_targets.append((rid, data, False))

    for _fn, stem, data in sidecars["cleanups"]:
        if data.get("taskId") != task_id:
            continue
        if not (entry.get("cleanupIntent") or {}).get("settled") and continuation.cleanup_needs_worker_wake(data):
            unconsumed_wake_targets.append((stem, data, True))

    if not is_closed_task:
        for _fn, _stem, data in sidecars["conflicts"]:
            if data.get("taskId") == task_id and continuation.is_conflict_marker_live(data, rec, repo=repo):
                drifts.append({"code": "receipt_conflict", "logicalKey": data.get("logicalKey")})

        for _fn, _stem, data in sidecars["late_conflicts"]:
            if data.get("taskId") == task_id:
                drifts.append({"code": "late_receipt_conflict", "receiptId": data.get("receiptId")})

    if dispatcher and epoch and not is_closed_task:
        for rid, rdata, is_cln in unconsumed_wake_targets:
            expected = transport.canonical_wake_tuple(
                group, task_id=task_id, receipt_id=rid, receipt_data=rdata, is_cleanup=is_cln,
            )
            if not continuation.has_valid_wake_ack(
                repo, gid, rid, active_epoch=epoch, active_dispatcher=dispatcher,
                receipt_digest=expected["receiptDigest"], task_id=task_id,
                client_request_id=expected["clientRequestId"],
            ):
                drifts.append({"code": "worker_wake_unacked", "receiptId": rid})

    if wt_path and not is_closed_task:
        if wt_error:
            drifts.append({"code": "worktree_probe_error", "detail": wt_error})
        elif wf_state:
            st = wf_state.get("stage")
            if st == "completed" and rec.get("event") != "task.completed":
                drifts.append({"code": "worktree_milestone_unreported", "stage": st})
            if wt_pr_url and not continuation.flow_has_settled_publication(rec, wt_pr_url, wt_head):
                drifts.append({"code": "worktree_pr_published_unreported", "prUrl": wt_pr_url})

    # Liveness-check worker Stop breaker markers strictly against Worker's OWN live debt instances (C3).
    # The debt check runs Git at the recorded path, so a skipped worktree has no such check.
    hdir = hook_state_dir(repo)
    if not is_closed_task and task_id not in skip_worktree and hdir.is_dir() and not hdir.is_symlink():
        from policy.stop_debt import breaker_marker_matches_live_debts, build_worker_binding, evaluate_role_debt
        for dp in sorted(hdir.glob(f"drift-{gid}-worker-*.json")):
            if dp.is_symlink():
                continue
            try:
                ddata = read_private_json(dp)
                if isinstance(ddata, dict) and ddata.get("taskId") == task_id:
                    wb = build_worker_binding(
                        group, task_id, rec=rec,
                        thread_id=ddata.get("threadId"),
                        worktree_path=wt_path,
                        command_id=ddata.get("commandId"),
                    )
                    live_debts = evaluate_role_debt(repo, wb)
                    if breaker_marker_matches_live_debts(ddata.get("debts"), live_debts):
                        drifts.append({"code": "stop_breaker_tripped", "file": dp.name, "debts": ddata.get("debts")})
            except Exception:
                continue

    k_hint = None
    if kenotex_ctx is not None:
        k_hint = kenotex_ctx.query_task_signal(repo, gid, task_id)
        if k_hint and k_hint.get("signalCompleted") and rec.get("event") != "task.completed" and entry.get("status") not in ("settled", "closed"):
            drifts.append({"code": "kenotex_completed_without_report", "todoId": k_hint["todoId"]})

    return {"taskId": task_id, "drifts": drifts, "worktreeProbeError": wt_error, "kenotexHint": k_hint}


def compute_group_drift(repo, group, *, kenotex_ctx=None, skip_worktree=frozenset()):
    """Unpaginated strictly read-only drift summary across ALL tasks & outbox of a group (I-14, I-31)."""
    gid = group["groupId"]
    if group.get("status", "active") != "active":
        return {
            "groupId": gid, "hasDrift": False, "groupDrifts": [],
            "taskDrifts": {}, "receiptErrors": [], "totalTasksScanned": 0,
        }
    sidecars = _scan_group_sidecars_failsoft(repo, gid)
    group_drifts = []
    lead_ob = transport.select_deliverable_outbox(group, role="lead")
    disp_ob = transport.select_deliverable_outbox(group, role="dispatcher")
    if lead_ob:
        group_drifts.append({"code": "unacked_outbox_lead", "count": len(lead_ob),
                             "outboxIds": [o["outboxId"] for o in lead_ob]})
    if disp_ob:
        group_drifts.append({"code": "unacked_outbox_dispatcher", "count": len(disp_ob),
                             "outboxIds": [o["outboxId"] for o in disp_ob]})
    if sidecars["errors"]:
        group_drifts.append({"code": "corrupt_sidecar", "count": len(sidecars["errors"])})
    tasks = group.get("tasks") or {}
    task_drifts = {}
    has_pending_conv = False
    for tid in sorted(tasks.keys()):
        res = compute_task_drift(repo, group, tid, tasks[tid], sidecars=sidecars, kenotex_ctx=kenotex_ctx,
                                 skip_worktree=skip_worktree)
        if any(d.get("code") == "pending_group_convergence" for d in res["drifts"]):
            has_pending_conv = True
        if res["drifts"] or res["worktreeProbeError"] or res["kenotexHint"]:
            task_drifts[tid] = res

    # Liveness-check group Stop breaker markers against active role binding AND live debt instances (C3).
    hdir = hook_state_dir(repo)
    if hdir.is_dir() and not hdir.is_symlink():
        from policy.stop_debt import breaker_marker_matches_live_debts, evaluate_role_debt
        for role in ("lead", "dispatcher"):
            active_tid = group.get("leadThreadId") if role == "lead" else group.get("activeDispatcherThreadId")
            if not active_tid:
                continue
            live_debts = evaluate_role_debt(repo, {"role": role, "groupId": gid, "threadId": active_tid})
            if not live_debts:
                continue
            for dp in sorted(hdir.glob(f"drift-{gid}-{role}-*.json")):
                if dp.is_symlink():
                    continue
                try:
                    ddata = read_private_json(dp)
                except Exception:
                    continue
                if not isinstance(ddata, dict):
                    continue
                if ddata.get("threadId") and ddata.get("threadId") != active_tid:
                    continue
                if not breaker_marker_matches_live_debts(ddata.get("debts"), live_debts):
                    continue
                group_drifts.append({"code": "stop_breaker_tripped_group", "role": role, "file": dp.name})
    has_drift = bool(group_drifts) or any(bool(v["drifts"]) for v in task_drifts.values())
    return {
        "groupId": gid, "hasDrift": has_drift, "groupDrifts": group_drifts,
        "taskDrifts": task_drifts, "receiptErrors": sidecars["errors"],
        "totalTasksScanned": len(tasks),
    }
