"""Request-slot locking, opKey candidate storage, frozen replay, conflict arbitration, and wakeAck (I-18/19/23/28/30/33)."""
from contextlib import contextmanager
import hashlib
from pathlib import Path
import re
import urllib.parse

from .contracts import digest, require, validate

_SAFE_RECEIPT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,180}$")
from .group_store import (
    atomic_write_json,
    ensure_private_dir,
    file_lock,
    now_iso,
    read_private_json,
    receipts_dir,
)


def _task_dig(task_id):
    return digest(task_id)[:16]


def op_key_hash(request_id, op_key):
    return hashlib.sha256(f"{request_id}\0{op_key}".encode("utf-8")).hexdigest()[:16]


def strip_recorded_at(payload):
    if not isinstance(payload, dict):
        return payload
    return {k: v for k, v in payload.items() if k != "recordedAt"}


def canonical_payload_digest(payload):
    return digest(strip_recorded_at(payload))


def compute_logical_key(group_scope_id, task_id, prior_request, prior_bound_run, prior_receipt, milestone, head):
    return digest([
        group_scope_id or "",
        task_id or "",
        prior_request or "",
        prior_bound_run or "",
        prior_receipt or "",
        milestone or "",
        head or "",
    ])


def format_report_attestation(group_id, receipt_id, payload_digest):
    return f"[t3-report:{group_id}:{receipt_id}:{payload_digest[:12]}]"


def slot_lock_path(repo, group_id, task_id, request_id):
    return receipts_dir(repo) / f"slot-{group_id}-{_task_dig(task_id)}-{request_id}.lock"


def normal_result_path(repo, group_id, task_id, request_id):
    return receipts_dir(repo) / f"result-{group_id}-{digest([task_id])[:12]}-{request_id}.json"


def normal_result_revision_path(repo, group_id, task_id, request_id, payload_digest):
    base = normal_result_path(repo, group_id, task_id, request_id)
    return base.parent / f"{base.stem}-{payload_digest[:8]}.json"


def list_normal_result_paths(repo, group_id, task_id, request_id):
    """Return base normal result path plus any content-addressed post-reject revision paths for request_id (C6)."""
    rdir = receipts_dir(repo)
    base = normal_result_path(repo, group_id, task_id, request_id)
    out = []
    if base.is_file() and not base.is_symlink():
        out.append(base)
    if rdir.is_dir() and not rdir.is_symlink():
        prefix = f"{base.stem}-"
        for p in sorted(rdir.glob(f"{prefix}*.json")):
            if p.is_file() and not p.is_symlink() and p != base:
                out.append(p)
    return out


def find_active_normal_result(repo, group_id, task_id, request_id, record=None):
    """Single SSOT resolver for the active (non-rejected) normal/revised result sidecar for request_id (C6)."""
    candidates = []
    for p in list_normal_result_paths(repo, group_id, task_id, request_id):
        try:
            data = read_private_json(p)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        rid = data.get("receiptId") or p.stem
        if record is not None and is_receipt_rejected(record, receipt_id=rid):
            continue
        candidates.append((p, data, rid))
    if not candidates:
        return None, None
    if isinstance(record, dict):
        # Prefer the exact receipt already recorded in active flow or history[] when replaying consumed/archived slots.
        recorded_rids = {record.get("receipt"), record.get("sidecarReceiptId")} - {None, ""}
        for h in (record.get("history") or []):
            if isinstance(h, dict) and h.get("request") == request_id:
                recorded_rids.update({h.get("receipt"), h.get("sidecarReceiptId")} - {None, ""})
        for p, data, rid in candidates:
            if rid in recorded_rids:
                return p, data
    return candidates[-1][0], candidates[-1][1]


def resolve_normal_result_receipt_id(repo, group_id, task_id, request_id, payload_digest, record=None):
    """Resolve the canonical normal/revised sidecar receiptId for (request_id, payload_digest) (C6)."""
    base_rid = normal_result_path(repo, group_id, task_id, request_id).stem
    if record is None or not is_receipt_rejected(record, receipt_id=base_rid):
        return base_rid
    if is_receipt_rejected(record, receipt_id=base_rid, payload_digest=payload_digest):
        return base_rid
    return f"{base_rid}-{payload_digest[:8]}"


def event_receipt_prefixes(group_id, task_id):
    """File name prefixes of every normal, revised and human-direct event receipt of a task, with their kind."""
    return {f"result-{group_id}-{digest([task_id])[:12]}-": "result",
            f"cont-{group_id}-{_task_dig(task_id)}-": "continuation"}


def _require_same_facts(existing, standing_facts):
    """The event digest does not cover the worker's decision facts, so a replay must repeat them too (SR-I-2)."""
    require(existing.get("standingFacts") == standing_facts,
            "conflicting payload: the event was already published with different decision facts")


def cont_receipt_path(repo, group_id, task_id, request_id, op_key):
    return receipts_dir(repo) / f"cont-{group_id}-{_task_dig(task_id)}-{op_key_hash(request_id, op_key)}.json"


def pub_receipt_path(repo, group_id, task_id, key_hex16):
    return receipts_dir(repo) / f"pub-{group_id}-{_task_dig(task_id)}-{key_hex16}.json"


def conflict_marker_path(repo, group_id, task_id, logical_key):
    return receipts_dir(repo) / f"conflict-{group_id}-{_task_dig(task_id)}-{logical_key[:16]}.json"


def late_conflict_path(repo, group_id, task_id, logical_key, payload_digest):
    return receipts_dir(repo) / f"late-conflict-{group_id}-{_task_dig(task_id)}-{logical_key[:16]}-{payload_digest[:8]}.json"


def wake_ack_path(repo, group_id, receipt_id):
    return receipts_dir(repo) / f"wake-ack-{group_id}-{receipt_id}.json"


@contextmanager
def slot_lock(repo, group_id, task_id, request_id):
    rdir = ensure_private_dir(receipts_dir(repo), create=True)
    lpath = rdir / f"slot-{group_id}-{_task_dig(task_id)}-{request_id}.lock"
    with file_lock(lpath, "continuation_receipt", write=True):
        yield


