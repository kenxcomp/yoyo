"""Idempotent, crash-resumable role downgrade for legacy rollback (I-13).

Enforces strict lock order: settings.lock -> recommendations/cache.lock.
Tracks progress in ~/.config/t3-workflow/downgrade-state.json (0o600):
  - settingsCleanedTarget: bound to actual restored target ('version:<sha>' or 'unlinked')
  - cacheRestored: bool
Legacy restoration gates on: settingsCleanedTarget == actualRestoredTarget and cacheRestored is True.
"""
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from uuid import uuid4

from settings import Settings, read

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from recommendations import cache as rec_cache


def state_path():
    return Path.home() / ".config/t3-workflow/downgrade-state.json"


def _write_private_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError(f"Unsafe symlink path: {path}")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            os.chmod(tmp_path, 0o600)
            json.dump(payload, tmp, ensure_ascii=False, indent=2, sort_keys=True)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp_path, path)
        finally:
            tmp_path.unlink(missing_ok=True)


def _load_state():
    path = state_path()
    if not path.exists():
        return None
    if path.is_symlink():
        raise ValueError("Unsafe downgrade-state.json symlink")
    return read(path)


def _create_backup(settings_path, cache_root):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:6]
    bdir = Path.home() / ".config/t3-workflow/downgrade-backups" / stamp
    bdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    for src, name in (
        (settings_path, "model-settings.json"),
        (cache_root / "active", "recommendations-active"),
        (cache_root / rec_cache.COMPAT_ROLLBACK_FILE, rec_cache.COMPAT_ROLLBACK_FILE),
    ):
        if src.is_file() and not src.is_symlink():
            dst = bdir / name
            shutil.copy2(src, dst)
            os.chmod(dst, 0o600)
    return str(bdir)


def _runtime_covered_by_problem_mode(data, target_version, models):
    """Exact runtime resolvability check matching profiles.resolve(); without live models, return {} (safe custom conversion, C11)."""
    if not target_version or models is None:
        return {}
    import profiles as prof_mod
    from recommendations import panel as rec_panel

    checked = prof_mod.checked_catalog(models, data)
    try:
        rec = rec_cache.load(target_version)
    except (OSError, ValueError, TypeError):
        return {}
    by_pm = {}
    problems = {c.get("problem") for c in (rec.get("evidence", {}).get("cases") or []) if c.get("problem")}
    for prob in problems:
        rep = rec_panel.report(rec, checked, prob, version=target_version)
        for mode in ("best", "value"):
            by_pm[(prob, mode)] = set(prof_mod.assigned(rep, mode).keys())
    return by_pm


def _effective_covered(problem, mode, covered_roles, covered_by_problem, runtime_by_pm):
    # Only roles verified resolvable against a live catalog stay tracked; offline downgrade converts followed roles to custom (C11).
    if runtime_by_pm is not None:
        return set(runtime_by_pm.get((problem or "routine", mode or "best")) or ())
    return set()


