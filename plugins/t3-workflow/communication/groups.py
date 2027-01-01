"""Project Group lifecycle (bootstrap, takeover, bind/rotate Dispatcher), identity verification, board, and wake."""
import os
from pathlib import Path
from uuid import uuid4

from .contracts import digest, encode, require
from .group_store import (
    CLOSED_TASK_STATUSES,
    DEFAULT_REFRESH_THRESHOLD,
    GROUPS_DIR_NAME,
    LOCK_RANKS,
    OPEN_COMMAND_STATUSES,
    VALID_TRANSPORT_MODES,
    atomic_write_json,
    autonomous_group_paths,
    autonomous_project_key,
    commands_dir,
    ensure_private_dir,
    ensure_queued_command_wakes,
    file_lock,
    find_group,
    find_groups,
    format_delivery,
    group_path,
    group_slot_key,
    group_transaction,
    groups_dir,
    groups_root,
    is_pending_outbox,
    lock_rank_guard,
    normalize_pr_prefix,
    normalize_stream,
    normalize_target_ref,
    now_iso,
    publish_immutable_json,
    read_private_json,
    rebind_lead_outbox,
    receipts_dir,
    ref_digest,
    refresh_threshold,
    repo_groups_lock,
    require_active_group,
    require_live_lead,
    scan_groups,
)
from .state import common, project_key

__all__ = [
    "CLOSED_TASK_STATUSES", "DEFAULT_REFRESH_THRESHOLD", "GROUPS_DIR_NAME", "LOCK_RANKS",
    "VALID_TRANSPORT_MODES", "atomic_write_json", "autonomous_group_paths",
    "autonomous_project_key", "bind_dispatcher", "board", "bootstrap", "close_group",
    "commands_dir", "ensure_private_dir", "file_lock", "find_group", "find_groups", "format_delivery",
    "group_path", "group_slot_key", "group_transaction", "groups_dir", "groups_root", "is_open_task",
    "is_pending_outbox", "lock_rank_guard", "normalize_pr_prefix", "normalize_stream",
    "normalize_target_ref", "now_iso", "record_content_digest", "record_digest",
    "overlay_v2_task", "publish_immutable_json", "read_private_json", "rebind_lead_outbox", "receipts_dir",
    "ref_digest", "refresh_threshold", "repo_groups_lock", "require_active_group",
    "scan_groups", "task_is_open", "transfer_lead", "verify_task_identity", "verify_task_identity_against_group", "wake",
]


def _inherit_unbound_thread_prefs(repo, lead_thread, group_scope_id):
    """One-time copy of unbound founding-window thread overrides into groupScopeId (I-2)."""
    try:
        from settings import Settings
    except ImportError:
        import sys
        ms_dir = str(Path(__file__).resolve().parents[1] / "model-settings")
        if ms_dir not in sys.path:
            sys.path.insert(0, ms_dir)
        from settings import Settings
    from policy.preferences import copy_scope_layer_if_absent as copy_policy_layer
    src = Settings(repo, lead_thread)
    dst = Settings(repo, group_scope_id)
    src_key, dst_key = src.keys["thread"], dst.keys["thread"]
    if src_key == dst_key:
        return False
    copied_models = dst.copy_scope_layer_if_absent("thread", src_key, dst_key)
    copied_policy = copy_policy_layer("thread", src_key, dst_key)
    return copied_models or copied_policy


def transfer_lead(group, lead_thread, lead_link=""):
    """Move the lead in a group record: one history row, the new ID and link, and the pending notifications.

    Returns the rebound notifications. A takeover and an accepted rotation are the only callers.
    """
    group.setdefault("previousLeads", []).append({"threadId": group["leadThreadId"], "replacedAt": now_iso()})
    group["leadThreadId"] = lead_thread
    group["leadLink"] = lead_link or group.get("leadLink", "")
    return rebind_lead_outbox(group)