def _receipt_id_from_path(path):
    return Path(path).stem


def _is_safe_receipt_id(receipt_id):
    return (
        isinstance(receipt_id, str)
        and bool(_SAFE_RECEIPT_ID_RE.match(receipt_id))
        and ".." not in receipt_id
        and "/" not in receipt_id
        and "\\" not in receipt_id
    )


def validate_pr_url(pr_url):
    """Require exact control/whitespace-free https:// URL with valid hostname & port (matching Gate 1) (C1)."""
    require(
        isinstance(pr_url, str) and bool(pr_url)
        and not any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7f for ch in pr_url),
        "prUrl must be a non-empty https:// URL without whitespace or control characters",
    )
    parsed = urllib.parse.urlsplit(pr_url)
    require(
        parsed.scheme == "https" and bool(parsed.netloc) and bool(parsed.hostname),
        "valid https:// prUrl with hostname required",
    )
    hostport = parsed.netloc.rsplit("@", 1)[-1]
    require(
        not (hostport.endswith(":") or hostport.endswith("]:")),
        "valid https:// prUrl cannot have an empty port",
    )
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("valid https:// prUrl has invalid port") from exc
    if port is not None:
        require(1 <= port <= 65535, "valid https:// prUrl port must be between 1 and 65535")
    host = parsed.hostname
    if ":" not in host:
        require(all(bool(lbl) for lbl in host.split(".")), "valid https:// prUrl has malformed hostname")
    return pr_url


def is_valid_pr_url(pr_url):
    try:
        validate_pr_url(pr_url)
        return True
    except ValueError:
        return False


def published_pr_url(wf_state):
    """Single SSOT reader for a valid published crState.prUrl across publish, stop_debt, and drift (C1)."""
    if not isinstance(wf_state, dict):
        return None
    cr = wf_state.get("crState") or {}
    if cr.get("publishStatus") != "published":
        return None
    pr_url = cr.get("prUrl")
    return pr_url if is_valid_pr_url(pr_url) else None


def publication_matches_identity(entry, pr_url, head=None, *, head_field="head"):
    """True when a publication receipt or settled flow record matches (prUrl, head)."""
    if not isinstance(entry, dict) or not pr_url:
        return False
    if entry.get("prUrl") != pr_url:
        return False
    if head and entry.get(head_field) != head:
        return False
    return True


def flow_has_settled_publication(record, pr_url, head=None):
    """True when flow record settled (prUrl, head) via pub-* or a matching task.completed publication."""
    if not isinstance(record, dict) or not pr_url:
        return False
    for sp in (record.get("settledPublications") or []):
        if publication_matches_identity(sp, pr_url, head):
            return True
    if record.get("event") == "task.completed":
        comp = record.get("completedPublication")
        if publication_matches_identity(comp, pr_url, head):
            return True
    return False


def is_receipt_rejected(record, *, receipt_id=None, payload_digest=None):
    """Single SSOT check for receipts explicitly rejected via reconcile.confirm(decision='reject') (C6)."""
    if not isinstance(record, dict):
        return False
    for rr in (record.get("rejectedReceipts") or []):
        if not isinstance(rr, dict):
            continue
        if receipt_id and payload_digest:
            if rr.get("receiptId") == receipt_id and rr.get("payloadDigest") in (None, payload_digest):
                return True
        elif receipt_id and rr.get("receiptId") == receipt_id:
            return True
        elif payload_digest and rr.get("payloadDigest") == payload_digest and not receipt_id:
            return True
    return False


def is_conflict_marker_live(marker_data, record, *, repo=None):
    """Single SSOT conflict-marker liveness check unified with classify_receipt_state (C6).

    Retires a historical conflict marker to audit-only once EITHER recorded side is no longer actionable
    (rejected, consumed, or superseded_stale). Keeps fail-soft live semantics for malformed markers.
    """
    if not isinstance(marker_data, dict) or not isinstance(record, dict):
        return True
    ex_rid = marker_data.get("existingReceiptId")
    in_rid = marker_data.get("incomingReceiptId")
    if not (isinstance(ex_rid, str) and ex_rid and isinstance(in_rid, str) and in_rid):
        return True
    if is_receipt_rejected(record, receipt_id=ex_rid) or is_receipt_rejected(record, receipt_id=in_rid):
        return False
    gid = marker_data.get("groupId") or record.get("groupId")
    active_rids = {record.get("receipt"), record.get("sidecarReceiptId")} - {None, ""}
    if ex_rid in active_rids or in_rid in active_rids:
        return False
    for h in (record.get("history") or []):
        if isinstance(h, dict):
            h_rids = {h.get("receipt"), h.get("sidecarReceiptId")} - {None, ""}
            if ex_rid in h_rids or in_rid in h_rids:
                return False
    if repo is not None and gid:
        for rid in (ex_rid, in_rid):
            _p, rdata = find_receipt_by_id(repo, gid, rid)
            if isinstance(rdata, dict):
                if classify_receipt_state(rdata, record, receipt_id=rid) != "actionable":
                    return False
    return True


