"""Low-level Project Group filesystem store, lock ordering, and read-only scanning (I-1, I-4, I-14)."""
import calendar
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
STATE_LOCK_SECONDS = 2
VALID_TRANSPORT_MODES = ("local-v2", "local-direct-legacy", "remote-legacy", "non-shared-legacy")
LOCAL_MODES = VALID_TRANSPORT_MODES[:2]
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
STREAM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PR_PREFIX_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,64}$")
TARGET_REF_RE = re.compile(r"^refs/heads/[^\x00\s~^:?*\[]+$")

# Strict global lock order (I-1): workflow_state -> project_enable -> autonomous_session -> repo_groups -> group
# -> task -> standing_rules -> leaf locks (rank 6) -> standard_evidence (rank 7). Only the start and the settlement
# of a cleanup take workflow_state, the lock of t3-workflow-state.sh, and they give up after a short time, because
# holders of a group lock start that script. standard_evidence is a pure terminal leaf lock (never acquires another
# lock) and may be read while holding continuation_receipt during reconcile_receipt / reconcile.confirm.
LOCK_RANKS = {
    "workflow_state": -1,
    "project_enable": 0,
    "autonomous_session": 1,
    "repo_groups": 2,
    "group": 3,
    "task": 4,
    "standing_rules": 5,
    "cleanup_receipt": 6,
    "continuation_receipt": 6,
    "wake_ack": 6,
    "hook_state": 6,
    "kenotex_binding": 6,
    "confirm_receipts": 6,
    "wip_registry": 6,
    "standard_evidence": 7,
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
        # A standing release guard keeps task and rules locks past the group lock, so exits need not nest.
        stack.remove((rank, kind))


@contextmanager
def state_lock(git_dir, seconds=None):
    """The lock of t3-workflow-state.sh. Every write of the state ends before it or waits for its end."""
    with lock_rank_guard("workflow_state"):
        fd = os.open(Path(git_dir) / "t3-workflow-state.lock",
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, "r+") as handle:
            wait_flock(handle, "workflow_state", timeout=STATE_LOCK_SECONDS if seconds is None else seconds)
            yield


def wait_flock(handle, kind, *, write=True, timeout=5.0):
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(handle, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                busy = ValueError(f"{kind} lock busy, reconcile after active operation")
                busy.is_lock_busy = True
                raise busy from None
            time.sleep(0.05)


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


def normalize_stream(stream):
    if stream is None:
        return ""
    require(isinstance(stream, str), "invalid stream")
    value = stream.strip()
    if not value:
        return ""
    require(STREAM_RE.fullmatch(value) and ".." not in value, "invalid stream")
    return value


def normalize_pr_prefix(pr_prefix):
    if pr_prefix is None:
        return ""
    require(isinstance(pr_prefix, str), "invalid prPrefix")
    value = pr_prefix.strip()
    if not value:
        return ""
    require(PR_PREFIX_RE.fullmatch(value), "invalid prPrefix")
    return value


def ref_digest(target_ref):
    return hashlib.sha256(normalize_target_ref(target_ref).encode("utf-8")).hexdigest()


def group_slot_key(target_ref, stream=None):
    norm = normalize_target_ref(target_ref)
    norm_stream = normalize_stream(stream)
    if norm_stream:
        return hashlib.sha256(f"{norm}\0{norm_stream.lower()}".encode("utf-8")).hexdigest()
    return ref_digest(norm)


def slot_marker(target_ref, stream=None):
    norm = normalize_target_ref(target_ref)
    norm_stream = normalize_stream(stream)
    return f"[stream:{ref_digest(norm)[:12]}#{norm_stream}]" if norm_stream else ""


def canonicalize_slot(*, target_ref=None, stream=None):
    """Single source of truth for (targetRef, stream, marker) canonicalization across Python & shell callers."""
    norm_stream = normalize_stream(stream)
    if target_ref is not None:
        norm_ref = normalize_target_ref(target_ref)
    else:
        require(not norm_stream, "--stream requires --target")
        norm_ref = ""
    marker = slot_marker(norm_ref, norm_stream) if (norm_ref and norm_stream) else ""
    return {"targetRef": norm_ref, "stream": norm_stream, "marker": marker}


def groups_root(repo):
    return common(repo) / GROUPS_DIR_NAME


def groups_dir(repo):
    return groups_root(repo) / "groups"


def receipts_dir(repo):
    return groups_root(repo) / "receipts"


def commands_dir(repo):
    return groups_root(repo) / "commands"


def hook_state_dir(repo):
    return groups_root(repo) / "hook-state"


def group_path(repo, target_ref, stream=None):
    return groups_dir(repo) / (group_slot_key(target_ref, stream) + ".json")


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
            wait_flock(handle, kind, write=write, timeout=timeout)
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
    stream_val = normalize_stream(data.get("stream"))
    if "stream" in data and data["stream"] is not None:
        require(data["stream"] == stream_val, "unnormalized stream")
    pr_prefix_val = normalize_pr_prefix(data.get("prPrefix"))
    if "prPrefix" in data and data["prPrefix"] is not None:
        require(data["prPrefix"] == pr_prefix_val, "unnormalized prPrefix")
    require(isinstance(data.get("epoch"), int) and data["epoch"] >= 1, "invalid group epoch")
    if expected_path is not None:
        require(expected_path.name == group_slot_key(norm, stream_val) + ".json",
                "group filename/targetRef mismatch")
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


def find_groups(repo, *, target_ref=None, stream=None, active_only=False, strict=True):
    """Pure read-only multi-group lookup filtered by optional targetRef and/or stream."""
    all_groups = scan_groups(repo, strict=strict)
    matches = all_groups
    if active_only:
        matches = [g for g in matches if g.get("status", "active") == "active"]
    if target_ref is not None:
        norm = normalize_target_ref(target_ref)
        matches = [g for g in matches if g["targetRef"] == norm]
    if stream is not None:
        s_norm = normalize_stream(stream).lower()
        matches = [g for g in matches if normalize_stream(g.get("stream")).lower() == s_norm]
    return matches


def find_group(repo, *, group_id=None, target_ref=None, stream=None, lead_thread=None,
               dispatcher_thread=None, strict=True):
    """Pure read-only group lookup intersecting ALL supplied selectors without creating directories."""
    if (group_id is None and target_ref is None and stream is None
            and lead_thread is None and dispatcher_thread is None):
        return None
    matches = scan_groups(repo, strict=strict)
    if group_id is not None:
        matches = [g for g in matches if g["groupId"] == group_id]
    if target_ref is not None:
        norm = normalize_target_ref(target_ref)
        matches = [g for g in matches if g["targetRef"] == norm]
    if stream is not None:
        s_norm = normalize_stream(stream).lower()
        matches = [g for g in matches if normalize_stream(g.get("stream")).lower() == s_norm]
    if lead_thread is not None:
        matches = [g for g in matches if g.get("status", "active") == "active" and g["leadThreadId"] == lead_thread]
    if dispatcher_thread is not None:
        matches = [
            g for g in matches
            if g.get("activeDispatcherThreadId") == dispatcher_thread
            or dispatcher_thread in (g.get("retiredDispatchers") or [])
        ]
    if len(matches) > 1:
        raise ValueError("ambiguous project group match; specify --group or --stream")
    return matches[0] if matches else None


def group_role_threads(record):
    """The threads that have a role in a group record now. The lead of a closed group has none."""
    found = {record.get("activeDispatcherThreadId")}
    if record.get("status", "active") == "active":
        found.add(record.get("leadThreadId"))
    for task in (record.get("tasks") or {}).values():
        found |= {task.get("workerThreadId"), task.get("remoteThreadId"),
                  (task.get("cleanupIntent") or {}).get("workerThreadId")}
    return found - {None}


def refuse_hub(threads):
    """Refuse a new role for the thread of the Kerrigan hub. Without its folder this is one file check."""
    if threads:
        from kerrigan import store
        if store.exists():
            from kerrigan import registry
            registry.refuse_hub(threads)


@contextmanager
def group_transaction(repo, target_ref, *, stream=None, write=True):
    norm = normalize_target_ref(target_ref)
    gdir = ensure_private_dir(groups_dir(repo), create=write)
    key = group_slot_key(norm, stream)
    path = gdir / (key + ".json")
    lock_path = gdir / (key + ".lock")
    with file_lock(lock_path, "group", write=write):
        record = {}
        if path.exists():
            record = validate_group_record(read_private_json(path), expected_path=path)
        before = digest(record) if record else None
        roles = group_role_threads(record) if write else None
        yield record
        if not write or not record:
            return
        validate_group_record(record, expected_path=path)
        if before != digest(record):
            refuse_hub(group_role_threads(record) - roles)
            record["updatedAt"] = now_iso()
            atomic_write_json(path, record)


from .group_outbox import (  # noqa: F401
    enqueue_refresh_outbox,
    ensure_queued_command_wakes,
    format_delivery,
    is_pending_outbox,
    make_command_wake_outbox,
    rebind_lead_outbox,
)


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
TERMINAL_DECISION_STATUSES = ("resolved", "resolved-externally", "superseded")
CLOSED_TASK_STATUSES = ("settled", "completed", "closed", "rejected")


def upsert_or_transition_decision(group, *, decision_id, action, notification=None,
                                  reason=None, command_id=None, receipt_id=None, run_id=None,
                                  command_op=None):
    """Single decision-lifecycle writer keyed by decisionId + frozen provenance & originKind ownership (I-29, C12)."""
    decisions = group.setdefault("decisions", {})
    existing = decisions.get(decision_id)
    if action == "open":
        require(isinstance(notification, dict), "open decision requires notification payload")
        if existing is not None:
            if existing.get("status") in TERMINAL_DECISION_STATUSES:
                require(existing.get("notificationId") == notification.get("notificationId"),
                        f"cannot reopen terminal decision {decision_id} ({existing['status']}) with new notificationId")
                return {"changed": False, "terminal": True, "decision": existing}
            same = (
                existing.get("taskId") == notification.get("taskId")
                and existing.get("options") == notification.get("options")
                and existing.get("recommendation") == notification.get("recommendation")
                and existing.get("originReceiptId") == notification.get("originReceiptId")
            )
            require(same, f"conflicting decision payload reusing open decisionId {decision_id}")
            return {"changed": False, "terminal": False, "decision": existing}
        rec = {
            "decisionId": decision_id, "notificationId": notification["notificationId"],
            "taskId": notification.get("taskId"), "status": "open",
            "options": notification["options"], "recommendation": notification["recommendation"],
            "expectedHeadSha": notification.get("expectedHeadSha"), "createdAt": now_iso(),
        }
        for key in ("stage", "commandId", "originKind", "originRequest", "originEvent",
                    "originRunId", "originReceiptId", "pauseKind", "expectedPlanGuard"):
            if key in notification:
                rec[key] = notification[key]
        decisions[decision_id] = rec
        return {"changed": True, "terminal": False, "decision": rec}
    require(action in TERMINAL_DECISION_STATUSES, f"invalid decision transition: {action}")
    if existing is None:
        return {"changed": False, "terminal": False, "decision": None}
    if existing.get("status") in TERMINAL_DECISION_STATUSES:
        return {"changed": False, "terminal": True, "decision": existing}
    if action == "resolved" and command_op is not None:
        origin = existing.get("originKind", "worker-pause")
        if origin == "dispatcher-gate":
            require(command_op == "reconcile.confirm",
                    f"dispatcher-gate confirmation decision {decision_id} cannot be resolved by {command_op}; use reconcile.confirm")
        elif command_op == "reconcile.confirm":
            require(False, f"reconcile.confirm cannot resolve non-dispatcher-gate decision {decision_id}")
    existing["status"] = action
    existing["resolvedAt"] = now_iso()
    for field, val in (("resolutionReason", reason), ("resolvedByCommandId", command_id),
                       ("supersededByReceiptId", receipt_id), ("supersededByRunId", run_id)):
        if val:
            existing[field] = val
    return {"changed": True, "terminal": True, "decision": existing}


def require_active_group(group, group_id=None):
    """Single authoritative active-group guard (C19)."""
    require(isinstance(group, dict) and bool(group.get("groupId")), "project group not found")
    if group_id is not None:
        require(group.get("groupId") == group_id, "project group not found or mismatched")
    require(group.get("status", "active") == "active", "project group is closed")
    return group


def require_live_lead(group, lead_thread, command):
    """The lead identity of a group command. A wrong ID is always refused, a missing one only after a rotation."""
    if lead_thread is not None:
        require(group.get("leadThreadId") == lead_thread, f"{command} --lead does not match active leadThreadId")
    else:
        # A former lead without the option would pass for the live one.
        require(not (group.get("leadContinuity") or {}).get("identityRequired"),
                f"this group had a lead rotation, so {command} needs --lead with the live leadThreadId")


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


STANDING_BASIS = "standing-rule"


def permit_is_current(cmd, epoch):
    """Read a committed permit in either form. A standing one has its own field, which released code ignores (SR-I-13)."""
    if cmd.get("authBasis") == STANDING_BASIS:
        permit = cmd.get("standingPermit") or {}
        return bool(permit.get("committedAt")) and permit.get("epoch") == epoch
    return bool(cmd.get("permitCommittedAt")) and cmd.get("permitEpoch") == epoch


def transfer_permit(cmd, epoch):
    """Carry an already committed permit over to a later epoch. Never mints one."""
    standing = cmd.get("authBasis") == STANDING_BASIS
    form, key = (cmd.get("standingPermit") or {}, "epoch") if standing else (cmd, "permitEpoch")
    old = form.get(key)
    if (old or 0) <= epoch and permit_is_current(cmd, old):
        form[key] = epoch


SETTLED_HOLD = "command_of_settled_task"


SEND_AGE = 300


def is_recent_send(cmd, dispatcher_thread):
    """Whether this thread recorded the send intent a short time ago, so that it can repeat the identical call.

    T3 drops a repeated request ID only within one provider session of the caller. A later turn can have a new session,
    where the same call would start a second Worker or run. The age limit stops most of these. The Dispatcher skill
    forbids a repeat in any later turn.
    """
    age = time.time() - calendar.timegm(time.strptime(cmd["sendIntentAt"], "%Y-%m-%dT%H:%M:%SZ"))
    return cmd["sendIntentBy"] == dispatcher_thread and age <= SEND_AGE


def is_settled_hold(group, cmd):
    """Whether a command was held when the cleanup of its task was settled, or later. Nobody may carry it forward.

    Only the settled cleanup decides. The task status can change without it, and old records show no order of events.
    """
    intent = ((group.get("tasks") or {}).get(cmd.get("taskId")) or {}).get("cleanupIntent") or {}
    return (cmd.get("status") == "held" and intent.get("settled") is True
            and intent.get("commandId") != cmd.get("commandId"))


def refuse_settled_hold(group, cmd):
    require(not is_settled_hold(group, cmd),
            f"{SETTLED_HOLD}: {cmd.get('commandId')} is held and the cleanup of its task is settled; "
            "reject it and submit the work again")


def authorize_command(repo, group, group_id, command_id, *, allowed_ops,
                      dispatcher_thread, epoch, expected_task=None):
    """Single execution-gate authority shared across flow fence, cleanup freeze, and merge (C3/C4/C19)."""
    require_active_dispatcher(group, group_id, dispatcher_thread, epoch)
    cmd = (group.get("commands") or {}).get(command_id)
    require(cmd is not None and cmd.get("op") in allowed_ops,
            f"unknown or incompatible command for {allowed_ops}")
    refuse_settled_hold(group, cmd)
    require(cmd.get("status") in RECOVERABLE_COMMAND_STATUSES and cmd.get("claimedEpoch") == epoch,
            "command must be claimed in current epoch before execution")
    if cmd.get("authSource") == "autonomous-policy":
        require(permit_is_current(cmd, epoch), "autonomous command requires committed permit in current epoch")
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


def extract_convergence_targets(conv, task_id):
    """Single SSOT extractor for decisions and commands owned/closed by a pendingGroupConvergence (C8)."""
    reject_cmds = set()
    closing_worker_dids = set()
    closing_confirm_dids = set()
    closing_plan_tasks = set()
    active_confirm_cmds = set()
    if not isinstance(conv, dict):
        return {
            "rejectCmds": reject_cmds, "closingWorkerDids": closing_worker_dids,
            "closingConfirmDids": closing_confirm_dids, "closingPlanTasks": closing_plan_tasks,
            "activeConfirmCmds": active_confirm_cmds,
        }
    ga = conv.get("groupActions") or {}
    for rcid in (ga.get("rejectQueuedCommands") or []):
        if isinstance(rcid, str) and rcid:
            reject_cmds.add(rcid)
    task_closing = False
    for cd in (ga.get("closeDecisions") or []):
        if isinstance(cd, dict) and isinstance(cd.get("decisionId"), str) and cd["decisionId"]:
            closing_worker_dids.add(cd["decisionId"])
            task_closing = True
    cs = conv.get("confirmSettlement") or {}
    if isinstance(cs, dict):
        ac = cs.get("confirmCommandId")
        if isinstance(ac, str) and ac:
            active_confirm_cmds.add(ac)
        cdid = cs.get("confirmDecisionId")
        if isinstance(cdid, str) and cdid:
            closing_confirm_dids.add(cdid)
        sup_did = cs.get("supersededWorkerDecisionId")
        if isinstance(sup_did, str) and sup_did:
            closing_worker_dids.add(sup_did)
            task_closing = True
    if (task_closing or conv.get("closesTaskPause") is True) and conv.get("kind") != "reject_receipt":
        if isinstance(task_id, str) and task_id:
            closing_plan_tasks.add(task_id)
    return {
        "rejectCmds": reject_cmds,
        "closingWorkerDids": closing_worker_dids,
        "closingConfirmDids": closing_confirm_dids,
        "closingPlanTasks": closing_plan_tasks,
        "activeConfirmCmds": active_confirm_cmds,
    }


def command_matches_convergence_targets(cid, cmd, targets):
    """Single SSOT matcher for commands blocked/superseded by pendingGroupConvergence (C8)."""
    if not isinstance(cmd, dict) or not isinstance(targets, dict):
        return False
    if cid and cid in targets.get("activeConfirmCmds", set()):
        return False
    if cid and cid in targets.get("rejectCmds", set()):
        return True
    op = cmd.get("op")
    if op in ("task.resolve", "plan.approve") and cmd.get("decisionId") in targets.get("closingWorkerDids", set()):
        return True
    if op == "plan.approve" and not cmd.get("decisionId") and cmd.get("taskId") in targets.get("closingPlanTasks", set()):
        return True
    if op == "reconcile.confirm" and cmd.get("confirmDecisionId") in targets.get("closingConfirmDids", set()):
        return True
    return False