def bootstrap(repo, *, target_ref, lead_thread, project, environment="local",
              lead_link="", inherit_prefs=True, refresh_threshold_val=None,
              takeover=False, dispatcher_batch=None, expected_dispatcher_model=None,
              stream=None, pr_prefix=None, kerrigan_request=None, lead_refresh_threshold=None):
    """Create, re-enter, or explicitly take over a Project Group (I-1, I-2, I-14)."""
    require(kerrigan_request is None or not takeover, "a launch from Kerrigan never takes over a slot")
    require(isinstance(lead_thread, str) and lead_thread.strip(), "missing lead thread")
    require(isinstance(project, str) and project.strip(), "missing project ID")
    from . import lead_turns
    lead_threshold = lead_turns.parse_threshold(lead_refresh_threshold)
    norm = normalize_target_ref(target_ref)
    norm_stream = normalize_stream(stream)
    norm_pr_prefix = normalize_pr_prefix(pr_prefix)
    repo_project = project_key(repo)
    with repo_groups_lock(repo, write=True):
        ensure_private_dir(groups_dir(repo), create=True)
        ensure_private_dir(receipts_dir(repo), create=True)
        ensure_private_dir(commands_dir(repo), create=True)
        for other in scan_groups(repo, strict=True):
            same_slot = (
                other["targetRef"] == norm
                and normalize_stream(other.get("stream")).lower() == norm_stream.lower()
            )
            if other.get("status", "active") == "active" and other["leadThreadId"] == lead_thread and not same_slot:
                other_label = f"{other['targetRef']} ({other['stream']})" if other.get("stream") else other["targetRef"]
                raise ValueError(
                    f"main window {lead_thread} is already bound to active group {other['groupId']} "
                    f"({other_label}); switch window/branch or close that group first"
                )
        with group_transaction(repo, norm, stream=norm_stream, write=True) as group:
            if not (group and group.get("status", "active") == "active" and group["leadThreadId"] == lead_thread):
                from kerrigan import store as hub
                if kerrigan_request is not None or hub.exists():
                    # Before the preferences are copied. A dismissal waits for the lock that this command holds.
                    from kerrigan import registry
                    registry.check_bootstrap(common(repo), norm, norm_stream, lead_thread, kerrigan_request)
            if group and group.get("status", "active") == "active":
                if group["leadThreadId"] == lead_thread:
                    if lead_link:
                        group["leadLink"] = lead_link
                    action = "reentered"
                else:
                    if not takeover:
                        slot_label = f"{norm} (stream={norm_stream})" if norm_stream else norm
                        raise ValueError(
                            f"active group {group['groupId']} for {slot_label} is owned by main window "
                            f"{group['leadThreadId']}; pass --takeover to transfer ownership"
                        )
                    transfer_lead(group, lead_thread, lead_link)
                    action = "taken_over"
                if pr_prefix is not None:
                    group["prPrefix"] = norm_pr_prefix
                if refresh_threshold_val is not None:
                    require(isinstance(refresh_threshold_val, int) and refresh_threshold_val >= 1, "invalid refresh threshold")
                    group["refreshThreshold"] = refresh_threshold_val
                if dispatcher_batch is not None:
                    group["pendingDispatcherBatch"] = dispatcher_batch
                if expected_dispatcher_model is not None:
                    group["expectedDispatcherModel"] = expected_dispatcher_model
            else:
                # Preserve retired Dispatchers & historical workers from a closed group on the same slot (C19).
                prior_dispatchers = []
                prior_workers = []
                prior_visual = []
                if group:
                    from visualgate import gate
                    prior_visual = gate.launched_with_gate(repo, group)
                    for d in (group.get("retiredDispatchers") or []):
                        if d and d not in prior_dispatchers:
                            prior_dispatchers.append(d)
                    if group.get("activeDispatcherThreadId") and group["activeDispatcherThreadId"] not in prior_dispatchers:
                        prior_dispatchers.append(group["activeDispatcherThreadId"])
                    prior_workers = _collect_excluded_workers(repo, group)
                group.clear()
                gid = "g-" + uuid4().hex[:12]
                scope_id = f"group-{gid}"
                inherited = _inherit_unbound_thread_prefs(repo, lead_thread, scope_id) if inherit_prefs else False
                group.update({
                    "version": 1, "status": "active", "groupId": gid, "groupScopeId": scope_id,
                    "repo": str(Path(repo).resolve(strict=True)), "projectKey": repo_project,
                    "project": project, "environment": environment, "targetRef": norm,
                    "stream": norm_stream, "prPrefix": norm_pr_prefix,
                    "leadThreadId": lead_thread, "leadLink": lead_link, "previousLeads": [],
                    "activeDispatcherThreadId": None, "dispatcherLink": "",
                    "retiredDispatchers": prior_dispatchers,
                    "historicalExcludedWorkers": prior_workers,
                    "epoch": 1, "launchClientRequestId": str(uuid4()),
                    "pendingDispatcherBatch": dispatcher_batch,
                    "expectedDispatcherModel": expected_dispatcher_model,
                    "refreshThreshold": refresh_threshold_val or DEFAULT_REFRESH_THRESHOLD,
                    "completedOpsSinceRefresh": 0, "refreshSeq": 0, "inheritedThreadPrefs": inherited,
                    "tasks": {}, "commands": {}, "decisions": {}, "notifications": {},
                    "outbox": [], "consensus": [], "createdAt": now_iso(), "updatedAt": now_iso(),
                })
                if prior_visual:
                    group["historicalVisualGates"] = prior_visual
                action = "created"
            if lead_threshold is not None:
                group["leadRefreshThreshold"] = lead_threshold
            return {
                "action": action, "groupId": group["groupId"], "groupScopeId": group["groupScopeId"],
                "targetRef": group["targetRef"], "stream": group.get("stream", ""),
                "prPrefix": group.get("prPrefix", ""),
                "leadThreadId": group["leadThreadId"],
                "activeDispatcherThreadId": group.get("activeDispatcherThreadId"),
                "epoch": group["epoch"], "launchClientRequestId": group["launchClientRequestId"],
                "inheritedThreadPrefs": group.get("inheritedThreadPrefs", False),
            }


