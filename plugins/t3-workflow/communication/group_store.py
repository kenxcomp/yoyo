"""Low-level Project Group filesystem store, lock ordering, and read-only scanning (I-1, I-4, I-14)."""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import tempfile
import threading
import time

from .contracts import decode, digest, encode, require
from .state import common

GROUPS_DIR_NAME = "t3-project-groups-v1"
DEFAULT_REFRESH_THRESHOLD = 12
VALID_TRANSPORT_MODES = ("local-v2", "local-direct-legacy", "remote-legacy", "non-shared-legacy")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
TARGET_REF_RE = re.compile(r"^refs/heads/[^\x00\s~^:?*\[]+$")

# Strict global lock order (I-1): autonomous_session -> repo_groups -> group -> task -> standard_evidence/cleanup_receipt
LOCK_RANKS = {
    "autonomous_session": 0,
    "repo_groups": 1,
    "group": 2,
    "task": 3,
    "standard_evidence": 4,
    "cleanup_receipt": 4,
}
_LOCK_STATE = threading.local()


def _lock_stack():
    stack = getattr(_LOCK_STATE, "stack", None)
    if stack is None:
        stack = []
        _LOCK_STATE.stack = stack
    return stack


@contextmanager
def lock_rank_guard(kind):
    require(kind in LOCK_RANKS, "unknown lock kind")
    rank = LOCK_RANKS[kind]
    stack = _lock_stack()
    if stack and rank <= stack[-1][0]:
        raise ValueError(f"lock order violation: cannot acquire {kind} while holding {stack[-1][1]}")
    stack.append((rank, kind))
    try:
        yield
    finally:
        stack.pop()


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def refresh_threshold(group=None):
    raw = os.environ.get("T3_DISPATCHER_REFRESH_THRESHOLD", "").strip()
    if raw:
        val = int(raw)
        require(val >= 1, "invalid refresh threshold")
        return val
    if isinstance(group, dict) and isinstance(group.get("refreshThreshold"), int):
        require(group["refreshThreshold"] >= 1, "invalid group refresh threshold")
        return group["refreshThreshold"]
    return DEFAULT_REFRESH_THRESHOLD


def normalize_target_ref(branch_or_ref):
    require(isinstance(branch_or_ref, str) and branch_or_ref.strip(), "missing target branch or ref")
    value = branch_or_ref.strip()
    ref = value if value.startswith("refs/") else ("refs/heads/" + value)
    require(TARGET_REF_RE.fullmatch(ref) and ".." not in ref and not ref.endswith("/")
            and not ref.endswith(".lock") and "/." not in ref and "//" not in ref,
            "invalid targetRef")
    return ref


def ref_digest(target_ref):
    return hashlib.sha256(normalize_target_ref(target_ref).encode("utf-8")).hexdigest()


def groups_root(repo):
    return common(repo) / GROUPS_DIR_NAME


def groups_dir(repo):
    return groups_root(repo) / "groups"


def receipts_dir(repo):
    return groups_root(repo) / "receipts"


def commands_dir(repo):
    return groups_root(repo) / "commands"


def group_path(repo, target_ref):
    return groups_dir(repo) / (ref_digest(target_ref) + ".json")


def autonomous_project_key(repo):
    """Matches t3-autonomous-state.sh's sanitize_key_with_hash($GIT_COMMON_DIR, 'repo')."""
    raw = str(common(repo))
    slug = (re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-") or "repo")[:32]
    return f"{slug}-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:12]}"


def autonomous_group_paths(repo, group_id, target_ref):
    base = Path(os.environ.get("T3_AUTONOMOUS_STATE_DIR") or (Path.home() / ".config/t3-workflow/autonomous"))
    gdir = base / autonomous_project_key(repo) / "groups"
    dig8 = ref_digest(target_ref)[:8]
    return gdir / f"{group_id}-{dig8}.json", gdir / f"{group_id}-{dig8}.lock"


def ensure_private_dir(path, *, create=False):
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not path.is_symlink() and path.is_dir(), f"missing or unsafe directory: {path.name}")
    st = path.stat()
    require(st.st_uid == os.getuid() and (st.st_mode & 0o077) == 0,
            f"unsafe directory permissions: {path.name}")
    return path