def validate_receipt_shape(data, *, kind_hint=None):
    """Fail-soft structural validator for receipt sidecars enforcing kind-specific required fields (C22)."""
    if not isinstance(data, dict):
        raise ValueError("receipt JSON root must be an object")
    for str_key in ("taskId", "receiptId", "kind", "groupId"):
        val = data.get(str_key)
        if val is not None and (not isinstance(val, str) or not val.strip()):
            raise ValueError(f"invalid {str_key} type in receipt")
    for opt_str in ("request", "priorRequest", "priorBoundRun", "priorReceipt",
                    "payloadDigest", "prUrl", "head", "commandId", "logicalKey"):
        val = data.get(opt_str)
        if val is not None and not isinstance(val, str):
            raise ValueError(f"invalid {opt_str} type in receipt")
    if "event" in data and data["event"] is not None:
        ev = data["event"]
        if not isinstance(ev, dict):
            raise ValueError("invalid event field in receipt (must be object)")
        for ev_k in ("event", "head", "request", "task"):
            ev_v = ev.get(ev_k)
            if ev_v is not None and not isinstance(ev_v, str):
                raise ValueError(f"invalid event.{ev_k} type in receipt")
    eff_kind = kind_hint or data.get("kind")
    if eff_kind == "continuation":
        ev = data.get("event")
        if not (isinstance(data.get("taskId"), str) and data["taskId"].strip()):
            raise ValueError("continuation receipt requires non-empty taskId")
        if not isinstance(ev, dict):
            raise ValueError("continuation receipt requires event object")
        validate("event", ev)
    elif eff_kind == "result":
        ev = data.get("event")
        if not isinstance(ev, dict):
            raise ValueError("result receipt requires event object")
        validate("event", ev)
    elif eff_kind == "pr.published":
        if not (isinstance(data.get("taskId"), str) and data["taskId"].strip()):
            raise ValueError("publication receipt requires non-empty taskId")
        validate_pr_url(data.get("prUrl"))
        if not (isinstance(data.get("head"), str) and data["head"].strip()):
            raise ValueError("publication receipt requires non-empty head")
    elif eff_kind == "cleanup":
        if not (isinstance(data.get("taskId"), str) and data["taskId"].strip()
                and isinstance(data.get("commandId"), str) and data["commandId"].strip()):
            raise ValueError("cleanup receipt requires non-empty taskId and commandId")
    return data


def cleanup_needs_worker_wake(receipt_data):
    """True only while cleanup receipt is still a Worker-authored unverified receipt awaiting Dispatcher wake (C16)."""
    if not isinstance(receipt_data, dict):
        return False
    if receipt_data.get("source") == "dispatcher" or receipt_data.get("status") == "verified":
        return False
    return True


def matches_flow_receipt(repo, record, receipt_id):
    """Match an originReceiptId against active flow receipt, sidecarReceiptId, or pre-upgrade baseline sidecar (C5)."""
    if not isinstance(receipt_id, str) or not receipt_id or not isinstance(record, dict):
        return False
    active_rids = {record.get("receipt"), record.get("sidecarReceiptId")} - {None, ""}
    if receipt_id in active_rids:
        return True
    # Pre-upgrade baseline compat: flow record has consume() digest token but lacks sidecarReceiptId.
    if (
        repo is not None
        and record.get("groupId")
        and record.get("run")
        and record.get("receipt")
        and not record.get("sidecarReceiptId")
    ):
        _p, rdata = find_receipt_by_id(repo, record["groupId"], receipt_id)
        if isinstance(rdata, dict) and isinstance(rdata.get("event"), dict):
            cmd = record.get("command") or {}
            if (
                rdata.get("kind", "result") == "result"
                and rdata.get("taskId") == record.get("task")
                and (rdata.get("request") or rdata["event"].get("request")) == cmd.get("request")
            ):
                tok = digest([record["run"], cmd.get("channel", "message"), rdata["event"]])
                if tok == record["receipt"]:
                    return True
    return False


def find_receipt_by_id(repo, group_id, receipt_id, *, include_cleanup=False):
    """Find any receipt sidecar (result-*/cont-*/pub-*, optional cleanup-*) matching receiptId for group_id."""
    if not _is_safe_receipt_id(receipt_id):
        return None, None
    rdir = receipts_dir(repo)
    if not rdir.is_dir() or rdir.is_symlink():
        return None, None
    prefixes = ("cont-", "pub-", "result-", "cleanup-") if include_cleanup else ("cont-", "pub-", "result-")
    direct = rdir / f"{receipt_id}.json"
    if (
        any(receipt_id.startswith(f"{pref}{group_id}-") for pref in prefixes)
        and direct.is_file()
        and not direct.is_symlink()
    ):
        try:
            data = read_private_json(direct)
        except Exception:
            data = None
        if isinstance(data, dict) and data.get("groupId") == group_id:
            return direct, data
    for prefix in prefixes:
        for p in sorted(rdir.glob(f"{prefix}{group_id}-*.json")):
            if p.is_symlink():
                continue
            try:
                data = read_private_json(p)
            except Exception:
                continue
            if not isinstance(data, dict) or data.get("groupId") != group_id:
                continue
            if data.get("receiptId") == receipt_id or p.stem == receipt_id:
                return p, data
    return None, None


def is_pause_slot_free(repo, record, *, group_id, task_id, request_id, op_key=None):
    """Whether no report is stored yet where the publishers below would store this one. With `op_key`, a human-direct
    event has a slot of its own, and a normal result does not occupy it."""
    if (record.get("command") or {}).get("request") != request_id:
        return False
    if op_key is not None:
        path = cont_receipt_path(repo, group_id, task_id, request_id, op_key)
        return not (path.exists() or path.is_symlink())
    return not record.get("event") and find_active_normal_result(repo, group_id, task_id, request_id, record)[0] is None


def pause_slot_holds_decision(repo, record, *, group_id, task_id, request_id, human_direct_receipt=None):
    """Whether the slot of a report holds a decision.required event. The human-direct slot is named by its receipt."""
    if human_direct_receipt is None:
        existing = find_active_normal_result(repo, group_id, task_id, request_id, record)[1]
    else:
        require(_is_safe_receipt_id(human_direct_receipt), "invalid receipt ID")
        path = receipts_dir(repo) / f"{human_direct_receipt}.json"
        existing = read_private_json(path) if path.is_file() else None
    return ((existing or {}).get("event") or {}).get("event") == "decision.required"


def _is_archived_request(record, request_id):
    for h in (record.get("history") or []):
        if h.get("request") == request_id:
            return h
    return None


