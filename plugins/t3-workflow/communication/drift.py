"""Shared strictly read-only drift reconciliation engine for group board & watchdog (I-14, I-31)."""
from collections import namedtuple
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from . import continuation, run_diagnostics, settlement, state, transport, worker_observations
from .contracts import decode, digest, require
from .group_store import hook_state_dir, read_private_json, receipts_dir
from .groups import overlay_v2_task, verify_task_identity_against_group
from .host_response import is_text
from .state import common

# What one scan has read about a task. `wf_state` is the recorded state of its worktree.
TaskFacts = namedtuple("TaskFacts", "task_id entry rec worktree wf_state")
_DAMAGED = (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError)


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


def _git_readonly(worktree, *args):
    """The output of a Git query in this worktree, or None. An inherited `GIT_*` can name another repository (I-40)."""
    p = subprocess.run(
        ["git", "-C", str(worktree), *args], text=True, capture_output=True, timeout=3,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    )
    return p.stdout.strip() if p.returncode == 0 else None


def _read_worktree_head_readonly(worktree_path):
    """Read worktree HEAD SHA strictly read-only with bounded timeout."""
    wt = Path(worktree_path)
    if not wt.is_dir():
        return None
    try:
        return _git_readonly(wt, "rev-parse", "HEAD") or None
    except Exception:
        return None


def _read_worktree_state_readonly(worktree_path):
    """Read worktree t3-workflow-state.json strictly read-only without creating locks or mutating Git.

    The result is `(state, error)`. Both are None when there is no state file.
    """
    wt = Path(worktree_path)
    if not wt.is_dir():
        return None, "worktree_missing"
    try:
        raw_path = _git_readonly(wt, "rev-parse", "--git-path", "t3-workflow-state.json")
        if not raw_path:
            return None, "git_rev_parse_failed"
        spath = (wt / raw_path).parent.resolve() / Path(raw_path).name
        try:
            fd = os.open(spath, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except FileNotFoundError:
            return None, None
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)  # Python refuses to open a directory from a descriptor.
            return None, "unsafe_state_file"
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return (data, None) if isinstance(data, dict) else (None, "invalid_state_root")
    except Exception as exc:
        return None, str(exc)


def _scan_sidecars(repo, prefixes):
    """Per-item fail-soft scan of the sidecars with these `(file name prefix, key of the answer, kind)` (I-31)."""
    out = {**{key: [] for _, key, _ in prefixes}, "errors": []}
    rdir = receipts_dir(repo)
    if not rdir.is_dir() or rdir.is_symlink():
        return out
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


def _scan_group_sidecars_failsoft(repo, group_id):
    """All receipt sidecars of a group."""
    return _scan_sidecars(repo, (
        (f"result-{group_id}-", "results", "result"),
        (f"cont-{group_id}-", "continuations", "continuation"),
        (f"pub-{group_id}-", "publications", "pr.published"),
        (f"cleanup-{group_id}-", "cleanups", "cleanup"),
        (f"conflict-{group_id}-", "conflicts", None),
        (f"late-conflict-{group_id}-", "late_conflicts", None),
    ))


def _scan_task_event_sidecars_failsoft(repo, group_id, task_id):
    """Only the results and continuations of one task. No other file is opened."""
    keys = {"result": "results", "continuation": "continuations"}
    return _scan_sidecars(repo, [(prefix, keys[kind], kind) for prefix, kind
                                 in continuation.event_receipt_prefixes(group_id, task_id).items()])


# ---- runtime diagnosis ----
def _worker_thread(facts):
    return facts.rec.get("thread") or facts.entry.get("workerThreadId")


def _receipt_verdict(repo, group, facts, sidecars):
    """(whether a receipt covers the active request, the reason why that is uncertain or None) (I-38, I-41)."""
    gid, task_id, rec = group["groupId"], facts.task_id, facts.rec
    request = rec["command"]["request"]
    wanted = {"priorRequest": request, "priorBoundRun": rec["run"], "priorReceipt": rec.get("receipt") or ""}
    # A receipt must name its own scope. Only the group scope can be absent, because the first writer has none.
    scope = {"groupId": gid, "taskId": task_id, "workerThreadId": rec["thread"]}
    is_partial = has_match = False
    for kind in ("results", "continuations"):
        for _name, stem, data in sidecars[kind]:
            if (any(data.get(name) != value for name, value in scope.items())
                    or ("groupScopeId" in data and data["groupScopeId"] != group["groupScopeId"])
                    or continuation.classify_receipt_state(data, rec, receipt_id=data.get("receiptId") or stem)
                    != "actionable"):
                continue
            present = wanted.keys() & data.keys()
            if any((data[name] or "") != wanted[name] and not (name == "priorReceipt" and not data[name])
                   for name in present):
                continue  # Another generation. Reconciliation refuses it too.
            if {"priorRequest", "priorBoundRun"} <= present:
                has_match = True
            elif present or kind == "continuations":
                is_partial = True
            else:
                try:
                    found = continuation.resolve_legacy_predecessor(data, rec)
                except ValueError:
                    continue
                has_match |= found == tuple(wanted.values())
    if has_match:
        return True, None
    if is_partial:
        return False, "partial_predecessor_metadata"
    return False, _unreadable_receipt(repo, gid, facts, sidecars["errors"])