def read_private_json(path):
    require(not path.is_symlink() and path.is_file(), f"missing or unsafe file: {path.name}")
    st = path.stat()
    require(st.st_uid == os.getuid() and (st.st_mode & 0o077) == 0,
            f"unsafe file permissions: {path.name}")
    return decode(path.read_bytes())


def atomic_write_json(path, data):
    ensure_private_dir(path.parent, create=True)
    require(not path.is_symlink(), f"unsafe symlink target: {path.name}")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            os.chmod(tmp_path, 0o600)
            tmp.write(encode(data).encode("utf-8"))
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp_path, path)
        finally:
            tmp_path.unlink(missing_ok=True)


def publish_immutable_json(path, data):
    """Create-only publication via fsync + hard link (I-4)."""
    ensure_private_dir(path.parent, create=True)
    require(not path.is_symlink(), f"unsafe symlink target: {path.name}")
    encoded = encode(data).encode("utf-8")
    expected_digest = digest(data)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            os.chmod(tmp_path, 0o600)
            tmp.write(encoded)
            tmp.flush()
            os.fsync(tmp.fileno())
            try:
                os.link(tmp_path, path)
            except FileExistsError:
                existing = read_private_json(path)
                require(digest(existing) == expected_digest, "immutable command payload conflict")
        finally:
            tmp_path.unlink(missing_ok=True)
    return expected_digest