def _strip_role_from_profile(profile, role, target_version, covered_roles, covered_by_problem,
                             layer_roles, runtime_by_pm=None):
    """Strip `role` and convert unresolvable followed roles to custom selections (preserving saved models)."""
    if not isinstance(profile, dict):
        return None
    prof = copy.deepcopy(profile)
    roles = [r for r in (prof.get("roles") or []) if r != role]
    tracking = [r for r in (prof.get("tracking") or []) if r != role]
    history = {k: v for k, v in (prof.get("history") or {}).items() if k != role}
    routes = {k: v for k, v in (prof.get("routes") or {}).items() if k != role}
    if isinstance(prof.get("applied"), dict):
        prof["applied"] = {k: v for k, v in prof["applied"].items() if k != role}
    elif isinstance(prof.get("applied"), list):
        prof["applied"] = [r for r in prof["applied"] if r != role]

    # Check coverage against THIS profile's specific (problem, mode) & live resolvability (C11).
    problem_covered = _effective_covered(
        prof.get("problem"), prof.get("mode"), covered_roles, covered_by_problem, runtime_by_pm
    )
    kept_roles = []
    kept_tracking = []
    for r in roles:
        is_tracked = r in tracking or bool(prof.get("follow"))
        can_resolve = bool(target_version) and (r in problem_covered)
        if is_tracked and not can_resolve:
            # Saved model remains intact in layer_roles[r]; convert to custom selection.
            history.pop(r, None)
            routes.pop(r, None)
            continue
        if not target_version:
            # Without any active compatible snapshot, drop legacy profile tracking to avoid blocked reads.
            history.pop(r, None)
            routes.pop(r, None)
            continue
        kept_roles.append(r)
        if r in tracking and can_resolve:
            kept_tracking.append(r)

    if not kept_roles:
        return None
    prof["roles"] = sorted(kept_roles)
    prof["tracking"] = sorted(kept_tracking)
    prof["follow"] = bool(kept_tracking)
    prof["history"] = {k: v for k, v in history.items() if k in kept_roles}
    prof["routes"] = {k: v for k, v in routes.items() if k in kept_roles}
    return prof


def _strip_role_from_previous(prev_entry, role, target_version, covered_roles, covered_by_problem,
                              runtime_by_pm=None):
    if not isinstance(prev_entry, dict):
        return None
    entry = copy.deepcopy(prev_entry)
    if entry.get("kind") == "personal":
        entry["changed"] = [r for r in (entry.get("changed") or []) if r != role]
        entry["roles"] = {k: v for k, v in (entry.get("roles") or {}).items() if k != role}
        proles = {k: v for k, v in (entry.get("profile_roles") or {}).items() if k != role}
        pmeta = entry.get("profile_meta") if isinstance(entry.get("profile_meta"), dict) else {}
        prob_cov = _effective_covered(
            pmeta.get("problem"), pmeta.get("mode"), covered_roles, covered_by_problem, runtime_by_pm
        )
        if not target_version:
            proles = {}
        else:
            proles = {k: v for k, v in proles.items() if k in prob_cov}
        entry["profile_roles"] = proles
        if not proles:
            entry["profile_meta"] = None
        return entry if entry["changed"] or entry["roles"] else None
    roles = {k: v for k, v in (entry.get("roles") or {}).items() if k != role}
    prof = _strip_role_from_profile(
        entry.get("profile"), role, target_version, covered_roles, covered_by_problem, roles, runtime_by_pm
    )
    entry["roles"] = roles
    entry["profile"] = prof
    return entry


def _scrub_settings_data(data, role, target_version, covered_roles, covered_by_problem=None, models=None):
    cleaned = copy.deepcopy(data)
    runtime_by_pm = _runtime_covered_by_problem_mode(cleaned, target_version, models)
    if isinstance(cleaned.get("global"), dict):
        cleaned["global"].pop(role, None)
    for bucket in ("projects", "threads", "tasks"):
        mapping = cleaned.get(bucket)
        if not isinstance(mapping, dict):
            continue
        for k in list(mapping.keys()):
            if isinstance(mapping[k], dict):
                mapping[k].pop(role, None)
    presets = cleaned.get("presets")
    if isinstance(presets, dict):
        for name, roles in list(presets.items()):
            if isinstance(roles, dict):
                roles.pop(role, None)
    profiles = cleaned.get("profiles")
    if isinstance(profiles, dict):
        for key in list(profiles.keys()):
            layer_roles = (cleaned["global"] if key == "global"
                           else cleaned.get("projects", {}).get(key)
                           or cleaned.get("threads", {}).get(key)
                           or cleaned.get("tasks", {}).get(key) or {})
            updated = _strip_role_from_profile(
                profiles[key], role, target_version, covered_roles, covered_by_problem, layer_roles, runtime_by_pm
            )
            if updated is None:
                profiles.pop(key, None)
            else:
                profiles[key] = updated
    previous = cleaned.get("previous")
    if isinstance(previous, dict):
        for key in list(previous.keys()):
            updated = _strip_role_from_previous(
                previous[key], role, target_version, covered_roles, covered_by_problem, runtime_by_pm
            )
            if updated is None:
                previous.pop(key, None)
            else:
                previous[key] = updated
    return cleaned


