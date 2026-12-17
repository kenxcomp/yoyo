"""Independent multi-harness installer/checker/uninstaller for reporting Stop/bind hooks (I-25, AC-4)."""
import json
import os
from pathlib import Path
import shlex
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MARKER = "t3-reporting-guard.py"
ANTIGRAVITY_HOOK_KEY = "yoyo-t3-reporting-guard"


def _config_path(harness, *, project_root=None, home_dir=None):
    home = Path(home_dir).expanduser().resolve() if home_dir else Path.home().resolve()
    if project_root is not None:
        proj = Path(project_root).expanduser().resolve()
        return {
            "claude": proj / ".claude" / "settings.local.json",
            "antigravity": proj / ".agents" / "hooks.json",
            "codex": proj / ".codex" / "hooks.json",
        }[harness]
    return {
        "claude": home / ".claude" / "settings.json",
        "antigravity": home / ".gemini" / "config" / "hooks.json",
        "codex": home / ".codex" / "hooks.json",
    }[harness]


def _atomic_write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as tmp:
        try:
            json.dump(data, tmp, indent=2, ensure_ascii=False)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        except Exception:
            Path(tmp.name).unlink(missing_ok=True)
            raise


def _load_json(path):
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"hook config is not a JSON object: {path}")
    return data


def _is_ours(entry):
    if not isinstance(entry, dict):
        return False
    cmd = entry.get("command")
    if isinstance(cmd, str) and MARKER in cmd:
        return True
    for h in entry.get("hooks") or []:
        if isinstance(h, dict) and isinstance(h.get("command"), str) and MARKER in h["command"]:
            return True
    return False


def _hook_command(harness, event, script_path):
    q = shlex.quote(str(script_path))
    return f"[ -f {q} ] || exit 0; exec python3 -B {q} hook --event {event} --harness {harness}"


def _desired_antigravity_entry(script_path):
    # Antigravity hooks.json contract: PreInvocation & Stop are flat handler arrays; PostToolUse is grouped with matcher (C3).
    return {
        "enabled": True,
        "PreInvocation": [
            {"type": "command", "command": _hook_command("antigravity", "prompt-bind", script_path), "timeout": 10},
        ],
        "PostToolUse": [{
            "matcher": "run_command",
            "hooks": [{"type": "command", "command": _hook_command("antigravity", "lead-bind", script_path), "timeout": 10}],
        }],
        "Stop": [
            {"type": "command", "command": _hook_command("antigravity", "stop", script_path), "timeout": 10},
        ],
    }


def _desired_entries(harness, script_path):
    return {
        "UserPromptSubmit": [{
            "hooks": [{"type": "command", "command": _hook_command(harness, "prompt-bind", script_path), "timeout": 10}],
        }],
        "PostToolUse": [{
            "matcher": "Bash",
            "hooks": [{"type": "command", "command": _hook_command(harness, "lead-bind", script_path), "timeout": 10}],
        }],
        "Stop": [{
            "hooks": [{"type": "command", "command": _hook_command(harness, "stop", script_path), "timeout": 10}],
        }],
    }


def _apply_antigravity(path, script_path, mode):
    desired = _desired_antigravity_entry(script_path)
    if mode == "check":
        if not path.exists():
            return {"harness": "antigravity", "path": str(path), "status": "MISSING"}
        try:
            data = _load_json(path)
        except Exception as exc:
            return {"harness": "antigravity", "path": str(path), "status": "CORRUPT", "error": str(exc)}
        cur = data.get(ANTIGRAVITY_HOOK_KEY)
        if cur is None:
            return {"harness": "antigravity", "path": str(path), "status": "MISSING"}
        if cur != desired:
            return {"harness": "antigravity", "path": str(path), "status": "MISMATCH"}
        return {"harness": "antigravity", "path": str(path), "status": "OK"}

    if mode == "uninstall":
        if not path.exists():
            return {"harness": "antigravity", "path": str(path), "status": "SKIPPED"}
        data = _load_json(path)
        removed = 0
        if ANTIGRAVITY_HOOK_KEY in data:
            data.pop(ANTIGRAVITY_HOOK_KEY, None)
            removed += 1
        # Also clean any legacy hooks.* entries written by older versions without touching third-party/test-gate keys.
        hooks = data.get("hooks")
        if isinstance(hooks, dict):
            for ev_name in list(hooks.keys()):
                if not isinstance(hooks[ev_name], list):
                    continue
                kept = [item for item in hooks[ev_name] if not _is_ours(item)]
                removed += len(hooks[ev_name]) - len(kept)
                if kept:
                    hooks[ev_name] = kept
                else:
                    del hooks[ev_name]
            if not hooks:
                data.pop("hooks", None)
        if removed == 0:
            return {"harness": "antigravity", "path": str(path), "status": "SKIPPED"}
        _atomic_write_json(path, data)
        return {"harness": "antigravity", "path": str(path), "status": "REMOVED", "removed": removed}

    # install (idempotent atomic merge preserving yoyo-t3-test-gate and all third-party top-level entries)
    data = _load_json(path) if path.exists() else {}
    changed = data.get(ANTIGRAVITY_HOOK_KEY) != desired
    data[ANTIGRAVITY_HOOK_KEY] = desired
    # Migrate away any legacy reporting-guard entries under data["hooks"] if present.
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for ev_name in list(hooks.keys()):
            if not isinstance(hooks[ev_name], list):
                continue
            kept = [item for item in hooks[ev_name] if not _is_ours(item)]
            if len(kept) != len(hooks[ev_name]):
                changed = True
                if kept:
                    hooks[ev_name] = kept
                else:
                    del hooks[ev_name]
        if not hooks:
            data.pop("hooks", None)
    if not changed and path.exists():
        return {"harness": "antigravity", "path": str(path), "status": "UNCHANGED"}
    _atomic_write_json(path, data)
    return {"harness": "antigravity", "path": str(path), "status": "INSTALLED"}