def bind_dispatcher(repo, *, group_id, dispatcher_thread, dispatcher_link="",
                    rotate=False, old_dispatcher_dead_evidence=None, model_selection=None, lead_thread=None):
    """Bind initial or rotated Dispatcher thread and enqueue dispatcher.init outbox entry (I-1, I-11)."""
    require(isinstance(dispatcher_thread, str) and dispatcher_thread.strip(), "missing dispatcher thread")
    with repo_groups_lock(repo, write=True):
        existing = find_group(repo, group_id=group_id, strict=True)
        require(existing is not None, "unknown project group")
        require(dispatcher_thread != existing["leadThreadId"],
                "dispatcher thread cannot be the same as main window lead thread")
        with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
            require_active_group(group, group_id)
            require_live_lead(group, lead_thread, "bind-dispatcher")
            current = group.get("activeDispatcherThreadId")
            if current is None:
                require(dispatcher_thread not in (group.get("retiredDispatchers") or []),
                        "cannot rebind a retired dispatcher thread")
                group["activeDispatcherThreadId"] = dispatcher_thread
                group["dispatcherLink"] = dispatcher_link
                group["launchClientRequestId"] = str(uuid4())
            elif current == dispatcher_thread and not rotate:
                if dispatcher_link:
                    group["dispatcherLink"] = dispatcher_link
                if model_selection is not None:
                    group["dispatcherModelSelection"] = model_selection
                return {
                    "bound": True, "rotated": False, "groupId": group["groupId"],
                    "groupScopeId": group["groupScopeId"], "activeDispatcherThreadId": current,
                    "epoch": group["epoch"],
                }
            else:
                require(rotate, "active dispatcher already bound; pass --rotate with dead evidence")
                require(isinstance(old_dispatcher_dead_evidence, str) and old_dispatcher_dead_evidence.strip(),
                        "rotation requires confirmed dead evidence for previous dispatcher")
                require(dispatcher_thread != current and
                        dispatcher_thread not in (group.get("retiredDispatchers") or []),
                        "cannot rebind an existing or retired dispatcher thread")
                group.setdefault("retiredDispatchers", []).append(current)
                group["epoch"] += 1
                group["activeDispatcherThreadId"] = dispatcher_thread
                group["dispatcherLink"] = dispatcher_link
                group["lastRotationEvidence"] = old_dispatcher_dead_evidence.strip()
                group["launchClientRequestId"] = str(uuid4())
                group["completedOpsSinceRefresh"] = 0
                for item in group.get("outbox", []):
                    if not item.get("acked") and item.get("targetThreadId") == current:
                        item["supersededByEpoch"] = group["epoch"]
                        if item.get("kind") == "dispatcher.refresh" and item.get("state") == "pending":
                            item["state"] = "superseded"
            if model_selection is not None:
                group["dispatcherModelSelection"] = model_selection
            init_key = f"dispatcher.init:{group['groupId']}:e{group['epoch']}"
            outbox = group.setdefault("outbox", [])
            init_item = next((x for x in outbox if x["businessKey"] == init_key), None)
            if init_item is None:
                init_item = {
                    "outboxId": "ob-" + uuid4().hex[:12], "kind": "dispatcher.init",
                    "businessKey": init_key, "targetThreadId": dispatcher_thread,
                    "epoch": group["epoch"], "ownerRole": "lead", "dispatchRenderVersion": 2,
                    "deliveryClientRequestId": str(uuid4()),
                    "frozenPayload": {
                        "kind": "dispatcher.init", "groupId": group["groupId"],
                        "groupScopeId": group["groupScopeId"], "targetRef": group["targetRef"],
                        "epoch": group["epoch"],
                        **({"stream": group["stream"]} if group.get("stream") else {}),
                        **({"prPrefix": group["prPrefix"]} if group.get("prPrefix") else {}),
                    },
                    "acked": False, "createdAt": now_iso(),
                }
                outbox.append(init_item)
            # Enqueue live command.wake outbox items for any commands submitted before initial bind (C9).
            ensure_queued_command_wakes(group)
            return {
                "bound": True, "rotated": bool(rotate), "groupId": group["groupId"],
                "groupScopeId": group["groupScopeId"], "activeDispatcherThreadId": dispatcher_thread,
                "epoch": group["epoch"], "initOutbox": format_delivery(init_item),
            }