def downgrade_role(role="DISPATCHER", *, repo=None, models=None, _after_settings_hook=None):
    """Execute idempotent, crash-resumable downgrade under settings.lock -> cache.lock (I-13, C11)."""
    if role != "DISPATCHER":
        raise ValueError(f"Unsupported downgrade role: {role}")
    settings = Settings(Path(repo or os.getcwd()), scope="global", models=models)
    cache_root = rec_cache.directory()
    raw_prior = _load_state() or {}
    # A finished downgrade (cacheRestored=True) or different role starts a fresh transaction & backup (C2).
    resuming = bool(raw_prior and not raw_prior.get("cacheRestored") and raw_prior.get("role") == role)
    prior_state = raw_prior if resuming else {}
    backup_dir = (prior_state.get("backupDir") if resuming else None) or _create_backup(settings.path, cache_root)

    # Strict lock order: settings.lock (outer) -> recommendations/cache.lock (inner).
    with settings.locked():
        # Live-revalidate target compatible snapshot right before scrubbing & committing.
        plan = rec_cache.plan_compatible_restore(role, models=models)
        target_version = plan["targetVersion"]
        actual_target = f"version:{target_version}" if target_version else "unlinked"
        covered_roles = set(plan["coveredRoles"])
        covered_by_problem = plan.get("coveredByProblem") or {}

        # Always verify current settings under lock and scrub if dirty or target changed (C2/C11).
        data = settings.load()
        cleaned = _scrub_settings_data(data, role, target_version, covered_roles, covered_by_problem, models=models)
        if cleaned != data or prior_state.get("settingsCleanedTarget") != actual_target:
            if cleaned != data:
                settings.write(cleaned)
            mid_state = {
                "version": 1,
                "role": role,
                "backupDir": backup_dir,
                "settingsCleanedTarget": actual_target,
                "cacheRestored": False,
                "targetVersion": target_version or "",
                "compatibleVersions": plan["compatibleVersions"],
                "updatedAt": datetime.now(timezone.utc).isoformat(),
            }
            _write_private_json(state_path(), mid_state)
            prior_state = mid_state

        # Test hook for injecting crashes or snapshot expiry between settings scrub and cache commit.
        if _after_settings_hook is not None:
            _after_settings_hook(prior_state)

        # Acquire cache.lock inside settings.locked() and re-verify target didn't expire mid-step.
        with rec_cache.locked_cache() as (_root, _index):
            live_plan = rec_cache.plan_compatible_restore(role, models=models)
            live_version = live_plan["targetVersion"]
            live_target = f"version:{live_version}" if live_version else "unlinked"
            live_data = settings.load()
            live_cleaned = _scrub_settings_data(
                live_data, role, live_version, set(live_plan["coveredRoles"]),
                live_plan.get("coveredByProblem") or {}, models=models,
            )
            if live_cleaned != live_data or live_target != prior_state.get("settingsCleanedTarget"):
                if live_cleaned != live_data:
                    settings.write(live_cleaned)
                prior_state["settingsCleanedTarget"] = live_target
                prior_state["targetVersion"] = live_version or ""
                _write_private_json(state_path(), prior_state)
            commit = rec_cache.commit_compatible_restore_locked(live_plan)

        final_state = {
            "version": 1,
            "role": role,
            "backupDir": backup_dir,
            "settingsCleanedTarget": live_target,
            "cacheRestored": True,
            "targetVersion": live_version or "",
            "compatibleVersions": commit["compatibleVersions"],
            "activeUnlinked": commit["unlinked"],
            "catalogDrifted": bool(live_plan.get("catalogDrifted")),
            "readyForLegacyRestore": True,
            "updatedAt": datetime.now(timezone.utc).isoformat(),
        }
        _write_private_json(state_path(), final_state)
        return final_state