def _receipt_belongs_to_record_or_history(data, record):
    req = data.get("priorRequest") or data.get("request")
    if not req:
        return False
    cmd = record.get("command") or {}
    if cmd.get("request") == req:
        return True
    if _is_archived_request(record, req) is not None:
        return True
    for sp in (record.get("settledPublications") or []):
        if sp.get("receiptId") == data.get("receiptId"):
            return True
    return False


def classify_receipt_state(data, record, *, receipt_id=None, current_pr_url=None, current_head=None):
    """Single SSOT receipt lifecycle classifier: 'consumed' | 'superseded_stale' | 'actionable' (C24, C6, C1)."""
    if not isinstance(data, dict) or not isinstance(record, dict):
        return "actionable"
    rid = data.get("receiptId") or receipt_id
    if rid and is_receipt_rejected(record, receipt_id=rid):
        return "superseded_stale"
    if _already_consumed_for_receipt(data, record):
        return "consumed"
    active_req = (record.get("command") or {}).get("request")
    kind = data.get("kind") or "result"
    req = data.get("priorRequest") or data.get("request")
    if kind == "pr.published":
        if active_req and req and req != active_req:
            return "superseded_stale"
        pub_head = data.get("head")
        pub_url = data.get("prUrl")
        if pub_head:
            if current_head and pub_head != current_head:
                return "superseded_stale"
            if current_pr_url and current_head and pub_head == current_head and pub_url and pub_url != current_pr_url:
                return "superseded_stale"
            for sp in (record.get("settledPublications") or []):
                if (isinstance(sp, dict) and sp.get("head") == pub_head
                        and sp.get("prUrl") == pub_url and sp.get("receiptId") != rid):
                    return "superseded_stale"
        return "actionable"
    if kind == "result":
        if active_req and req and req != active_req:
            return "superseded_stale"
        if record.get("event") is not None:
            return "superseded_stale"
        return "actionable"
    if kind == "continuation":
        if active_req and req and req != active_req:
            return "superseded_stale"
        if "priorRequest" in data and "priorBoundRun" in data:
            cur_req = active_req or ""
            cur_run = record.get("run") or ""
            cur_rcpt = record.get("receipt") or ""
            cur_sidecar = record.get("sidecarReceiptId") or ""
            prior_req = data.get("priorRequest") or ""
            prior_run = data.get("priorBoundRun") or ""
            prior_rcpt = data.get("priorReceipt") or ""
            rcpt_matches = (
                prior_rcpt == cur_rcpt
                or (bool(prior_rcpt) and prior_rcpt == cur_sidecar)
                or (prior_rcpt == "" and not record.get("event"))
            )
            if prior_req != cur_req or prior_run != cur_run or not rcpt_matches:
                return "superseded_stale"
        return "actionable"
    return "actionable"


def _already_consumed_for_receipt(data, record, *, receipt_id=None):
    if not isinstance(data, dict) or not isinstance(record, dict):
        return False
    rid = data.get("receiptId") or receipt_id
    if rid and is_receipt_rejected(record, receipt_id=rid):
        return False
    req = data.get("priorRequest") or data.get("request")
    active_req = (record.get("command") or {}).get("request")
    if data.get("kind") == "pr.published":
        return any(isinstance(sp, dict) and sp.get("receiptId") == rid for sp in (record.get("settledPublications") or []))
    # Only treat as archived when the request is NO LONGER the current active command request (C24).
    if req and req != active_req and _is_archived_request(record, req) is not None:
        return True
    for h in (record.get("history") or []):
        if isinstance(h, dict) and rid and (h.get("receipt") == rid or h.get("sidecarReceiptId") == rid):
            return True
    if record.get("receipt") and data.get("kind") != "pr.published":
        if rid and (record.get("receipt") == rid or record.get("sidecarReceiptId") == rid):
            return True
        aud = record.get("continuationAudit")
        if isinstance(aud, list) and any(isinstance(a, dict) and a.get("receiptId") == rid for a in aud):
            return True
        if isinstance(aud, dict) and aud.get("receiptId") == rid:
            return True
        if active_req and active_req == req and data.get("kind", "result") == "result":
            return bool(record.get("event"))
    return False


def record_late_conflict(repo, *, group_id, task_id, logical_key, receipt_id, payload_digest, reason, observed_run_id=None):
    ensure_private_dir(receipts_dir(repo), create=True)
    path = late_conflict_path(repo, group_id, task_id, logical_key, payload_digest)
    entry = {
        "version": 1, "kind": "late-conflict", "groupId": group_id, "taskId": task_id,
        "logicalKey": logical_key, "receiptId": receipt_id, "payloadDigest": payload_digest,
        "reason": reason, "observedRunId": observed_run_id, "recordedAt": now_iso(),
    }
    if not path.exists():
        atomic_write_json(path, entry)
    return path, entry


def record_conflict_marker(repo, *, group_id, task_id, logical_key, existing_receipt_id, existing_digest,
                           incoming_receipt_id, incoming_digest, reason):
    ensure_private_dir(receipts_dir(repo), create=True)
    path = conflict_marker_path(repo, group_id, task_id, logical_key)
    entry = {
        "version": 1, "kind": "receipt-conflict", "groupId": group_id, "taskId": task_id,
        "logicalKey": logical_key, "existingReceiptId": existing_receipt_id,
        "existingDigest": existing_digest, "incomingReceiptId": incoming_receipt_id,
        "incomingDigest": incoming_digest, "reason": reason, "recordedAt": now_iso(),
    }
    atomic_write_json(path, entry)
    return path, entry