def _verified_route(repo, meta, task):
    route = meta["modelConfig"]["_routing"]
    require(type(route["version"]) is int and route["version"] == 1
            and route["task"] == task
            and route["project"] == project_key(repo), "model routing scope mismatch")
    return route


def _verify_membership(group, meta, route):
    require(route.get("groupId") == group["groupId"] and route["thread"] == group["groupScopeId"],
            "grouped task scope mismatch")
    valid_dispatchers = set(group.get("retiredDispatchers") or [])
    if group.get("activeDispatcherThreadId"):
        valid_dispatchers.add(group["activeDispatcherThreadId"])
    require(meta["coordinatorThreadId"] in valid_dispatchers,
            "grouped task coordinatorThreadId is not a dispatcher of this group")


def verify_task_identity_against_group(repo, group, meta, task):
    """Verify a grouped task against a group record that the caller has read. No other group file is opened (I-37)."""
    _verify_membership(group, meta, _verified_route(repo, meta, task))


def verify_task_identity(repo, meta, task, coordinator_or_scope=None, *, require_host=True):
    """Unified read-only identity verifier for legacy v1 and grouped v2 tasks (I-2)."""
    route = _verified_route(repo, meta, task)
    if require_host:
        require(meta["modelConfig"].get("HOST"), "missing HOST")
    group_id = route.get("groupId")
    if group_id is None:
        expected = coordinator_or_scope if coordinator_or_scope is not None else meta["coordinatorThreadId"]
        require(route["thread"] == expected == meta["coordinatorThreadId"], "model routing scope mismatch")
        return {"grouped": False, "scopeThread": route["thread"], "groupId": None}
    require(isinstance(group_id, str) and group_id.strip(), "invalid routing groupId")
    group = find_group(repo, group_id=group_id, strict=True)
    require(group is not None, "unknown project group for task")
    _verify_membership(group, meta, route)
    if coordinator_or_scope is not None:
        require(coordinator_or_scope in (group["groupScopeId"], meta["coordinatorThreadId"]),
                "wrong grouped coordinator scope")
    return {
        "grouped": True, "groupId": group_id, "groupScopeId": group["groupScopeId"],
        "scopeThread": group["groupScopeId"], "activeDispatcherThreadId": group.get("activeDispatcherThreadId"),
        "epoch": group["epoch"], "targetRef": group["targetRef"],
    }


def task_is_open(projected):
    """Pure open-task predicate over a task entry that already carries its live flow state."""
    if projected.get("pendingGroupConvergence") is not None:
        return True
    if projected.get("status") in CLOSED_TASK_STATUSES:
        return False
    if (projected.get("cleanupIntent") or {}).get("settled"):
        return False
    return True


def is_open_task(repo, group, task_id, entry):
    """Single authoritative open-task predicate shared by close_group and board (I-21, C19)."""
    return task_is_open(_project_v2_task(repo, group["groupScopeId"], task_id, entry))


