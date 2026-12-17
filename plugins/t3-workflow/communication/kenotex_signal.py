"""Optional read-only Kenotex cross-signal adapter with single /health probe & <=2.0s command budget (I-31)."""
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

from .contracts import digest, require
from .group_store import (
    atomic_write_json,
    ensure_private_dir,
    file_lock,
    find_group,
    now_iso,
    read_private_json,
    receipts_dir,
    require_active_group,
)


def _binding_paths(repo, group_id, task_id):
    tdig = digest(task_id)[:16]
    rdir = receipts_dir(repo)
    return rdir / f"kenotex-{group_id}-{tdig}.json", rdir / f"kenotex-{group_id}-{tdig}.lock"


def bind_kenotex(repo, *, group_id, task_id, todo_id, subtask_id=None):
    """Persist task <-> Kenotex todo/subtask binding under rank-4 kenotex_binding lock (0o600)."""
    require(isinstance(todo_id, str) and todo_id.strip(), "todoId required")
    group = find_group(repo, group_id=group_id, strict=True)
    require_active_group(group, group_id)
    require(task_id in (group.get("tasks") or {}), f"unknown taskId {task_id} in group {group_id}")
    ensure_private_dir(receipts_dir(repo), create=True)
    bpath, block = _binding_paths(repo, group_id, task_id)
    with file_lock(block, "kenotex_binding", write=True):
        rec = {
            "version": 1, "groupId": group_id, "taskId": task_id,
            "todoId": todo_id.strip(),
            "subtaskId": subtask_id.strip() if isinstance(subtask_id, str) and subtask_id.strip() else None,
            "recordedAt": now_iso(),
        }
        atomic_write_json(bpath, rec)
        return {"bound": True, "path": str(bpath), "binding": rec}


def read_kenotex_binding(repo, group_id, task_id):
    """Strictly read-only fail-soft Kenotex binding lookup."""
    bpath, _ = _binding_paths(repo, group_id, task_id)
    if not bpath.is_file() or bpath.is_symlink():
        return None
    try:
        data = read_private_json(bpath)
        if data.get("groupId") == group_id and data.get("taskId") == task_id and data.get("todoId"):
            return data
    except Exception:
        return None
    return None


def _resolve_base_url():
    for key in ("T3_KENOTEX_TEST_URL", "T3_KENOTEX_API_URL"):
        val = os.environ.get(key, "").strip().rstrip("/")
        if val:
            return val
    if sys.platform != "darwin":
        return None
    port = os.environ.get("KENOTEX_PORT", "47321").strip()
    return f"http://127.0.0.1:{port}"


class KenotexCommandContext:
    """Per-command read-only Kenotex client: at most 1 /health probe & shared <=2.0s HTTP budget (I-31)."""

    def __init__(self, *, base_url=None, total_budget_sec=2.0):
        self.base_url = base_url if base_url is not None else _resolve_base_url()
        self.total_budget_sec = max(0.05, min(float(total_budget_sec), 2.0))
        self.started_at = time.monotonic()
        self.deadline = self.started_at + self.total_budget_sec
        self.health_checked = False
        self.healthy = False
        self.health_calls = 0
        self.http_calls = 0

    def _remaining(self):
        return self.deadline - time.monotonic()

    def _get_json(self, path):
        if not self.base_url:
            return None
        rem = self._remaining()
        if rem <= 0.03:
            return None
        url = self.base_url + path
        req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
        self.http_calls += 1
        try:
            with urllib.request.urlopen(req, timeout=min(rem, 0.8)) as resp:
                if getattr(resp, "status", 200) != 200:
                    return None
                raw = resp.read(256 * 1024)
                return json.loads(raw.decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return None

    def is_available(self):
        if not self.base_url:
            return False
        if self.health_checked:
            return self.healthy and self._remaining() > 0.03
        self.health_checked = True
        self.health_calls += 1
        data = self._get_json("/health")
        if isinstance(data, dict):
            svc = str(data.get("service") or data.get("app") or data.get("name") or "").lower()
            if data.get("ok") is True and (not svc or "kenotex" in svc):
                self.healthy = True
                return True
        self.healthy = False
        return False

    def query_task_signal(self, repo, group_id, task_id):
        """Return optional read-only completion hint for a bound task; fail-open silently on any error."""
        binding = read_kenotex_binding(repo, group_id, task_id)
        if not binding:
            return None
        if not self.is_available():
            return None
        todo_id = binding["todoId"]
        sub_id = binding.get("subtaskId")
        todo_resp = self._get_json(f"/v1/todos/{todo_id}")
        if not isinstance(todo_resp, dict):
            return None
        todo = todo_resp.get("data") if isinstance(todo_resp.get("data"), dict) else todo_resp
        todo_completed = bool(todo.get("completed") or todo.get("status") == "completed")
        subtask_completed = None
        if sub_id:
            subs = todo.get("subtasks")
            if not isinstance(subs, list):
                s_resp = self._get_json(f"/v1/todos/{todo_id}/subtasks")
                if isinstance(s_resp, dict):
                    subs = s_resp.get("data") if isinstance(s_resp.get("data"), list) else s_resp.get("subtasks")
            if isinstance(subs, list):
                for s in subs:
                    if isinstance(s, dict) and s.get("id") == sub_id:
                        subtask_completed = bool(s.get("completed") or s.get("status") == "completed")
                        break
        return {
            "todoId": todo_id,
            "subtaskId": sub_id,
            "todoCompleted": todo_completed,
            "subtaskCompleted": subtask_completed,
            "signalCompleted": subtask_completed if subtask_completed is not None else todo_completed,
        }
