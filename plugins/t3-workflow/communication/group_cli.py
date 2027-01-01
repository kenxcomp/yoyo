"""Thin CLI parser & dispatcher for `t3-flow.py group <subcommand>`."""
from pathlib import Path
import sys

from . import group_commands, group_store, groups, reconcile
from .contracts import decode, require, validate


def _read_bytes(path):
    return Path(path).read_bytes() if path != "-" else sys.stdin.buffer.read()


def _read_json(path):
    return decode(_read_bytes(path))


def _finish_pause(root, group_id, task_id):
    """After the locks, also for a duplicate. The Worker can have died before it finished the pause of its report."""
    from policy import pause_fence
    from . import store

    def worktree():
        group = groups.find_group(root, group_id=group_id, strict=False) or {}
        return group.get("groupScopeId") and store.peek(root, group["groupScopeId"], task_id).get("worker")

    pause_fence.finish_after_commit(worktree)


def _wip_ended(root, *, no_send=False, **rows):
    """Release what the committed records of these rows ended. The answer goes through `attach` of the result (wip-cap.md)."""
    from wip import delivery, recovery
    from .state import common
    note = delivery.Note(no_send=no_send)
    note.attempt(recovery.refresh, note, common(root), **rows)
    return note


def _add_observations(parser):
    parser.add_argument("--thread-observations", action="append", metavar="FILE",
                        help="saved t3_thread_read or t3_thread_list answers; repeatable, - once for stdin")