def record_content_digest(group, flows):
    """Digest of everything a close could lose: the group record and the flow record of each local-v2 task."""
    live = {tid: flows.get(tid) or None for tid, entry in (group.get("tasks") or {}).items()
            if entry.get("transportMode") == "local-v2"}
    return digest([{k: v for k, v in group.items() if k != "updatedAt"}, live])


def record_digest(repo, group):
    """`record_content_digest` of the records on disk. An unreadable flow record raises."""
    flows, directory = {}, common(repo) / "t3-flow-v1"
    for tid, entry in (group.get("tasks") or {}).items():
        path = directory / (digest([group["groupScopeId"], tid]) + ".json")
        if entry.get("transportMode") == "local-v2" and os.path.lexists(path):
            flows[tid] = read_private_json(path)
            require(isinstance(flows[tid], dict) and flows[tid].get("task") == tid
                    and flows[tid].get("coordinator") == group["groupScopeId"], "wrong dispatch scope")
    return record_content_digest(group, flows)


def _refuse_open_patrol(repo, group):
    """A closed group ends its patrols by itself, which a paused schedule never does. A pause takes this group lock too."""
    from autonomous import session
    try:
        found = session.enabled(repo, group)
    except session.DAMAGED:
        return
    require(not (found and session.operation(found)),
            "the patrol of this group's autonomous session is paused or not settled; turn autonomous mode off first "
            "(delete the schedule, then t3-autonomous-state.sh disable) and close the group afterwards")


def close_group(repo, *, group_id, lead_thread, force=False, reason="", expect_record=None):
    """Close/retire an active Project Group under repo_groups -> group (C19).

    With `expect_record` the close is refused before any write when a record differs from the caller's reading.
    Every grouped flow writer holds the group lock too, so none can write between this check and the close.
    """
    require(isinstance(lead_thread, str) and lead_thread.strip(), "missing lead thread")
    with repo_groups_lock(repo, write=True):
        existing = find_group(repo, group_id=group_id, strict=True)
        require(existing is not None, "unknown project group")
        with group_transaction(repo, existing["targetRef"], stream=existing.get("stream"), write=True) as group:
            require(group["leadThreadId"] == lead_thread,
                    "only the active group lead main window may close this group")
            if group.get("status") == "closed":
                return {"closed": True, "idempotent": True, "groupId": group["groupId"],
                        "targetRef": group["targetRef"], "status": "closed"}
            require(expect_record is None or record_digest(repo, group) == expect_record,
                    "project group record changed since it was compared; nothing was closed")
            _refuse_open_patrol(repo, group)
            open_cmds = [
                cid for cid, c in (group.get("commands") or {}).items()
                if c.get("status") in OPEN_COMMAND_STATUSES
            ]
            open_tasks = [
                tid for tid, t in (group.get("tasks") or {}).items()
                if is_open_task(repo, group, tid, t)
            ]
            if (open_cmds or open_tasks) and not force:
                raise ValueError(
                    f"cannot close group with open commands ({len(open_cmds)}) or tasks ({len(open_tasks)}); "
                    "drain them first or pass --force with --reason"
                )
            if force:
                require(isinstance(reason, str) and reason.strip(), "--force requires a non-empty --reason")
                unfinished = []
                for tid, t in (group.get("tasks") or {}).items():
                    proj = _project_v2_task(repo, group["groupScopeId"], tid, t)
                    if proj.get("pendingGroupConvergence") is not None:
                        unfinished.append({"taskId": tid, "convergence": proj["pendingGroupConvergence"]})
                if unfinished:
                    group["unfinishedConvergences"] = unfinished
            for o in group.get("outbox") or []:
                if is_pending_outbox(o):
                    o["state"] = "superseded"
                    o["supersededByClose"] = True
            group["status"] = "closed"
            group["closedAt"] = now_iso()
            if reason and reason.strip():
                group["closeReason"] = reason.strip()
            from policy.stop_guard import delete_group_bind_key
            delete_group_bind_key(repo, group["groupId"])
            return {"closed": True, "idempotent": False, "groupId": group["groupId"],
                    "targetRef": group["targetRef"], "status": "closed"}


