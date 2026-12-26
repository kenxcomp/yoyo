"""Declarative role-local self-dischargeable Stop debt SSOT table (I-25b)."""
from dataclasses import dataclass
from pathlib import Path
import shlex
import subprocess
from typing import Callable

from communication import continuation, drift, settlement, transport
from communication.group_store import find_group, read_private_json, receipts_dir


def _flow_cmd():
    return transport.flow_cli_prefix()


@dataclass(frozen=True)
class DebtSpec:
    debt_code: str
    owner_role: str
    evaluator: Callable


def _git_head_readonly(wt_path):
    try:
        p = subprocess.run(["git", "-C", str(wt_path), "rev-parse", "--verify", "HEAD"],
                           text=True, capture_output=True, timeout=3)
        return p.stdout.strip() if p.returncode == 0 else None
    except Exception:
        return None


def _scan_task_worker_receipts(repo, group_id, task_id):
    """Read-only scan of receipts published by this Worker for (group_id, task_id)."""
    out = {"events": [], "pubs": [], "cleanups": []}
    rdir = receipts_dir(repo)
    if not rdir.is_dir() or rdir.is_symlink():
        return out
    for p in sorted(rdir.iterdir(), key=lambda x: x.name):
        if not p.name.endswith(".json") or p.is_symlink():
            continue
        is_res = p.name.startswith(f"result-{group_id}-")
        is_cont = p.name.startswith(f"cont-{group_id}-")
        is_ev = is_res or is_cont
        is_pub = p.name.startswith(f"pub-{group_id}-")
        is_cln = p.name.startswith(f"cleanup-{group_id}-")
        if not (is_ev or is_pub or is_cln):
            continue
        kind_hint = "result" if is_res else ("continuation" if is_cont else ("pr.published" if is_pub else "cleanup"))
        try:
            data = continuation.validate_receipt_shape(read_private_json(p), kind_hint=kind_hint)
        except Exception:
            continue
        if data.get("taskId") != task_id:
            continue
        rid = data.get("receiptId") or p.stem
        if is_ev:
            out["events"].append((rid, data))
        elif is_pub:
            out["pubs"].append((rid, data))
        elif is_cln:
            out["cleanups"].append((rid, data))
    return out


def build_worker_binding(group, task_id, *, rec=None, thread_id=None, worktree_path=None, command_id=None):
    """Single SSOT worker role-binding builder shared by stop_debt, stop_guard, and drift (C3)."""
    gid = group["groupId"]
    t_entry = (group.get("tasks") or {}).get(task_id) or {}
    rec_d = rec if isinstance(rec, dict) else {}
    resolved_tid = thread_id or rec_d.get("thread") or t_entry.get("workerThreadId")
    resolved_wt = worktree_path or rec_d.get("worker") or t_entry.get("worktreePath")
    resolved_cid = command_id
    if not resolved_cid:
        ci = t_entry.get("cleanupIntent")
        if (isinstance(ci, dict) and not ci.get("settled") and ci.get("commandId")
                and (not ci.get("workerThreadId") or ci.get("workerThreadId") == resolved_tid)):
            resolved_cid = ci["commandId"]
    out = {
        "role": "worker",
        "groupId": gid,
        "taskId": task_id,
        "threadId": resolved_tid,
        "worktreePath": resolved_wt,
    }
    if resolved_cid:
        out["commandId"] = resolved_cid
    return out


