"""Multi-harness Stop Hook guard: group-scoped HMAC binding & single-transaction turnKey circuit breaker (I-25)."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets

from communication.contracts import encode
from communication.group_store import (
    atomic_write_json,
    ensure_private_dir,
    file_lock,
    find_group,
    hook_state_dir,
    normalize_worktree_path,
    now_iso,
    read_private_json,
)

BIND_HEADER_RE = re.compile(
    r"\[t3-bind:(worker|cleanup|dispatcher|lead):([A-Za-z0-9._-]+):([A-Za-z0-9._:+/-]+):([0-9a-f]{32})\]"
)
UNCONDITIONAL_ALLOW_REASONS = frozenset({
    "USER_CANCELED", "USER_CANCELLED", "CANCELED", "CANCELLED",
    "ERROR", "ABORTED", "INTERRUPTED", "TIMEOUT",
})
MAX_TRANSCRIPT_BYTES = 2 * 1024 * 1024


def _safe_slug(val):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(val or ""))[:64] or "x"


def _bind_key_path(repo, group_id):
    return hook_state_dir(repo) / f"bind-key-{_safe_slug(group_id)}.key"


def _bind_key_lock(repo, group_id):
    return hook_state_dir(repo) / f"bind-key-{_safe_slug(group_id)}.lock"


def _session_paths(repo, harness, session_id):
    dig = hashlib.sha256(f"{harness}:{session_id}".encode("utf-8")).hexdigest()[:24]
    hdir = hook_state_dir(repo)
    return hdir / f"session-{dig}.json", hdir / f"session-{dig}.lock"


def _drift_marker_path(repo, group_id, role_key):
    return hook_state_dir(repo) / f"drift-{_safe_slug(group_id)}-{_safe_slug(role_key)}.json"


def _read_bind_key_bytes(path):
    if not path.exists() or path.is_symlink():
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        raw = os.fdopen(fd, "r", encoding="utf-8").read().strip()
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        return None
    try:
        key = bytes.fromhex(raw)
        return key if len(key) == 32 else None
    except ValueError:
        return None


def ensure_group_bind_key(repo, group_id):
    """Atomically lazily create and return the immutable 256-bit group HMAC root key (I-25a)."""
    hdir = hook_state_dir(repo)
    ensure_private_dir(hdir, create=True)
    path = _bind_key_path(repo, group_id)
    key = _read_bind_key_bytes(path)
    if key is not None:
        return key
    with file_lock(_bind_key_lock(repo, group_id), "hook_state", write=True):
        key = _read_bind_key_bytes(path)
        if key is not None:
            return key
        key = secrets.token_bytes(32)
        tmp = path.with_suffix(".key.tmp." + secrets.token_hex(6))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(key.hex() + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
            os.chmod(path, 0o600)
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        return key


def delete_group_bind_key(repo, group_id):
    """Best-effort removal of group HMAC root key on group close (I-25a)."""
    hdir = hook_state_dir(repo)
    if not hdir.exists():
        return
    path = _bind_key_path(repo, group_id)
    try:
        if path.exists() and not path.is_symlink():
            path.unlink()
    except OSError:
        pass


def derive_bind_token(key_bytes, *, role, group_id, dispatch_key):
    msg = f"{role}:{group_id}:{dispatch_key}".encode("utf-8")
    return hmac.new(key_bytes, msg, hashlib.sha256).hexdigest()[:32]


def format_bind_header(repo, *, role, group_id, dispatch_key):
    key = ensure_group_bind_key(repo, group_id)
    token = derive_bind_token(key, role=role, group_id=group_id, dispatch_key=dispatch_key)
    return f"[t3-bind:{role}:{group_id}:{dispatch_key}:{token}]"


def format_worker_bind_header(repo, *, group_id, task_id, request_id):
    return format_bind_header(repo, role="worker", group_id=group_id, dispatch_key=f"{task_id}:{request_id}")


def format_cleanup_bind_header(repo, *, group_id, task_id, command_id):
    return format_bind_header(repo, role="cleanup", group_id=group_id, dispatch_key=f"{task_id}:{command_id}")


def format_dispatcher_bind_header(repo, *, group_id, epoch, outbox_id):
    return format_bind_header(repo, role="dispatcher", group_id=group_id, dispatch_key=f"e{epoch}:{outbox_id}")


def format_lead_bind_token(repo, *, group_id, lead_thread, nonce):
    return format_bind_header(repo, role="lead", group_id=group_id, dispatch_key=f"{lead_thread}:{nonce}")


def parse_bind_headers(text):
    if not isinstance(text, str) or "[t3-bind:" not in text:
        return []
    out = []
    for m in BIND_HEADER_RE.finditer(text):
        out.append({
            "role": m.group(1),
            "groupId": m.group(2),
            "dispatchKey": m.group(3),
            "token": m.group(4),
        })
    return out


def verify_bind_claim(repo, claim, *, cwd=None):
    """Constant-time HMAC + live active-group verification for a parsed bind header (I-25a)."""
    role = claim.get("role")
    group_id = claim.get("groupId")
    dispatch_key = claim.get("dispatchKey")
    token = claim.get("token")
    if role not in ("worker", "cleanup", "dispatcher", "lead") or not (group_id and dispatch_key and token):
        return None
    group = find_group(repo, group_id=group_id, strict=False)
    if not group or group.get("status", "active") != "active":
        return None
    key = _read_bind_key_bytes(_bind_key_path(repo, group_id))
    if key is None:
        return None
    expected = derive_bind_token(key, role=role, group_id=group_id, dispatch_key=dispatch_key)
    if not hmac.compare_digest(expected, token):
        return None
    if role == "worker":
        parts = dispatch_key.rsplit(":", 1)
        if len(parts) != 2:
            return None
        task_id, req_id = parts
        t_entry = (group.get("tasks") or {}).get(task_id)
        if not isinstance(t_entry, dict) or t_entry.get("transportMode") != "local-v2":
            return None
        if (t_entry.get("cleanupIntent") or {}).get("settled") or t_entry.get("status") in ("settled", "closed"):
            return None
        from communication import store as flow_store
        try:
            with flow_store.transaction(repo, group["groupScopeId"], task_id, write=False) as rec:
                if not rec or rec.get("groupId") != group_id:
                    return None
                known_reqs = {(rec.get("command") or {}).get("request")}
                known_reqs.update(h.get("request") for h in (rec.get("history") or []) if isinstance(h, dict))
                if req_id not in known_reqs:
                    return None
                wt = rec.get("worker") or t_entry.get("worktreePath")
                if wt and cwd:
                    try:
                        if normalize_worktree_path(wt) != normalize_worktree_path(cwd):
                            return None
                    except Exception:
                        return None
                return {
                    "role": "worker",
                    "groupId": group_id,
                    "groupScopeId": group["groupScopeId"],
                    "taskId": task_id,
                    "threadId": rec.get("thread") or t_entry.get("workerThreadId"),
                    "worktreePath": wt or (normalize_worktree_path(cwd) if cwd else None),
                    "dispatchKey": dispatch_key,
                    "bindSource": "hmac",
                }
        except Exception:
            return None
    if role == "cleanup":
        parts = dispatch_key.rsplit(":", 1)
        if len(parts) != 2:
            return None
        task_id, cmd_id = parts
        t_entry = (group.get("tasks") or {}).get(task_id) or {}
        ci = t_entry.get("cleanupIntent") or {}
        if ci.get("commandId") != cmd_id or ci.get("settled"):
            return None
        wt = ci.get("expectedWorktree")
        if wt and cwd:
            try:
                if normalize_worktree_path(wt) != normalize_worktree_path(cwd):
                    return None
            except Exception:
                return None
        return {
            "role": "worker",
            "groupId": group_id,
            "groupScopeId": group["groupScopeId"],
            "taskId": task_id,
            "commandId": cmd_id,
            "threadId": ci.get("workerThreadId"),
            "worktreePath": wt,
            "dispatchKey": dispatch_key,
            "bindSource": "hmac-cleanup",
        }
    if role == "dispatcher":
        parts = dispatch_key.split(":", 1)
        if len(parts) != 2 or not parts[0].startswith("e"):
            return None
        try:
            claim_epoch = int(parts[0][1:])
        except ValueError:
            return None
        ob_id = parts[1]
        if claim_epoch != group.get("epoch"):
            return None
        if not any(isinstance(o, dict) and o.get("outboxId") == ob_id for o in (group.get("outbox") or [])):
            return None
        return {
            "role": "dispatcher",
            "groupId": group_id,
            "groupScopeId": group["groupScopeId"],
            "threadId": group.get("activeDispatcherThreadId"),
            "epoch": group["epoch"],
            "dispatchKey": dispatch_key,
            "bindSource": "hmac",
        }
    if role == "lead":
        parts = dispatch_key.rsplit(":", 1)
        if len(parts) != 2:
            return None
        lead_tid = parts[0]
        if lead_tid != group.get("leadThreadId"):
            return None
        return {
            "role": "lead",
            "groupId": group_id,
            "groupScopeId": group["groupScopeId"],
            "threadId": lead_tid,
            "dispatchKey": dispatch_key,
            "bindSource": "hmac",
        }
    return None


def _resolve_trusted_thread_binding(repo, thread_id, *, cwd=None):
    """Resolve binding from a trusted host threadId when supplied by the harness (I-25a)."""
    if not isinstance(thread_id, str) or not thread_id.strip():
        return None
    from communication.group_store import scan_groups
    from communication import store as flow_store
    for group in scan_groups(repo, strict=False):
        if group.get("status", "active") != "active":
            continue
        gid = group["groupId"]
        if group.get("leadThreadId") == thread_id:
            return {"role": "lead", "groupId": gid, "groupScopeId": group["groupScopeId"],
                    "threadId": thread_id, "bindSource": "trusted-thread"}
        if group.get("activeDispatcherThreadId") == thread_id:
            return {"role": "dispatcher", "groupId": gid, "groupScopeId": group["groupScopeId"],
                    "threadId": thread_id, "epoch": group["epoch"], "bindSource": "trusted-thread"}
        for tid, t_entry in (group.get("tasks") or {}).items():
            if not isinstance(t_entry, dict) or t_entry.get("transportMode") != "local-v2":
                continue
            if (t_entry.get("cleanupIntent") or {}).get("settled") or t_entry.get("status") in ("settled", "closed"):
                continue
            wt = t_entry.get("worktreePath")
            w_tid = t_entry.get("workerThreadId")
            try:
                with flow_store.transaction(repo, group["groupScopeId"], tid, write=False) as rec:
                    if rec and rec.get("groupId") == gid:
                        w_tid = rec.get("thread") or w_tid
                        wt = rec.get("worker") or wt
            except Exception:
                pass
            if w_tid == thread_id:
                if wt and cwd:
                    try:
                        if normalize_worktree_path(wt) != normalize_worktree_path(cwd):
                            continue
                    except Exception:
                        continue
                return {"role": "worker", "groupId": gid, "groupScopeId": group["groupScopeId"],
                        "taskId": tid, "threadId": thread_id, "worktreePath": wt,
                        "bindSource": "trusted-thread"}
    return None


def _is_binding_still_valid(repo, binding, *, cwd=None):
    if not isinstance(binding, dict):
        return False
    group = find_group(repo, group_id=binding.get("groupId"), strict=False)
    if not group or group.get("status", "active") != "active":
        return False
    role = binding.get("role")
    if role == "lead":
        return binding.get("threadId") == group.get("leadThreadId")
    if role == "dispatcher":
        return (binding.get("threadId") == group.get("activeDispatcherThreadId")
                and (binding.get("epoch") is None or binding.get("epoch") == group.get("epoch")))
    if role == "worker":
        tid = binding.get("taskId")
        t_entry = (group.get("tasks") or {}).get(tid)
        if not isinstance(t_entry, dict) or t_entry.get("transportMode") != "local-v2":
            return False
        if (t_entry.get("cleanupIntent") or {}).get("settled") or t_entry.get("status") in ("settled", "closed"):
            return False
        wt = binding.get("worktreePath") or t_entry.get("worktreePath")
        if wt and cwd:
            try:
                if normalize_worktree_path(wt) != normalize_worktree_path(cwd):
                    return False
            except Exception:
                return False
        return True
    return False


def _read_private_transcript_text(transcript_path):
    if not isinstance(transcript_path, str) or not transcript_path.strip():
        return ""
    p = Path(transcript_path)
    if not p.is_file() or p.is_symlink():
        return ""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(p, flags)
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())
            if st.st_size <= MAX_TRANSCRIPT_BYTES:
                data = fh.read(MAX_TRANSCRIPT_BYTES)
            else:
                half = MAX_TRANSCRIPT_BYTES // 2
                head = fh.read(half)
                fh.seek(max(half, st.st_size - half))
                tail = fh.read(half)
                data = head + b"\n" + tail
        return data.decode("utf-8", errors="replace")
    except OSError:
        return ""


_LEAD_TOKEN_RE = re.compile(
    r"T3_FLOW_BIND_TOKEN=(\[t3-bind:lead:[A-Za-z0-9._-]+:[A-Za-z0-9._:+/-]+:[0-9a-f]{32}\])"
)


def _extract_strings_from_obj(obj, *, skip_keys=()):
    out = []
    if isinstance(obj, str):
        if obj:
            out.append(obj)
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_extract_strings_from_obj(item, skip_keys=skip_keys))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k in skip_keys:
                continue
            out.extend(_extract_strings_from_obj(v, skip_keys=skip_keys))
    return out


def _collect_transcript_bind_claims(t_text):
    """Extract harness-attributed transcript claims from structured JSONL only (Claude/Codex/Antigravity) (C2).

    - Lead claims: ONLY `T3_FLOW_BIND_TOKEN=[t3-bind:lead:...]` from tool-result / function_call_output entries.
    - Inbound role claims (worker/cleanup/dispatcher): ONLY from inbound user/prompt entries (incl. Codex
      `response_item.payload` user messages); never from tool outputs, assistant messages, or unattributed plain text.
    """
    if not isinstance(t_text, str) or "[t3-bind:" not in t_text:
        return [], []
    lead_claims = []
    inbound_claims = []

    def _collect_lead_from_text(txt):
        if isinstance(txt, str) and "T3_FLOW_BIND_TOKEN=" in txt:
            for m in _LEAD_TOKEN_RE.finditer(txt):
                lead_claims.extend(parse_bind_headers(m.group(1)))

    def _collect_inbound_from_text(txt):
        if isinstance(txt, str) and "[t3-bind:" in txt:
            for cl in parse_bind_headers(txt):
                if cl.get("role") in ("worker", "cleanup", "dispatcher"):
                    inbound_claims.append(cl)

    def _scan_content_blocks(content, *, is_user_container=False):
        if isinstance(content, str):
            if is_user_container:
                _collect_inbound_from_text(content)
            return
        if not isinstance(content, list):
            return
        for blk in content:
            if isinstance(blk, str):
                if is_user_container:
                    _collect_inbound_from_text(blk)
                continue
            if not isinstance(blk, dict):
                continue
            btype = str(blk.get("type") or "").lower()
            if btype in ("tool_result", "tool_response", "function_response", "function_call_output"):
                for s in _extract_strings_from_obj(blk):
                    _collect_lead_from_text(s)
            elif is_user_container and btype in ("text", "input_text"):
                _collect_inbound_from_text(blk.get("text"))

    for line in t_text.splitlines():
        s = line.strip()
        if not (s.startswith("{") and s.endswith("}")):
            continue
        try:
            row = json.loads(s)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        row_type = str(row.get("type") or row.get("role") or "").lower()
        msg = row.get("message") if isinstance(row.get("message"), dict) else None
        msg_role = str((msg or {}).get("role") or "").lower()
        payload_obj = row.get("payload") if isinstance(row.get("payload"), dict) else None

        # 1. Tool-result / function_call_output entries -> Lead token extraction ONLY
        if row_type in ("tool_result", "tool_response", "tool", "function_call_output") or msg_role == "tool":
            for t in _extract_strings_from_obj(row):
                _collect_lead_from_text(t)
        for tk in ("tool_response", "toolResponse", "output", "stderr", "stdout"):
            tv = row.get(tk)
            if tv is not None:
                for t in _extract_strings_from_obj(tv):
                    _collect_lead_from_text(t)

        # 2. Codex JSONL: `{"type": "response_item", "payload": {"type": "message"|"function_call_output", ...}}`
        if row_type == "response_item" and payload_obj is not None:
            ptype = str(payload_obj.get("type") or "").lower()
            prole = str(payload_obj.get("role") or "").lower()
            if ptype == "function_call_output":
                for t in _extract_strings_from_obj(payload_obj.get("output")):
                    _collect_lead_from_text(t)
            elif ptype == "message" and prole == "user":
                _scan_content_blocks(payload_obj.get("content"), is_user_container=True)
            continue

        # 3. Claude / Antigravity user & assistant messages (excluding tool_result blocks from inbound prompts)
        is_user_msg = (row_type in ("user", "user_prompt", "human", "input") or msg_role == "user")
        content = (msg or {}).get("content", row.get("content"))
        _scan_content_blocks(content, is_user_container=is_user_msg)

        for pk in ("prompt", "user_prompt", "lastUserInput"):
            pv = row.get(pk)
            if isinstance(pv, str) and pv:
                _collect_inbound_from_text(pv)

    return lead_claims, inbound_claims


def _extract_session_id(harness, payload):
    for key in ("session_id", "sessionId", "conversation_id", "conversationId"):
        v = payload.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _extract_stop_reason(payload):
    for key in (
        "terminationReason", "termination_reason",
        "stop_reason", "stopReason", "finish_reason", "finishReason", "end_reason", "status",
    ):
        v = payload.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip().upper()
    return ""


def _is_unconditional_allow_reason(reason):
    if not reason:
        return False
    return reason in UNCONDITIONAL_ALLOW_REASONS or reason.startswith("MAX_")


def _extract_turn_key(payload):
    for key in ("turn_id", "turnId", "invocation_id", "invocationId", "message_id", "messageId", "request_id"):
        v = payload.get(key)
        if isinstance(v, (str, int)) and str(v).strip():
            return f"{key}:{v}"
    tp = payload.get("transcript_path") or payload.get("transcriptPath")
    if isinstance(tp, str) and tp.strip():
        try:
            st = Path(tp).stat()
            return f"tp:{st.st_size}:{int(st.st_mtime)}"
        except OSError:
            pass
    return "turn:default"


def _persist_session_binding(repo, harness, session_id, binding):
    hdir = hook_state_dir(repo)
    ensure_private_dir(hdir, create=True)
    spath, slock = _session_paths(repo, harness, session_id)
    with file_lock(slock, "hook_state", write=True):
        existing = read_private_json(spath) if spath.exists() and not spath.is_symlink() else {}
        rec = dict(existing) if isinstance(existing, dict) else {}
        for stale_k in ("taskId", "requestId", "commandId", "outboxId", "epoch", "worktreePath"):
            rec.pop(stale_k, None)
        rec.update(binding)
        rec.update(harness=harness, sessionId=session_id, boundAt=rec.get("boundAt") or now_iso(),
                   updatedAt=now_iso())
        atomic_write_json(spath, rec)
        return rec


def handle_prompt_bind(repo, *, harness, payload):
    """Handle UserPromptSubmit (Claude/Codex) or PreInvocation (Antigravity, incl. cleanup rebinds on invocationNum > 0) (C2)."""
    session_id = _extract_session_id(harness, payload)
    if not session_id:
        return {}
    texts = []
    for k in ("prompt", "user_prompt", "lastUserInput", "message", "text"):
        v = payload.get(k)
        if isinstance(v, str) and v:
            texts.append(v)
    if harness == "antigravity" and payload.get("invocationNum") not in (None, 0):
        if not any("[t3-bind:" in t for t in texts):
            return {}
    cwd = payload.get("cwd") or str(repo)
    for text in texts:
        for claim in reversed(parse_bind_headers(text)):
            verified = verify_bind_claim(repo, claim, cwd=cwd)
            if verified is not None:
                _persist_session_binding(repo, harness, session_id, verified)
                return {}
    return {}


def handle_lead_bind(repo, *, harness, payload):
    """Handle Lead PostToolUse observing T3_FLOW_BIND_TOKEN from group bootstrap/takeover (incl. Antigravity transcript fallback)."""
    session_id = _extract_session_id(harness, payload)
    if not session_id:
        return {}
    cwd = payload.get("cwd") or str(repo)
    chunks = []
    for k in ("tool_response", "toolResponse", "output", "stderr", "stdout", "result"):
        v = payload.get(k)
        if isinstance(v, str):
            chunks.append(v)
        elif isinstance(v, dict):
            chunks.append(encode(v))
    for chunk in chunks:
        for claim in reversed(parse_bind_headers(chunk)):
            if claim.get("role") != "lead":
                continue
            verified = verify_bind_claim(repo, claim, cwd=cwd)
            if verified is not None:
                _persist_session_binding(repo, harness, session_id, verified)
                return {}
    # Antigravity PostToolUse omits inline tool output; fall back to bounded transcript head+tail for T3_FLOW_BIND_TOKEN (C2).
    tp = payload.get("transcript_path") or payload.get("transcriptPath")
    t_text = _read_private_transcript_text(tp)
    if t_text:
        lead_claims, _ = _collect_transcript_bind_claims(t_text)
        for claim in reversed(lead_claims):
            verified = verify_bind_claim(repo, claim, cwd=cwd)
            if verified is not None:
                _persist_session_binding(repo, harness, session_id, verified)
                return {}
    return {}


def _format_stop_response(harness, *, block, reason=""):
    if not block:
        return {}
    if harness == "antigravity":
        # Strict protojson Stop response for Antigravity: decision="continue" keeps the agent turning with reason.
        return {"decision": "continue", "reason": reason}
    return {"decision": "block", "reason": reason}


def handle_stop(repo, *, harness, payload):
    """Evaluate Stop hook under Lock 1 (binding), Lock 2 (role-local debt), Lock 3 (single-tx turnKey breaker)."""
    try:
        if not isinstance(payload, dict):
            return _format_stop_response(harness, block=False)
        if _is_unconditional_allow_reason(_extract_stop_reason(payload)):
            return _format_stop_response(harness, block=False)
        session_id = _extract_session_id(harness, payload)
        if not session_id:
            return _format_stop_response(harness, block=False)
        cwd = payload.get("cwd") or str(repo)
        spath, slock = _session_paths(repo, harness, session_id)
        # Fast fail-open check BEFORE acquiring or creating any lock/dir (I-25a: <100ms, zero writes for unbound sessions).
        existing_binding = None
        if spath.exists() and not spath.is_symlink():
            try:
                existing_binding = read_private_json(spath)
            except Exception:
                return _format_stop_response(harness, block=False)
        if existing_binding is None or not _is_binding_still_valid(repo, existing_binding, cwd=cwd):
            # Try trusted threadId mapping or private transcript_path HMAC claim.
            trusted_tid = payload.get("threadId") or payload.get("thread_id")
            candidate = _resolve_trusted_thread_binding(repo, trusted_tid, cwd=cwd) if trusted_tid else None
            tp = payload.get("transcript_path") or payload.get("transcriptPath")
            if candidate is None:
                t_text = _read_private_transcript_text(tp)
                lead_claims, inbound_claims = _collect_transcript_bind_claims(t_text)
                # Explicit T3_FLOW_BIND_TOKEN lead claims take priority over any echoed outbound headers;
                # worker/cleanup/dispatcher claims are accepted ONLY from inbound user prompt entries (C2).
                for claim in reversed(lead_claims):
                    candidate = verify_bind_claim(repo, claim, cwd=cwd)
                    if candidate is not None:
                        break
                if candidate is None:
                    # Iterate newest-first so later verified cleanup/re-dispatch headers supersede initial bind (C2).
                    for claim in reversed(inbound_claims):
                        candidate = verify_bind_claim(repo, claim, cwd=cwd)
                        if candidate is not None:
                            break
            elif candidate.get("role") == "worker" and not candidate.get("commandId") and tp:
                # Enrich generic trusted-thread worker binding with a matching verified cleanup bind from transcript (C2).
                t_text = _read_private_transcript_text(tp)
                _lead_claims, inbound_claims = _collect_transcript_bind_claims(t_text)
                for claim in reversed(inbound_claims):
                    if claim.get("role") != "cleanup":
                        continue
                    verified_cln = verify_bind_claim(repo, claim, cwd=cwd)
                    if (verified_cln is not None
                            and verified_cln.get("groupId") == candidate.get("groupId")
                            and verified_cln.get("taskId") == candidate.get("taskId")):
                        candidate = verified_cln
                        break
            if candidate is None:
                return _format_stop_response(harness, block=False)
            existing_binding = _persist_session_binding(repo, harness, session_id, candidate)

        from policy.stop_debt import evaluate_role_debt
        debts = evaluate_role_debt(repo, existing_binding)
        turn_key = _extract_turn_key(payload)
        cont_active = bool(payload.get("stop_hook_active") or payload.get("continuationActive")
                           or payload.get("continuation_active"))

        hdir = hook_state_dir(repo)
        ensure_private_dir(hdir, create=True)
        with file_lock(slock, "hook_state", write=True):
            rec = read_private_json(spath) if spath.exists() and not spath.is_symlink() else dict(existing_binding)
            if rec.get("turnKey") != turn_key:
                rec["turnKey"] = turn_key
                rec["blockedCount"] = 0
            if not debts:
                role_key = f"{rec['role']}-{rec.get('taskId') or rec.get('threadId') or 'group'}"
                dpath = _drift_marker_path(repo, rec["groupId"], role_key)
                try:
                    if dpath.exists() and not dpath.is_symlink():
                        dpath.unlink()
                except OSError:
                    pass
                if rec.get("blockedCount", 0) != 0:
                    rec["blockedCount"] = 0
                    rec["updatedAt"] = now_iso()
                    atomic_write_json(spath, rec)
                return _format_stop_response(harness, block=False)
            blocked_count = int(rec.get("blockedCount", 0))
            if cont_active or blocked_count >= 1:
                role_key = f"{rec['role']}-{rec.get('taskId') or rec.get('threadId') or 'group'}"
                dpath = _drift_marker_path(repo, rec["groupId"], role_key)
                drift_payload = {
                    "version": 1,
                    "groupId": rec["groupId"],
                    "role": rec["role"],
                    "taskId": rec.get("taskId"),
                    "threadId": rec.get("threadId"),
                    "turnKey": turn_key,
                    "debts": debts,
                    "recordedAt": now_iso(),
                }
                if rec.get("commandId"):
                    drift_payload["commandId"] = rec["commandId"]
                atomic_write_json(dpath, drift_payload)
                rec["lastBreakerAt"] = now_iso()
                rec["updatedAt"] = now_iso()
                atomic_write_json(spath, rec)
                return _format_stop_response(harness, block=False)
            rec["blockedCount"] = blocked_count + 1
            rec["lastBlockedAt"] = now_iso()
            rec["updatedAt"] = now_iso()
            atomic_write_json(spath, rec)
            first = debts[0]
            reason = (
                f"[t3-reporting-guard] Unreported workflow debt ({first['debtCode']}): "
                f"{first['summary']}\nRun this single command to discharge and exit cleanly:\n"
                f"{first['remedyCommand']}"
            )
            return _format_stop_response(harness, block=True, reason=reason)
    except Exception:
        return _format_stop_response(harness, block=False)