def overlay_v2_task(entry, record):
    """Pure overlay of a local-v2 flow record onto a copy of its task board entry (C12)."""
    out = dict(entry)
    if out.get("transportMode") != "local-v2" or not record:
        return out
    if record.get("thread"):
        out["workerThreadId"] = record["thread"]
    if record.get("run"):
        out["activeRunId"] = record["run"]
    if record.get("worker"):
        out["worktreePath"] = record["worker"]
    if record.get("event"):
        out["flowEvent"] = record["event"]
    if record.get("pauseKind"):
        out["pauseKind"] = record["pauseKind"]
    if record.get("pendingGroupConvergence") is not None:
        out["pendingGroupConvergence"] = record["pendingGroupConvergence"]
    if record.get("reportedPublication") is not None:
        out["reportedPublication"] = record["reportedPublication"]
    command = record.get("command")
    if command and not isinstance(command, dict):
        # The board always kept what it had read up to a damaged command and ignored the rest.
        return out
    if command and command.get("stage"):
        out["stage"] = command["stage"]
    if record.get("event") == "task.completed":
        if out.get("status") not in ("settled", "closed"):
            out["status"] = "completed"
    elif record.get("run"):
        if out.get("status") not in ("settled", "closed"):
            out["status"] = "running"
    elif command and out.get("status") == "queued":
        out["status"] = "prepared"
    return out


def _project_v2_task(repo, scope_id, task_id, entry):
    """Overlay live local-v2 flow state onto a task board entry read-only (C12)."""
    out = dict(entry)
    if out.get("transportMode") != "local-v2":
        return out
    from . import store as flow_store
    try:
        with flow_store.transaction(repo, scope_id, task_id, write=False) as rec:
            out = overlay_v2_task(entry, rec)
    except Exception:
        pass
    return out


def _collect_excluded_workers(repo, group):
    """Collect unpaginated workerThreadIds across ALL tasks & historical closed groups (C12/C14/C19)."""
    workers = {w for w in (group.get("historicalExcludedWorkers") or []) if isinstance(w, str) and w.strip()}
    scope_id = group["groupScopeId"]
    for tid, t in (group.get("tasks") or {}).items():
        if not isinstance(t, dict):
            continue
        for key in ("workerThreadId", "remoteThreadId"):
            val = t.get(key)
            if isinstance(val, str) and val.strip():
                workers.add(val)
        ci = t.get("cleanupIntent")
        if isinstance(ci, dict) and isinstance(ci.get("workerThreadId"), str) and ci["workerThreadId"].strip():
            workers.add(ci["workerThreadId"])
        if t.get("transportMode") == "local-v2":
            proj = _project_v2_task(repo, scope_id, tid, t)
            if isinstance(proj.get("workerThreadId"), str) and proj["workerThreadId"].strip():
                workers.add(proj["workerThreadId"])
    return sorted(workers)


def _scan_receipts(repo, group_id, *, active=True):
    empty = {"results": [], "cleanups": [], "standards": [], "continuations": [], "publications": [], "errors": []}
    if not active:
        return empty
    rdir = receipts_dir(repo)
    if not rdir.exists():
        return empty
    try:
        ensure_private_dir(rdir, create=False)
    except Exception as exc:
        empty["errors"].append({"file": str(rdir.name), "error": str(exc)})
        return empty
    prefixes = (
        (f"result-{group_id}-", empty["results"], "result"),
        (f"cleanup-{group_id}-", empty["cleanups"], "cleanup"),
        (f"standard-{group_id}-", empty["standards"], None),
        (f"cont-{group_id}-", empty["continuations"], "continuation"),
        (f"pub-{group_id}-", empty["publications"], "pr.published"),
    )
    for entry in sorted(rdir.iterdir(), key=lambda p: p.name):
        if not entry.name.endswith(".json"):
            continue
        for pref, bucket, khint in prefixes:
            if entry.name.startswith(pref):
                try:
                    from . import continuation
                    data = continuation.validate_receipt_shape(read_private_json(entry), kind_hint=khint)
                    bucket.append(data)
                except Exception as exc:
                    empty["errors"].append({"file": entry.name, "error": str(exc)})
                break
    return empty