def _eval_worker_milestone_unreported(repo, group, binding):
    gid = group["groupId"]
    tid = binding.get("taskId")
    t_entry = (group.get("tasks") or {}).get(tid) or {}
    rec, _ = drift._read_flow_readonly(repo, group["groupScopeId"], tid)
    wt = binding.get("worktreePath") or rec.get("worker") or t_entry.get("worktreePath")
    req = (rec.get("command") or {}).get("request") or "<request>"
    w_tid = binding.get("threadId") or rec.get("thread") or t_entry.get("workerThreadId") or "<workerThreadId>"
    receipts = _scan_task_worker_receipts(repo, gid, tid)

    # Check frozen cleanupIntent if cleanup was requested
    ci = t_entry.get("cleanupIntent")
    if isinstance(ci, dict) and not ci.get("settled") and binding.get("commandId") == ci.get("commandId"):
        cid = ci["commandId"]
        has_cln = any(d.get("commandId") == cid for _, d in receipts["cleanups"])
        if not has_cln:
            return {
                "debtCode": "worker_milestone_unreported",
                "ownerRole": "worker",
                "debtKeys": [f"cleanup:{cid}"],
                "summary": f"Cleanup receipt missing for task {tid} command {cid} (write cleanup receipt JSON first, then run cleanup-receipt)",
                "remedyCommand": (
                    f"{_flow_cmd()} group cleanup-receipt --group {shlex.quote(str(gid))} "
                    f"--command {shlex.quote(str(cid))} --thread {shlex.quote(str(w_tid))} "
                    f"--file '<path-to-cleanup-receipt.json>' --deliver"
                ),
            }
        return None

    if not wt:
        return None
    wf_state, err = drift._read_worktree_state_readonly(wt)
    if err or not wf_state:
        return None
    head = _git_head_readonly(wt)
    stage = wf_state.get("stage")
    meta = wf_state.get("taskMeta") or {}
    needs_report = False
    if stage == "completed":
        needs_report = True
    elif stage == "stage2-calibrated":
        needs_report = True
    elif stage == "stage1-planning" and (meta.get("planDocRef") or meta.get("taskDir")):
        # Stage 1 ready only if plan file actually exists on disk
        plan_ref = meta.get("planDocRef") or meta.get("taskDir")
        if plan_ref and (Path(wt) / plan_ref).exists():
            needs_report = True
    if not needs_report:
        return None
    # Discharged strictly by Worker's own non-rejected published receipt matching BOTH milestone stage/event AND HEAD (C25, C6).
    for rid, data in receipts["events"]:
        if continuation.is_receipt_rejected(rec, receipt_id=rid):
            continue
        ev = data.get("event") or {}
        if not (head and ev.get("head") == head):
            continue
        ev_type = ev.get("event")
        ev_stage = ev.get("stage")
        if stage == "completed":
            if ev_type == "task.completed":
                return None
        elif stage == "stage2-calibrated":
            if ev_stage == 2 and ev_type in ("stage.completed", "task.completed", "decision.required", "blocked", "failed"):
                return None
        elif stage == "stage1-planning":
            if ev_stage == 1 and ev_type in ("stage.completed", "decision.required", "blocked", "failed"):
                return None
    npath = continuation.normal_result_path(repo, gid, tid, str(req)) if req and req != "<request>" else None
    normal_rejected = bool(npath and continuation.is_receipt_rejected(rec, receipt_id=npath.stem))
    hd_flag = " --human-direct --op-key '<op-key>'" if (rec.get("event") or normal_rejected) else ""
    if stage == "stage1-planning" and not rec.get("authorized"):
        remedy = (
            f"{_flow_cmd()} result --request {shlex.quote(str(req))} "
            f"--thread {shlex.quote(str(w_tid))}{hd_flag} "
            f"--incident '<path-to-plan-approval-incident.json>' --deliver"
        )
        summary = (
            f"Worktree stage 'stage1-planning' at HEAD {(head or '')[:10]} awaits plan-approval report "
            "(provide an incident JSON with event='decision.required', decisionKind='plan-approval', summary, options, recommendation)"
        )
    else:
        remedy = (
            f"{_flow_cmd()} result --request {shlex.quote(str(req))} "
            f"--thread {shlex.quote(str(w_tid))}{hd_flag} --deliver"
        )
        summary = f"Worktree stage '{stage}' at HEAD {(head or '')[:10]} has no published worker receipt"
    return {
        "debtCode": "worker_milestone_unreported",
        "ownerRole": "worker",
        "debtKeys": [f"milestone:{stage}:{head or ''}"],
        "summary": summary,
        "remedyCommand": remedy,
    }


