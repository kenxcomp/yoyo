"""Local loopback panel for snapshot management, batch model retry and adoption."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import webbrowser

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MODEL_SETTINGS = ROOT / "model-settings"
if str(MODEL_SETTINGS) not in sys.path:
    sys.path.insert(0, str(MODEL_SETTINGS))

from observability.comparisons import personal_calibration
from settings import catalog
from .store import RetryStore

WEB = Path(__file__).resolve().parent / "web"
STATIC = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
}


def panel_url(value):
    if not isinstance(value, str):
        raise ValueError("缺少本地重试面板链接。")
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/#[A-Za-z0-9_-]{43}", value)
    if not match or int(match[1]) > 65535:
        raise ValueError("无效的本地重试面板链接。")
    return value


def open_external(url):
    if not webbrowser.open(url):
        raise ValueError("无法打开系统浏览器。")


def _redact_session(session):
    """Hide candidate model identities in HTTP state while a blind session is unresolved."""
    if not (session.get("blind") and not session.get("outcome")):
        return session
    redacted = dict(session)
    cands = []
    for c in sorted(session.get("candidates", []), key=lambda item: item.get("alias", "")):
        cands.append(dict(
            id=c["id"],
            alias=c["alias"],
            status=c["status"],
            elapsedMs=c.get("elapsedMs"),
            summary=c.get("summary", ""),
            hasWorktree=bool(c.get("worktreePath")),
            worktreePath=c.get("worktreePath", ""),
            resultRef=c.get("resultRef", ""),
        ))
    redacted["candidates"] = cands
    return redacted


class RetryPanelApp:
    def __init__(self, store, models, runs=None, origin=None, origin_run_id=""):
        self.store = store
        self.models = models
        self.runs = runs or []
        self.origin = origin
        self.origin_run_id = origin_run_id

    def _resolve_anchor(self, source_point):
        sp = source_point if source_point is not None else {"type": "latest_stable"}
        if not isinstance(sp, dict):
            raise ValueError("sourcePoint must be an object")
        kind = sp.get("type")
        if kind == "checkpoint":
            return sp
        if kind == "run":
            run_id = (sp.get("runId") or "").strip()
            if not run_id:
                raise ValueError("sourcePoint.runId is required when type is 'run'")
            match = next((r for r in self.runs if r.get("runId") == run_id), None)
            if match is not None and match.get("status") != "completed":
                raise ValueError(f"Run {run_id} is not completed (status={match.get('status')}); choose a completed run.")
            return sp
        if kind != "latest_stable":
            raise ValueError(f"invalid sourcePoint.type: {kind!r} (expected 'run', 'checkpoint', or 'latest_stable')")
        # Strict allowlist: pick highest-ordinal completed run regardless of input order.
        completed = [r for r in self.runs if r.get("runId") and r.get("status") == "completed"]
        if not completed:
            raise ValueError("No completed runId available to resolve latest_stable; select a concrete runId or checkpointId.")
        picked = max(completed, key=lambda r: (r.get("ordinal") if isinstance(r.get("ordinal"), int) else -1))
        return {"type": "run", "runId": picked["runId"]}

    def _validate_candidates(self, candidates):
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("candidates must be a non-empty list")
        validated = []
        for raw in candidates:
            if not isinstance(raw, dict):
                raise ValueError("each candidate must be an object")
            prov = (raw.get("provider") or "").strip()
            mod = (raw.get("model") or "").strip()
            spec = self.models.get((prov, mod))
            if not spec:
                raise ValueError(f"model {prov}/{mod} is not available in live capabilities")
            access = spec.get("access", "")
            if access in ("unauthorized", "temporary"):
                raise ValueError(f"model {prov}/{mod} is currently {access} and cannot be scheduled")
            effort = (raw.get("effort") or "").strip()
            efforts = spec.get("efforts") or []
            if effort and effort not in efforts:
                raise ValueError(f"unsupported effort {effort!r} for {prov}/{mod} (allowed: {efforts})")
            effort_key = spec.get("effortKey") or raw.get("effortKey") or ""
            validated.append(dict(provider=prov, model=mod, effort=effort, effortKey=effort_key if effort else ""))
        return validated

    def _origin_for_run(self, source_point):
        # Never borrow current thread config onto a manual checkpoint or unverified/older run.
        if not source_point or source_point.get("type") != "run":
            return None
        run_id = source_point.get("runId")
        match = next((r for r in self.runs if r.get("runId") == run_id), None)
        if not match:
            return None
        prov = match.get("providerInstanceId")
        mod = match.get("executedModel") or match.get("model")
        if not (prov and mod):
            return None
        effort = (match.get("effort") or "").strip()
        if (not effort and self.origin and self.origin_run_id and self.origin_run_id == run_id
                and self.origin.get("provider") == prov and self.origin.get("model") == mod):
            effort = (self.origin.get("effort") or "").strip()
        return dict(provider=prov, model=mod, effort=effort)

    def _personal_summary(self):
        try:
            cal = personal_calibration(self.store.project_key, self.models, days=90, min_samples=3)
            return dict(
                totalComparisons=cal["totalComparisons"],
                transitions=cal["transitions"][:6],
                roles={k: dict(samples=v["samples"], status=v["status"], selection=v["selection"])
                       for k, v in cal["roles"].items() if v["samples"] > 0},
            )
        except Exception:
            return dict(totalComparisons=0, transitions=[], roles={})

    def state(self):
        data = self.store.load()
        return dict(
            project=str(self.store.repo),
            threadId=self.store.thread_id,
            origin=self.origin,
            runs=self.runs,
            models=list(self.models.values()),
            snapshots=data["snapshots"],
            sessions=[_redact_session(s) for s in data["sessions"]],
            savedCombos=data.get("savedCombos", []),
            personal=self._personal_summary(),
        )

    def handle_action(self, body):
        if not isinstance(body, dict):
            raise ValueError("Invalid request body")
        action = body.get("action")
        if action == "snapshot":
            sp = self._resolve_anchor(body.get("sourcePoint"))
            origin = body.get("origin") or self._origin_for_run(sp)
            snap = self.store.create_snapshot(
                label=body.get("label", ""),
                source_point=sp,
                origin=origin,
                note=body.get("note", ""),
                prompt=body.get("prompt", ""),
                eval_candidate=bool(body.get("evalCandidate")),
            )
            return dict(created=snap, state=self.state())
        if action == "deleteSnapshot":
            self.store.delete_snapshot(body["snapshotId"])
            return dict(state=self.state())
        if action == "saveCombo":
            self.store.save_combo(body.get("name", ""), body.get("routes", []))
            return dict(state=self.state())
        if action == "deleteCombo":
            self.store.delete_combo(body.get("name", ""))
            return dict(state=self.state())
        if action == "planSession":
            snap_id = body.get("snapshotId") or None
            raw_sp = body.get("sourcePoint")
            if snap_id and raw_sp is not None:
                raise ValueError("cannot specify both snapshotId and sourcePoint")
            candidates = self._validate_candidates(body.get("candidates", []))
            sp = None if snap_id else self._resolve_anchor(raw_sp)
            # When reusing an existing snapshot, keep its stored origin unless explicitly overridden.
            origin = body.get("origin") if snap_id else (body.get("origin") or self._origin_for_run(sp))
            session = self.store.plan_session(
                snapshot_id=snap_id,
                source_point=sp,
                mode=body.get("mode", "worktree"),
                candidates=candidates,
                role=body.get("role", "HOST"),
                problem=body.get("problem", "implementation"),
                reason=body.get("reason", "other"),
                blind=bool(body.get("blind")),
                origin=origin,
                origin_prompt=body.get("originPrompt", ""),
                prompt=body.get("prompt", ""),
                replace_prompt=bool(body.get("replacePrompt")),
                prior_turns=int(body.get("priorTurns", 0) or 0),
                attempt_round=int(body.get("attemptRound", 1) or 1),
                eval_candidate=bool(body.get("evalCandidate")),
            )
            return dict(session=_redact_session(session), state=self.state())
        if action == "diffs":
            return dict(diffs=self.store.session_diffs(body["sessionId"]))
        if action == "resolve":
            res = self.store.resolve_session(
                body["sessionId"],
                outcome=body["outcome"],
                winner_id=body.get("winnerId", ""),
                adopt=bool(body.get("adopt")),
                cleanup=bool(body.get("cleanup", body["outcome"] != "merged")),
                eval_candidate=body.get("evalCandidate"),
                record_metrics=bool(body.get("recordMetrics", True)),
                confirm_pending=str(body.get("confirmPending") or ""),
            )
            return dict(resolved=res, state=self.state())
        if action == "cleanupWorktrees":
            res = self.store.cleanup_session_worktrees(body["sessionId"])
            return dict(cleaned=res, state=self.state())
        if action == "exportEval":
            return dict(evalCase=self.store.export_eval_case(body["sessionId"]))
        raise ValueError(f"Unknown action: {action}")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def reply(self, status, content, mime="application/json"):
        if not isinstance(content, bytes):
            content = json.dumps(content, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; object-src 'none'; form-action 'none'")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _handle(self, write=False):
        host = self.server.host
        if self.headers.get("Host") != host:
            return self.reply(403, {"error": "Invalid Host header."})
        if not write and self.path in STATIC:
            file, mime = STATIC[self.path]
            return self.reply(200, (WEB / file).read_bytes(), mime)
        expected_path = "/api/action" if write else "/api/state"
        if self.path != expected_path:
            return self.reply(404, {"error": "Not found."})
        token = self.headers.get("X-Panel-Token", "").encode()
        if (not secrets.compare_digest(token, self.server.token.encode())
                or (write and self.headers.get("Origin") != "http://" + host)):
            return self.reply(403, {"error": "Invalid panel token."})
        try:
            if write:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 262144 or self.headers.get_content_type() != "application/json":
                    return self.reply(400, {"error": "Invalid JSON request."})
                payload = json.loads(self.rfile.read(length))
                result = self.server.app.handle_action(payload)
            else:
                result = self.server.app.state()
            self.server.last_active = time.monotonic()
            return self.reply(200, result)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return self.reply(400, {"error": str(exc)})
        except RuntimeError as exc:
            return self.reply(409, {"error": str(exc)})
        except subprocess.TimeoutExpired as exc:
            return self.reply(504, {"error": f"Git operation timed out: {exc}"})
        except OSError as exc:
            return self.reply(500, {"error": str(exc)})

    def do_GET(self):
        self._handle(False)

    def do_POST(self):
        self._handle(True)


def server_for(app):
    app.state()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.host = "127.0.0.1:" + str(server.server_port)
    server.token = secrets.token_urlsafe(32)
    server.app = app
    server.timeout = 1
    server.last_active = time.monotonic()
    return server


def serve_panel(repo, thread_id, caps, *, runs=None, origin=None, origin_run_id="", idle=1800):
    models = catalog(caps)
    store = RetryStore(repo, thread_id)
    app = RetryPanelApp(store, models, runs=runs, origin=origin, origin_run_id=origin_run_id)
    with server_for(app) as server:
        print(f"http://{server.host}/#{server.token}", flush=True)
        while time.monotonic() - server.last_active < idle:
            server.handle_request()


def launch_panel(script_path, repo, thread_id, caps, *, runs=None, origin=None, origin_run_id="", idle=1800,
                 t3_preview=False, no_browser=False):
    catalog(caps)
    cmd = [sys.executable, "-B", str(script_path), "serve",
           "--repo", str(repo), "--thread", thread_id, "--idle", str(idle), "--payload", "-"]
    proc = subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        json.dump(dict(capabilities=caps, runs=runs or [], origin=origin, originRunId=origin_run_id or ""), proc.stdin)
        proc.stdin.close()
        line = proc.stdout.readline().strip()
        if not line.startswith("http://127.0.0.1:"):
            raise ValueError(line or "重试面板启动失败。")
        url = panel_url(line)
    except BaseException:
        proc.terminate()
        raise
    finally:
        proc.stdout.close()
    if t3_preview:
        print(json.dumps({"url": url, "open": True, "reuseExistingTab": False}), flush=True)
    else:
        print(url, flush=True)
        if not no_browser:
            open_external(url)