def register_group_parser(commands):
    g = commands.add_parser("group", help="Project Group control plane & read-only projections")
    sub = g.add_subparsers(dest="group_op", required=True)

    c = sub.add_parser("bootstrap")
    c.add_argument("--target", required=True, help="target branch or refs/heads/...")
    c.add_argument("--stream", help="optional logical stream/version slug on --target (e.g. v1.6.0)")
    c.add_argument("--pr-prefix", help="optional PR title prefix for this group (e.g. '[v1.6.0]')")
    c.add_argument("--lead", required=True, help="main window threadId")
    c.add_argument("--project", required=True)
    c.add_argument("--environment", default="local")
    c.add_argument("--lead-link", default="")
    c.add_argument("--no-inherit-prefs", action="store_true")
    c.add_argument("--refresh-threshold", type=int)
    c.add_argument("--lead-refresh-threshold", metavar="N", help="turns of the lead until the board says leadRefreshDue")
    c.add_argument("--takeover", action="store_true")
    c.add_argument("--dispatcher-batch")
    c.add_argument("--expected-dispatcher-model")
    c.add_argument("--kerrigan-request", metavar="ID", help="the accepted Kerrigan request that launched this thread")
    c.add_argument("--deliver", action="store_true")
    c.add_argument("--no-send", action="store_true")

    c = sub.add_parser("bind-dispatcher")
    c.add_argument("--group", required=True)
    c.add_argument("--dispatcher", required=True)
    c.add_argument("--lead", help="caller lead thread ID; required after a rotation of the lead")
    c.add_argument("--dispatcher-link", default="")
    c.add_argument("--rotate", action="store_true")
    c.add_argument("--dead-evidence")
    c.add_argument("--selection", help="observed modelSelection JSON file")
    c.add_argument("--deliver", action="store_true")
    c.add_argument("--no-send", action="store_true")

    c = sub.add_parser("board")
    c.add_argument("--target")
    c.add_argument("--stream", help="optional logical stream/version slug on --target")
    c.add_argument("--all-streams", action="store_true", help="list all streams on --target (or repo)")
    c.add_argument("--group")
    c.add_argument("--lead")
    c.add_argument("--task")
    c.add_argument("--page", type=int, default=1)
    c.add_argument("--page-size", type=int, default=20)
    c.add_argument("--json", action="store_true")
    _add_observations(c)

    c = sub.add_parser("submit")
    source = c.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", help="group-command JSON file or -")
    source.add_argument("--decision", help="standing decision dossier JSON file or -")
    c.add_argument("--payload", help="optional auxiliary payload JSON file (only with --file)")
    c.add_argument("--lead", help="optional leadThreadId ownership verification")
    c.add_argument("--deliver", action="store_true")
    c.add_argument("--no-send", action="store_true")

    c = sub.add_parser("claim")
    c.add_argument("--group", required=True)
    c.add_argument("--dispatcher", required=True)
    c.add_argument("--epoch", required=True, type=int)
    c.add_argument("--command")
    c.add_argument("--claim-refresh-seq", type=int)

    c = sub.add_parser("permit")
    c.add_argument("--group", required=True)
    c.add_argument("--command", required=True)
    c.add_argument("--dispatcher", required=True)
    c.add_argument("--epoch", required=True, type=int)
    c.add_argument("--session")

    c = sub.add_parser("close")
    c.add_argument("--group", required=True)
    c.add_argument("--lead", required=True)
    c.add_argument("--force", action="store_true")
    c.add_argument("--reason", default="")
    c.add_argument("--expect-record", metavar="DIGEST")

    c = sub.add_parser("verify-merge")
    c.add_argument("--group", required=True)
    c.add_argument("--command", required=True)
    c.add_argument("--dispatcher", required=True)
    c.add_argument("--epoch", required=True, type=int)
    c.add_argument("--pr-observation", required=True, help="live PR/CI/Codex observation JSON")
    c.add_argument("--deliver", action="store_true")
    c.add_argument("--no-send", action="store_true")

    c = sub.add_parser("complete")
    c.add_argument("--group", required=True)
    c.add_argument("--command", required=True)
    c.add_argument("--dispatcher", required=True)
    c.add_argument("--epoch", required=True, type=int)
    c.add_argument("--status", default="completed",
                   choices=("completed", "rejected", "held", "reconcile_required", "dispatched"))
    c.add_argument("--result-ref")
    c.add_argument("--error")
    c.add_argument("--worker-read", help="saved t3_thread_read pages of the bound cross-repo Worker")
    c.add_argument("--deliver", action="store_true")
    c.add_argument("--no-send", action="store_true")

    c = sub.add_parser("prepare-direct")
    c.add_argument("--group", required=True)
    c.add_argument("--command", required=True)
    c.add_argument("--dispatcher", required=True)
    c.add_argument("--epoch", required=True, type=int)
    c.add_argument("--worker-read", help="saved t3_thread_read pages that show the running Worker of a steer")

    c = sub.add_parser("notify")
    c.add_argument("--file", required=True, help="group-notification JSON file or -")
    c.add_argument("--dispatcher", required=True)
    c.add_argument("--deliver", action="store_true")
    c.add_argument("--no-send", action="store_true")

    c = sub.add_parser("pending-deliveries")
    c.add_argument("--group", required=True)
    c.add_argument("--ack", help="mark outboxId acknowledged")
    c.add_argument("--rebind", action="store_true")
    c.add_argument("--flush", action="store_true")
    c.add_argument("--role", choices=("lead", "dispatcher"))
    c.add_argument("--deliver", action="store_true")
    c.add_argument("--no-send", action="store_true")

    c = sub.add_parser("freeze-cleanup")
    c.add_argument("--group", required=True)
    c.add_argument("--command", required=True)
    c.add_argument("--task", required=True)
    c.add_argument("--worker-thread", required=True)
    c.add_argument("--worktree", required=True)
    c.add_argument("--dispatcher", required=True)
    c.add_argument("--epoch", required=True, type=int)
    c.add_argument("--environment")

    c = sub.add_parser("bind-cleanup")
    c.add_argument("--group", required=True)
    c.add_argument("--command", required=True)
    c.add_argument("--task", required=True)
    c.add_argument("--dispatcher", required=True)
    c.add_argument("--epoch", required=True, type=int)
    c.add_argument("--run")
    c.add_argument("--messages", help="t3_thread_read messages JSON array for correlationMarker recovery")

    c = sub.add_parser("cleanup-receipt")
    c.add_argument("--group", required=True)
    c.add_argument("--command", required=True)
    c.add_argument("--thread", required=True)
    c.add_argument("--file", required=True, help="cleanup receipt JSON payload or -")
    c.add_argument("--from-dispatcher", action="store_true")
    c.add_argument("--dispatcher")
    c.add_argument("--epoch", type=int)
    c.add_argument("--deliver", action="store_true")
    c.add_argument("--no-send", action="store_true")

    c = sub.add_parser("settle-cleanup")
    c.add_argument("--group", required=True)
    c.add_argument("--command", required=True)
    c.add_argument("--task", required=True)
    c.add_argument("--dispatcher", required=True)
    c.add_argument("--epoch", required=True, type=int)
    c.add_argument("--run", required=True)
    c.add_argument("--status", required=True)
    c.add_argument("--idle", action="store_true")
    c.add_argument("--confirm-organized", action="store_true")
    c.add_argument("--extend-correction", action="store_true",
                   help="open one more correction after the user has decided (needs --evidence)")
    c.add_argument("--evidence", help="reference to the decision of the user")

    for _sub_name in ("remote-state", "task-state"):
        c = sub.add_parser(_sub_name)
        c.add_argument("--group", required=True)
        c.add_argument("--task", required=True)
        c.add_argument("--dispatcher", required=True)
        c.add_argument("--epoch", required=True, type=int)
        c.add_argument("--environment", required=True)
        c.add_argument("--remote-thread", required=True)
        c.add_argument("--remote-run")
        c.add_argument("--awaiting-recheck", action="store_true")
        c.add_argument("--status")
        c.add_argument("--worktree")
        c.add_argument("--launch-request-id")
        c.add_argument("--worker-read", help="saved t3_thread_read pages of the cross-repo Worker")

    c = sub.add_parser("verify-task")
    c.add_argument("--workflow", required=True, help="workflow state JSON file")
    c.add_argument("--coordinator")

    c = sub.add_parser("wake")
    c.add_argument("--group", required=True)
    c.add_argument("--kind", choices=("result", "cleanup"), default="result")
    c.add_argument("--task")
    c.add_argument("--request")
    c.add_argument("--command")

    c = sub.add_parser("validate")
    c.add_argument("kind", choices=("group-command", "group-notification", "group-cleanup-receipt"))
    c.add_argument("file")

    c = sub.add_parser("canonicalize")
    c.add_argument("--target", help="optional target branch or refs/heads/...")
    c.add_argument("--stream", help="optional logical stream/version slug on --target")

    c = sub.add_parser("reconcile")
    c.add_argument("--group", required=True)
    c.add_argument("--task")
    c.add_argument("--dispatcher")
    c.add_argument("--epoch", type=int)
    c.add_argument("--receipt-id")
    c.add_argument("--run-observation", help="runObservation JSON file")
    c.add_argument("--publication", help="authoritative remote PR observation JSON file")
    c.add_argument("--confirm-command-id")
    c.add_argument("--resume-convergence", action="store_true")
    _add_observations(c)
    c.add_argument("--json", action="store_true")
    c.add_argument("--deliver", action="store_true")
    c.add_argument("--no-send", action="store_true")

    c = sub.add_parser("ack-wake")
    c.add_argument("--group", required=True)
    c.add_argument("--task", required=True)
    c.add_argument("--receipt-id", required=True)
    c.add_argument("--receipt-digest", required=True)
    c.add_argument("--target-thread", required=True)
    c.add_argument("--epoch", required=True, type=int)
    c.add_argument("--client-request-id", required=True)
    c.add_argument("--via", default="manual")

    c = sub.add_parser("bind-kenotex")
    c.add_argument("--group", required=True)
    c.add_argument("--task", required=True)
    c.add_argument("--todo-id", required=True)
    c.add_argument("--subtask-id")

    c = sub.add_parser("lead-turn")
    c.add_argument("--group", required=True)
    c.add_argument("--lead", required=True)
    c.add_argument("--file", required=True, help="own thread as shown by the host, or -")
    c.add_argument("--reset", action="store_true")

    rotate = sub.add_parser("lead-rotate").add_subparsers(dest="rotate_op", required=True)
    for name in ("prepare", "accept", "cancel", "status", "record", "finish"):
        c = rotate.add_parser(name)
        c.add_argument("--group", required=True)
        c.add_argument("--lead", required=True, help="the caller's own threadId")
        if name in ("prepare", "accept", "status", "finish"):
            c.add_argument("--file", required=name in ("prepare", "accept"), help="host observation JSON file or -")
        if name == "prepare":
            c.add_argument("--confirmed-by", required=True, metavar="REF", help="message ID or claim ID of the yes")
            c.add_argument("--summary-file", required=True)
        elif name == "accept":
            c.add_argument("--handoff", required=True, metavar="ID")
            c.add_argument("--no-send", action="store_true")
        elif name == "record":
            which = c.add_mutually_exclusive_group(required=True)
            which.add_argument("--reviewed-through", type=int, metavar="POSITION")
            which.add_argument("--continuation", action="store_true")
            which.add_argument("--archive-before", metavar="OBS")
        elif name == "finish":
            c.add_argument("--waive", metavar="REASON")

    c = sub.add_parser("watchdog")
    c.add_argument("--json", action="store_true")
    c.add_argument("--include-autonomous", action="store_true")
    c.add_argument("--list-thread-reads", action="store_true",
                   help="also return the host reads that could show an idle Worker")
    _add_observations(c)


