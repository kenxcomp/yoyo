"""Thread-scoped snapshot and batch-retry session store + Phase 2 eval export contract."""
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
import time

from observability.quality import contracts as quality_contracts
from .snapshots import (
    REF_PREFIX,
    AdoptPreMutationError,
    NestedGitRetainedError,
    _checkout_adopt_lock,
    WorktreeRetainedError,
    adopt_worktree,
    candidate_diff,
    capture_tree_commit,
    check_unpublished_worktree,
    commit_exists,
    commit_sha_of,
    create_candidate_worktree,
    create_snapshot,
    create_unique_ref,
    delete_snapshot,
    flock_exclusive,
    index_commit_sha_of,
    index_tree_sha_of,
    pending_adoption_state,
    pin_rescue_ref,
    pin_snapshot_ref,
    read_snapshot_ref,
    remove_worktree,
    repo_paths,
    tree_sha_of,
)

EFFORT_KEYS = {"codex": "reasoningEffort", "claudeAgent": "effort", "antigravity": "thought_level"}
VALID_OUTCOMES = ("selected", "merged", "all_rejected", "cancelled")
VALID_MODES = ("readonly", "worktree")
TERMINAL_CANDIDATE_STATES = ("completed", "failed", "cancelled")
# Claiming pending -> running is strictly one-shot so two dispatches can never share one candidate slot/worktree.
VALID_CANDIDATE_TRANSITIONS = {
    "pending": {"pending", "running", "completed", "failed", "cancelled"},
    "running": {"completed", "failed", "cancelled"},
    "completed": {"completed"},
    "failed": {"failed"},
    "cancelled": {"cancelled"},
}
ROUTE_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./:@+-]{0,255}$")
MAX_ELAPSED_MS = 86_400_000


def comparison_enums():
    props = quality_contracts()["comparison"][1]
    efforts = tuple(props["origin"]["properties"]["effort"]["enum"])
    return dict(
        roles=tuple(props["role"]["enum"]),
        problems=tuple(props["problem"]["enum"]),
        reasons=tuple(props["reason"]["enum"]),
        efforts=efforts,
    )


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _now_ms():
    return time.time_ns() // 1_000_000


def _short_id(prefix):
    return f"{prefix}-{secrets.token_hex(4)}"


def _build_dispatch_prompt(mode, effective_prompt):
    """Wrap readonly retries with explicit non-mutation guardrails on the shared checkout."""
    if mode != "readonly":
        return effective_prompt
    return (
        "[READ-ONLY RETRY ON SHARED CHECKOUT]\n"
        "Do NOT modify, create, or delete any file in the working tree, staging index, or Git refs. "
        "Analyze, plan, review, or propose code changes in text/diff blocks ONLY "
        "(use mode='worktree' for code-modifying retries).\n\n"
        f"Original task & retry context:\n{effective_prompt}"
    )


def _alias(index):
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    return f"Option {letters[index]}" if index < len(letters) else f"Option {index + 1}"


def _normalize_source_point(source_point):
    """Require an immutable anchor (runId or checkpointId) so breakpoints never drift."""
    if not isinstance(source_point, dict):
        raise ValueError("sourcePoint with concrete runId or checkpointId is required")
    kind = source_point.get("type")
    if kind == "run":
        run_id = (source_point.get("runId") or "").strip()
        if not run_id:
            raise ValueError("sourcePoint.runId is required for type=run")
        return {"type": "run", "runId": run_id}
    if kind == "checkpoint":
        cp_id = (source_point.get("checkpointId") or "").strip()
        if not cp_id:
            raise ValueError("sourcePoint.checkpointId is required for type=checkpoint")
        return {"type": "checkpoint", "checkpointId": cp_id}
    raise ValueError("sourcePoint must resolve to a concrete runId or checkpointId (not dynamic latest_stable)")


def _normalize_route(item):
    provider = (item or {}).get("provider", "").strip()
    model = (item or {}).get("model", "").strip()
    if not provider or not model:
        raise ValueError("route requires provider and model")
    if not ROUTE_ID_RE.fullmatch(provider) or not ROUTE_ID_RE.fullmatch(model):
        raise ValueError(f"invalid route identifier: {provider}/{model}")
    effort = (item.get("effort") or "").strip()
    if effort and effort not in comparison_enums()["efforts"]:
        raise ValueError(f"unsupported effort value for comparison contract: {effort}")
    effort_key = (item.get("effortKey") or "").strip()
    if effort and not effort_key:
        effort_key = EFFORT_KEYS.get(provider, "")
    return dict(provider=provider, model=model, effort=effort, effortKey=effort_key)


def _require_replay_prompt(origin_prompt):
    if not (origin_prompt or "").strip():
        raise ValueError("original request (originPrompt) is required for eval candidates and export; "
                         "provide prompt on the snapshot or pass originPrompt explicitly")


def _compose_prompt(origin_prompt, retry_instructions, replace_prompt=False):
    orig = (origin_prompt or "").strip()
    extra = (retry_instructions or "").strip()
    if replace_prompt or not orig:
        return extra
    if not extra:
        return orig
    return f"{orig}\n\n[Retry Instructions]\n{extra}"


def _validate_metadata(role, problem, reason, attempt_round, prior_turns):
    enums = comparison_enums()
    if role not in enums["roles"]:
        raise ValueError(f"invalid role: {role}")
    if problem and problem not in enums["problems"]:
        raise ValueError(f"invalid problem: {problem}")
    if reason and reason not in enums["reasons"]:
        raise ValueError(f"invalid reason: {reason}")
    if type(attempt_round) is not int or not 1 <= attempt_round <= 99:
        raise ValueError("attempt_round must be integer in 1..99")
    if type(prior_turns) is not int or not 0 <= prior_turns <= 999:
        raise ValueError("prior_turns must be integer in 0..999")


