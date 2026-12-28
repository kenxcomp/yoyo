"""Unified outbound delivery transport, kill-switch, outbox role ownership, and Worker wake ack (I-22, I-24, I-25a, I-33)."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess

from . import continuation
from .contracts import digest, encode, require
from .group_outbox import is_pending_outbox, render_authorized_dispatch
from .group_store import find_group, require_active_group

_CLI_PROBE_CACHE = {}


def derive_outbox_owner_role(group, item):
    """Derive authoritative ownerRole for current, legacy, and pre-upgrade coalesced outbox items (I-24)."""
    if not isinstance(item, dict):
        return None
    kind = item.get("kind")
    if kind == "notification.deliver":
        return "dispatcher"
    if kind in ("command.wake", "dispatcher.init"):
        return "lead"
    if kind == "dispatcher.refresh":
        if item.get("commandId") is not None or bool(item.get("coalescedCommandIds")):
            return "lead"
        # Pre-upgrade coalesced threshold refresh linked to a queued explicit Lead dispatcher.refresh command (D2).
        if (item.get("state") == "pending"
                and item.get("epoch") == group.get("epoch")
                and item.get("targetThreadId") == group.get("activeDispatcherThreadId")):
            for cmd in (group.get("commands") or {}).values():
                if (isinstance(cmd, dict) and cmd.get("op") == "dispatcher.refresh"
                        and cmd.get("status") == "queued"):
                    return "lead"
        return item.get("ownerRole") or "dispatcher"
    return item.get("ownerRole")


def is_actionable_outbox_debt(group, item):
    """True only when an outbox item is still live, unacked, and requires outbound delivery (I-24)."""
    if not is_pending_outbox(item):
        return False
    if not item.get("targetThreadId"):
        return False
    kind = item.get("kind")
    if kind == "dispatcher.refresh" and item.get("state") == "claimed":
        return False
    if kind == "command.wake" and item.get("commandId"):
        cmd = (group.get("commands") or {}).get(item["commandId"])
        if isinstance(cmd, dict) and cmd.get("status") != "queued":
            return False
    return True


def select_deliverable_outbox(group, *, role=None, outbox_ids=None):
    """Single authoritative outbox selection shared across producers, terminal replays, and --flush (I-24)."""
    id_set = set(outbox_ids) if outbox_ids is not None else None
    selected = []
    for item in group.get("outbox") or []:
        if not is_actionable_outbox_debt(group, item):
            continue
        if id_set is not None and item.get("outboxId") not in id_set:
            continue
        owner = derive_outbox_owner_role(group, item)
        if role is not None and owner != role:
            continue
        selected.append(item)
    return selected


def _read_user_reporting_config():
    cfg_path = Path(os.environ.get("T3_WORKFLOW_REPORTING_CONFIG")
                    or (Path.home() / ".config" / "t3-workflow" / "reporting.json"))
    if not cfg_path.is_file() or cfg_path.is_symlink():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def resolve_auto_deliver(group=None, *, no_send=False):
    """Deterministic global auto-delivery kill-switch precedence (I-22)."""
    if no_send:
        return False, "disabled_by_cli_no_send"
    env_val = os.environ.get("T3_FLOW_AUTO_DELIVER", "").strip().lower()
    if env_val in ("0", "false", "no", "off"):
        return False, "disabled_by_env"
    user_cfg = _read_user_reporting_config()
    if user_cfg.get("autoDeliver") is False:
        return False, "disabled_by_user_config"
    if isinstance(group, dict) and group.get("autoDeliver") is False:
        return False, "disabled_by_group_config"
    return True, "enabled"


def flow_cli_prefix():
    """Resolved absolute invocation prefix for scripts/t3-flow.py so emitted commands work from any CWD (C17)."""
    script = (Path(__file__).resolve().parents[1] / "scripts" / "t3-flow.py").resolve()
    return f"python3 -B {shlex.quote(str(script))}"


def probe_transport():
    """Runtime capability probe: ACP t3_thread_send primary; bare t3 CLI without idempotency flags fails safe (D11, C2)."""
    acp_node = os.environ.get("T3_ACP_MCP_NODE", "").strip()
    if acp_node and Path(acp_node).is_file() and os.access(acp_node, os.X_OK):
        acp_ep = os.environ.get("T3_ACP_MCP_ENTRYPOINT", "").strip()
        return {"available": True, "kind": "acp-node", "node": acp_node, "entrypoint": acp_ep}
    acp_bin = os.environ.get("T3_ACP_MCP_CALL", "").strip() or shutil.which("acp-mcp-call")
    if acp_bin and Path(acp_bin).is_file() and os.access(acp_bin, os.X_OK):
        return {"available": True, "kind": "acp-call", "bin": str(acp_bin), "node": acp_node}
    cli_bin = os.environ.get("T3_FLOW_T3_CLI", "").strip() or shutil.which("t3")
    if cli_bin and Path(cli_bin).is_file():
        cached = _CLI_PROBE_CACHE.get(cli_bin)
        if cached is None:
            try:
                p = subprocess.run([cli_bin, "thread", "send", "--help"],
                                   text=True, capture_output=True, timeout=3)
                help_txt = (p.stdout or "") + "\n" + (p.stderr or "")
                cached = (p.returncode == 0
                          and "--client-request-id" in help_txt
                          and "--fresh-context" in help_txt)
            except Exception:
                cached = False
            _CLI_PROBE_CACHE[cli_bin] = cached
        if cached:
            return {"available": True, "kind": "t3-cli", "bin": str(cli_bin)}
        return {"available": False, "kind": "none", "reason": "t3_cli_lacks_idempotent_flags"}
    return {"available": False, "kind": "none", "reason": "no_idempotent_transport"}


def send_via_transport(transport_info, args):
    """Execute one idempotent t3_thread_send IPC call strictly OUTSIDE protocol locks (I-20, D11, C2, C21)."""
    kind = transport_info.get("kind")
    try:
        if kind == "acp-node":
            ep = transport_info.get("entrypoint") or ""
            cmd = (
                [transport_info["node"], ep, "acp-mcp-call", "t3_thread_send", encode(args)]
                if ep
                else [transport_info["node"], "acp-mcp-call", "t3_thread_send", encode(args)]
            )
            env = {**os.environ, "ELECTRON_RUN_AS_NODE": "1"}
            p = subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=15)
            if p.returncode != 0:
                return False, (p.stderr or p.stdout or f"acp exit {p.returncode}").strip()[:300]
            return True, "acp_delivered"
        if kind in ("acp-call", "acp"):
            # Windows explicit helper contract: `T3_ACP_MCP_CALL <tool> -` with JSON payload on stdin (C2).
            cmd = [transport_info["bin"], "t3_thread_send", "-"]
            env = dict(os.environ)
            if transport_info.get("node"):
                env["T3_ACP_MCP_NODE"] = transport_info["node"]
            p = subprocess.run(cmd, env=env, input=encode(args), text=True, capture_output=True, timeout=15)
            if p.returncode != 0:
                return False, (p.stderr or p.stdout or f"acp exit {p.returncode}").strip()[:300]
            return True, "acp_delivered"
        if kind == "t3-cli":
            cmd = [
                transport_info["bin"], "thread", "send",
                "--thread-id", str(args["threadId"]),
                "--mode", str(args.get("mode", "queue")),
                "--client-request-id", str(args["clientRequestId"]),
                "--message", str(args["message"]),
            ]
            if args.get("freshContext"):
                cmd.append("--fresh-context")
            p = subprocess.run(cmd, text=True, capture_output=True, timeout=15)
            if p.returncode != 0:
                return False, (p.stderr or p.stdout or f"t3 cli exit {p.returncode}").strip()[:300]
            return True, "t3_cli_delivered"
    except (subprocess.TimeoutExpired, OSError) as exc:
        return False, f"transport_error:{type(exc).__name__}"
    return False, "unsupported_transport"


def build_worker_wake(group, *, task_id, receipt_id, receipt_digest, wake_kind,
                      request_id=None, command_id=None):
    """Build independent receipt-bound Worker wake payload, hostCall, and ackCommand (I-33)."""
    gid = group["groupId"]
    dispatcher = group.get("activeDispatcherThreadId")
    require(bool(dispatcher), "no active dispatcher bound for group")
    epoch = group["epoch"]
    prefix_map = {
        "result": ("worker.result", f"wake-result-{gid}-{digest([task_id, receipt_id])[:16]}-e{epoch}"),
        "continuation": ("worker.continuation", f"wake-cont-{gid}-{digest([task_id, receipt_id])[:16]}-e{epoch}"),
        "publication": ("worker.publication", f"wake-pub-{gid}-{digest([task_id, receipt_id])[:16]}-e{epoch}"),
        "cleanup": ("cleanup.receipt", f"wake-cleanup-{gid}-{command_id or receipt_id}-{receipt_digest[:12]}-e{epoch}"),
    }
    require(wake_kind in prefix_map, f"unsupported wake_kind: {wake_kind}")
    msg_kind, crid = prefix_map[wake_kind]
    payload = {
        "kind": msg_kind, "groupId": gid, "taskId": task_id,
        "receiptId": receipt_id, "receiptDigest": receipt_digest, "epoch": epoch,
    }
    if request_id:
        payload["request"] = request_id
    if command_id:
        payload["commandId"] = command_id
    msg = encode(payload)
    args = {
        "threadId": dispatcher, "mode": "queue",
        "clientRequestId": crid, "message": msg, "freshContext": False,
    }
    ack_cmd = (
        f"{flow_cli_prefix()} group ack-wake --group {shlex.quote(str(gid))} "
        f"--task {shlex.quote(str(task_id))} --receipt-id {shlex.quote(str(receipt_id))} "
        f"--receipt-digest {shlex.quote(str(receipt_digest))} "
        f"--target-thread {shlex.quote(str(dispatcher))} --epoch {epoch} "
        f"--client-request-id {shlex.quote(str(crid))} --via host"
    )
    return {
        "threadId": dispatcher, "epoch": epoch, "clientRequestId": crid,
        "payload": payload, "serializedMessage": msg,
        "hostCall": {"tool": "t3_thread_send", "args": args},
        "ackCommand": ack_cmd,
    }


def _derive_wake_fields(group, *, task_id, receipt_id, receipt_data, is_cleanup=False):
    """Single shared derivation of (wake_kind, receipt_digest, request_id, command_id) for disk receipts (C16)."""
    gid = group["groupId"]
    rid_str = receipt_id if isinstance(receipt_id, str) else ""
    if is_cleanup or rid_str.startswith(f"cleanup-{gid}-"):
        return (
            "cleanup",
            continuation.canonical_payload_digest(receipt_data),
            None,
            receipt_data.get("commandId"),
        )
    if receipt_data.get("kind") == "pr.published" or rid_str.startswith(f"pub-{gid}-"):
        return (
            "publication",
            receipt_data.get("payloadDigest") or continuation.canonical_payload_digest(receipt_data),
            receipt_data.get("request"),
            None,
        )
    if receipt_data.get("kind") == "continuation" or rid_str.startswith(f"cont-{gid}-"):
        return (
            "continuation",
            receipt_data.get("payloadDigest") or continuation.canonical_payload_digest(receipt_data.get("event") or receipt_data),
            receipt_data.get("request"),
            None,
        )
    return (
        "result",
        receipt_data.get("payloadDigest") or continuation.canonical_payload_digest(receipt_data.get("event") or receipt_data),
        receipt_data.get("request"),
        None,
    )


def canonical_wake_tuple(group, *, task_id, receipt_id, receipt_data, is_cleanup=False):
    """Derive canonical wake delivery identity (wakeKind, receiptDigest, clientRequestId, threadId, epoch) from disk receipt (C16)."""
    wake_kind, pdig, req_id, cmd_id = _derive_wake_fields(
        group, task_id=task_id, receipt_id=receipt_id, receipt_data=receipt_data, is_cleanup=is_cleanup,
    )
    wake_obj = build_worker_wake(
        group, task_id=task_id, receipt_id=receipt_id, receipt_digest=pdig,
        wake_kind=wake_kind, request_id=req_id, command_id=cmd_id,
    )
    return {
        "wakeKind": wake_kind,
        "receiptDigest": pdig,
        "clientRequestId": wake_obj["clientRequestId"],
        "threadId": wake_obj["threadId"],
        "epoch": wake_obj["epoch"],
    }


def resolve_receipt_wake(repo, group, receipt_id, *, expected_task_id=None):
    """Resolve authoritative wake identity & wake object from an on-disk receipt sidecar (C16)."""
    gid = group["groupId"]
    path, data = continuation.find_receipt_by_id(repo, gid, receipt_id, include_cleanup=True)
    if path is None or not isinstance(data, dict):
        return None
    is_cleanup = path.stem.startswith(f"cleanup-{gid}-")
    kind_hint = (
        "cleanup" if is_cleanup else
        "pr.published" if path.stem.startswith(f"pub-{gid}-") else
        "continuation" if path.stem.startswith(f"cont-{gid}-") else
        "result"
    )
    data = continuation.validate_receipt_shape(data, kind_hint=kind_hint)
    tid = data.get("taskId") or expected_task_id
    require(bool(tid), "receipt missing taskId")
    if expected_task_id is not None:
        require(tid == expected_task_id, "receipt taskId mismatch")
    rid = path.stem if is_cleanup else (data.get("receiptId") or path.stem)
    wake_kind, pdig, req_id, cmd_id = _derive_wake_fields(
        group, task_id=tid, receipt_id=rid, receipt_data=data, is_cleanup=is_cleanup,
    )
    wake_obj = build_worker_wake(
        group, task_id=tid, receipt_id=rid, receipt_digest=pdig,
        wake_kind=wake_kind, request_id=req_id, command_id=cmd_id,
    )
    return {
        "path": str(path),
        "data": data,
        "taskId": tid,
        "receiptId": rid,
        "wakeKind": wake_kind,
        "receiptDigest": pdig,
        "requestId": req_id,
        "commandId": cmd_id,
        "wakeObj": wake_obj,
    }


def deliver_worker_wake(repo, *, group_id, task_id, receipt_id, receipt_digest, wake_kind,
                        request_id=None, command_id=None, no_send=False, sender=None):
    """Attempt atomic receipt-bound Worker wake delivery outside protocol locks; always fail safe to hostCall."""
    group = find_group(repo, group_id=group_id, strict=True)
    require_active_group(group, group_id)
    dispatcher = group.get("activeDispatcherThreadId")
    if not dispatcher:
        return {"status": "awaiting_dispatcher_bind", "delivered": False, "hostCall": None, "ackCommand": None}
    epoch = group["epoch"]
    # The settlement has refused the cleanup receipt in the meantime, so nobody may act on it.
    superseded = {"status": "superseded", "delivered": False, "epoch": epoch, "hostCall": None, "ackCommand": None}
    resolved = resolve_receipt_wake(repo, group, receipt_id, expected_task_id=task_id)
    if resolved is not None:
        receipt_id = resolved["receiptId"]
        wake_kind = resolved["wakeKind"]
        receipt_digest = resolved["receiptDigest"]
        request_id = resolved["requestId"]
        command_id = resolved["commandId"]
        wake_obj = resolved["wakeObj"]
    elif wake_kind == "cleanup":
        return superseded
    else:
        wake_obj = build_worker_wake(
            group, task_id=task_id, receipt_id=receipt_id, receipt_digest=receipt_digest,
            wake_kind=wake_kind, request_id=request_id, command_id=command_id,
        )
    if continuation.has_valid_wake_ack(
        repo, group_id, receipt_id, active_epoch=epoch, active_dispatcher=dispatcher,
        receipt_digest=receipt_digest, task_id=task_id, client_request_id=wake_obj["clientRequestId"],
    ):
        return {
            "status": "already_acked", "delivered": True, "epoch": epoch,
            "clientRequestId": wake_obj["clientRequestId"],
            "hostCall": wake_obj["hostCall"], "ackCommand": wake_obj["ackCommand"],
        }
    enabled, reason = resolve_auto_deliver(group, no_send=no_send)
    if enabled and sender is None:
        tinfo = probe_transport()
        enabled, reason = tinfo["available"], tinfo.get("reason")

    def is_refused():
        """Whether a cleanup receipt was refused in the meantime. The probe and the send take time."""
        if wake_kind != "cleanup":
            return False
        current = resolve_receipt_wake(repo, group, receipt_id, expected_task_id=task_id)
        return current is None or current["receiptDigest"] != receipt_digest

    # A wake that is already on its way does no harm, because the settlement reads only the active receipt.
    if is_refused():
        return superseded
    if not enabled:
        return {
            "status": "fallback_host_call", "delivered": False, "reason": reason,
            "epoch": epoch, "clientRequestId": wake_obj["clientRequestId"],
            "hostCall": wake_obj["hostCall"], "ackCommand": wake_obj["ackCommand"],
        }
    if sender is not None:
        ok, detail = sender(wake_obj["hostCall"]["args"])
    else:
        ok, detail = send_via_transport(tinfo, wake_obj["hostCall"]["args"])
    if ok:
        continuation.write_wake_ack(
            repo, group_id=group_id, task_id=task_id, receipt_id=receipt_id,
            receipt_digest=receipt_digest, target_thread=dispatcher, epoch=epoch,
            client_request_id=wake_obj["clientRequestId"], via="auto",
            allow_digest_update=(wake_kind == "cleanup"),
            allow_same_epoch_repair=True,
        )
        return {
            "status": "delivered", "delivered": True, "detail": detail, "epoch": epoch,
            "clientRequestId": wake_obj["clientRequestId"],
            "hostCall": wake_obj["hostCall"], "ackCommand": wake_obj["ackCommand"],
        }
    if is_refused():
        return superseded
    return {
        "status": "fallback_host_call", "delivered": False, "reason": detail, "epoch": epoch,
        "clientRequestId": wake_obj["clientRequestId"],
        "hostCall": wake_obj["hostCall"], "ackCommand": wake_obj["ackCommand"],
    }


def deliver_group_outbox(repo, *, group_id, role=None, outbox_ids=None, no_send=False, sender=None):
    """Attempt atomic delivery of actionable group outbox items outside locks; ack each on success (I-22, I-24)."""
    from . import group_commands
    group = find_group(repo, group_id=group_id, strict=True)
    require_active_group(group, group_id)
    items = select_deliverable_outbox(group, role=role, outbox_ids=outbox_ids)
    enabled, kill_reason = resolve_auto_deliver(group, no_send=no_send)
    tinfo = None if (not enabled or sender is not None) else probe_transport()
    delivered, fallback = [], []
    for item in items:
        rendered = render_authorized_dispatch(repo, group, item)
        ob_id = item["outboxId"]
        ack_cmd = (
            f"{flow_cli_prefix()} group pending-deliveries "
            f"--group {shlex.quote(str(group_id))} --ack {shlex.quote(str(ob_id))}"
        )
        entry = {
            "outboxId": ob_id, "kind": item.get("kind"),
            "ownerRole": derive_outbox_owner_role(group, item),
            "hostCall": rendered["hostCall"], "ackCommand": ack_cmd,
        }
        if not enabled:
            entry.update(status="fallback_host_call", reason=kill_reason)
            fallback.append(entry)
            continue
        if sender is not None:
            ok, detail = sender(rendered["hostCall"]["args"])
        elif tinfo and tinfo["available"]:
            ok, detail = send_via_transport(tinfo, rendered["hostCall"]["args"])
        else:
            ok, detail = False, (tinfo or {}).get("reason", "no_idempotent_transport")
        if ok:
            group_commands.pending_deliveries(repo, group_id=group_id, ack_outbox_id=ob_id)
            entry.update(status="delivered", detail=detail)
            delivered.append(entry)
        else:
            entry.update(status="fallback_host_call", reason=detail)
            fallback.append(entry)
    return {
        "groupId": group_id, "role": role, "autoDeliverEnabled": enabled,
        "delivered": delivered, "fallback": fallback,
        "deliveredCount": len(delivered), "fallbackCount": len(fallback),
    }