def _eval_worker_pr_published_unreported(repo, group, binding):
    gid = group["groupId"]
    tid = binding.get("taskId")
    t_entry = (group.get("tasks") or {}).get(tid) or {}
    rec, _ = drift._read_flow_readonly(repo, group["groupScopeId"], tid)
    wt = binding.get("worktreePath") or rec.get("worker") or t_entry.get("worktreePath")
    if not wt:
        return None
    wf_state, err = drift._read_worktree_state_readonly(wt)
    if err or not wf_state:
        return None
    pr_url = continuation.published_pr_url(wf_state)
    if not pr_url:
        return None
    head = _git_head_readonly(wt)
    receipts = _scan_task_worker_receipts(repo, gid, tid)
    # Discharged strictly by Worker's own non-rejected pub-* or task.completed receipt for (prUrl, HEAD) (C6, C1).
    for rid, data in receipts["pubs"]:
        if continuation.is_receipt_rejected(rec, receipt_id=rid):
            continue
        if continuation.publication_matches_identity(data, pr_url, head):
            return None
    for rid, data in receipts["events"]:
        if continuation.is_receipt_rejected(rec, receipt_id=rid):
            continue
        ev = data.get("event") or {}
        if (
            ev.get("event") == "task.completed"
            and data.get("prUrl") == pr_url
            and (not head or ev.get("head") == head)
        ):
            return None
    req = (rec.get("command") or {}).get("request") or "<request>"
    w_tid = binding.get("threadId") or rec.get("thread") or t_entry.get("workerThreadId") or "<workerThreadId>"
    hd_flag = " --human-direct --op-key '<op-key>'" if rec.get("event") else ""
    return {
        "debtCode": "worker_pr_published_unreported",
        "ownerRole": "worker",
        "debtKeys": [f"pr:{pr_url}:{head or ''}"],
        "summary": f"Published PR {pr_url} at HEAD {(head or '')[:10]} has no worker publication receipt",
        "remedyCommand": (
            f"{_flow_cmd()} result --request {shlex.quote(str(req))} "
            f"--thread {shlex.quote(str(w_tid))} --pr-published{hd_flag} --deliver"
        ),
    }