def publish_normal_result(repo, *, group_id, group_scope_id, task_id, request_id, worker_thread,
                          event, record, receipt_id=None, pr_url=None, standing_facts=None):
    """Normal bound-run result sidecar writer with I-19/I-28/I-33 post-consume & archived history replay."""
    with slot_lock(repo, group_id, task_id, request_id):
        if receipt_id:
            p, existing = find_receipt_by_id(repo, group_id, receipt_id)
            require(
                isinstance(existing, dict)
                and existing.get("groupId") == group_id
                and existing.get("taskId") == task_id
                and _receipt_belongs_to_record_or_history(existing, record),
                "unknown receiptId for task",
            )
            r_id = existing.get("receiptId") or p.stem
            return {
                "path": str(p), "receiptId": r_id,
                "payloadDigest": existing.get("payloadDigest") or canonical_payload_digest(existing.get("event") or existing),
                "replayed": True, "alreadyConsumed": _already_consumed_for_receipt(existing, record),
                "receiptState": classify_receipt_state(existing, record, receipt_id=r_id),
                "record": existing, "event": existing.get("event") or event,
            }

        path = normal_result_path(repo, group_id, task_id, request_id)
        archived = _is_archived_request(record, request_id)
        if archived is not None:
            ap, existing = find_active_normal_result(repo, group_id, task_id, request_id, record)
            if ap is not None and existing is not None:
                existing_event = existing.get("event") or {}
                pdig = existing.get("payloadDigest") or canonical_payload_digest(existing_event)
                return {
                    "path": str(ap), "receiptId": existing.get("receiptId") or ap.stem,
                    "payloadDigest": pdig, "replayed": True, "alreadyConsumed": True,
                    "receiptState": "consumed",
                    "record": existing, "event": existing_event,
                }
        validate("event", event)

        pdig = canonical_payload_digest(event)
        prior_bound_run = record.get("run") or ""
        prior_receipt = ""
        lkey = compute_logical_key(
            group_scope_id, task_id, request_id, prior_bound_run, prior_receipt, event["event"], event["head"]
        )
        rid = path.stem

        # Inspect ALL existing normal + revision files under slot_lock so rejected slots stay immutable,
        # exact rejected payloads fail closed, and conflicting active revisions are rejected cleanly (C6).
        existing_files = list_normal_result_paths(repo, group_id, task_id, request_id)
        active_existing = None
        for ep in existing_files:
            existing = read_private_json(ep)
            if not isinstance(existing, dict):
                continue
            existing_event = existing.get("event") or {}
            existing_dig = existing.get("payloadDigest") or canonical_payload_digest(existing_event)
            existing_rid = existing.get("receiptId") or ep.stem
            if existing_dig == pdig:
                require(
                    not is_receipt_rejected(record, receipt_id=existing_rid),
                    f"receipt {existing_rid} was rejected; publish a corrected payload",
                )
                _require_same_facts(existing, standing_facts)
                return {
                    "path": str(ep), "receiptId": existing_rid,
                    "payloadDigest": existing_dig, "replayed": True,
                    "alreadyConsumed": _already_consumed_for_receipt(existing, record) or bool(record.get("event") and record.get("receipt")),
                    "receiptState": classify_receipt_state(existing, record, receipt_id=existing_rid),
                    "record": existing, "event": existing_event,
                }
            if not is_receipt_rejected(record, receipt_id=existing_rid):
                active_existing = (ep, existing, existing_rid, existing_dig)
        if active_existing is not None:
            _ep, _existing, existing_rid, existing_dig = active_existing
            if record.get("receipt"):
                record_late_conflict(
                    repo, group_id=group_id, task_id=task_id, logical_key=lkey,
                    receipt_id=rid, payload_digest=pdig, reason="conflicting normal result after commit",
                )
            else:
                record_conflict_marker(
                    repo, group_id=group_id, task_id=task_id, logical_key=lkey,
                    existing_receipt_id=existing_rid, existing_digest=existing_dig,
                    incoming_receipt_id=f"{rid}-{pdig[:8]}" if existing_files else rid,
                    incoming_digest=pdig, reason="conflicting normal result payload",
                )
            raise ValueError("conflicting result sidecar already published for request")
        if existing_files:
            # All existing files for request_id are explicitly rejected; allocate independent revision path.
            path = normal_result_revision_path(repo, group_id, task_id, request_id, pdig)
            rid = path.stem

        # Cross-path check against active (non-rejected) unconsumed cont-* on same logicalKey (C6)
        rdir = receipts_dir(repo)
        for cp in sorted(rdir.glob(f"cont-{group_id}-{_task_dig(task_id)}-*.json")):
            if cp.is_symlink() or is_receipt_rejected(record, receipt_id=cp.stem):
                continue
            try:
                cdata = read_private_json(cp)
            except Exception:
                continue
            if not isinstance(cdata, dict) or is_receipt_rejected(record, receipt_id=cdata.get("receiptId") or cp.stem):
                continue
            if cdata.get("logicalKey") == lkey and cdata.get("priorReceipt", "") == "":
                cdig = cdata.get("payloadDigest") or canonical_payload_digest(cdata.get("event") or {})
                if cdig != pdig:
                    record_conflict_marker(
                        repo, group_id=group_id, task_id=task_id, logical_key=lkey,
                        existing_receipt_id=cdata.get("receiptId") or cp.stem, existing_digest=cdig,
                        incoming_receipt_id=rid, incoming_digest=pdig, reason="cross-path result vs cont conflict",
                    )
                    raise ValueError("conflicting continuation candidate exists for same logicalKey")

        payload = {
            "version": 2, "kind": "result", "receiptId": rid, "groupId": group_id,
            "groupScopeId": group_scope_id, "taskId": task_id, "request": request_id,
            "priorRequest": request_id, "priorBoundRun": prior_bound_run, "priorReceipt": prior_receipt,
            "logicalKey": lkey, "payloadDigest": pdig, "workerThreadId": worker_thread,
            "event": event, "recordedAt": now_iso(),
        }
        if standing_facts is not None:
            payload["standingFacts"] = standing_facts
        if pr_url:
            validate_pr_url(pr_url)
            payload["prUrl"] = pr_url
        atomic_write_json(path, payload)
        return {
            "path": str(path), "receiptId": rid, "payloadDigest": pdig,
            "replayed": False, "alreadyConsumed": False, "receiptState": "actionable",
            "record": payload, "event": event,
        }