@contextmanager
def file_lock(lock_path, kind, *, write=True, timeout=5.0):
    with lock_rank_guard(kind):
        ensure_private_dir(lock_path.parent, create=write)
        flags = (os.O_CREAT | os.O_RDWR) if write else os.O_RDONLY
        fd = os.open(lock_path, flags | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+" if write else "r") as handle:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(handle, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise ValueError(f"{kind} lock busy, reconcile after active operation") from None
                    time.sleep(0.05)
            yield handle


@contextmanager
def repo_groups_lock(repo, *, write=True):
    root = ensure_private_dir(groups_root(repo), create=write)
    with file_lock(root / "groups.lock", "repo_groups", write=write):
        yield root


def validate_group_record(data, expected_path=None):
    require(isinstance(data, dict) and data.get("version") == 1, "corrupt project group record")
    for field_name in ("groupId", "groupScopeId", "targetRef", "leadThreadId", "project"):
        require(isinstance(data.get(field_name), str) and data[field_name].strip(),
                f"corrupt project group field: {field_name}")
    require(data["groupScopeId"] == f"group-{data['groupId']}", "invalid groupScopeId")
    require(SAFE_ID_RE.fullmatch(data["groupScopeId"]), "unsafe groupScopeId")
    norm = normalize_target_ref(data["targetRef"])
    require(norm == data["targetRef"], "unnormalized targetRef")
    require(isinstance(data.get("epoch"), int) and data["epoch"] >= 1, "invalid group epoch")
    if expected_path is not None:
        require(expected_path.name == ref_digest(norm) + ".json", "group filename/targetRef mismatch")
    return data


def scan_groups(repo, *, strict=True):
    """Strictly read-only scan of single-authoritative groups/*.json (I-14)."""
    root = groups_root(repo)
    if not root.exists():
        return []
    ensure_private_dir(root, create=False)
    gdir = groups_dir(repo)
    if not gdir.exists():
        return []
    ensure_private_dir(gdir, create=False)
    results = []
    for entry in sorted(gdir.iterdir(), key=lambda p: p.name):
        if not entry.name.endswith(".json"):
            continue
        try:
            data = validate_group_record(read_private_json(entry), expected_path=entry)
            results.append(data)
        except Exception as exc:
            if strict:
                raise ValueError(f"corrupt project group file {entry.name}: {exc}") from exc
    return results


def find_group(repo, *, group_id=None, target_ref=None, lead_thread=None,
               dispatcher_thread=None, strict=True):
    """Pure read-only group lookup without acquiring write locks or creating directories."""
    all_groups = scan_groups(repo, strict=strict)
    if target_ref is not None:
        norm = normalize_target_ref(target_ref)
        matches = [g for g in all_groups if g["targetRef"] == norm]
    elif group_id is not None:
        matches = [g for g in all_groups if g["groupId"] == group_id]
    elif lead_thread is not None:
        matches = [g for g in all_groups if g.get("status", "active") == "active" and g["leadThreadId"] == lead_thread]
    elif dispatcher_thread is not None:
        matches = [
            g for g in all_groups
            if g.get("activeDispatcherThreadId") == dispatcher_thread
            or dispatcher_thread in (g.get("retiredDispatchers") or [])
        ]
    else:
        return None
    if len(matches) > 1:
        raise ValueError("ambiguous project group match")
    return matches[0] if matches else None


@contextmanager
def group_transaction(repo, target_ref, *, write=True):
    norm = normalize_target_ref(target_ref)
    gdir = ensure_private_dir(groups_dir(repo), create=write)
    key = ref_digest(norm)
    path = gdir / (key + ".json")
    lock_path = gdir / (key + ".lock")
    with file_lock(lock_path, "group", write=write):
        record = {}
        if path.exists():
            record = validate_group_record(read_private_json(path), expected_path=path)
        before = digest(record) if record else None
        yield record
        if not write or not record:
            return
        validate_group_record(record, expected_path=path)
        if before != digest(record):
            record["updatedAt"] = now_iso()
            atomic_write_json(path, record)


def is_pending_outbox(item):
    """Single authoritative predicate for live undelivered outbox entries (C1 / I-11)."""
    return (
        isinstance(item, dict)
        and not item.get("acked")
        and item.get("state") != "superseded"
        and "supersededByEpoch" not in item
        and "supersededByLead" not in item
    )


def format_delivery(item):
    """Single authoritative outbox wire view with serializedMessage, freshContext, and hostCall (C9)."""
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


def make_command_wake_outbox(group, command_id, op):
    """Build a single canonical command.wake outbox entry for the current active Dispatcher & epoch (C9)."""
    from uuid import uuid4

    return {
        "outboxId": "ob-" + uuid4().hex[:12],
        "kind": "command.wake",
        "businessKey": f"command.wake:{group['groupId']}:{command_id}:e{group['epoch']}",
        "targetThreadId": group["activeDispatcherThreadId"],
        "epoch": group["epoch"],
        "commandId": command_id,
        "deliveryClientRequestId": str(uuid4()),
        "frozenPayload": {
            "kind": "command.wake",
            "groupId": group["groupId"],
            "commandId": command_id,
            "op": op,
            "epoch": group["epoch"],
        },
        "acked": False,
        "createdAt": now_iso(),
    }


def ensure_queued_command_wakes(group, *, enqueue_refresh=None):
    """Ensure every still-queued command has a live pending outbox item for the active Dispatcher (C9)."""
    dispatcher = group.get("activeDispatcherThreadId")
    if not dispatcher:
        return []
    outbox = group.setdefault("outbox", [])
    created = []
    for cid, cmd in sorted((group.get("commands") or {}).items(), key=lambda kv: kv[1].get("createdAt", "")):
        if cmd.get("status") != "queued":
            continue
        if cmd.get("op") == "dispatcher.refresh":
            if enqueue_refresh is not None:
                enqueue_refresh(group, reason="explicit-command", command_id=cid)
            continue
        has_live = any(
            is_pending_outbox(o) and o.get("kind") == "command.wake"
            and o.get("commandId") == cid and o.get("targetThreadId") == dispatcher
            and o.get("epoch") == group["epoch"]
            for o in outbox
        )
        if not has_live:
            item = make_command_wake_outbox(group, cid, cmd["op"])
            outbox.append(item)
            created.append(item)
    return created


def rebind_lead_outbox(group):
    """Atomically supersede and rebind pending lead-window notifications to current leadThreadId (C1)."""
    from uuid import uuid4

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
                "deliveryClientRequestId": str(uuid4()),
                "frozenPayload": o["frozenPayload"],
                "acked": False,
                "createdAt": now_iso(),
            }
            outbox.append(new_item)
            rebound.append(new_item)
    return rebound


