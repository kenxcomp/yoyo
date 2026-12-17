"""Optional read-only Kenotex cross-signal adapter with single /health probe & <=2.0s command budget (I-31)."""
import http.client
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
import urllib.parse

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


def _read_private_text_nofollow(path, *, max_bytes=65536):
    p = Path(path)
    if not p.is_file() or p.is_symlink():
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(p, flags)
        with os.fdopen(fd, "rb") as fh:
            return fh.read(max_bytes).decode("utf-8", errors="replace").strip()
    except OSError:
        return None


def _pid_is_alive(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _default_kenotex_dir():
    return (
        Path.home() / "Library" / "Containers" / "com.kenxcomp.kenotex"
        / "Data" / "Library" / "Application Support" / "Kenotex"
    )


def _resolve_connection_config():
    """Resolve Kenotex Local API base URL, expected identity, and optional Bearer token (I-31, C18)."""
    env_token = (
        os.environ.get("T3_KENOTEX_API_TOKEN", "").strip()
        or os.environ.get("KENOTEX_API_TOKEN", "").strip()
        or None
    )
    tok_override = os.environ.get("T3_KENOTEX_TOKEN_FILE", "").strip()
    if not env_token and tok_override:
        env_token = _read_private_text_nofollow(tok_override) or None

    for key in ("T3_KENOTEX_TEST_URL", "T3_KENOTEX_API_URL"):
        val = os.environ.get(key, "").strip().rstrip("/")
        if val:
            return {"base_url": val, "token": env_token, "expected_identity": None}

    inst_override = os.environ.get("T3_KENOTEX_INSTANCE_FILE", "").strip()
    if not inst_override and sys.platform != "darwin":
        return {"base_url": None, "token": None, "expected_identity": None}

    inst_path = Path(inst_override) if inst_override else (_default_kenotex_dir() / "local-http-instance.json")
    raw_inst = _read_private_text_nofollow(inst_path)
    if raw_inst:
        try:
            inst = json.loads(raw_inst)
        except ValueError:
            inst = None
        if isinstance(inst, dict):
            pid = inst.get("pid")
            port = inst.get("port")
            if _pid_is_alive(pid) and isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535:
                token = env_token or _read_private_text_nofollow(inst_path.parent / "local-http-token")
                return {
                    "base_url": f"http://127.0.0.1:{port}",
                    "token": token,
                    "expected_identity": inst.get("identity") if isinstance(inst.get("identity"), str) else None,
                }
        return {"base_url": None, "token": None, "expected_identity": None}

    if os.environ.get("KENOTEX_PORT", "").strip():
        port = os.environ["KENOTEX_PORT"].strip()
        token = env_token or _read_private_text_nofollow(_default_kenotex_dir() / "local-http-token")
        return {"base_url": f"http://127.0.0.1:{port}", "token": token, "expected_identity": None}
    return {"base_url": None, "token": None, "expected_identity": None}


def _resolve_base_url():
    return _resolve_connection_config()["base_url"]


class KenotexCommandContext:
    """Per-command read-only Kenotex client: at most 1 /health probe & shared <=2.0s HTTP budget (I-31)."""

    def __init__(self, *, base_url=None, token=None, expected_identity=None, total_budget_sec=2.0):
        if base_url is not None:
            self.base_url = base_url.rstrip("/") if isinstance(base_url, str) else base_url
            self.token = token
            self.expected_identity = expected_identity
        else:
            cfg = _resolve_connection_config()
            self.base_url = cfg["base_url"]
            self.token = token if token is not None else cfg["token"]
            self.expected_identity = expected_identity if expected_identity is not None else cfg["expected_identity"]
        self.total_budget_sec = max(0.05, min(float(total_budget_sec), 2.0))
        self.started_at = time.monotonic()
        self.deadline = self.started_at + self.total_budget_sec
        self.health_checked = False
        self.healthy = False
        self.health_calls = 0
        self.http_calls = 0

    def _remaining(self):
        return self.deadline - time.monotonic()

    def _get_json(self, path, *, authenticated=False):
        if not self.base_url:
            return None
        rem = self._remaining()
        if rem <= 0.03:
            return None
        try:
            parsed = urllib.parse.urlsplit(self.base_url)
            scheme = (parsed.scheme or "http").lower()
            host = parsed.hostname
            port = parsed.port
        except ValueError:
            return None
        if scheme not in ("http", "https") or not host:
            return None
        if port is not None and not (1 <= port <= 65535):
            return None
        base_path = parsed.path.rstrip("/")
        full_path = f"{base_path}{path}" if path.startswith("/") else f"{base_path}/{path}"
        headers = {"Accept": "application/json"}
        # Never transmit Bearer token until /health confirmed identity (C18).
        if authenticated and self.healthy and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self.http_calls += 1
        conn_cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(host, port=port, timeout=max(0.05, min(rem, 0.8)))
        aborted = threading.Event()
        sock_lock = threading.Lock()
        tracked_socks = []
        resp_ref = [None]

        def _track_sock(s):
            if s is not None:
                with sock_lock:
                    if s not in tracked_socks:
                        tracked_socks.append(s)

        def _close_sock(s):
            if s is None:
                return
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass

        def _abort():
            aborted.set()
            with sock_lock:
                socks = list(tracked_socks)
            cur_sock = getattr(conn, "sock", None)
            if cur_sock is not None and cur_sock not in socks:
                socks.append(cur_sock)
            resp = resp_ref[0]
            if resp is not None:
                rfp = getattr(resp, "fp", None)
                rsock = getattr(getattr(rfp, "raw", None), "_sock", None)
                if rsock is not None and rsock not in socks:
                    socks.append(rsock)
            for s in socks:
                _close_sock(s)
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
            try:
                conn.close()
            except Exception:
                pass

        # Absolute deadline timer covers connect, headers, chunk headers (incl. Connection: close), and body (C26/C28).
        timer = threading.Timer(max(0.01, rem), _abort)
        timer.daemon = True
        timer.start()
        try:
            conn.connect()
            _track_sock(getattr(conn, "sock", None))
            if aborted.is_set() or self._remaining() <= 0.01:
                return None
            conn.request("GET", full_path, headers=headers)
            resp = conn.getresponse()
            resp_ref[0] = resp
            _track_sock(getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None))
            if aborted.is_set() or resp.status != 200 or self._remaining() <= 0:
                return None
            buf = bytearray()
            read_once = getattr(resp, "read1", resp.read)
            while len(buf) < 256 * 1024:
                rem_now = self._remaining()
                if aborted.is_set() or rem_now <= 0.01:
                    return None
                chunk = read_once(4096)
                if not chunk:
                    break
                buf.extend(chunk)
            if aborted.is_set() or self._remaining() <= 0:
                return None
            return json.loads(buf.decode("utf-8"))
        except Exception:
            return None
        finally:
            timer.cancel()
            resp = resp_ref[0]
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
            with sock_lock:
                socks = list(tracked_socks)
            for s in socks:
                _close_sock(s)
            try:
                conn.close()
            except Exception:
                pass

    def is_available(self):
        if not self.base_url:
            return False
        if self.health_checked:
            return self.healthy and self._remaining() > 0.03
        self.health_checked = True
        self.health_calls += 1
        data = self._get_json("/health", authenticated=False)
        if isinstance(data, dict):
            svc = str(data.get("service") or data.get("app") or data.get("name") or "").lower()
            status_ok = (data.get("status") == "ok") or (data.get("ok") is True)
            svc_ok = (not svc) or ("kenotex" in svc)
            id_ok = (self.expected_identity is None) or (data.get("identity") == self.expected_identity)
            if status_ok and svc_ok and id_ok:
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
        todo_resp = self._get_json(f"/v1/todos/{todo_id}", authenticated=True)
        if not isinstance(todo_resp, dict):
            return None
        todo = todo_resp.get("data") if isinstance(todo_resp.get("data"), dict) else todo_resp
        todo_completed = bool(todo.get("completed") or todo.get("status") == "completed")
        subtask_completed = None
        if sub_id:
            subs = todo.get("subtasks")
            if not isinstance(subs, list):
                s_resp = self._get_json(f"/v1/todos/{todo_id}/subtasks", authenticated=True)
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