def publish_human_direct_event(repo, *, group_id, group_scope_id, task_id, request_id, worker_thread,
                               op_key, event, record, receipt_id=None, pr_url=None, standing_facts=None):
    """Explicit --human-direct candidate writer with opKey storage identity (I-18/I-19/I-23/I-28)."""
    with slot_lock(repo, group_id, task_id, request_id):
        if receipt_id:
            p, existing = find_receipt_by_id(repo, group_id, receipt_id)
            require(
                isinstance(existing, dict)
                and existing.get("groupId") == group_id
                and existing.get("taskId") == task_id
                and _receipt_belongs_to_record_or_history(existing, record),
                "unknown receiptId for task",
            )
            pdig = existing.get("payloadDigest") or canonical_payload_digest(existing.get("event") or {})
            r_id = existing.get("receiptId") or p.stem
            return {
                "path": str(p), "receiptId": r_id,
                "payloadDigest": pdig, "replayed": True,
                "alreadyConsumed": _already_consumed_for_receipt(existing, record),
                "receiptState": classify_receipt_state(existing, record, receipt_id=r_id),
                "record": existing, "event": existing.get("event") or event,
            }
        validate("event", event)

        require(isinstance(op_key, str) and op_key.strip(),
                "--human-direct requires caller-retained --op-key (or explicit --receipt-id replay)")
        op_key = op_key.strip()
        pdig = canonical_payload_digest(event)
        path = cont_receipt_path(repo, group_id, task_id, request_id, op_key)
        rid = path.stem

        if path.is_file() and not path.is_symlink():
            existing = read_private_json(path)
            existing_dig = existing.get("payloadDigest") or canonical_payload_digest(existing.get("event") or {})
            require(existing_dig == pdig, f"conflicting payload for existing --op-key {op_key}")
            _require_same_facts(existing, standing_facts)
            r_id = existing.get("receiptId") or rid
            return {
                "path": str(path), "receiptId": r_id,
                "payloadDigest": existing_dig, "replayed": True,
                "alreadyConsumed": _already_consumed_for_receipt(existing, record),
                "receiptState": classify_receipt_state(existing, record, receipt_id=r_id),
                "record": existing, "event": existing.get("event") or event,
            }

        prior_req = (record.get("command") or {}).get("request") or request_id
        prior_bound_run = record.get("run") or ""
        prior_receipt = record.get("receipt") or "" if record.get("event") else ""
        lkey = compute_logical_key(
            group_scope_id, task_id, prior_req, prior_bound_run, prior_receipt, event["event"], event["head"]
        )

        # Unconsumed initial/AC-2 slot cross-path conflict check against active (non-rejected) normal/revised result-* (C6)
        if prior_receipt == "":
            for npath in list_normal_result_paths(repo, group_id, task_id, request_id):
                if is_receipt_rejected(record, receipt_id=npath.stem):
                    continue
                ndata = read_private_json(npath)
                if isinstance(ndata, dict) and not is_receipt_rejected(record, receipt_id=ndata.get("receiptId") or npath.stem):
                    ndig = ndata.get("payloadDigest") or canonical_payload_digest(ndata.get("event") or {})
                    n_evt = ndata.get("event") or {}
                    if n_evt.get("event") == event["event"] and n_evt.get("head") == event["head"] and ndig != pdig:
                        record_conflict_marker(
                            repo, group_id=group_id, task_id=task_id, logical_key=lkey,
                            existing_receipt_id=ndata.get("receiptId") or npath.stem, existing_digest=ndig,
                            incoming_receipt_id=rid, incoming_digest=pdig, reason="cross-path cont vs result conflict",
                        )
                        raise ValueError("conflicting normal result already published for same logicalKey")

        payload = {
            "version": 2, "kind": "continuation", "receiptId": rid, "opKey": op_key,
            "groupId": group_id, "groupScopeId": group_scope_id, "taskId": task_id,
            "request": request_id, "priorRequest": prior_req, "priorBoundRun": prior_bound_run,
            "priorReceipt": prior_receipt, "logicalKey": lkey, "payloadDigest": pdig,
            "workerThreadId": worker_thread, "event": event, "recordedAt": now_iso(),
        }
        if standing_facts is not None:
            payload["standingFacts"] = standing_facts
        if pr_url:
            validate_pr_url(pr_url)
            payload["prUrl"] = pr_url
        atomic_write_json(path, payload)
        return {
            "path": str(path), "receiptId": rid, "payloadDigest": pdig,
            "replayed": False, "alreadyConsumed": False, "record": payload, "event": event,
        }