def board(repo, *, target_ref=None, stream=None, all_streams=False, group_id=None, lead_thread=None,
          task_id=None, page=1, page_size=20, thread_observations=None):
    """Strictly read-only group board projection (I-14).

    `thread_observations` are files with saved host answers. `task_id` is the first task whose processes are probed, so
    it gets a proof even when the budget of a whole scan ends before it. The drift summary still covers every task.
    """
    require(page >= 1 and 1 <= page_size <= 100, "invalid pagination")
    if all_streams:
        require(group_id is None and lead_thread is None and stream is None,
                "cannot combine --all-streams with --group, --lead, or --stream")
        selected = find_groups(repo, target_ref=target_ref, strict=True) if target_ref is not None else scan_groups(repo, strict=True)
        single_mode = False
    elif group_id is not None or lead_thread is not None or target_ref is not None or stream is not None:
        # Backward-compatible default-group contract: `--target <branch>` alone selects the unnamed default slot
        # (stream="") so adding/closing named streams on that branch never breaks single-group callers.
        eff_stream = stream
        if target_ref is not None and stream is None and group_id is None and lead_thread is None:
            eff_stream = ""
        g = find_group(
            repo, group_id=group_id, target_ref=target_ref, stream=eff_stream,
            lead_thread=lead_thread, strict=True,
        )
        selected = [g] if g is not None else []
        single_mode = True
    else:
        selected = scan_groups(repo, strict=True)
        single_mode = False
    from . import drift, kenotex_signal, lead_turns, run_diagnostics, worker_observations
    scan = run_diagnostics.Scan(worker_observations.load(thread_observations))
    kctx = kenotex_signal.KenotexCommandContext(total_budget_sec=2.0)
    items = []
    for g in selected:
        tasks = g.get("tasks") or {}
        scope_id = g["groupScopeId"]
        if task_id is not None:
            task_entries = ({task_id: _project_v2_task(repo, scope_id, task_id, tasks[task_id])}
                            if task_id in tasks else {})
        else:
            keys = sorted(tasks.keys())
            start = (page - 1) * page_size
            task_entries = {k: _project_v2_task(repo, scope_id, k, tasks[k]) for k in keys[start:start + page_size]}
        commands = g.get("commands") or {}
        pending_cmds = [c for c in commands.values() if c.get("status") in OPEN_COMMAND_STATUSES]
        open_decisions = [d for d in (g.get("decisions") or {}).values() if d.get("status") == "open"]
        pending_outbox = [format_delivery(o) for o in (g.get("outbox") or []) if is_pending_outbox(o)]
        excluded_workers = _collect_excluded_workers(repo, g)
        is_active = g.get("status", "active") == "active"
        items.append({
            "groupId": g["groupId"], "groupScopeId": scope_id, "status": g.get("status", "active"),
            "repo": g.get("repo"), "project": g.get("project"), "environment": g.get("environment"),
            "targetRef": g["targetRef"], "stream": g.get("stream", ""), "prPrefix": g.get("prPrefix", ""),
            "leadThreadId": g["leadThreadId"], "leadLink": g.get("leadLink", ""),
            "activeDispatcherThreadId": g.get("activeDispatcherThreadId"),
            "dispatcherLink": g.get("dispatcherLink", ""), "retiredDispatchers": g.get("retiredDispatchers") or [],
            "excludedWorkerThreadIds": excluded_workers,
            "epoch": g["epoch"], "completedOpsSinceRefresh": g.get("completedOpsSinceRefresh", 0),
            "refreshThreshold": refresh_threshold(g), "tasks": task_entries, "totalTasks": len(tasks),
            "pendingCommands": pending_cmds, "openDecisions": open_decisions, "pendingOutbox": pending_outbox,
            "receipts": _scan_receipts(repo, g["groupId"], active=is_active),
            "drift": drift.compute_group_drift(repo, g, kenotex_ctx=kctx if is_active else None, scan=scan,
                                               first_task=task_id),
            "consensus": g.get("consensus") or [],
            **lead_turns.board_fields(repo, g), **lead_turns.rotation_field(g),
        })
    from wip import projection
    errors = scan.evidence.unattached_errors()
    noted = {"observationErrors": errors} if errors else {}
    if single_mode:
        return projection.on_board({"found": bool(items), "group": items[0] if items else None, **noted}, items)
    out = {"groups": items, "count": len(items), **noted}
    if target_ref is not None:
        out["targetRef"] = normalize_target_ref(target_ref)
    return projection.on_board(out, items)