def _apply_one(harness, path, script_path, mode):
    if harness == "antigravity":
        return _apply_antigravity(path, script_path, mode)
    desired = _desired_entries(harness, script_path)
    if mode == "check":
        if not path.exists():
            return {"harness": harness, "path": str(path), "status": "MISSING"}
        try:
            data = _load_json(path)
        except Exception as exc:
            return {"harness": harness, "path": str(path), "status": "CORRUPT", "error": str(exc)}
        hooks = data.get("hooks")
        if not isinstance(hooks, dict):
            return {"harness": harness, "path": str(path), "status": "MISSING"}
        for ev_name, want_list in desired.items():
            existing = hooks.get(ev_name)
            if not isinstance(existing, list):
                return {"harness": harness, "path": str(path), "status": "MISSING", "event": ev_name}
            for w in want_list:
                if w not in existing:
                    return {"harness": harness, "path": str(path), "status": "MISMATCH", "event": ev_name}
        return {"harness": harness, "path": str(path), "status": "OK"}

    if mode == "uninstall":
        if not path.exists():
            return {"harness": harness, "path": str(path), "status": "SKIPPED"}
        data = _load_json(path)
        hooks = data.get("hooks")
        if not isinstance(hooks, dict):
            return {"harness": harness, "path": str(path), "status": "SKIPPED"}
        removed = 0
        for ev_name in list(hooks.keys()):
            if not isinstance(hooks[ev_name], list):
                continue
            kept = [item for item in hooks[ev_name] if not _is_ours(item)]
            removed += len(hooks[ev_name]) - len(kept)
            if kept:
                hooks[ev_name] = kept
            else:
                del hooks[ev_name]
        if removed == 0:
            return {"harness": harness, "path": str(path), "status": "SKIPPED"}
        _atomic_write_json(path, data)
        return {"harness": harness, "path": str(path), "status": "REMOVED", "removed": removed}

    # install (idempotent atomic merge preserving all third-party & test-gate hooks!)
    data = _load_json(path) if path.exists() else {}
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"hooks field is not an object in {path}")
    changed = False
    for ev_name, want_list in desired.items():
        cur = hooks.get(ev_name)
        if cur is None:
            cur = []
        elif not isinstance(cur, list):
            raise ValueError(f"hooks.{ev_name} is not a list in {path}")
        # Preserve every third-party & test-gate entry; replace any stale reporting-guard entries.
        preserved = [item for item in cur if not _is_ours(item)]
        updated = preserved + list(want_list)
        if updated != cur:
            hooks[ev_name] = updated
            changed = True
    if not changed and path.exists():
        return {"harness": harness, "path": str(path), "status": "UNCHANGED"}
    _atomic_write_json(path, data)
    return {"harness": harness, "path": str(path), "status": "INSTALLED"}


def manage_reporting_hooks(*, harnesses, mode="install", project_root=None, home_dir=None, script_path=None):
    if mode not in ("install", "check", "uninstall"):
        raise ValueError(f"invalid mode: {mode}")
    script = Path(script_path).resolve() if script_path else (ROOT / "scripts" / MARKER).resolve()
    results = []
    for h in harnesses:
        if h not in ("claude", "antigravity", "codex"):
            raise ValueError(f"unknown harness: {h}")
        cfg = _config_path(h, project_root=project_root, home_dir=home_dir)
        results.append(_apply_one(h, cfg, script, mode))
    ok = all(r["status"] in ("OK", "INSTALLED", "REMOVED", "UNCHANGED", "SKIPPED") for r in results)
    return {"ok": ok, "mode": mode, "results": results}