def _eval_worker_wake_unacked(repo, group, binding):
    gid = group["groupId"]
    tid = binding.get("taskId")
    epoch = group.get("epoch")
    dispatcher = group.get("activeDispatcherThreadId")
    if not (epoch and dispatcher):
        return None
    t_entry = (group.get("tasks") or {}).get(tid) or {}
    rec, _ = drift._read_flow_readonly(repo, group["groupScopeId"], tid)
    req = (rec.get("command") or {}).get("request") or "<request>"
    w_tid = binding.get("threadId") or rec.get("thread") or t_entry.get("workerThreadId") or "<workerThreadId>"
    wt = binding.get("worktreePath") or rec.get("worker") or t_entry.get("worktreePath")
    cur_pr_url, cur_head = None, None
    if wt:
        wf_st, _err = drift._read_worktree_state_readonly(wt)
        cur_pr_url = continuation.published_pr_url(wf_st)
        cur_head = _git_head_readonly(wt)
    receipts = _scan_task_worker_receipts(repo, gid, tid)
    unacked_keys = []
    primary = None
    for rid, data in receipts["events"]:
        if continuation.classify_receipt_state(data, rec, receipt_id=rid) != "actionable":
            continue
        expected = transport.canonical_wake_tuple(
            group, task_id=tid, receipt_id=rid, receipt_data=data, is_cleanup=False,
        )
        if not continuation.has_valid_wake_ack(
            repo, gid, rid, active_epoch=epoch, active_dispatcher=dispatcher,
            receipt_digest=expected["receiptDigest"], task_id=tid,
            client_request_id=expected["clientRequestId"],
        ):
            unacked_keys.append(f"wake:{rid}:{epoch}:{dispatcher}:{expected['receiptDigest'][:12]}")
            if primary is None:
                hd_flag = " --human-direct" if data.get("kind") == "continuation" or data.get("humanDirect") else ""
                primary = {
                    "debtCode": "worker_wake_unacked",
                    "ownerRole": "worker",
                    "summary": f"Published receipt {rid} lacks wakeAck for active dispatcher epoch {epoch}",
                    "remedyCommand": (
                        f"{_flow_cmd()} result --request {shlex.quote(str(data.get('request') or req))} "
                        f"--thread {shlex.quote(str(w_tid))} --receipt-id {shlex.quote(str(rid))}{hd_flag} --deliver"
                    ),
                }
    for rid, data in receipts["pubs"]:
        if settlement.receipt_state(
            t_entry, data, rec, receipt_id=rid, current_pr_url=cur_pr_url, current_head=cur_head,
        ) != "actionable":
            continue
        expected = transport.canonical_wake_tuple(
            group, task_id=tid, receipt_id=rid, receipt_data=data, is_cleanup=False,
        )
        if not continuation.has_valid_wake_ack(
            repo, gid, rid, active_epoch=epoch, active_dispatcher=dispatcher,
            receipt_digest=expected["receiptDigest"], task_id=tid,
            client_request_id=expected["clientRequestId"],
        ):
            unacked_keys.append(f"wake:{rid}:{epoch}:{dispatcher}:{expected['receiptDigest'][:12]}")
            if primary is None:
                hd_flag = " --human-direct" if data.get("humanDirect") else ""
                primary = {
                    "debtCode": "worker_wake_unacked",
                    "ownerRole": "worker",
                    "summary": f"Published receipt {rid} lacks wakeAck for active dispatcher epoch {epoch}",
                    "remedyCommand": (
                        f"{_flow_cmd()} result --request {shlex.quote(str(data.get('request') or req))} "
                        f"--thread {shlex.quote(str(w_tid))} --receipt-id {shlex.quote(str(rid))} "
                        f"--pr-published{hd_flag} --deliver"
                    ),
                }
    for rid, data in receipts["cleanups"]:
        if not (t_entry.get("cleanupIntent") or {}).get("settled") and continuation.cleanup_needs_worker_wake(data):
            expected = transport.canonical_wake_tuple(
                group, task_id=tid, receipt_id=rid, receipt_data=data, is_cleanup=True,
            )
            if not continuation.has_valid_wake_ack(
                repo, gid, rid, active_epoch=epoch, active_dispatcher=dispatcher,
                receipt_digest=expected["receiptDigest"], task_id=tid,
                client_request_id=expected["clientRequestId"],
            ):
                unacked_keys.append(f"wake:{rid}:{epoch}:{dispatcher}:{expected['receiptDigest'][:12]}")
                if primary is None:
                    cid = data.get("commandId") or "<commandId>"
                    cln_path = receipts_dir(repo) / f"{rid}.json"
                    primary = {
                        "debtCode": "worker_wake_unacked",
                        "ownerRole": "worker",
                        "summary": f"Cleanup receipt {rid} lacks wakeAck for active dispatcher epoch {epoch}",
                        "remedyCommand": (
                            f"{_flow_cmd()} group cleanup-receipt --group {shlex.quote(str(gid))} "
                            f"--command {shlex.quote(str(cid))} --thread {shlex.quote(str(w_tid))} "
                            f"--file {shlex.quote(str(cln_path))} --deliver"
                        ),
                    }
    if primary is not None:
        primary["debtKeys"] = unacked_keys
        return primary
    return None


def _eval_dispatcher_outbox_unacked(repo, group, binding):
    gid = group["groupId"]
    items = transport.select_deliverable_outbox(group, role="dispatcher")
    if not items:
        return None
    return {
        "debtCode": "dispatcher_outbox_unacked",
        "ownerRole": "dispatcher",
        "debtKeys": [f"outbox:{o['outboxId']}" for o in items if isinstance(o, dict) and o.get("outboxId")],
        "summary": f"{len(items)} unacked dispatcher outbox item(s) pending delivery",
        "remedyCommand": f"{_flow_cmd()} group pending-deliveries --group {shlex.quote(str(gid))} --flush --role dispatcher",
    }