def _unreadable_receipt(repo, gid, facts, errors):
    """Why an unreadable file can hold the report of the active request, or None.

    The name of a result holds its request, and a revision adds eight digits of its digest. The slot of the active
    request is checked first, because the name of another request can look like one of its revisions.
    """
    def slot_of(request):
        base = re.escape(continuation.normal_result_path(repo, gid, facts.task_id, request).stem)
        return re.compile(base + r"(?:-[0-9a-f]{8})?\.json")

    active = slot_of(facts.rec["command"]["request"])
    archived = [slot_of(row["request"]) for row in facts.rec.get("history") or []
                if isinstance(row, dict) and is_text(row.get("request"))]
    for prefix, kind in continuation.event_receipt_prefixes(gid, facts.task_id).items():
        for name in (error["file"] for error in errors if error["file"].startswith(prefix)):
            if kind == "continuation":
                return "unreadable_continuation"
            if active.fullmatch(name) or not any(slot.fullmatch(name) for slot in archived):
                return "unreadable_result"
    return None


def _is_in_flight(group, facts):
    """Whether the bound Worker still owes the report of the active request."""
    rec, entry = facts.rec, facts.entry
    command = rec.get("command")
    request = command.get("request") if isinstance(command, dict) else None
    return (rec.get("task") == facts.task_id and rec.get("coordinator") == group["groupScopeId"]
            and rec.get("groupId", group["groupId"]) == group["groupId"]
            and all(map(is_text, (request, rec.get("thread"), rec.get("run"))))
            and not (rec.get("event") or rec.get("receipt") or rec.get("sidecarReceiptId"))
            and rec.get("pendingGroupConvergence") is None and not entry.get("pendingContinuationCheck")
            and not any(isinstance(row, dict) and row.get("request") == request for row in rec.get("history") or [])
            and overlay_v2_task(entry, rec).get("status") == "running")


def _check_gate_owner(repo, group, facts):
    """Raise ValueError unless the recorded worktree state belongs to this task of this repository (I-37)."""
    rec, wf_state = facts.rec, facts.wf_state
    try:
        root, shared = Path(facts.worktree).resolve(strict=True), common(repo)
        require(Path(state.git(root, "rev-parse", "--show-toplevel")).resolve() == root
                and Path(wf_state["worktreeRoot"]).resolve() == root, "wrong worktree path")
        require(common(root) == shared and Path(wf_state["gitCommonDir"]).resolve() == shared, "repository mismatch")
        meta = wf_state["taskMeta"]
        verify_task_identity_against_group(repo, group, meta, facts.task_id)
        require(not rec or wf_state["taskBranch"] == rec.get("branch"), "wrong branch")
        worker = _worker_thread(facts)
        require(not worker or meta["taskThreadId"] == worker, "wrong thread")
    except _DAMAGED as exc:
        # Only a plain refusal is free of paths and raw input.
        raise ValueError(str(exc) if type(exc) is ValueError else f"damaged record ({type(exc).__name__})") from None


def _reread_gate(worktree):
    wf_state, error = _read_worktree_state_readonly(worktree)
    require(error is None, "the state cannot be read again")
    return (wf_state or {}).get("testGate")