def _patrol_role(args):
    """The role that the command has verified, or None for a command without a patrol instruction."""
    from autonomous import hints
    op = args.group_op
    if op == "bootstrap" or op == "submit" and args.lead is not None:
        return hints.LEAD
    if op == "submit":
        return hints.UNKNOWN
    if op == "notify" and args.notification_id.startswith(hints.PREFIX):
        return None  # The answer to the instruction itself.
    if op in ("claim", "notify", "complete") or op == "reconcile" and (args.receipt_id or args.resume_convergence):
        return hints.DISPATCHER
    return None


def _may_name_pull_request(args, res):
    """Whether the command may have shown a new pull request. Its outbox entry may be acknowledged already."""
    if args.group_op == "notify":
        return bool(res["notification"].get("prUrl"))
    # What a Worker reported or published. The answer does not always name the pull request, for example after a
    # recovered convergence, so every such write leads to one check.
    return args.group_op == "reconcile"


def dispatch_group(root, args):
    res = _dispatch(root, args)
    # Every lock is released here, and the group ID is known for each form of the command.
    role = _patrol_role(args)
    if role is None:
        return res
    from autonomous import hints
    return hints.attach(root, res, group_id=res["groupId"] if args.group_op == "bootstrap" else args.group, role=role,
                        names_pull_request=_may_name_pull_request(args, res))


