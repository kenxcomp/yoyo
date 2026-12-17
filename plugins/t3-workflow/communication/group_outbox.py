"""Single-source-of-truth Project Group outbox delivery formatting, coalescing, and rebind (I-11, I-17, C1/C9)."""
import time
from uuid import uuid4

from .contracts import encode


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def is_pending_outbox(item):
    """Single authoritative predicate for live undelivered outbox entries (C1 / I-11)."""
    return (
        isinstance(item, dict)
        and not item.get("acked")
        and item.get("state") != "superseded"
        and "supersededByEpoch" not in item
        and "supersededByLead" not in item
    )


def format_delivery_projection(item):
    """Strictly read-only outbox wire projection; NEVER derives or injects HMAC bind tokens (I-25a)."""
    if item is None:
        return None
    msg = encode(item["frozenPayload"])
    fresh = bool(item.get("freshContext", False))
    return {
        **item,
        "freshContext": fresh,
        "serializedMessage": msg,
        "hostCall": {
            "tool": "t3_thread_send",
            "args": {
                "threadId": item.get("targetThreadId"),
                "mode": "queue",
                "clientRequestId": item["deliveryClientRequestId"],
                "message": msg,
                "freshContext": fresh,
            },
            "ackOutboxId": item["outboxId"],
        },
    }


format_delivery = format_delivery_projection


def render_authorized_dispatch(repo, group, item):
    """Authorized outbound dispatch renderer; derives HMAC header ONLY for dispatchRenderVersion >= 2 (I-25a)."""
    if item is None:
        return None
    proj = format_delivery_projection(item)
    msg = proj["serializedMessage"]
    if item.get("kind") in ("dispatcher.init", "dispatcher.refresh") and item.get("dispatchRenderVersion", 1) >= 2:
        from policy.stop_guard import format_dispatcher_bind_header
        hdr = format_dispatcher_bind_header(
            repo, group_id=group["groupId"], epoch=item["epoch"], outbox_id=item["outboxId"]
        )
        msg = hdr + "\n" + msg
    proj["serializedMessage"] = msg
    proj["hostCall"] = {
        **proj["hostCall"],
        "args": {**proj["hostCall"]["args"], "message": msg},
    }
    return proj


def make_command_wake_outbox(group, command_id, op):
    """Build a single canonical command.wake outbox entry for the current active Dispatcher & epoch (C9)."""
    return {
        "outboxId": "ob-" + uuid4().hex[:12],
        "kind": "command.wake",
        "businessKey": f"command.wake:{group['groupId']}:{command_id}:e{group['epoch']}",
        "targetThreadId": group["activeDispatcherThreadId"],
        "epoch": group["epoch"],
        "commandId": command_id,
        "ownerRole": "lead",
        "deliveryClientRequestId": str(uuid4()),
        "frozenPayload": {
            "kind": "command.wake",
            "groupId": group["groupId"],
            "commandId": command_id,
            "op": op,
            "epoch": group["epoch"],
        },
        "acked": False,
        "createdAt": _now_iso(),
    }


def enqueue_refresh_outbox(group, *, reason="threshold", command_id=None):
    """Enqueue or coalesce a live dispatcher.refresh outbox item for the active Dispatcher & epoch (C9/I-17)."""
    dispatcher = group.get("activeDispatcherThreadId")
    if not dispatcher:
        return None
    epoch = group["epoch"]
    outbox = group.setdefault("outbox", [])
    existing = next(
        (x for x in outbox
         if x.get("kind") == "dispatcher.refresh" and x.get("epoch") == epoch
         and x.get("targetThreadId") == dispatcher and x.get("state") == "pending"),
        None,
    )
    if existing is not None:
        if command_id is not None:
            coalesced = existing.setdefault("coalescedCommandIds", [])
            if command_id not in coalesced:
                coalesced.append(command_id)
            existing["ownerRole"] = "lead"
        return existing
    seq = int(group.get("refreshSeq", 0)) + 1
    group["refreshSeq"] = seq
    item = {
        "outboxId": "ob-" + uuid4().hex[:12], "kind": "dispatcher.refresh",
        "businessKey": f"dispatcher.refresh:{group['groupId']}:e{epoch}:s{seq}",
        "targetThreadId": dispatcher, "epoch": epoch, "refreshSeq": seq,
        "state": "pending", "freshContext": True, "dispatchRenderVersion": 2,
        "ownerRole": "lead" if command_id is not None else "dispatcher",
        "coalescedCommandIds": [command_id] if command_id is not None else [],
        "deliveryClientRequestId": str(uuid4()),
        "frozenPayload": {
            "kind": "dispatcher.refresh", "groupId": group["groupId"],
            "epoch": epoch, "refreshSeq": seq, "reason": reason,
        },
        "commandId": command_id, "acked": False, "createdAt": _now_iso(),
    }
    outbox.append(item)
    return item


def _is_unsuperseded_for_target(item, *, kind, target_thread, epoch, command_id=None):
    """True when an outbox entry (pending OR already acked) already covers (kind, commandId, target, epoch) (C9)."""
    if (item.get("kind") != kind or item.get("targetThreadId") != target_thread
            or item.get("epoch") != epoch or item.get("state") == "superseded"
            or "supersededByEpoch" in item or "supersededByLead" in item):
        return False
    return command_id is None or item.get("commandId") == command_id


def ensure_queued_command_wakes(group):
    """Ensure every still-queued command (including dispatcher.refresh) has ONE non-superseded outbox item (C9)."""
    dispatcher = group.get("activeDispatcherThreadId")
    if not dispatcher:
        return []
    outbox = group.setdefault("outbox", [])
    epoch = group["epoch"]
    created = []
    for cid, cmd in sorted((group.get("commands") or {}).items(), key=lambda kv: kv[1].get("createdAt", "")):
        if cmd.get("status") != "queued":
            continue
        if cmd.get("op") == "dispatcher.refresh":
            has_refresh = any(
                _is_unsuperseded_for_target(o, kind="dispatcher.refresh", target_thread=dispatcher, epoch=epoch)
                and (o.get("state") == "pending" or o.get("commandId") == cid)
                for o in outbox
            )
            if not has_refresh:
                item = enqueue_refresh_outbox(group, reason="explicit-command", command_id=cid)
                if item is not None:
                    created.append(item)
            continue
        has_wake = any(
            _is_unsuperseded_for_target(o, kind="command.wake", target_thread=dispatcher,
                                        epoch=epoch, command_id=cid)
            for o in outbox
        )
        if not has_wake:
            item = make_command_wake_outbox(group, cid, cmd["op"])
            outbox.append(item)
            created.append(item)
    return created


def rebind_lead_outbox(group):
    """Atomically supersede and rebind pending lead-window notifications to current leadThreadId (C1)."""
    outbox = group.setdefault("outbox", [])
    lead = group["leadThreadId"]
    rebound = []
    for o in list(outbox):
        if not is_pending_outbox(o):
            continue
        if o.get("kind") == "notification.deliver" and o.get("targetThreadId") != lead:
            o["supersededByLead"] = lead
            new_item = {
                "outboxId": "ob-" + uuid4().hex[:12],
                "kind": "notification.deliver",
                "businessKey": o["businessKey"] + f":lead:{lead[:8]}",
                "targetThreadId": lead,
                "epoch": group["epoch"],
                "ownerRole": "dispatcher",
                "deliveryClientRequestId": str(uuid4()),
                "frozenPayload": o["frozenPayload"],
                "acked": False,
                "createdAt": _now_iso(),
            }
            outbox.append(new_item)
            rebound.append(new_item)
    return rebound