def publish_pr_milestone(repo, *, group_id, group_scope_id, task_id, request_id, worker_thread,
                         stage, head, pr_url, branch, target_branch, record,
                         human_direct=False, op_key=None, receipt_id=None):
    """Independent PR-published receipt with closed stdout contract (I-30, C1)."""
    validate_pr_url(pr_url)
    with slot_lock(repo, group_id, task_id, request_id):
        if receipt_id:
            p, existing = find_receipt_by_id(repo, group_id, receipt_id)
            require(
                isinstance(existing, dict)
                and existing.get("groupId") == group_id
                and existing.get("taskId") == task_id
                and existing.get("kind") == "pr.published",
                "unknown pr.published receiptId",
            )
            r_id = existing["receiptId"]
            return {
                "path": str(p), "receiptId": r_id, "payloadDigest": existing["payloadDigest"],
                "replayed": True, "alreadyConsumed": _already_consumed_for_receipt(existing, record),
                "receiptState": classify_receipt_state(
                    existing, record, receipt_id=r_id, current_pr_url=pr_url, current_head=head,
                ),
                "record": existing, "stdout": existing["stdoutPayload"],
            }

        prior_req = (record.get("command") or {}).get("request") or request_id
        prior_bound_run = record.get("run") or ""
        prior_receipt = record.get("receipt") or "" if record.get("event") else ""
        lkey = compute_logical_key(
            group_scope_id, task_id, prior_req, prior_bound_run, prior_receipt, "pr.published", head
        )
        if human_direct:
            require(isinstance(op_key, str) and op_key.strip(),
                    "--pr-published --human-direct requires caller-retained --op-key (or --receipt-id)")
            op_key = op_key.strip()
            key16 = op_key_hash(request_id, op_key)
        else:
            # Include pr_url in normal pub-* slot identity so correcting a PR URL on the same HEAD
            # writes an independent candidate without colliding with an outdated/rejected slot (C1).
            key16 = digest([lkey, pr_url])[:16]

        path = pub_receipt_path(repo, group_id, task_id, key16)
        rid = path.stem
        core = {
            "v": 1, "kind": "pr.published", "groupId": group_id, "task": task_id,
            "request": request_id, "stage": stage, "head": head,
            "prUrl": pr_url, "branch": branch, "targetBranch": target_branch,
        }
        pdig = canonical_payload_digest(core)
        stdout_payload = dict(core, receiptId=rid, payloadDigest=pdig)

        if path.is_file() and not path.is_symlink():
            existing = read_private_json(path)
            require(existing.get("payloadDigest") == pdig, "conflicting pr.published payload for receipt slot")
            r_id = existing["receiptId"]
            return {
                "path": str(path), "receiptId": r_id, "payloadDigest": existing["payloadDigest"],
                "replayed": True, "alreadyConsumed": _already_consumed_for_receipt(existing, record),
                "receiptState": classify_receipt_state(
                    existing, record, receipt_id=r_id, current_pr_url=pr_url, current_head=head,
                ),
                "record": existing, "stdout": existing["stdoutPayload"],
            }

        payload = {
            "version": 2, "kind": "pr.published", "receiptId": rid, "humanDirect": bool(human_direct),
            "opKey": op_key, "groupId": group_id, "groupScopeId": group_scope_id, "taskId": task_id,
            "request": request_id, "priorRequest": prior_req, "priorBoundRun": prior_bound_run,
            "priorReceipt": prior_receipt, "logicalKey": lkey, "payloadDigest": pdig,
            "workerThreadId": worker_thread, "prUrl": pr_url, "head": head, "stage": stage,
            "branch": branch, "targetBranch": target_branch, "stdoutPayload": stdout_payload,
            "recordedAt": now_iso(),
        }
        atomic_write_json(path, payload)
        return {
            "path": str(path), "receiptId": rid, "payloadDigest": pdig,
            "replayed": False, "alreadyConsumed": False, "receiptState": "actionable",
            "record": payload, "stdout": stdout_payload,
        }


def resolve_legacy_predecessor(receipt, record):
    """Version-aware adapter for pre-upgrade baseline result-* sidecars lacking prior* fields (I-28)."""
    if "priorRequest" in receipt and "priorBoundRun" in receipt:
        return receipt["priorRequest"], receipt.get("priorBoundRun") or "", receipt.get("priorReceipt") or ""
    req = receipt.get("request") or (receipt.get("event") or {}).get("request")
    cmd_req = (record.get("command") or {}).get("request")
    archived = _is_archived_request(record, req) if req else None
    require(
        bool(req) and req == cmd_req and record.get("event") is None
        and not record.get("receipt") and archived is None,
        "legacy baseline result sidecar cannot be reconciled after flow advanced; republish with --human-direct --op-key",
    )
    return req, record.get("run") or "", ""


def list_conflicting_siblings(repo, *, group_id, task_id, logical_key, payload_digest, receipt_id=None, record=None):
    """Enumerate active (non-rejected) sibling cont-* candidates sharing logical_key with a different payloadDigest (C14, C6)."""
    rdir = receipts_dir(repo)
    if not rdir.is_dir():
        return []
    siblings = []
    for cp in sorted(rdir.glob(f"cont-{group_id}-{_task_dig(task_id)}-*.json")):
        if cp.is_symlink() or cp.stem == receipt_id:
            continue
        if record is not None and is_receipt_rejected(record, receipt_id=cp.stem):
            continue
        try:
            cdata = validate_receipt_shape(read_private_json(cp), kind_hint="continuation")
        except Exception:
            continue
        if record is not None and is_receipt_rejected(record, receipt_id=cdata.get("receiptId") or cp.stem):
            continue
        if cdata.get("logicalKey") == logical_key and cdata.get("payloadDigest") != payload_digest:
            siblings.append((cp.stem, cdata))
    return siblings


def assert_no_receipt_conflict(repo, *, group_id, task_id, request_id, logical_key, payload_digest,
                               receipt_id=None, prior_receipt="", observed_run_id=None,
                               assistant_messages=None, confirmed=False, locked=False, record=None):
    """Shared pre-commit conflict arbitration used by BOTH normal delivery.consume and reconcile.py (I-28, C14, C6)."""
    from contextlib import nullcontext
    ctx = nullcontext() if locked else slot_lock(repo, group_id, task_id, request_id)
    with ctx:
        cpath = conflict_marker_path(repo, group_id, task_id, logical_key)
        if cpath.is_file() and not cpath.is_symlink() and not confirmed:
            try:
                cdata = read_private_json(cpath)
            except Exception:
                cdata = None
            if is_conflict_marker_live(cdata, record, repo=repo):
                raise ValueError(f"receipt conflict marker present: {cpath.name}")
        rdir = receipts_dir(repo)
        if not rdir.is_dir():
            return
        if prior_receipt == "":
            for npath in list_normal_result_paths(repo, group_id, task_id, request_id):
                if npath.stem == receipt_id or (record is not None and is_receipt_rejected(record, receipt_id=npath.stem)):
                    continue
                ndata = read_private_json(npath)
                if isinstance(ndata, dict):
                    nrid = ndata.get("receiptId") or npath.stem
                    if nrid == receipt_id or (record is not None and is_receipt_rejected(record, receipt_id=nrid)):
                        continue
                    ndig = ndata.get("payloadDigest") or canonical_payload_digest(ndata.get("event") or {})
                    nlkey = ndata.get("logicalKey")
                    if (nlkey == logical_key or nlkey is None) and ndig != payload_digest and not confirmed:
                        raise ValueError("cross-path conflicting normal result sidecar exists")
        siblings = list_conflicting_siblings(
            repo, group_id=group_id, task_id=task_id,
            logical_key=logical_key, payload_digest=payload_digest, receipt_id=receipt_id, record=record,
        )
        if not siblings:
            return
        if receipt_id is None:
            # Normal delivery.consume() cross-path check against unconsumed cont-* on initial/AC-2 slot.
            for stem, cdata in siblings:
                if cdata.get("priorReceipt", "") == "":
                    raise ValueError(f"conflicting continuation candidate {stem} for same logicalKey")
            return
        if confirmed:
            # Explicit reconcile.confirm chose this exact (receiptId, payloadDigest, observedRunId).
            return
        non_empty_msgs = [m for m in (assistant_messages or []) if isinstance(m, str) and m.strip()] if isinstance(assistant_messages, list) else []
        if not non_empty_msgs:
            raise ValueError(
                f"conflicting continuation candidate {siblings[0][0]} for same logicalKey; "
                "provide non-empty assistantMessages in runObservation or reconcile.confirm to arbitrate"
            )
        for stem, cdata in siblings:
            sib_rid = cdata.get("receiptId") or stem
            sib_dig = cdata.get("payloadDigest") or ""
            if isinstance(sib_rid, str) and isinstance(sib_dig, str) and sib_dig:
                sib_att = format_report_attestation(group_id, sib_rid, sib_dig)
                if any(sib_att in m for m in non_empty_msgs):
                    raise ValueError(f"conflicting continuation candidate {stem} attested in same run for same logicalKey")