def _eval_dispatcher_convergence_pending(repo, group, binding):
    gid = group["groupId"]
    scope = group["groupScopeId"]
    disp = group.get("activeDispatcherThreadId") or binding.get("threadId") or "<dispatcher>"
    epoch = group.get("epoch") or 1
    conv_keys = []
    primary = None
    for tid in sorted((group.get("tasks") or {}).keys()):
        t_entry = group["tasks"][tid]
        if not isinstance(t_entry, dict) or t_entry.get("transportMode") != "local-v2":
            continue
        rec, _ = drift._read_flow_readonly(repo, scope, tid)
        conv = rec.get("pendingGroupConvergence")
        if conv is not None:
            cid = conv.get("convergenceId") if isinstance(conv, dict) else ""
            conv_keys.append(f"conv:{tid}:{cid or ''}")
            if primary is None:
                primary = {
                    "debtCode": "dispatcher_convergence_pending",
                    "ownerRole": "dispatcher",
                    "summary": f"Task {tid} has unfinished pendingGroupConvergence",
                    "remedyCommand": (
                        f"{_flow_cmd()} group reconcile --group {shlex.quote(str(gid))} --task {shlex.quote(str(tid))} "
                        f"--dispatcher {shlex.quote(str(disp))} --epoch {epoch} --resume-convergence --deliver"
                    ),
                }
    if primary is not None:
        primary["debtKeys"] = conv_keys
        return primary
    return None


def _eval_lead_outbox_unacked(repo, group, binding):
    gid = group["groupId"]
    items = transport.select_deliverable_outbox(group, role="lead")
    if not items:
        return None
    return {
        "debtCode": "lead_outbox_unacked",
        "ownerRole": "lead",
        "debtKeys": [f"outbox:{o['outboxId']}" for o in items if isinstance(o, dict) and o.get("outboxId")],
        "summary": f"{len(items)} unacked lead outbox item(s) pending delivery",
        "remedyCommand": f"{_flow_cmd()} group pending-deliveries --group {shlex.quote(str(gid))} --flush --role lead",
    }


def breaker_marker_matches_live_debts(recorded_debts, live_debts):
    """Single SSOT liveness match between a Stop breaker drift marker and live role debts (C3).

    Matches specific canonical debt instance keys (`debtKeys`, e.g. wake:<rid>:<epoch>:<disp>:<dig>,
    outbox:<id>, conv:<tid>:<cid>, milestone:<stage>:<head>, pr:<url>:<head>, cleanup:<cid>).
    Legacy markers lacking `debtKeys` are retired to audit-only so they never resurrect on new debts.
    """
    if not live_debts:
        return False
    live_by_code = {}
    for ld in live_debts:
        if not isinstance(ld, dict) or not ld.get("debtCode"):
            continue
        code = ld["debtCode"]
        keys = {k for k in (ld.get("debtKeys") or []) if isinstance(k, str) and k}
        live_by_code.setdefault(code, set()).update(keys)
    rec_list = [d for d in (recorded_debts or []) if isinstance(d, dict) and d.get("debtCode")]
    if not rec_list:
        return False
    for rd in rec_list:
        code = rd["debtCode"]
        if code not in live_by_code:
            continue
        rec_keys = [k for k in (rd.get("debtKeys") or []) if isinstance(k, str) and k]
        if rec_keys and (set(rec_keys) & live_by_code[code]):
            return True
    return False


DEBT_REGISTRY = (
    DebtSpec("worker_milestone_unreported", "worker", _eval_worker_milestone_unreported),
    DebtSpec("worker_pr_published_unreported", "worker", _eval_worker_pr_published_unreported),
    DebtSpec("worker_wake_unacked", "worker", _eval_worker_wake_unacked),
    DebtSpec("dispatcher_outbox_unacked", "dispatcher", _eval_dispatcher_outbox_unacked),
    DebtSpec("dispatcher_convergence_pending", "dispatcher", _eval_dispatcher_convergence_pending),
    DebtSpec("lead_outbox_unacked", "lead", _eval_lead_outbox_unacked),
)


def evaluate_role_debt(repo, binding):
    """Evaluate strictly role-local self-dischargeable Stop debts for a verified binding (I-25b)."""
    if not isinstance(binding, dict):
        return []
    role = binding.get("role")
    gid = binding.get("groupId")
    if role not in ("worker", "dispatcher", "lead") or not gid:
        return []
    group = find_group(repo, group_id=gid, strict=False)
    if not group or group.get("status", "active") != "active":
        return []
    debts = []
    for spec in DEBT_REGISTRY:
        if spec.owner_role != role:
            continue
        item = spec.evaluator(repo, group, binding)
        if item is not None:
            debts.append(item)
    return debts