def _orphan_finding(repo, group, facts, subject, sidecars, worker, gate):
    """The finding about an open request whose Worker has ended, or None when a report covers the request."""
    is_covered, doubt = _receipt_verdict(repo, group, facts, sidecars)
    if not is_covered and not doubt:
        # The report can have arrived during the scan.
        rec, error = _read_flow_readonly(repo, group["groupScopeId"], facts.task_id)
        again = facts._replace(rec=rec)
        names = ("command", "run", "thread", "worker")
        if error or not _is_in_flight(group, again) or any(rec.get(name) != facts.rec.get(name) for name in names):
            return None
        is_covered, doubt = _receipt_verdict(
            repo, group, again, _scan_task_event_sidecars_failsoft(repo, group["groupId"], facts.task_id))
    if is_covered:
        return None
    known = {"workerThreadId": _worker_thread(facts), "runId": subject.run, "request": subject.request}
    if doubt:
        return run_diagnostics.item(
            run_diagnostics.RECEIPT_UNCERTAIN, subject, reason=doubt, **known,
            recovery="A receipt file of this task can hold the report of the open request. Inspect that file and the "
                     "Worker thread before any other decision.")
    is_gone = worker.state == worker_observations.GONE
    return run_diagnostics.item(
        run_diagnostics.ORPHAN_TASK, subject, **known, boundRunId=subject.run, workerState=worker.state,
        observedLatestRunId=worker.latest_run, latestRunRelation=worker.relation, observedStatus=worker.status,
        activeRunId=None, observedAt=worker.observed_at, observationSource=worker.source,
        worktreePath=facts.worktree, hasActiveRun=gate.has_run, gateRunId=gate.run_id,
        recovery=("The Worker thread is gone. Look for a recoverable report in its worktree, and ask the Coordinator "
                  "for an explicit resolution or settlement of the task." if is_gone else
                  "Read the Worker thread again and inspect its worktree. Settle a recorded test-gate run first. Consume "
                  "or reconcile a verifiable report. Without one, ask the Coordinator to resume the open request on the "
                  "same Worker or to settle the task.")
                 + " Never prepare or retry a request that is bound and unreported.")


def _diagnose(repo, group, facts, sidecars, scan, links):
    """The findings about the Worker and the test-gate run of one open task."""
    rec, entry = facts.rec, facts.entry
    if settlement.is_closed(entry):
        return []
    command = rec.get("command")
    subject = run_diagnostics.Subject(
        group["groupId"], facts.task_id, command.get("request") if isinstance(command, dict) else None,
        rec.get("run") or entry.get("activeRunId"), facts.worktree)
    thread = _worker_thread(facts)
    worker = scan.evidence.observe(
        worker_observations.local_of(group, rec, thread, facts.worktree), links=links, bound_run=subject.run,
        archived={row["run"] for row in rec.get("history") or [] if isinstance(row, dict) and is_text(row.get("run"))},
        now=scan.now)
    gate = run_diagnostics.examine(
        scan, subject, (facts.wf_state or {}).get("testGate"), worker,
        check_owner=lambda: _check_gate_owner(repo, group, facts), reread=lambda: _reread_gate(facts.worktree))
    if facts.wf_state is None:
        gate = gate._replace(has_run=None)
    is_in_flight = _is_in_flight(group, facts)
    if is_text(thread) and (is_in_flight or gate.is_owned):
        scan.request_read(thread)
    found = []
    has_ended = worker.state in (worker_observations.IDLE, worker_observations.GONE)
    # A Worker that was read before its own gate run has worked since then (I-39). The gate items report that.
    if is_in_flight and has_ended and not gate.observation_predates_gate:
        found.append(_orphan_finding(repo, group, facts, subject, sidecars, worker, gate))
    found += gate.items
    reasons = [*worker.defects, *([worker.reason] if worker.reason and (is_in_flight or gate.is_owned) else [])]
    found += [run_diagnostics.item(run_diagnostics.OBSERVATION_ERROR, subject, reason=reason, workerThreadId=thread)
              for reason in reasons]
    return [finding for finding in found if finding]


def compute_task_drift(repo, group, task_id, entry, *, sidecars=None, kenotex_ctx=None, skip_worktree=frozenset(),
                       include_runtime_diagnostics=True, scan=None):
    """Strictly read-only per-task drift computation for active local-v2 tasks (I-14, I-31).

    For a task in `skip_worktree` nothing is read at its worktree path. Receipts and records are still classified,
    and a receipt that only the worktree could settle stays actionable. Without the runtime diagnostics no process is
    probed. `scan` has the saved host answers and the probe budget.
    """
    if sidecars is None and group.get("status", "active") == "active":
        sidecars = _scan_group_sidecars_failsoft(repo, group["groupId"])
    try:
        result, facts = _task_drift(repo, group, task_id, entry, sidecars, kenotex_ctx, skip_worktree)
    except _DAMAGED as exc:
        damage = _damage(exc)
        return {"taskId": task_id, "drifts": [damage], "worktreeProbeError": damage["detail"], "kenotexHint": None}
    if facts and include_runtime_diagnostics:
        scan = scan or run_diagnostics.Scan()
        links = scan.evidence.links([_worker_thread(facts)])
        try:
            result["drifts"] += _diagnose(repo, group, facts, sidecars, scan, links)
        except _DAMAGED as exc:
            result["drifts"].append(_damage(exc))
    return result