def normalize_worktree_path(path_str):
    require(isinstance(path_str, str) and path_str.strip(), "missing worktreePath")
    p = Path(path_str)
    try:
        return str(p.resolve(strict=False))
    except OSError:
        return os.path.normpath(path_str)


def command_file_path(repo, group_id, command_id):
    return commands_dir(repo) / f"{group_id}-{command_id}.json"


def load_frozen_command(repo, group_id, command_id):
    path = command_file_path(repo, group_id, command_id)
    if not path.exists():
        return None
    return read_private_json(path)


OPEN_COMMAND_STATUSES = ("queued", "claimed", "permit_committed", "held", "dispatched", "reconcile_required")
RECOVERABLE_COMMAND_STATUSES = ("claimed", "permit_committed", "held", "dispatched", "reconcile_required")
TERMINAL_COMMAND_STATUSES = ("completed", "rejected")
CLOSED_TASK_STATUSES = ("settled", "completed", "closed", "rejected")


def require_active_group(group, group_id=None):
    """Single authoritative active-group guard (C19)."""
    require(isinstance(group, dict) and bool(group.get("groupId")), "project group not found")
    if group_id is not None:
        require(group.get("groupId") == group_id, "project group not found or mismatched")
    require(group.get("status", "active") == "active", "project group is closed")
    return group


def require_active_dispatcher(group, group_id, dispatcher_thread, epoch):
    """Single authoritative active-group + active-dispatcher + epoch guard (C19 / I-10)."""
    require_active_group(group, group_id)
    require(bool(dispatcher_thread) and epoch is not None
            and group.get("activeDispatcherThreadId") == dispatcher_thread
            and group.get("epoch") == epoch,
            "stale or unauthorized dispatcher epoch")


def load_verified_frozen_command(repo, group_id, command_id, expected_digest):
    """Load immutable command envelope and fail closed on missing or tampered file (C4)."""
    frozen = load_frozen_command(repo, group_id, command_id)
    require(isinstance(frozen, dict) and isinstance(frozen.get("command"), dict),
            "missing or corrupt immutable command envelope")
    require(digest(frozen) == expected_digest, "immutable command envelope digest mismatch")
    return frozen


def authorize_command(repo, group, group_id, command_id, *, allowed_ops,
                      dispatcher_thread, epoch, expected_task=None):
    """Single execution-gate authority shared across flow fence, cleanup freeze, and merge (C3/C4/C19)."""
    require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
    cmd = (group.get("commands") or {}).get(command_id)
    require(cmd is not None and cmd.get("op") in allowed_ops,
            f"unknown or incompatible command for {allowed_ops}")
    require(cmd.get("status") in RECOVERABLE_COMMAND_STATUSES and cmd.get("claimedEpoch") == epoch,
            "command must be claimed in current epoch before execution")
    if cmd.get("authSource") == "autonomous-policy":
        require(bool(cmd.get("permitCommittedAt")) and cmd.get("permitEpoch") == epoch,
                "autonomous command requires committed permit in current epoch")
    if expected_task is not None and cmd.get("taskId") is not None:
        require(cmd["taskId"] == expected_task, "command taskId mismatch")
    frozen = load_verified_frozen_command(repo, group_id, command_id, cmd["digest"]) if repo is not None else None
    return cmd, frozen


def _strip_model_config(obj):
    import copy
    cleaned = copy.deepcopy(obj)
    if isinstance(cleaned, dict) and isinstance(cleaned.get("meta"), dict):
        cleaned["meta"].pop("modelConfig", None)
    return cleaned


def verify_frozen_launch_payload(frozen_payload, launch_obj):
    """Verify full submitted launch brief equals frozen task.launch payload (ignoring injected modelConfig, C4)."""
    require(isinstance(frozen_payload, dict) and isinstance(launch_obj, dict),
            "task.launch requires a frozen launch payload matching --launch")
    require(_strip_model_config(launch_obj) == _strip_model_config(frozen_payload),
            "launch brief differs from frozen task.launch payload")