def _dispatch(root, args):
    op = args.group_op
    # A caller can build the namespace itself, without the options that a later version has added.
    observations = getattr(args, "thread_observations", None)
    if op == "validate":
        validate(args.kind, _read_json(args.file))
        return {"valid": True}
    if op == "canonicalize":
        return group_store.canonicalize_slot(target_ref=args.target, stream=args.stream)
    if op == "bootstrap":
        old = group_store.find_group(root, target_ref=args.target, stream=args.stream or "", strict=False)
        # The new group replaces the record of a closed one, which can still prove that something was never sent.
        ended = (_wip_ended(root, no_send=args.no_send, group_id=old["groupId"], locked=True)
                 if old and old.get("status") == "closed" else None)
        res = groups.bootstrap(
            root, target_ref=args.target, lead_thread=args.lead, project=args.project,
            environment=args.environment, lead_link=args.lead_link,
            inherit_prefs=not args.no_inherit_prefs,
            refresh_threshold_val=args.refresh_threshold, takeover=args.takeover,
            dispatcher_batch=args.dispatcher_batch,
            expected_dispatcher_model=args.expected_dispatcher_model,
            stream=args.stream, pr_prefix=args.pr_prefix, kerrigan_request=args.kerrigan_request,
            lead_refresh_threshold=args.lead_refresh_threshold,
        )
        from uuid import uuid4
        from policy.stop_guard import format_lead_bind_token
        hdr = format_lead_bind_token(root, group_id=res["groupId"], lead_thread=args.lead, nonce=uuid4().hex[:12])
        sys.stderr.write("T3_FLOW_BIND_TOKEN=" + hdr + "\n")
        if args.deliver or args.no_send:
            from . import transport
            res["delivery"] = transport.deliver_group_outbox(
                root, group_id=res["groupId"], no_send=bool(args.no_send),
            )
        return ended.attach(res) if ended else res
    if op == "bind-dispatcher":
        res = groups.bind_dispatcher(
            root, group_id=args.group, dispatcher_thread=args.dispatcher,
            dispatcher_link=args.dispatcher_link, rotate=args.rotate,
            old_dispatcher_dead_evidence=args.dead_evidence,
            model_selection=_read_json(args.selection) if args.selection else None, lead_thread=args.lead,
        )
        if args.deliver or args.no_send:
            from . import transport
            res["delivery"] = transport.deliver_group_outbox(
                root, group_id=args.group, role="lead", no_send=bool(args.no_send),
            )
        return res
    if op == "board":
        return groups.board(
            root, target_ref=args.target, stream=args.stream, all_streams=args.all_streams,
            group_id=args.group, lead_thread=args.lead, task_id=args.task,
            page=args.page, page_size=args.page_size, thread_observations=observations,
        )
    if op == "submit":
        if args.decision is not None:
            from standing.dossier import parse
            require(args.payload is None, "--decision already contains the payload; remove --payload")
            dossier = parse(_read_bytes(args.decision))
            res = group_commands.submit_decision(root, dossier, lead_thread=args.lead)
            cmd_obj = dossier.action["command"]
        else:
            cmd_obj = _read_json(args.file)
            res = group_commands.submit(
                root, cmd_obj,
                payload=_read_json(args.payload) if args.payload else None,
                lead_thread=args.lead,
            )
        args.group = cmd_obj["groupId"]
        if args.deliver or args.no_send:
            from . import transport
            ob = res.get("outbox")
            res["delivery"] = transport.deliver_group_outbox(
                root, group_id=cmd_obj["groupId"],
                outbox_ids=[ob["outboxId"]] if ob else None, role="lead",
                no_send=bool(args.no_send),
            )
        return res
    if op == "claim":
        res = group_commands.claim(
            root, group_id=args.group, dispatcher_thread=args.dispatcher,
            epoch=args.epoch, command_id=args.command,
            claim_refresh_seq=args.claim_refresh_seq,
        )
        from wip import projection
        waiting = projection.tickets_of(args.group)
        return {**res, "wipTickets": waiting} if waiting else res
    if op == "permit":
        return group_commands.permit(
            root, group_id=args.group, command_id=args.command,
            dispatcher_thread=args.dispatcher, epoch=args.epoch, session_id=args.session,
        )
    if op == "close":
        res = groups.close_group(
            root, group_id=args.group, lead_thread=args.lead,
            force=args.force, reason=args.reason, expect_record=args.expect_record,
        )
        return _wip_ended(root, group_id=args.group, locked=True).attach(res)
    if op == "verify-merge":
        res = group_commands.verify_merge_gate(
            root, group_id=args.group, command_id=args.command,
            dispatcher_thread=args.dispatcher, epoch=args.epoch,
            pr_observation=_read_json(args.pr_observation),
        )
        if args.deliver or args.no_send:
            from . import transport
            ref_ob = res.get("refreshOutbox")
            res["delivery"] = transport.deliver_group_outbox(
                root, group_id=args.group,
                outbox_ids=[ref_ob["outboxId"]] if ref_ob else None,
                role="dispatcher", no_send=bool(args.no_send),
            )
        return res
    if op == "complete":
        res = group_commands.complete(
            root, group_id=args.group, command_id=args.command,
            dispatcher_thread=args.dispatcher, epoch=args.epoch,
            status=args.status, result_ref=args.result_ref, error=args.error,
            worker_read=_read_json(args.worker_read) if args.worker_read else None, no_send=bool(args.no_send),
        )
        if (args.deliver or args.no_send) and "command" in res:
            from . import transport
            ref_ob = res.get("refreshOutbox")
            res["delivery"] = transport.deliver_group_outbox(
                root, group_id=args.group,
                outbox_ids=[ref_ob["outboxId"]] if ref_ob else None,
                role="dispatcher", no_send=bool(args.no_send),
            )
        return res
    if op == "prepare-direct":
        from wip import marked
        return marked.prepare_direct(
            root, group_id=args.group, command_id=args.command, dispatcher_thread=args.dispatcher, epoch=args.epoch,
            worker_read=_read_json(args.worker_read) if args.worker_read else None,
        )
    if op == "notify":
        n_obj = _read_json(args.file)
        res = group_commands.notify(
            root, n_obj, dispatcher_thread=args.dispatcher,
        )
        args.group, args.notification_id = n_obj["groupId"], n_obj["notificationId"]
        if args.deliver or args.no_send:
            from . import transport
            ob = res.get("outbox")
            res["delivery"] = transport.deliver_group_outbox(
                root, group_id=n_obj["groupId"],
                outbox_ids=[ob["outboxId"]] if ob else None,
                role="dispatcher", no_send=bool(args.no_send),
            )
        return res
    if op == "pending-deliveries":
        res = group_commands.pending_deliveries(
            root, group_id=args.group, ack_outbox_id=args.ack, rebind_for_current=args.rebind,
        )
        if args.flush or (args.rebind and (args.deliver or args.no_send)):
            from . import transport
            res["flushed"] = bool(args.flush)
            res["delivery"] = transport.deliver_group_outbox(
                root, group_id=args.group, role=args.role, no_send=bool(args.no_send),
            )
        return res
    if op == "freeze-cleanup":
        return group_commands.freeze_cleanup_intent(
            root, group_id=args.group, command_id=args.command, task_id=args.task,
            worker_thread=args.worker_thread, expected_worktree=args.worktree,
            dispatcher_thread=args.dispatcher, epoch=args.epoch,
            environment_id=args.environment,
        )
    if op == "bind-cleanup":
        return group_commands.bind_cleanup_run(
            root, group_id=args.group, command_id=args.command, task_id=args.task,
            dispatcher_thread=args.dispatcher, epoch=args.epoch,
            cleanup_run_id=args.run,
            observed_messages=_read_json(args.messages) if args.messages else None,
        )
    if op == "cleanup-receipt":
        res = group_commands.write_cleanup_receipt(
            root, group_id=args.group, command_id=args.command, worker_thread=args.thread,
            receipt_data=_read_json(args.file), from_dispatcher=args.from_dispatcher,
            dispatcher_thread=args.dispatcher, epoch=args.epoch,
        )
        if (args.deliver or args.no_send) and not args.from_dispatcher:
            from . import continuation, transport
            from .contracts import encode
            rcpt = res["receipt"]
            rid = f"cleanup-{args.group}-{args.command}"
            pdig = continuation.canonical_payload_digest(rcpt)
            deliv = transport.deliver_worker_wake(
                root, group_id=args.group, task_id=rcpt["taskId"], receipt_id=rid,
                receipt_digest=pdig, wake_kind="cleanup", command_id=args.command,
                no_send=bool(args.no_send),
            )
            res["delivery"] = deliv
            sys.stderr.write("T3_FLOW_DELIVERY_JSON=" + encode({
                "receiptId": rid, "payloadDigest": pdig,
                "replayed": bool(res.get("idempotent")), "delivery": deliv,
            }) + "\n")
        return res
    if op == "settle-cleanup":
        evidence = (args.evidence or "").strip() or None
        require(bool(args.extend_correction) == bool(evidence), "--extend-correction and --evidence belong together")
        require(not (evidence and args.confirm_organized), "--extend-correction does not confirm a settlement")
        res = group_commands.settle_cleanup(
            root, group_id=args.group, command_id=args.command, task_id=args.task,
            dispatcher_thread=args.dispatcher, epoch=args.epoch,
            run_id=args.run, run_status=args.status, run_idle=args.idle,
            confirm_organized=args.confirm_organized, extension_evidence=evidence,
        )
        return _wip_ended(root, group_id=args.group, task=args.task).attach(res)
    if op in ("remote-state", "task-state"):
        return group_commands.set_remote_task_state(
            root, group_id=args.group, task_id=args.task,
            dispatcher_thread=args.dispatcher, epoch=args.epoch,
            environment_id=args.environment, remote_thread_id=args.remote_thread,
            active_remote_run_id=args.remote_run, awaiting_remote_recheck=args.awaiting_recheck,
            status=args.status, worktree_path=args.worktree,
            launch_client_request_id=args.launch_request_id,
            worker_read=_read_json(args.worker_read) if args.worker_read else None,
        )
    if op == "verify-task":
        wf = _read_json(args.workflow)
        meta = wf["taskMeta"]
        task = meta["modelConfig"]["_routing"]["task"]
        return groups.verify_task_identity(root, meta, task, args.coordinator)
    if op == "wake":
        return groups.wake(
            root, group_id=args.group, task_id=args.task, request_id=args.request,
            kind=args.kind, command_id=args.command,
        )
    if op == "reconcile":
        if not args.task and not args.resume_convergence and not args.receipt_id:
            return reconcile.list_candidates(root, group_id=args.group, thread_observations=observations)
        require(not observations, "--thread-observations is only for the read-only listing of group reconcile")
        require(args.task and args.dispatcher and args.epoch is not None,
                "reconcile write requires --task, --dispatcher, and --epoch")
        if args.resume_convergence:
            res = reconcile.resume_convergence(
                root, group_id=args.group, task_id=args.task,
                dispatcher_thread=args.dispatcher, epoch=args.epoch,
            )
        else:
            require(args.receipt_id and args.run_observation,
                    "reconcile requires --receipt-id and --run-observation (or --resume-convergence)")
            res = reconcile.reconcile_receipt(
                root, group_id=args.group, task_id=args.task,
                dispatcher_thread=args.dispatcher, epoch=args.epoch,
                receipt_id=args.receipt_id, run_observation=_read_json(args.run_observation),
                publication=_read_json(args.publication) if args.publication else None,
                confirm_command_id=args.confirm_command_id,
            )
        _finish_pause(root, args.group, args.task)
        if args.deliver or args.no_send:
            from . import transport
            ob = res.get("outbox")
            res["delivery"] = transport.deliver_group_outbox(
                root, group_id=args.group,
                outbox_ids=[ob["outboxId"]] if ob else None, role="dispatcher",
                no_send=bool(args.no_send),
            )
        return _wip_ended(root, no_send=args.no_send, group_id=args.group, task=args.task).attach(res)
    if op == "ack-wake":
        from . import continuation, transport
        group = groups.find_group(root, group_id=args.group, strict=True)
        require(group is not None and group.get("status", "active") == "active", f"unknown or closed group {args.group}")
        rpath, rcpt = continuation.find_receipt_by_id(root, args.group, args.receipt_id, include_cleanup=True)
        require(
            isinstance(rcpt, dict)
            and rcpt.get("groupId") == args.group
            and rcpt.get("taskId") == args.task,
            f"unknown receiptId {args.receipt_id} for group {args.group} task {args.task}",
        )
        is_cleanup = rpath.name.startswith(f"cleanup-{args.group}-")
        expected = transport.canonical_wake_tuple(
            group, task_id=args.task, receipt_id=args.receipt_id, receipt_data=rcpt, is_cleanup=is_cleanup,
        )
        require(args.epoch == expected["epoch"],
                f"ack-wake epoch {args.epoch} does not match active group epoch {expected['epoch']}")
        require(args.target_thread == expected["threadId"],
                "ack-wake target-thread does not match active group dispatcher")
        require(args.receipt_digest == expected["receiptDigest"],
                "receipt-digest does not match receipt on disk")
        require(args.client_request_id == expected["clientRequestId"],
                "client-request-id does not match canonical wake idempotency key")
        return continuation.write_wake_ack(
            root, group_id=args.group, task_id=args.task, receipt_id=args.receipt_id,
            receipt_digest=args.receipt_digest, target_thread=args.target_thread,
            epoch=args.epoch, client_request_id=args.client_request_id, via=args.via,
            allow_digest_update=is_cleanup, allow_same_epoch_repair=True,
        )
    if op == "bind-kenotex":
        from . import kenotex_signal
        return kenotex_signal.bind_kenotex(
            root, group_id=args.group, task_id=args.task,
            todo_id=args.todo_id, subtask_id=args.subtask_id,
        )
    if op == "lead-turn":
        from . import lead_turns
        return lead_turns.report(root, group_id=args.group, lead=args.lead, reset=args.reset,
                                 read=lambda: _read_bytes(args.file))
    if op == "lead-rotate":
        from . import lead_rotate
        return lead_rotate.run(root, args)
    if op == "watchdog":
        from . import watchdog
        return watchdog.run_watchdog(
            root, include_autonomous=bool(args.include_autonomous), thread_observations=observations,
            list_thread_reads=bool(getattr(args, "list_thread_reads", False)),
        )
    require(False, f"unknown group op: {op}")