def wake(repo, *, group_id, task_id=None, request_id=None, kind="result", command_id=None):
    """Strictly read-only active-Dispatcher wake resolver aligned with canonical transport wake tuples (I-2, I-12, I-17, C16, C19).

    None for a cleanup receipt that the settlement has refused, because nobody may act on it.
    """
    from . import cleanup_correction, continuation, transport

    g = find_group(repo, group_id=group_id, strict=True)
    require_active_group(g, group_id)
    dispatcher = g.get("activeDispatcherThreadId")
    require(dispatcher, "no active dispatcher bound for group")
    epoch = g["epoch"]
    if kind == "result":
        require(task_id and request_id, "result wake requires taskId and request")
        for item in g.get("outbox") or []:
            if (item.get("kind") == "dispatcher.refresh" and item.get("epoch") == epoch
                    and item.get("targetThreadId") == dispatcher and item.get("state") == "pending"
                    and item.get("dispatchRenderVersion", 1) < 2):
                return {
                    "threadId": dispatcher, "mode": "queue", "freshContext": True,
                    "clientRequestId": item["deliveryClientRequestId"],
                    "message": encode(item["frozenPayload"]), "carriedRefresh": True,
                    "refreshSeq": item["refreshSeq"], "outboxId": item["outboxId"], "epoch": epoch,
                }
        flow_rec = None
        try:
            from . import store as flow_store
            with flow_store.transaction(repo, g["groupScopeId"], task_id, write=False) as frec:
                flow_rec = dict(frec) if frec else None
        except Exception:
            flow_rec = None
        active_p, _active_d = continuation.find_active_normal_result(repo, group_id, task_id, request_id, flow_rec)
        npath = active_p if active_p is not None else continuation.normal_result_path(repo, group_id, task_id, request_id)
        rid = npath.stem
        resolved = None
        try:
            resolved = transport.resolve_receipt_wake(repo, g, rid, expected_task_id=task_id)
        except Exception:
            resolved = None
        if resolved is not None:
            wobj = resolved["wakeObj"]
            return {
                "threadId": wobj["threadId"], "mode": "queue", "freshContext": False,
                "clientRequestId": wobj["clientRequestId"],
                "message": wobj["serializedMessage"], "carriedRefresh": False, "epoch": epoch,
                "receiptId": resolved["receiptId"], "receiptDigest": resolved["receiptDigest"],
                "ackCommand": wobj["ackCommand"],
            }
        # Distinct pre-sidecar legacy key so pre- and post-sidecar wakes never collide (C16).
        payload = {"kind": "worker.result", "groupId": group_id, "taskId": task_id, "request": request_id}
        return {
            "threadId": dispatcher, "mode": "queue", "freshContext": False,
            "clientRequestId": f"wake-legacy-result-{group_id}-{digest([task_id, rid])[:16]}-e{epoch}",
            "message": encode(payload), "carriedRefresh": False, "epoch": epoch,
            "receiptId": rid,
        }
    if kind == "cleanup":
        require(command_id, "cleanup wake requires commandId")
        cln_rid = f"cleanup-{group_id}-{command_id}"
        resolved = None
        try:
            resolved = transport.resolve_receipt_wake(repo, g, cln_rid, expected_task_id=task_id)
        except Exception:
            resolved = None
        if resolved is not None:
            wobj = resolved["wakeObj"]
            return {
                "threadId": wobj["threadId"], "mode": "queue", "freshContext": False,
                "clientRequestId": wobj["clientRequestId"],
                "message": wobj["serializedMessage"], "carriedRefresh": False, "epoch": epoch,
                "receiptId": resolved["receiptId"], "receiptDigest": resolved["receiptDigest"],
                "ackCommand": wobj["ackCommand"],
            }
        if cleanup_correction.is_superseded(repo, g, command_id):
            return None
        # Distinct pre-sidecar legacy key so pre- and post-sidecar wakes never collide (C16).
        payload = {"kind": "cleanup.receipt", "groupId": group_id, "commandId": command_id}
        return {
            "threadId": dispatcher, "mode": "queue", "freshContext": False,
            "clientRequestId": f"wake-legacy-cleanup-{group_id}-{command_id}-e{epoch}",
            "message": encode(payload), "carriedRefresh": False, "epoch": epoch,
        }
    raise ValueError("unsupported wake kind")