class RetryStore:
    """Three arguments of the writers are optional, and without them nothing changes for a caller. wait: seconds until
    a held lock is reported as busy. start: called once with all locks held, before the first effect; it may raise.
    Given IDs replace the random ones, so that a caller can record them first."""

    def __init__(self, repo, thread_id):
        if not thread_id or not isinstance(thread_id, str):
            raise ValueError("thread_id is required")
        self.repo, self.common_dir = repo_paths(repo)
        self.thread_id = thread_id
        self.project_key = _digest(str(self.common_dir))
        base = Path.home() / ".config/t3-workflow/retry" / self.project_key
        self.path = base / (_digest(thread_id) + ".json")

    @contextmanager
    def locked(self, wait=None):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(".lock")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as lock:
            flock_exclusive(lock, "retry_store", wait)
            yield

    @contextmanager
    def _writing(self, wait, start):
        with self.locked(wait):
            if start:
                start()
            yield

    def _empty(self):
        return dict(
            version=1,
            project=str(self.repo),
            threadId=self.thread_id,
            snapshots=[],
            sessions=[],
            savedCombos=[],
        )

    def load(self):
        if not self.path.exists():
            return self._empty()
        if self.path.is_symlink():
            raise ValueError("retry state file cannot be a symlink")
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if data.get("version") != 1:
            raise ValueError("unsupported retry state version")
        # Hydrate dispatchPrompt for pre-upgrade sessions so readonly forks always carry the read-only guardrail.
        for sess in data.get("sessions", []):
            raw_prompt = (sess.get("prompt") or "").strip()
            if not (sess.get("dispatchPrompt") or "").strip() and raw_prompt:
                sess["dispatchPrompt"] = _build_dispatch_prompt(sess.get("mode", "readonly"), raw_prompt)
        return data

    def _write(self, data):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False) as tmp:
            try:
                os.chmod(tmp.name, 0o600)
                json.dump(data, tmp, ensure_ascii=False, indent=2)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def create_snapshot(self, *, label="", source_point=None, origin=None, note="", prompt="", eval_candidate=False,
                        snapshot_id="", message="", wait=None, start=None):
        sp = _normalize_source_point(source_point)
        origin_norm = _normalize_route(origin) if origin else None
        clean_prompt = prompt.strip()
        if eval_candidate:
            _require_replay_prompt(clean_prompt)
        snap_id = snapshot_id or _short_id("snap")

        def capture():
            git_info = create_snapshot(self.repo, snap_id, message=message or f"t3-retry {label or snap_id}")
            return dict(
                id=snap_id,
                label=label.strip() or snap_id,
                createdAt=_now_ms(),
                repoRoot=str(self.repo),
                sourcePoint=sp,
                gitRef=git_info["gitRef"],
                gitSha=git_info["snapshotSha"],
                headSha=git_info["headSha"],
                indexTreeSha=git_info["indexTreeSha"],
                indexCommitSha=git_info["indexCommitSha"],
                dirtyCount=git_info["dirtyCount"],
                origin=origin_norm,
                prompt=clean_prompt,
                note=note.strip(),
                evalCandidate=bool(eval_candidate),
            )

        entry = None if start else capture()
        with self._writing(wait, start):
            entry = entry or capture()
            data = self.load()
            data["snapshots"].insert(0, entry)
            self._write(data)
        return entry

    def rename_snapshot(self, snapshot_id, label, *, wait=None, start=None):
        clean = (label or "").strip()
        if not clean:
            raise ValueError("snapshot label is required")
        with self._writing(wait, start):
            data = self.load()
            entry = next((s for s in data["snapshots"] if s["id"] == snapshot_id), None)
            if not entry:
                raise KeyError(f"unknown snapshot: {snapshot_id}")
            entry["label"] = clean
            self._write(data)
        return entry

    def delete_snapshot(self, snapshot_id, *, wait=None, start=None):
        with self._writing(wait, start):
            data = self.load()
            active_refs = [s["id"] for s in data["sessions"]
                           if s.get("snapshotId") == snapshot_id and not s.get("outcome")]
            if active_refs:
                raise ValueError(f"snapshot {snapshot_id} is referenced by active session(s): {', '.join(active_refs)}")
            kept, removed = [], None
            for item in data["snapshots"]:
                if item["id"] == snapshot_id:
                    removed = item
                else:
                    kept.append(item)
            if not removed:
                raise KeyError(f"unknown snapshot: {snapshot_id}")
            data["snapshots"] = kept
            self._write(data)
        if removed.get("gitRef"):
            delete_snapshot(self.repo, removed["gitRef"])
        return removed

    def save_combo(self, name, routes, *, wait=None, start=None):
        clean = (name or "").strip()
        if not 1 <= len(clean) <= 40:
            raise ValueError("combo name must be 1..40 chars")
        normalized = [_normalize_route(r) for r in routes]
        if not normalized:
            raise ValueError("combo requires at least one candidate")
        with self._writing(wait, start):
            data = self.load()
            combos = [c for c in data.get("savedCombos", []) if c["name"] != clean]
            combos.insert(0, dict(name=clean, routes=normalized, updatedAt=_now_ms()))
            data["savedCombos"] = combos[:20]
            self._write(data)
            return data["savedCombos"]

    def delete_combo(self, name, *, wait=None, start=None):
        with self._writing(wait, start):
            data = self.load()
            data["savedCombos"] = [c for c in data.get("savedCombos", []) if c["name"] != name]
            self._write(data)
            return data["savedCombos"]

    def plan_session(self, *, snapshot_id=None, source_point=None, mode="readonly", candidates=(),
                     role="HOST", problem="implementation", reason="other", blind=False,
                     origin=None, origin_prompt="", prompt="", replace_prompt=False, prior_turns=0,
                     attempt_round=1, eval_candidate=False, session_id="", auto_snapshot_id="", message="",
                     wait=None, start=None):
        if mode not in VALID_MODES:
            raise ValueError(f"invalid mode: {mode}")
        _validate_metadata(role, problem, reason, int(attempt_round), int(prior_turns))
        cand_routes = [_normalize_route(c) for c in candidates]
        if not 1 <= len(cand_routes) <= 12:
            raise ValueError("candidates must contain 1..12 routes")
        origin_norm = _normalize_route(origin) if origin else None
        if snapshot_id and source_point:
            raise ValueError("cannot specify both snapshot_id and source_point")

        with self._writing(wait, start):
            data = self.load()
            snap = None
            auto_snap_ref = ""
            if snapshot_id:
                snap = next((s for s in data["snapshots"] if s["id"] == snapshot_id), None)
                if not snap:
                    raise KeyError(f"unknown snapshot: {snapshot_id}")
                if snap.get("repoRoot") and snap["repoRoot"] != str(self.repo):
                    raise ValueError(f"snapshot belongs to checkout {snap['repoRoot']}, not {self.repo}")
                # Preserve the snapshot's recorded originPrompt by default; only accept form fallback when missing.
                resolved_origin_prompt = (snap.get("prompt") or "").strip() or origin_prompt.strip()
            else:
                sp = _normalize_source_point(source_point)
                resolved_origin_prompt = origin_prompt.strip()

            if replace_prompt and prompt.strip():
                resolved_origin_prompt = prompt.strip()
                retry_instructions = ""
            else:
                retry_instructions = prompt.strip()
            effective_prompt = _compose_prompt(resolved_origin_prompt, retry_instructions, replace_prompt=False)
            if not effective_prompt:
                raise ValueError("a non-empty original request (originPrompt) or retry instruction (prompt) is required")
            if eval_candidate:
                _require_replay_prompt(resolved_origin_prompt)

            session_id = session_id or _short_id("retry")
            if any(s["id"] == session_id for s in data["sessions"]):
                raise RuntimeError(f"session id collision: {session_id}")

            if not snapshot_id:
                snap_id = auto_snapshot_id or _short_id("snap")
                git_info = create_snapshot(self.repo, snap_id, message=message or f"t3-retry auto {snap_id}")
                auto_snap_ref = git_info["gitRef"]
                snap = dict(
                    id=snap_id,
                    label=f"Auto ({role}/{problem})",
                    createdAt=_now_ms(),
                    repoRoot=str(self.repo),
                    sourcePoint=sp,
                    gitRef=git_info["gitRef"],
                    gitSha=git_info["snapshotSha"],
                    headSha=git_info["headSha"],
                    indexTreeSha=git_info["indexTreeSha"],
                    indexCommitSha=git_info["indexCommitSha"],
                    dirtyCount=git_info["dirtyCount"],
                    origin=origin_norm,
                    prompt=resolved_origin_prompt,
                    note="",
                    evalCandidate=bool(eval_candidate),
                )
                data["snapshots"].insert(0, snap)

            session_ref = ""
            built_candidates = []
            created_worktrees = []
            # Shuffle candidates BEFORE assigning c1/c2 IDs, aliases and worktrees so blind IDs never leak order.
            ordered_routes = list(cand_routes)
            if blind:
                secrets.SystemRandom().shuffle(ordered_routes)
            try:
                session_ref = create_unique_ref(self.repo, f"sess-{session_id}", snap["gitSha"])
                for idx, route in enumerate(ordered_routes):
                    cid = f"c{idx + 1}"
                    wt = None
                    workspace_strategy = None
                    dispatch_kind = "fork"
                    if mode == "worktree":
                        wt = create_candidate_worktree(self.repo, snap["gitSha"], session_id, cid)
                        created_worktrees.append(wt)
                        dispatch_kind = "worktree_launch"
                        workspace_strategy = dict(type="existing_worktree", worktreePath=wt)
                    model_sel = dict(instanceId=route["provider"], model=route["model"])
                    if route["effort"] and route["effortKey"]:
                        model_sel["options"] = {route["effortKey"]: route["effort"]}
                    built_candidates.append(dict(
                        id=cid,
                        alias=_alias(idx),
                        provider=route["provider"],
                        model=route["model"],
                        effort=route["effort"],
                        effortKey=route["effortKey"],
                        dispatchKind=dispatch_kind,
                        workspaceStrategy=workspace_strategy,
                        modelSelection=model_sel,
                        worktreePath=wt,
                        resultRef="",
                        resultSha="",
                        threadId="",
                        threadLink="",
                        status="pending",
                        elapsedMs=None,
                        summary="",
                    ))

                effective_origin = origin_norm if origin_norm is not None else snap.get("origin")
                session = dict(
                    id=session_id,
                    repoRoot=str(self.repo),
                    snapshotId=snap["id"],
                    snapshotRef=session_ref,
                    snapshotSha=snap["gitSha"],
                    headSha=snap.get("headSha", ""),
                    sourcePoint=snap["sourcePoint"],
                    createdAt=_now_ms(),
                    status="running",
                    mode=mode,
                    role=role,
                    problem=problem,
                    reason=reason,
                    blind=bool(blind),
                    attemptRound=int(attempt_round),
                    priorTurns=int(prior_turns),
                    origin=effective_origin,
                    originPrompt=resolved_origin_prompt,
                    retryInstructions=retry_instructions,
                    prompt=effective_prompt,
                    dispatchPrompt=_build_dispatch_prompt(mode, effective_prompt),
                    candidates=built_candidates,
                    winnerId="",
                    outcome="",
                    adoptedAt=None,
                    preAdoptRef="",
                    recordedEventId="",
                    evalCandidate=bool(eval_candidate),
                )
                data["sessions"].insert(0, session)
                self._write(data)
            except Exception as orig_exc:
                retained_nested, retained_local = [], []
                for wt in created_worktrees:
                    try:
                        check_unpublished_worktree(self.repo, wt, snap["gitSha"])
                        remove_worktree(self.repo, wt, base_sha=snap["gitSha"])
                    except NestedGitRetainedError as nexc:
                        retained_nested.append(nexc.worktree_path or wt)
                    except WorktreeRetainedError as rexc:
                        retained_local.append(str(rexc))
                    except (OSError, RuntimeError, subprocess.TimeoutExpired):
                        pass
                if session_ref:
                    try:
                        delete_snapshot(self.repo, session_ref)
                    except (OSError, RuntimeError, subprocess.TimeoutExpired):
                        pass
                if auto_snap_ref:
                    try:
                        delete_snapshot(self.repo, auto_snap_ref)
                    except (OSError, RuntimeError, subprocess.TimeoutExpired):
                        pass
                if retained_nested:
                    retained_local.insert(0, f"retained worktree(s) with nested git repo(s): {', '.join(retained_nested)}")
                if retained_local:
                    raise RuntimeError("; ".join([str(orig_exc), *retained_local])) from orig_exc
                raise
            return session

    def bind_candidate(self, session_id, candidate_id, *, thread_id=None, thread_link=None,
                       status=None, elapsed_ms=None, summary=None):
        with self.locked():
            data = self.load()
            session = next((s for s in data["sessions"] if s["id"] == session_id), None)
            if not session:
                raise KeyError(f"unknown session: {session_id}")
            cand = next((c for c in session["candidates"] if c["id"] == candidate_id), None)
            if not cand:
                raise KeyError(f"unknown candidate: {candidate_id}")
            if session.get("pendingResolution"):
                raise ValueError(f"session {session_id} has an unfinished resolution; finish resolving before updating candidates")
            outcome = session.get("outcome", "")
            cancelled_runner = outcome == "cancelled" and cand["status"] == "running"
            finishing_cancelled_runner = cancelled_runner and (status in TERMINAL_CANDIDATE_STATES)
            binding_cancelled_runner = (
                cancelled_runner and status is None
                and elapsed_ms is None and summary is None
                and (thread_id is not None or thread_link is not None)
            )
            if status is not None:
                if status not in VALID_CANDIDATE_TRANSITIONS:
                    raise ValueError(f"invalid candidate status: {status}")
                cur = cand["status"]
                if status == "running":
                    if outcome:
                        raise ValueError(f"cannot claim candidate after session resolved as {outcome}")
                    if not (session.get("prompt") or "").strip() or not (session.get("dispatchPrompt") or "").strip():
                        raise ValueError("session has an empty prompt; recreate the retry session with a non-empty request")
                if status not in VALID_CANDIDATE_TRANSITIONS[cur]:
                    raise ValueError(f"illegal candidate status transition: {cur} -> {status}")
                if outcome and status != cur and not finishing_cancelled_runner:
                    raise ValueError(f"cannot change candidate status after session resolved as {outcome}")
                cand["status"] = status
            if outcome and not finishing_cancelled_runner and not binding_cancelled_runner:
                if thread_id is not None and thread_id != cand.get("threadId", ""):
                    raise ValueError(f"cannot modify candidate threadId after session resolved as {outcome}")
                if thread_link is not None and thread_link != cand.get("threadLink", ""):
                    raise ValueError(f"cannot modify candidate threadLink after session resolved as {outcome}")
                if elapsed_ms is not None and int(elapsed_ms) != cand.get("elapsedMs"):
                    raise ValueError(f"cannot modify candidate elapsedMs after session resolved as {outcome}")
                if summary is not None and summary[:2000] != cand.get("summary", ""):
                    raise ValueError(f"cannot modify candidate summary after session resolved as {outcome}")
            if thread_id is not None:
                if cand.get("threadId") and thread_id != cand["threadId"]:
                    raise ValueError(f"candidate {candidate_id} is already bound to thread {cand['threadId']}")
                cand["threadId"] = thread_id
            if thread_link is not None:
                if cand.get("threadLink") and thread_link != cand["threadLink"] and cand.get("threadId"):
                    raise ValueError(f"candidate {candidate_id} threadLink cannot be overwritten once bound")
                cand["threadLink"] = thread_link
            if elapsed_ms is not None:
                cand["elapsedMs"] = int(elapsed_ms)
            if summary is not None:
                cand["summary"] = summary[:2000]
            self._write(data)
            return {
                **cand,
                "sessionOutcome": outcome,
                "sessionStatus": session.get("status", ""),
                "sessionCancelled": outcome == "cancelled",
                "dispatchPrompt": session.get("dispatchPrompt", ""),
            }

    def session_diffs(self, session_id):
        data = self.load()
        session = next((s for s in data["sessions"] if s["id"] == session_id), None)
        if not session:
            raise KeyError(f"unknown session: {session_id}")
        base_sha = session["snapshotSha"]
        diffs = {}
        for cand in session["candidates"]:
            if cand.get("worktreePath"):
                try:
                    diffs[cand["id"]] = candidate_diff(cand["worktreePath"], base_sha)
                except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
                    diffs[cand["id"]] = dict(exists=True, error=str(exc)[:300],
                                             changedCount=0, files=[], stat="", patch="")
            else:
                diffs[cand["id"]] = dict(exists=False, changedCount=0, files=[], stat="", patch="")
        return diffs

    @staticmethod
    def _worktree_present(path):
        """False if there is no directory (any more). An error that leaves this open raises."""
        try:
            return stat.S_ISDIR(os.stat(path).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            return False

    def _snapshot_candidate_worktree(self, session_id, cand, *, post_cleanup=False, base_sha="", keep_post=False):
        """Best-effort snapshot of a candidate worktree; deduplicates post-cleanup captures by tree SHA.
        keep_post: a -post ref that exists is final. Other content in the directory is retained, never pinned over it."""
        wt = cand.get("worktreePath")
        ref_id = f"{session_id}-{cand['id']}"
        message = f"t3-retry result {session_id}/{cand['id']}"
        try:
            # A failed save or a cleared pending record can lose the link to an earlier rescue capture.
            post_sha = read_snapshot_ref(self.repo, f"{REF_PREFIX}{ref_id}-post")
            if post_sha:
                cand["postCleanupRef"] = f"{REF_PREFIX}{ref_id}-post"
                cand["postCleanupSha"] = post_sha
            if not wt or not self._worktree_present(wt):
                if cand.get("resultSha"):
                    cand.pop("snapshotError", None)
                return True
            info = capture_tree_commit(wt, message=message, base_sha=base_sha, check_nested_git=True)
            if info["repoRoot"] != str(Path(wt).resolve()):
                raise RuntimeError("the candidate directory is not a worktree of its own; worktree retained")
            if info.get("submoduleDirty"):
                subs = ", ".join(info.get("dirtySubmodules") or ["submodule"])
                cand["snapshotError"] = (
                    f"uncommitted or unstaged submodule changes cannot be captured safely ({subs}); "
                    f"worktree retained"
                )
                return False
            if keep_post and (post_sha or cand.get("postCleanupSha")):
                if not post_sha:
                    raise RuntimeError("saved post-cleanup result is missing; worktree retained")
                if (info["treeSha"], info["indexTreeSha"]) != (
                        tree_sha_of(self.repo, post_sha), index_tree_sha_of(self.repo, post_sha)):
                    cand["snapshotError"] = "worktree differs from its saved post-cleanup result; worktree retained"
                    return False
            elif post_cleanup and cand.get("resultSha"):
                # Only the live result ref proves what is preserved; tree IDs in the session give no authority.
                pinned = read_snapshot_ref(self.repo, cand.get("resultRef"))
                preserved = pinned == cand["resultSha"] and commit_exists(self.repo, pinned) and (
                    tree_sha_of(self.repo, pinned), index_tree_sha_of(self.repo, pinned)
                ) == (info["treeSha"], info["indexTreeSha"])
                if not preserved:
                    cand["postCleanupRef"], cand["postCleanupSha"] = pin_rescue_ref(
                        self.repo, f"{ref_id}-post", info, message,
                    )
            else:
                ref = pin_snapshot_ref(self.repo, ref_id, info["snapshotSha"])
                cand["resultRef"] = ref
                cand["resultSha"] = info["snapshotSha"]
                cand["resultTreeSha"] = info["treeSha"]
                cand["resultIndexTreeSha"] = info["indexTreeSha"]
            cand.pop("snapshotError", None)
            return True
        except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
            cand["snapshotError"] = str(exc)[:300]
            return False

    def _verify_checkout(self, session):
        expected = session.get("repoRoot")
        if expected and expected != str(self.repo):
            raise ValueError(f"session {session['id']} belongs to checkout {expected}, not {self.repo}")

    def _cleanup_candidates(self, session, *, snap_ok=None, save=None, prune=True):
        """Shared per-candidate worktree cleanup with uniform TimeoutExpired/OSError/RuntimeError fault isolation.
        Without snap_ok each candidate is captured here, and save() records its refs before the directory goes."""
        cleaned, retained = [], []
        for cand in session["candidates"]:
            wt = cand.get("worktreePath")
            if not wt:
                continue
            if cand.get("status") == "running":
                retained.append(cand["id"])
                continue
            if snap_ok is not None:
                if not snap_ok.get(cand["id"]):
                    retained.append(cand["id"])
                    continue
            elif not self._snapshot_candidate_worktree(
                session["id"], cand, post_cleanup=True, base_sha=session.get("snapshotSha", ""), keep_post=True,
            ):
                retained.append(cand["id"])
                continue
            else:
                save()
            try:
                remove_worktree(self.repo, wt, base_sha=session.get("snapshotSha", ""), prune=prune)
                cleaned.append(cand["id"])
                cand["worktreePath"] = ""
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                cand["snapshotError"] = f"worktree not removed: {exc}"[:300]
                retained.append(cand["id"])
        return cleaned, retained

    def cleanup_session_worktrees(self, session_id, *, prune=True, wait=None, start=None):
        """Snapshot and remove retained temporary worktrees for non-running candidates of a resolved session."""
        with self._writing(wait, start):
            data = self.load()
            session = next((s for s in data["sessions"] if s["id"] == session_id), None)
            if not session:
                raise KeyError(f"unknown session: {session_id}")
            self._verify_checkout(session)
            if not session.get("outcome"):
                raise ValueError("cannot clean up worktrees before session is resolved or cancelled")
            cleaned, retained = self._cleanup_candidates(session, save=lambda: self._write(data), prune=prune)
            self._write(data)
            return dict(session=session, cleanedWorktrees=cleaned, retainedWorktrees=retained)

    def _clear_pending_resolution(self, session_id, delete_backup_ref=""):
        """Clear pendingResolution from persisted state without saving transient in-memory candidate mutations."""
        clean_data = self.load()
        target = next((s for s in clean_data["sessions"] if s["id"] == session_id), None)
        if target and "pendingResolution" in target:
            target.pop("pendingResolution", None)
            self._write(clean_data)
        if delete_backup_ref and commit_exists(self.repo, delete_backup_ref):
            try:
                delete_snapshot(self.repo, delete_backup_ref)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                pass

    def _build_recovered_adopt_info(self, orig_backup_ref):
        orig_sha = commit_sha_of(self.repo, orig_backup_ref)
        orig_idx_commit = index_commit_sha_of(self.repo, orig_backup_ref)
        orig_idx_tree = index_tree_sha_of(self.repo, orig_backup_ref)
        return dict(
            applied=True,
            empty=True,
            preAdoptRef=orig_backup_ref,
            preAdoptSha=orig_sha,
            preAdoptIndexTreeSha=orig_idx_tree,
            preAdoptIndexCommitSha=orig_idx_commit,
            changedCount=0,
        )

    def resolve_session(self, session_id, *, outcome, winner_id="", adopt=False, cleanup=True,
                        eval_candidate=None, record_metrics=True, coordinator_id=None, task_id=None,
                        confirm_pending="", backup_id="", wait=None, start=None):
        """With start, the checkout lock is taken here too, once and right after the store lock, so that the caller's
        check covers the checkout as well. Without it the lock points stay where they were."""
        if outcome not in VALID_OUTCOMES:
            raise ValueError(f"invalid outcome: {outcome}")
        if confirm_pending not in ("", "finalize", "abandon"):
            raise ValueError(f"invalid confirm_pending action: {confirm_pending}")
        checkout_held = start is not None
        checkout = _checkout_adopt_lock(self.common_dir, self.repo, wait) if checkout_held else nullcontext()
        with self.locked(wait), checkout:
            if start:
                start()
            data = self.load()
            session = next((s for s in data["sessions"] if s["id"] == session_id), None)
            if not session:
                raise KeyError(f"unknown session: {session_id}")
            self._verify_checkout(session)

            # Idempotent replay or conflict rejection BEFORE any Git operation.
            if session.get("outcome"):
                if session["outcome"] == outcome and session.get("winnerId", "") == (winner_id or ""):
                    if adopt and not session.get("adoptedAt"):
                        raise ValueError("session already resolved without adoption; cannot adopt after resolution")
                    recorded = bool(session.get("recordedEventId"))
                    if record_metrics and session.get("metricsRequested", False) and not recorded:
                        event_id = f"retry:{session['id']}"
                        replay_winner = next((c for c in session["candidates"] if c["id"] == session.get("winnerId")), None)
                        recorded = self._record_observation(
                            session, replay_winner, event_id,
                            coordinator_id=coordinator_id or self.thread_id,
                            task_id=task_id or session["id"],
                        )
                        if recorded:
                            session["recordedEventId"] = event_id
                            self._write(data)
                    return dict(session=session, adopted=None, cleanedWorktrees=[],
                                metricsRecorded=recorded, idempotentReplay=True)
                raise ValueError(f"session {session_id} already resolved as {session['outcome']} "
                                 f"(winner={session.get('winnerId') or 'none'})")

            pending = session.get("pendingResolution")
            abandoning_pending = False
            pending_state = None
            pending_backup_ref = ""
            has_pending_backup = False
            if not pending and confirm_pending:
                raise ValueError("confirm_pending is only valid when recovering an unfinished pendingResolution")
            if pending:
                orig_bid = pending.get("backupId", "")
                pending_backup_ref = (REF_PREFIX + orig_bid) if orig_bid else ""
                has_pending_backup = bool(pending_backup_ref) and commit_exists(self.repo, pending_backup_ref)
                pending_state = pending_adoption_state(
                    self.repo, pending.get("resultSha", ""), session.get("snapshotSha", ""), pending_backup_ref,
                    write_started=pending.get("writeStarted"), lock_held=checkout_held,
                )
                if outcome == "cancelled" and not winner_id and not adopt:
                    if confirm_pending == "finalize":
                        raise ValueError("confirm_pending='finalize' cannot be used with outcome='cancelled'")
                    if pending_state == "landed":
                        raise ValueError(
                            f"session {session_id} pending adoption for {pending.get('winnerId')} has already landed "
                            f"in the checkout; retry the original resolution to finalize it"
                        )
                    if pending_state == "unwritten":
                        abandoning_pending = True
                    elif confirm_pending == "abandon":
                        abandoning_pending = True
                    else:
                        raise ValueError(
                            f"cannot cancel pending adoption for {pending.get('winnerId')}: checkout state is uncertain "
                            f"relative to pre-adopt backup {pending_backup_ref or '(missing)'}; inspect backup, "
                            f"retry with confirm_pending='finalize', or cancel explicitly with confirm_pending='abandon'"
                        )
                elif (pending.get("outcome") != outcome
                        or pending.get("winnerId", "") != (winner_id or "")
                        or bool(pending.get("adopt")) != bool(adopt)):
                    raise ValueError(
                        f"session {session_id} has an unfinished resolution for {pending.get('outcome')} "
                        f"(winner={pending.get('winnerId') or 'none'}); retry the same resolution to finish, "
                        f"or cancel if the adoption is confirmed unwritten"
                    )
                else:
                    if confirm_pending == "abandon":
                        raise ValueError("confirm_pending='abandon' requires outcome='cancelled' without winner_id or adopt")
                    if confirm_pending == "finalize" and pending_state == "unwritten":
                        raise ValueError(
                            f"cannot finalize pending adoption for {pending.get('winnerId')}: adoption never entered "
                            f"write phase (checkout matches pre-adopt backup); retry without confirm_pending to adopt or cancel it"
                        )
                    if pending_state == "uncertain" and confirm_pending != "finalize":
                        raise RuntimeError(
                            f"cannot auto-resume pending adoption for {pending.get('winnerId')}: checkout state is uncertain "
                            f"relative to pre-adopt backup {pending_backup_ref or '(missing)'}; refusing automatic re-apply "
                            f"to avoid overwriting manual edits/reverts. Inspect backup, or pass confirm_pending='finalize' "
                            f"(keep checkout & mark resolved) or outcome='cancelled' with confirm_pending='abandon'"
                        )
                    if confirm_pending == "finalize" and not has_pending_backup:
                        raise ValueError("confirm_pending='finalize' requires an existing pre-adopt backup ref")

            winner = None
            if outcome in ("selected", "merged"):
                if not winner_id:
                    raise ValueError(f"winner_id is required when outcome is {outcome}")
                winner = next((c for c in session["candidates"] if c["id"] == winner_id), None)
                if not winner:
                    raise KeyError(f"unknown winner candidate: {winner_id}")
                if winner["status"] != "completed":
                    raise ValueError(f"winner candidate {winner_id} must be completed (current status: {winner['status']})")
            elif winner_id:
                raise ValueError("cannot set winner_id when outcome is all_rejected or cancelled")

            if outcome != "cancelled":
                unfinished = [c["id"] for c in session["candidates"] if c["status"] not in TERMINAL_CANDIDATE_STATES]
                if unfinished:
                    raise ValueError(f"cannot resolve while candidates are still pending/running: {', '.join(unfinished)}")

            if eval_candidate:
                _require_replay_prompt(session.get("originPrompt", ""))

            # Phase 1: Snapshot non-running candidate worktrees BEFORE mutating the main checkout.
            # On resuming a pendingResolution, preserve already-pinned resultRef/resultSha via post_cleanup=True
            # so post-crash worktree edits are saved to -post without desynchronizing the adopted winner commit.
            snap_ok = {}
            for cand in session["candidates"]:
                if cand.get("worktreePath") and cand.get("status") != "running":
                    use_post = bool(pending and not abandoning_pending and cand.get("resultSha"))
                    snap_ok[cand["id"]] = self._snapshot_candidate_worktree(
                        session["id"], cand, post_cleanup=use_post, base_sha=session.get("snapshotSha", ""),
                    )
                else:
                    snap_ok[cand["id"]] = False

            # Phase 2: Explicit pending state machine before checkout mutation.
            effective_record_metrics = (
                bool(record_metrics) and bool(pending.get("recordMetrics", False))
            ) if (pending and not abandoning_pending) else bool(record_metrics)
            adopt_info = None
            if adopt:
                if not winner:
                    raise ValueError("adopt=True requires a winning candidate")
                if session["mode"] != "worktree":
                    raise ValueError("adopt=True only applies to worktree sessions")
                target_sha = (pending.get("resultSha") if pending else "") or winner.get("resultSha", "")
                if not target_sha:
                    err = winner.get("snapshotError") or "winning candidate worktree is missing or could not be snapshotted"
                    raise RuntimeError(f"cannot adopt winner: {err}")
                orig_backup_id = (pending.get("backupId") if pending else "") or backup_id or _short_id("preadopt")
                orig_backup_ref = REF_PREFIX + orig_backup_id
                has_orig_backup = bool(pending) and commit_exists(self.repo, orig_backup_ref)

                # Fast-path: confirmed landed resume OR explicit operator confirm_pending='finalize' never re-runs adopt_worktree.
                if pending and has_orig_backup and (pending_state == "landed" or confirm_pending == "finalize"):
                    adopt_info = self._build_recovered_adopt_info(orig_backup_ref)
                    session["adoptedAt"] = _now_ms()
                    session["preAdoptRef"] = orig_backup_ref
                    session["preAdoptIndexCommitSha"] = adopt_info["preAdoptIndexCommitSha"]
                elif winner.get("snapshotError"):
                    if pending and pending_state == "unwritten":
                        self._clear_pending_resolution(session_id, delete_backup_ref=orig_backup_ref)
                    raise RuntimeError(f"cannot adopt winner: {winner['snapshotError']}")
                else:
                    if not pending:
                        session["pendingResolution"] = dict(
                            outcome=outcome,
                            winnerId=winner["id"],
                            adopt=True,
                            resultSha=target_sha,
                            backupId=orig_backup_id,
                            recordMetrics=effective_record_metrics,
                            writeStarted=False,
                        )
                        self._write(data)

                    def _mark_write_started():
                        cur_data = self.load()
                        cur_sess = next((s for s in cur_data["sessions"] if s["id"] == session_id), None)
                        if cur_sess and isinstance(cur_sess.get("pendingResolution"), dict):
                            cur_sess["pendingResolution"]["writeStarted"] = True
                            self._write(cur_data)

                    try:
                        adopt_info = adopt_worktree(
                            self.repo, target_sha, session["snapshotSha"], orig_backup_id,
                            on_before_apply=_mark_write_started, lock_held=checkout_held,
                        )
                    except AdoptPreMutationError:
                        # Checkout guaranteed untouched: clear pendingResolution without saving transient mutations and drop unused backup ref.
                        self._clear_pending_resolution(session_id, delete_backup_ref=orig_backup_ref)
                        raise
                    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
                        if not pending and not commit_exists(self.repo, orig_backup_ref):
                            self._clear_pending_resolution(session_id)
                        raise
                    session["adoptedAt"] = _now_ms()
                    session["preAdoptRef"] = adopt_info["preAdoptRef"]
                    session["preAdoptIndexCommitSha"] = adopt_info["preAdoptIndexCommitSha"]
            elif abandoning_pending and has_pending_backup:
                if pending_state == "uncertain":
                    # Explicit abandon on uncertain state preserves and tracks the pre-adopt backup ref on the session.
                    session["preAdoptRef"] = pending_backup_ref
                    session["preAdoptIndexCommitSha"] = index_commit_sha_of(self.repo, pending_backup_ref)
                else:
                    try:
                        delete_snapshot(self.repo, pending_backup_ref)
                    except (OSError, RuntimeError, subprocess.TimeoutExpired):
                        pass

            # Phase 3: Persist final resolution FIRST before publishing comparison metrics or deleting worktrees.
            session["outcome"] = outcome
            session["winnerId"] = winner["id"] if winner else ""
            session["status"] = "adopted" if adopt_info else ("rejected" if outcome == "all_rejected" else outcome)
            session["metricsRequested"] = effective_record_metrics
            if eval_candidate is not None:
                session["evalCandidate"] = bool(eval_candidate)
            session.pop("pendingResolution", None)
            self._write(data)

            recorded = False
            event_id = f"retry:{session['id']}"
            if effective_record_metrics:
                recorded = self._record_observation(
                    session, winner, event_id,
                    coordinator_id=coordinator_id or self.thread_id,
                    task_id=task_id or session["id"],
                )
                if recorded:
                    session["recordedEventId"] = event_id
                    self._write(data)

            # Phase 4: Clean up ONLY non-running, safely-snapshotted candidate worktrees; retain running or unsaved ones.
            cleaned, retained = [], []
            if cleanup:
                cleaned, retained = self._cleanup_candidates(session, snap_ok=snap_ok)
                self._write(data)

            return dict(session=session, adopted=adopt_info, cleanedWorktrees=cleaned,
                        retainedWorktrees=retained, metricsRecorded=recorded, idempotentReplay=False)

    def _record_observation(self, session, winner, event_id, *, coordinator_id, task_id):
        from observability.quality import record_quality

        def to_route(item):
            route = dict(provider=item["provider"], model=item["model"])
            if item.get("effort"):
                route["effort"] = item["effort"]
            elapsed = item.get("elapsedMs")
            if isinstance(elapsed, int) and 0 <= elapsed <= MAX_ELAPSED_MS:
                route["elapsed_ms"] = elapsed
            return route

        outcome = session["outcome"]
        if outcome != "cancelled":
            comparable = [c for c in session["candidates"] if c.get("status") == "completed"]
            if not comparable:
                # No candidate produced a comparable output (e.g. all failed/cancelled); do not pollute win rates.
                return False
        else:
            comparable = list(session["candidates"])

        event = dict(
            v=1,
            event_id=event_id,
            kind="comparison",
            source="retry_fork",
            role=session["role"],
            outcome=outcome,
            candidates=[to_route(c) for c in comparable],
            attempt_round=session["attemptRound"],
            prior_turns=session["priorTurns"],
        )
        if session.get("problem"):
            event["problem"] = session["problem"]
        if session.get("reason"):
            event["reason"] = session["reason"]
        if session.get("blind"):
            event["blind"] = True
        if session.get("origin"):
            event["origin"] = to_route(session["origin"])
        if winner:
            event["winner"] = to_route(winner)
        if session.get("evalCandidate"):
            event["eval_candidate"] = True
        return record_quality(project=self.project_key, coordinator=coordinator_id, task=task_id, event=event)

    def export_eval_case(self, session_id):
        """Phase 2 contract: export a replayable private benchmark case spec."""
        data = self.load()
        session = next((s for s in data["sessions"] if s["id"] == session_id), None)
        if not session:
            raise KeyError(f"unknown session: {session_id}")
        if session.get("blind") and not session.get("outcome"):
            raise ValueError("resolve the blind session before exporting candidate identities")
        origin_prompt = (session.get("originPrompt") or "").strip()
        _require_replay_prompt(origin_prompt)
        prompt = (session.get("prompt") or origin_prompt).strip()
        snap_sha = session.get("snapshotSha", "")
        if not commit_exists(self.repo, snap_sha):
            raise ValueError(f"snapshot commit {snap_sha} is no longer reachable in this repository")
        snap = next((s for s in data["snapshots"] if s["id"] == session["snapshotId"]), {})
        git_ref = session.get("snapshotRef") or snap.get("gitRef", "")
        if not git_ref:
            raise ValueError("session has no pinned snapshot ref for replay")
        return dict(
            schemaVersion=1,
            caseId=f"eval-{session['id']}",
            exportedAt=_now_ms(),
            role=session["role"],
            problem=session["problem"],
            reason=session["reason"],
            source="retry_fork",
            snapshot=dict(
                id=session["snapshotId"],
                gitRef=git_ref,
                gitSha=snap_sha,
                headSha=session.get("headSha") or snap.get("headSha", ""),
                sourcePoint=session["sourcePoint"],
            ),
            originPrompt=session.get("originPrompt", ""),
            retryInstructions=session.get("retryInstructions", ""),
            prompt=prompt,
            origin=session.get("origin"),
            candidates=[
                dict(id=c["id"], alias=c["alias"], provider=c["provider"], model=c["model"], effort=c["effort"],
                     status=c["status"], elapsedMs=c["elapsedMs"], summary=c["summary"],
                     resultRef=c.get("resultRef", ""), resultSha=c.get("resultSha", ""))
                for c in session["candidates"]
            ],
            winnerId=session.get("winnerId", ""),
            outcome=session.get("outcome", ""),
            rubricTemplate=dict(
                verificationCommands=[],
                acceptanceCriteria=[],
                antiPatterns=[],
            ),
        )