def write_wake_ack(repo, *, group_id, task_id, receipt_id, receipt_digest, target_thread, epoch, client_request_id,
                   via="auto", allow_digest_update=False, allow_same_epoch_repair=False):
    """Persist wakeAck under rank-6 wake_ack lock, rejecting stale/mismatched tuples (I-19/I-33, C16)."""
    require(bool(group_id and task_id and receipt_id and receipt_digest and target_thread and client_request_id),
            "incomplete wake-ack tuple")
    require(_is_safe_receipt_id(receipt_id), "invalid wake-ack receiptId")
    require(isinstance(epoch, int) and epoch >= 1, "invalid wake-ack epoch")
    rdir = ensure_private_dir(receipts_dir(repo), create=True)
    lpath = rdir / f"wake-ack-{group_id}-{receipt_id}.lock"
    path = wake_ack_path(repo, group_id, receipt_id)
    with file_lock(lpath, "wake_ack", write=True):
        # Compute live on-disk digest (if receipt exists) so a late stale delivery NEVER overwrites a newer ack (C16).
        live_digest = None
        rpath, rdata = find_receipt_by_id(repo, group_id, receipt_id, include_cleanup=True)
        if isinstance(rdata, dict) and rpath is not None:
            if rpath.name.startswith(f"cleanup-{group_id}-"):
                live_digest = canonical_payload_digest(rdata)
            else:
                live_digest = rdata.get("payloadDigest") or canonical_payload_digest(rdata.get("event") or rdata)
        if path.is_file() and not path.is_symlink():
            existing = read_private_json(path)
            if isinstance(existing, dict):
                if (existing.get("epoch") == epoch and existing.get("targetThreadId") == target_thread
                        and existing.get("taskId") == task_id
                        and existing.get("receiptDigest") == receipt_digest
                        and existing.get("clientRequestId") == client_request_id):
                    return {"acked": True, "idempotent": True, "path": str(path), "wakeAck": existing}
                if (live_digest is not None
                        and existing.get("epoch") == epoch
                        and existing.get("receiptDigest") == live_digest
                        and receipt_digest != live_digest):
                    return {"acked": False, "staleDigest": True, "path": str(path), "wakeAck": existing}
                same_epoch_cleanup_update = (
                    allow_digest_update
                    and existing.get("epoch") == epoch
                    and existing.get("targetThreadId") == target_thread
                    and existing.get("taskId") == task_id
                    and existing.get("receiptDigest") != receipt_digest
                    and (live_digest is None or receipt_digest == live_digest)
                )
                same_epoch_repair = (
                    allow_same_epoch_repair
                    and existing.get("epoch") == epoch
                    and existing.get("taskId") == task_id
                    and (live_digest is None or receipt_digest == live_digest)
                )
                require(
                    epoch > int(existing.get("epoch", 0)) or same_epoch_cleanup_update or same_epoch_repair,
                    "stale or conflicting wake-ack tuple for receipt",
                )
        rec = {
            "version": 1, "groupId": group_id, "taskId": task_id, "receiptId": receipt_id,
            "receiptDigest": receipt_digest, "targetThreadId": target_thread, "epoch": epoch,
            "clientRequestId": client_request_id, "via": via, "ackedAt": now_iso(),
        }
        atomic_write_json(path, rec)
        return {"acked": True, "idempotent": False, "path": str(path), "wakeAck": rec}


def read_wake_ack(repo, group_id, receipt_id):
    if not _is_safe_receipt_id(receipt_id):
        return None
    path = wake_ack_path(repo, group_id, receipt_id)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = read_private_json(path)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def has_valid_wake_ack(repo, group_id, receipt_id, *, active_epoch, active_dispatcher=None,
                       receipt_digest=None, task_id=None, client_request_id=None):
    ack = read_wake_ack(repo, group_id, receipt_id)
    if not isinstance(ack, dict):
        return False
    if ack.get("groupId") != group_id or ack.get("receiptId") != receipt_id:
        return False
    if ack.get("epoch") != active_epoch:
        return False
    if active_dispatcher and ack.get("targetThreadId") != active_dispatcher:
        return False
    if receipt_digest is not None and ack.get("receiptDigest") != receipt_digest:
        return False
    if task_id is not None and ack.get("taskId") != task_id:
        return False
    if client_request_id is not None and ack.get("clientRequestId") != client_request_id:
        return False
    return True