def _damage(exc):
    """The drift of a task whose record breaks its own scan, so that its siblings keep theirs (I-31).

    The text of such an error can hold paths and raw input, so only its type is shown."""
    return {"code": "flow_read_error", "detail": f"damaged record ({type(exc).__name__})"}


def _task_drift(repo, group, task_id, entry, sidecars, kenotex_ctx, skip_worktree):
    """(the drift of the records of one task, its TaskFacts). The facts are None for a task without a readable flow."""
    gid = group["groupId"]
    empty = {"taskId": task_id, "drifts": [], "worktreeProbeError": None, "kenotexHint": None}
    if group.get("status", "active") != "active":
        return empty, None
    if not isinstance(entry, dict) or entry.get("transportMode") != "local-v2":
        return empty, None
    drifts = []
    wt_error = None
    rec, flow_err = _read_flow_readonly(repo, group["groupScopeId"], task_id)
    if flow_err:
        drifts.append({"code": "flow_read_error", "detail": flow_err})
        return {"taskId": task_id, "drifts": drifts, "worktreeProbeError": flow_err, "kenotexHint": None}, None

    epoch = group.get("epoch")
    dispatcher = group.get("activeDispatcherThreadId")
    pgc, command, cleanup_intent = rec.get("pendingGroupConvergence"), rec.get("command"), entry.get("cleanupIntent")
    if isinstance(pgc, dict):
        drifts.append({"code": "pending_group_convergence", "convergenceId": pgc.get("convergenceId")})
    elif pgc is not None:
        drifts.append({"code": "flow_read_error", "detail": "invalid_pending_group_convergence"})
    if command is not None and not isinstance(command, dict):
        drifts.append({"code": "flow_read_error", "detail": "invalid_command"})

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
    active_req = command.get("request") if isinstance(command, dict) else None

    wt_path = rec.get("worker") or entry.get("worktreePath")
    wf_state, wt_error = (None, None)
    wt_head, wt_pr_url = None, None
    is_closed_task = settlement.is_closed(entry)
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
        if settlement.receipt_state(
            entry, data, rec, receipt_id=rid, current_pr_url=wt_pr_url, current_head=wt_head,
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
        is_settled = isinstance(cleanup_intent, dict) and cleanup_intent.get("settled")
        if not is_settled and continuation.cleanup_needs_worker_wake(data):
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

    result = {"taskId": task_id, "drifts": drifts, "worktreeProbeError": wt_error, "kenotexHint": k_hint}
    return result, TaskFacts(task_id, entry, rec, str(wt_path) if wt_path else None, wf_state)


def compute_group_drift(repo, group, *, kenotex_ctx=None, skip_worktree=frozenset(), include_runtime_diagnostics=True,
                        scan=None, first_task=None):
    """Unpaginated strictly read-only drift summary across ALL tasks & outbox of a group (I-14, I-31).

    The processes of `first_task` are probed first, and the order of the answer stays the same.
    """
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
    tasks, results = group.get("tasks") or {}, {}
    for tid in sorted(tasks):
        try:
            results[tid] = _task_drift(repo, group, tid, tasks[tid], sidecars, kenotex_ctx, skip_worktree)
        except _DAMAGED as exc:
            damage = _damage(exc)
            results[tid] = {"taskId": tid, "drifts": [damage], "worktreeProbeError": damage["detail"],
                            "kenotexHint": None}, None
    if include_runtime_diagnostics:
        scan = scan or run_diagnostics.Scan()
        readable = [(res, facts) for res, facts in results.values() if facts]
        # A host environment that two Workers of the group claim is not proven, so the links need every task.
        links = scan.evidence.links({thread for _, facts in readable if is_text(thread := _worker_thread(facts))})
        for res, facts in sorted(readable, key=lambda row: row[1].task_id != first_task):
            try:
                res["drifts"] += _diagnose(repo, group, facts, sidecars, scan, links)
            except _DAMAGED as exc:
                res["drifts"].append(_damage(exc))
    task_drifts = {tid: res for tid, (res, _) in results.items()
                   if res["drifts"] or res["worktreeProbeError"] or res["kenotexHint"]}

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
