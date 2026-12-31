"""Scoped recommendations are snapshots. Only explicitly followed roles may track newer evidence."""
import copy
import os
from pathlib import Path
import sys

from settings import DEFAULTS, SCOPES, Conflict, SettingsError, digest, normalize, read

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# The legacy handoff helper has no live capabilities. Coordinator model changes
# belong to T3 itself. Neither is ever silently applied by a recommendation.
ASSIGNABLE = DEFAULTS.keys() - {"HANDOFF"}
NATIVE = {"t3-tri-plan": {"DESIGNERS", "JUDGE", "PLAN_COUNCIL", "PLAN_REVIEWER"},
          "t3-cr-loop": {"CR_REVIEWER", "CR_COUNCIL"}}


def identity(spec):
    return digest([spec[k] for k in ("provider", "model", "version", "effortKey", "efforts")])


def checked_catalog(models, data, roles=ASSIGNABLE):
    """Only a user confirmation can fill an unknown. It never overrides a denial."""
    allowed = {}
    for plugin, owned in NATIVE.items():
        if not owned.intersection(roles):
            continue
        var = plugin.upper().replace("-", "_") + "_CONFIG"
        file = Path(os.getenv(var) or Path.home() / ".config" / plugin / "config.json")
        providers = read(file, {}).get("authorizedProviders", [])
        allowed.update({role: providers if isinstance(providers, list) else [] for role in owned})
    result = {}
    confirmed = set(data.get("confirmed", []))
    confirmed_providers = set(data.get("confirmedProviders", []))
    excluded_providers = set(data.get("excludedProviders", []))
    for key, spec in models.items():
        denied = [role for role, providers in allowed.items() if key[0] not in providers]
        auto_detected = spec.get("accessSource") == "t3-provider" and spec.get("access") == "subscribed"
        if auto_detected:
            excluded = key[0] in excluded_providers
            result[key] = dict(spec, unauthorizedRoles=denied, confirmed=not excluded, excluded=excluded)
            if excluded:
                result[key]["access"] = "unsubscribed"
        else:
            # A saved provider exclusion suspends provider-level confirmation until the user restores it;
            # per-model confirmations stay bound to the exact model identity.
            provider_ok = key[0] in confirmed_providers and key[0] not in excluded_providers
            verified = spec.get("access") == "unknown" and (identity(spec) in confirmed or provider_ok)
            result[key] = dict(spec, unauthorizedRoles=denied, confirmed=verified, excluded=False)
            if verified:
                result[key]["access"] = "subscribed"
    return result


def ranking(models, version=None, problem="routine"):
    if not (ROOT / "recommendations/panel.py").is_file():
        return dict(status="missing", version="", versions=[], roles={}, problems=[], problem=problem)
    from recommendations.panel import preview
    result = preview(models, version=version, problem=problem)
    result["comparison"] = digest(result)
    return result


def refresh_status(result, data):
    status = result["status"]
    due = status != "ok"
    enabled = data.get("autoCheck") is True
    return dict(autoCheck=enabled, due=enabled and due, status=status)


def active(data, keys):
    return {scope: data.get("profiles", {}).get(key, {}) for scope, key in
            {"global": "global", **keys}.items() if key}


def preferences(keys):
    if not (ROOT / "policy/preferences.py").is_file():
        return None
    from policy.preferences import read_preferences
    return read_preferences(keys)


def cleanup_view(settings):
    if not (ROOT / "policy/cleanup_preferences.py").is_file():
        return None
    from policy import cleanup_preferences
    return cleanup_preferences.read(settings.git_project_key)


def _projections(settings, data):
    """(policy, cleanup) of one saved document. Both revisions cover the whole document, so a save changes both."""
    from policy import cleanup_preferences, preferences as store
    return store._view(data, settings.keys), cleanup_preferences.view(data, settings.git_project_key)


def read_projections(settings):
    """Build both panel projections from one strategy.json read so revisions always describe the same snapshot."""
    has_policy = (ROOT / "policy/preferences.py").is_file()
    has_cleanup = (ROOT / "policy/cleanup_preferences.py").is_file()
    if not has_policy:
        return None, cleanup_view(settings) if has_cleanup else None
    from policy import preferences as store
    data = store._read()
    policy = store._view(data, settings.keys)
    if not has_cleanup:
        return policy, None
    from policy import cleanup_preferences
    return policy, cleanup_preferences.view(data, settings.git_project_key)


def set_cleanup(settings, request):
    from policy import cleanup_preferences as store
    project, workflow, scope, value = settings.git_project_key, request["profile"], request["scope"], request["value"]
    if workflow not in store.WORKFLOWS or scope not in store.SCOPES:
        raise SettingsError("清理偏好只能保存在全局或当前项目。", "Cleanup preferences belong to Global or Project.")
    if scope == "project" and not project:
        raise SettingsError("此目录不是 Git 仓库，无法保存项目的清理偏好。",
                            "This folder is no Git repository, so it has no cleanup preferences of its own.")
    if value is not None and not store.is_profile(value):
        raise SettingsError("清理偏好格式无效。", "Invalid cleanup preferences.")
    current = store.read(project)
    if current["status"] != "ok":
        raise SettingsError("策略文件已损坏，已保留原文件。", "The strategy file is damaged. The original file is unchanged.")
    try:
        data = store.change(project, workflow, [scope], value, request["cleanupRevision"])
    except ValueError as exc:
        if str(exc) == store.STALE:
            raise Conflict("清理偏好已在别处更改，请刷新后重试。",
                           "Cleanup preferences changed elsewhere. Reload and try again.") from exc
        raise
    policy, cleanup = _projections(settings, data)
    return dict(cleanup=cleanup, policy=policy)


def set_preferences(settings, request):
    from policy.preferences import _UNSET, change_preferences
    keys = settings.keys
    metrics = request["metrics"] if "metrics" in request else _UNSET
    if metrics is not _UNSET and metrics is not None and request["scope"] != "global":
        raise SettingsError("请在全局范围修改统计。", "Change metrics under Global.")
    kwargs = {}
    if "tier" in request:
        kwargs["tier"] = request["tier"]
    if "shadow" in request:
        kwargs["shadow"] = request["shadow"]
    if "metrics" in request:
        kwargs["metrics"] = request["metrics"]
    if "uiDesign" in request:
        kwargs["ui_design"] = request["uiDesign"]
    if "uiDesignPrompt" in request:
        kwargs["ui_design_prompt"] = request["uiDesignPrompt"]
    try:
        data = change_preferences(keys, revision=request["policyRevision"], scope=request["scope"], **kwargs)
    except ValueError as exc:
        if preferences(keys)["revision"] != request["policyRevision"]:
            raise Conflict("策略已更改，请刷新。", "Strategy changed. Reload and retry.") from exc
        msg = str(exc)
        if "ui design prompt exceeds" in msg:
            raise SettingsError("UI 提示词补充过长（最多 1000 个字符）。",
                                "UI prompt note is too long (at most 1000 characters).") from exc
        if "ui design prompt" in msg:
            raise SettingsError("UI 提示词补充包含无效字符。",
                                "UI prompt note contains invalid characters.") from exc
        if "ui design mode" in msg:
            raise SettingsError("UI 设计方式无效。", "Invalid UI design mode.") from exc
        raise
    policy, cleanup = _projections(settings, data)
    return dict(policy, cleanup=cleanup)


def assigned(result, mode):
    if mode not in ("best", "value") or result["status"] != "ok":
        return {}
    picks = {role: entry[mode]["selection"] for role, entry in result["roles"].items()
             if role in ASSIGNABLE and entry[mode]["selection"]}
    if _same_pair(picks.get("UI_A"), picks.get("UI_B")):
        ranking_b = result["roles"].get("UI_B", {}).get(mode, {}).get("ranking", [])
        # Pick the best locally usable alternative (localRank), matching the primary selection order.
        eligible = [item for item in ranking_b
                    if not item.get("reason") and item.get("localRank") and not _same_pair(item, picks["UI_A"])]
        best = min(eligible, key=lambda item: item["localRank"], default=None)
        alt = best and {k: best[k] for k in ("model", "provider", "effortKey", "effort")}
        if alt:
            picks["UI_B"] = alt
        else:
            picks.pop("UI_B", None)
    return picks


def routes(value, models):
    return [identity(models[item["provider"], item["model"]])
            for item in (value if isinstance(value, list) else [value])]


def verified(role, value, models):
    for item in value if isinstance(value, list) else [value]:
        spec = models.get((item["provider"], item["model"]))
        if (not spec or spec["access"] != "subscribed" or role in spec["unauthorizedRoles"]
                or role not in spec.get("roles", ASSIGNABLE) or item["effortKey"] != spec["effortKey"]
                or item["effort"] not in (spec["efforts"] or [""])):
            return False
    return True


def resolve(settings, data, layers, wanted=None, *, display=False):
    """Resolve only winning assignments so a blocked parent cannot suppress a pin."""
    profiles = active(data, settings.keys)
    errors, sources, updates = {}, {}, {}
    pending = set(ASSIGNABLE if wanted is None else wanted)
    models = None
    cache = {}
    active_version = None
    for scope in reversed(SCOPES):
        current = layers[scope]
        profile = profiles.get(scope) or {}
        selected = set(profile.get("roles", [])) & current.keys() & pending
        if not display:
            pending.difference_update(current)
        if not selected:
            continue
        if settings.models is None:
            raise SettingsError("推荐方案需要实时模型目录。", "Recommended profiles require a live catalogue.")
        if models is None:
            models = checked_catalog(settings.models, data, ASSIGNABLE if wanted is None else wanted)
        tracking = selected.intersection(profile["tracking"]) if profile["follow"] else set()
        if tracking:
            problem = profile["problem"]
            if problem not in cache:
                cache[problem] = ranking(models, version=active_version, problem=problem)
                active_version = cache[problem]["version"]
            latest = cache[problem]
            choices = assigned(latest, profile["mode"])
            current = layers[scope] = current.copy()
        for role in selected:
            version = profile["history"][role]
            expected = profile["routes"][role]
            blocked = False
            if role in tracking:
                # Never silently revert to the initial profile on stale evidence.
                # Only a new version may change a verified choice, once per role.
                if latest["status"] != "ok" or role not in choices:
                    blocked = True
                elif latest["version"] != version:
                    version = latest["version"]
                    current[role] = choices[role]
                    expected = routes(current[role], models)
                    updates.setdefault(scope, {})[role] = current[role]
            if blocked or not verified(role, current[role], models) or routes(current[role], models) != expected:
                errors.setdefault(scope, []).append(role)
            sources.setdefault(scope, {})[role] = version
    if errors and not display:
        names = ", ".join(sorted(role for items in errors.values() for role in items))
        raise SettingsError(f"{names} 的推荐不可用，请检查证据、订阅和授权或选择自定义方案。",
                            f"{names} unavailable. Check evidence, plan access and authorization or choose Custom.")
    return dict(profiles=profiles, blocked=errors, versions=sources, updates=updates)


def freeze_updates(settings, data, info):
    """Called under the model-settings lock only for new dispatches."""
    profiles = active(data, settings.keys)
    layers = settings.layers(data)
    for scope, changes in info["updates"].items():
        for role, value in changes.items():
            layers[scope][role] = value
            profiles[scope]["history"][role] = info["versions"][scope][role]
            profiles[scope]["routes"][role] = routes(value, settings.models)


def _scope_profile_key(settings, scope):
    return "global" if scope == "global" else settings.keys.get(scope)


def _simulate_scope_data(settings, data, scope, roles, profile):
    """Build a copy of data with scope's persisted layer and profile replaced, without mutating disk."""
    proposed = copy.deepcopy(data)
    key = _scope_profile_key(settings, scope)
    if profile:
        proposed.setdefault("profiles", {})[key] = copy.deepcopy(profile)
    elif key:
        proposed.get("profiles", {}).pop(key, None)
    if scope == "global":
        proposed["global"] = copy.deepcopy(roles)
    elif roles:
        proposed.setdefault(scope + "s", {})[key] = copy.deepcopy(roles)
    elif key:
        proposed.get(scope + "s", {}).pop(key, None)
    return proposed


def _ui_pair_collides_for_data(settings, proposed_data, start_scope):
    """Single source of truth: verify UI_A != UI_B across raw persisted AND live-resolved layers from start_scope up."""
    raw_layers = {k: dict(v) for k, v in settings.layers(proposed_data).items()}
    start_idx = SCOPES.index(start_scope)

    def _has_collision(layer_map):
        merged = dict(DEFAULTS)
        for idx, level in enumerate(SCOPES):
            merged.update(layer_map[level])
            if idx >= start_idx and _same_pair(merged.get("UI_A"), merged.get("UI_B")):
                return True
        return False

    if _has_collision(raw_layers):
        return True
    resolved_layers = {k: dict(v) for k, v in raw_layers.items()}
    if settings.models is not None:
        resolve(settings, proposed_data, resolved_layers, wanted={"UI_A", "UI_B"}, display=True)
    return _has_collision(resolved_layers)


def _ui_pair_collides(settings, data, scope, incoming=None):
    """Verify UI_A != UI_B if incoming personal roles were applied at scope."""
    if not incoming:
        return _ui_pair_collides_for_data(settings, data, scope)
    raw_layer = dict(settings.layers(data)[scope])
    orig_profile = active(data, settings.keys).get(scope)
    changed = sorted(incoming.keys())
    next_roles, next_profile, _ = _apply_role_patch(raw_layer, orig_profile, changed, incoming, None, {})
    proposed = _simulate_scope_data(settings, data, scope, next_roles, next_profile)
    return _ui_pair_collides_for_data(settings, proposed, scope)


def _apply_role_patch(raw_layer, orig_profile, changed, target_roles, target_profile_meta, target_profile_roles):
    """Symmetric per-role patch operating on raw disk state; returns (next_roles, next_profile, inverse_patch)."""
    changed_list = sorted(set(changed))
    changed_set = set(changed_list)
    inv_roles = {r: raw_layer[r] for r in changed_list if r in raw_layer}
    inv_prof_roles = {}
    if orig_profile:
        orig_roles_set = set(orig_profile.get("roles", []))
        orig_track_set = set(orig_profile.get("tracking", []))
        for r in changed_list:
            if r in orig_roles_set:
                inv_prof_roles[r] = dict(
                    history=orig_profile.get("history", {}).get(r),
                    routes=orig_profile.get("routes", {}).get(r),
                    tracked=r in orig_track_set,
                )
    inv_prof_meta = (dict(mode=orig_profile["mode"], problem=orig_profile["problem"],
                          follow=bool(orig_profile.get("follow")))
                     if orig_profile and inv_prof_roles else None)

    next_roles = dict(raw_layer)
    for r in changed_list:
        if r in target_roles:
            next_roles[r] = target_roles[r]
        else:
            next_roles.pop(r, None)

    r_set = {r for r in (orig_profile.get("roles", []) if orig_profile else []) if r not in changed_set}
    t_set = {r for r in (orig_profile.get("tracking", []) if orig_profile else []) if r not in changed_set}
    hist = {r: v for r, v in (orig_profile.get("history", {}) if orig_profile else {}).items() if r not in changed_set}
    rts = {r: v for r, v in (orig_profile.get("routes", {}) if orig_profile else {}).items() if r not in changed_set}
    for r, meta in (target_profile_roles or {}).items():
        if r not in changed_set:
            continue
        r_set.add(r)
        if meta.get("tracked"):
            t_set.add(r)
        if meta.get("history") is not None:
            hist[r] = meta["history"]
        if meta.get("routes") is not None:
            rts[r] = meta["routes"]

    next_profile = None
    if r_set:
        meta_src = orig_profile or target_profile_meta
        if meta_src:
            next_profile = dict(
                mode=meta_src["mode"],
                problem=meta_src["problem"],
                follow=bool(t_set),
                roles=sorted(r_set),
                tracking=sorted(t_set),
                history=hist,
                routes=rts,
            )

    inverse = dict(
        kind="personal",
        changed=changed_list,
        roles=inv_roles,
        profile_meta=inv_prof_meta,
        profile_roles=inv_prof_roles,
    )
    return next_roles, next_profile, inverse


def _same_pair(a, b):
    return bool(a and b and a["provider"] == b["provider"] and a["model"] == b["model"])


def _guard_ui_diversity(cal, settings, data, scope):
    if not cal or "roles" not in cal:
        return cal
    guarded = copy.deepcopy(cal)
    ui_a = guarded["roles"].get("UI_A")
    ui_b = guarded["roles"].get("UI_B")
    if not ui_a or not ui_b:
        return guarded
    incoming = {}
    if ui_a.get("status") == "ready" and ui_a.get("selection"):
        incoming["UI_A"] = ui_a["selection"]
    if ui_b.get("status") == "ready" and ui_b.get("selection"):
        incoming["UI_B"] = ui_b["selection"]
    if not incoming:
        return guarded
    if _ui_pair_collides(settings, data, scope, incoming):
        if "UI_A" in incoming and "UI_B" in incoming:
            a_ok = not _ui_pair_collides(settings, data, scope, {"UI_A": incoming["UI_A"]})
            b_ok = not _ui_pair_collides(settings, data, scope, {"UI_B": incoming["UI_B"]})
            if a_ok:
                ui_b["selection"] = None
                ui_b["diversityBlocked"] = True
            elif b_ok:
                ui_a["selection"] = None
                ui_a["diversityBlocked"] = True
            else:
                ui_a["selection"] = None
                ui_a["diversityBlocked"] = True
                ui_b["selection"] = None
                ui_b["diversityBlocked"] = True
        elif "UI_A" in incoming:
            ui_a["selection"] = None
            ui_a["diversityBlocked"] = True
        elif "UI_B" in incoming:
            ui_b["selection"] = None
            ui_b["diversityBlocked"] = True
    # Independently evaluate whether each remaining UI slot can be applied solo (e.g. a swap pair needs batch apply).
    for ui_role in ("UI_A", "UI_B"):
        ent = guarded["roles"].get(ui_role)
        if ent and ent.get("status") == "ready" and ent.get("selection"):
            ent["canApplySolo"] = not _ui_pair_collides(settings, data, scope, {ui_role: ent["selection"]})
    return guarded


def personal(settings, data, models, *, refresh=True, strict=False):
    """Best-effort personal comparison rankings matched to the live catalog (single-pass + cached on settings)."""
    if not (ROOT / "observability/comparisons.py").is_file():
        return None
    try:
        project_key = settings.keys.get("project") or None
        cached = getattr(settings, "_personal_raw", None)
        if refresh:
            from observability.comparisons import personal_calibrations
            raw_proj, raw_glob = personal_calibrations(project_key, models, days=90, min_samples=3)
            settings._personal_raw = (project_key, raw_proj, raw_glob)
        elif cached and cached[0] == project_key:
            _, raw_proj, raw_glob = cached
        else:
            return None
        out = {
            "global": _guard_ui_diversity(raw_glob, settings, data, "global"),
            "project": _guard_ui_diversity(raw_proj, settings, data, "project") if project_key else None,
        }
        scoped_src = raw_proj if raw_proj is not None else raw_glob
        for extra in ("thread", "task"):
            if settings.keys.get(extra):
                out[extra] = _guard_ui_diversity(scoped_src, settings, data, extra)
        return out
    except Exception:
        if strict:
            raise
        return None


def _stale_profile_scopes(profiles_map, current):
    """Return scopes whose saved non-following profile predates the active evidence version."""
    if not current or current.get("status") != "ok" or not current.get("version"):
        return []
    active_ver = current["version"]
    stale = []
    for scope, prof in profiles_map.items():
        if not prof or prof.get("mode") not in ("best", "value") or prof.get("follow"):
            continue
        history = prof.get("history") or {}
        if not history or any(ver != active_ver for ver in history.values()):
            stale.append(scope)
    return stale


def panel_state(settings, data, layers, *, include_personal=True, refresh_personal=True):
    import research
    result = resolve(settings, data, layers, display=True)
    models = checked_catalog(settings.models, data)
    current = ranking(models)
    demoted_scopes = _stale_profile_scopes(result["profiles"], current)
    saved_ids = set(data.get("confirmed", []))
    confirmed_providers = set(data.get("confirmedProviders", []))
    excluded_providers = set(data.get("excludedProviders", []))
    policy_proj, cleanup_proj = read_projections(settings)
    result.update(recommendation=current, refresh=refresh_status(current, data),
                  research=research.read_research(data),
                  demotedScopes=demoted_scopes,
                  # Same verdict dispatch uses, so the panel never shows a confirmation dispatch ignores.
                  confirmed=[models[key]["confirmed"] for key in settings.models],
                  # Stored manual confirmations, effective or not, so the panel can always offer revocation.
                  savedConfirmed=[identity(spec) in saved_ids or spec["provider"] in confirmed_providers
                                  for spec in settings.models.values()],
                  confirmedProviders=sorted(confirmed_providers),
                  excludedProviders=sorted(excluded_providers),
                  rollback=[s for s, key in {"global": "global", **settings.keys}.items()
                            if key and key in data.get("previous", {})],
                  policy=policy_proj,
                  cleanup=cleanup_proj,
                  personal=personal(settings, data, models, refresh=refresh_personal) if include_personal else None)
    return result


def modify(settings, data, request):
    action = request["action"]
    if action == "autoCheck":
        if not isinstance(request["enabled"], bool):
            raise ValueError("Invalid automatic check preference")
        data["autoCheck"] = request["enabled"]
        return
    if action == "research":
        import research
        patch = {k: v for k, v in request.items() if k not in ("action", "revision")}
        research.apply_research(data, patch)
        return
    if action == "confirm":
        if not isinstance(request.get("subscribed"), bool):
            raise SettingsError("只能确认未知的订阅状态。", "Only unknown access can be confirmed.")
        confirmations = set(data.get("confirmed", []))
        providers = set(data.get("confirmedProviders", []))
        excluded = set(data.get("excludedProviders", []))
        if request.get("all") is True or not request.get("model"):
            provider = request.get("provider")
            targets = [spec for (pid, _), spec in settings.models.items() if pid == provider]
            if not targets:
                raise SettingsError("未找到该服务商的模型。", "No models found for this provider.")
            mode = request.get("confirmMode", "auto")
            has_auto = any(spec.get("accessSource") == "t3-provider" and spec.get("access") == "subscribed"
                           for spec in targets)
            has_unknown = any(spec["access"] == "unknown" for spec in targets)
            if mode == "exclude":
                if not has_auto:
                    raise SettingsError("该服务商未启用自动识别。", "Provider is not auto-detected.")
                if request["subscribed"]:
                    excluded.discard(provider)
                else:
                    excluded.add(provider)
            elif mode == "manual":
                if request["subscribed"]:
                    if not has_unknown and provider not in providers:
                        raise SettingsError("只能确认未知的订阅状态。", "Only unknown access can be confirmed.")
                    for spec in targets:
                        if spec["access"] == "unknown":
                            confirmations.add(identity(spec))
                    providers.add(provider)
                else:
                    providers.discard(provider)
                    for spec in targets:
                        confirmations.discard(identity(spec))
            else:
                if request["subscribed"]:
                    excluded.discard(provider)
                    changed = 0
                    for spec in targets:
                        if spec["access"] == "unknown":
                            confirmations.add(identity(spec))
                            changed += 1
                    if not changed and not has_auto and provider not in providers:
                        raise SettingsError("只能确认未知的订阅状态。", "Only unknown access can be confirmed.")
                    if changed:
                        providers.add(provider)
                else:
                    providers.discard(provider)
                    if has_auto:
                        excluded.add(provider)
                    for spec in targets:
                        confirmations.discard(identity(spec))
            data["confirmed"] = sorted(confirmations)
            if providers:
                data["confirmedProviders"] = sorted(providers)
            else:
                data.pop("confirmedProviders", None)
            if excluded:
                data["excludedProviders"] = sorted(excluded)
            else:
                data.pop("excludedProviders", None)
            return
        spec = settings.models[request["provider"], request["model"]]
        # A fresh catalogue may know the status now. Still allow revocation
        # so that an old manual confirmation cannot resurface later.
        if request["subscribed"] and spec["access"] != "unknown":
            raise SettingsError("只能确认未知的订阅状态。", "Only unknown access can be confirmed.")
        if request["subscribed"]:
            confirmations.add(identity(spec))
        else:
            if spec["provider"] in providers:
                # Backfill siblings only when the provider confirmation was in effect; an
                # exclusion suspends it, so copying it would re-admit excluded models.
                was_effective = spec["provider"] not in excluded
                providers.discard(spec["provider"])
                for (pid, _), other in (settings.models.items() if was_effective else ()):
                    if pid == spec["provider"] and other is not spec and other["access"] == "unknown":
                        confirmations.add(identity(other))
            confirmations.discard(identity(spec))
        data["confirmed"] = sorted(confirmations)
        if providers:
            data["confirmedProviders"] = sorted(providers)
        else:
            data.pop("confirmedProviders", None)
        return

    scope = request["scope"]
    key = _scope_profile_key(settings, scope)
    if not key:
        raise SettingsError("此范围不可用。", "This scope is unavailable.")
    layers = settings.layers(data)
    raw_layer = dict(layers[scope])
    orig_profile = active(data, settings.keys).get(scope)
    old = orig_profile
    if old:
        prior = resolve(settings, data, layers, display=True)
        old = dict(old, follow=False, tracking=[], history=prior["versions"].get(scope, {}))
        old["routes"] = {role: routes(layers[scope][role], settings.models)
                         if role not in prior["blocked"].get(scope, []) else old["routes"][role]
                         for role in old["roles"]}
    profile = None
    next_previous = None
    keep_previous = False
    if action == "profile":
        checked = checked_catalog(settings.models, data)
        result = ranking(checked, request["version"], request["problem"])
        if not request.get("comparison") or request["comparison"] != result.get("comparison"):
            raise Conflict("推荐证据已更新，请刷新。", "Evidence changed. Reload the preview.")
        mode, follow = request["mode"], request["follow"]
        choices = assigned(result, mode)
        if (not choices or not isinstance(follow, bool) or
                any(not verified(role, value, checked) for role, value in choices.items())):
            raise SettingsError("没有可应用的推荐，请核对订阅与证据。", "Check subscription and evidence.")
        if follow and ranking(checked)["version"] != result["version"]:
            raise Conflict("只能从当前推荐版本开始跟随。", "Follow updates from the current version only.")
        roles = {**layers[scope], **normalize(choices, settings.models)}
        # A partial recommendation must never turn previously protected
        # assignments into unguarded custom overrides.
        history = dict(old["history"]) if old else {}
        identities = dict(old["routes"]) if old else {}
        for role, value in choices.items():
            history[role] = result["version"]
            identities[role] = routes(value, checked)
        profile = dict(mode=mode, problem=result["problem"], follow=follow,
                       roles=sorted(history), tracking=sorted(choices) if follow else [],
                       history=history, routes=identities)
    elif action == "personal":
        incoming = normalize(request["roles"], settings.models)
        if not incoming:
            raise SettingsError("没有可应用的个人实测建议。", "No personal recommendations to apply.")
        checked = checked_catalog(settings.models, data, incoming.keys())
        for role, value in incoming.items():
            if role not in ASSIGNABLE:
                raise SettingsError(f"{role} 不支持个人自动应用。", f"{role} cannot be applied automatically.")
            for item in (value if isinstance(value, list) else [value]):
                spec = checked.get((item["provider"], item["model"]))
                if (not spec or spec.get("access") in ("unauthorized", "temporary")
                        or role in spec.get("unauthorizedRoles", [])
                        or role not in spec.get("roles", ASSIGNABLE)):
                    raise SettingsError(f"{role} 的模型未获当前角色或插件授权，无法应用。",
                                        f"{role} model is unauthorized or unsupported for this role.")
        orig_managed = set(orig_profile.get("roles", [])) if orig_profile else set()
        changed = sorted(r for r, v in incoming.items() if raw_layer.get(r) != v or r in orig_managed)
        if not changed:
            roles = dict(raw_layer)
            profile = orig_profile
            keep_previous = True
        else:
            roles, profile, next_previous = _apply_role_patch(
                raw_layer, orig_profile, changed,
                {r: incoming[r] for r in changed}, None, {},
            )
            # Freeze pre-apply effective choices for profile-managed roles so Scope Undo restores
            # the exact active choice (and stays frozen) without jumping to newer evidence.
            if old:
                for r in changed:
                    if r in orig_managed:
                        next_previous["roles"][r] = layers[scope][r]
                        next_previous["profile_roles"][r] = dict(
                            history=old["history"].get(r),
                            routes=old["routes"].get(r),
                            tracked=False,
                        )
                if next_previous["profile_roles"]:
                    next_previous["profile_meta"] = dict(
                        mode=old["mode"], problem=old["problem"], follow=False,
                    )
    elif action == "rollback":
        previous = data["previous"][key]
        if previous.get("kind") == "personal":
            changed = list(previous.get("changed", []))
            restored = normalize(previous.get("roles", {}), settings.models)
            roles, profile, next_previous = _apply_role_patch(
                raw_layer, orig_profile, changed,
                restored, previous.get("profile_meta"), previous.get("profile_roles") or {},
            )
        else:
            prev_roles = previous["roles"]
            # Preserve untouched entries identical to the current layer so a delisted unrelated model never blocks Undo.
            kept_prev = {r: v for r, v in prev_roles.items() if raw_layer.get(r) == v}
            changed_prev = {r: v for r, v in prev_roles.items() if raw_layer.get(r) != v}
            roles = {**kept_prev, **normalize(changed_prev, settings.models)}
            profile = previous["profile"]
    else:
        roles = normalize(request["roles"], settings.models)
        # The editor posts an entire layer even when only one role changed.
        # Keep unavailable, untouched assignments protected until the user
        # removes or replaces them. Never convert them to manual routes.
        if old:
            blocked = prior["blocked"].get(scope, [])
            retained = [role for role in blocked if roles.get(role) == layers[scope][role]]
            if retained:
                names = ", ".join(sorted(retained))
                raise SettingsError(f"请先恢复订阅、更新证据、重选或移除 {names}。",
                                    f"Restore access, refresh evidence, replace or remove {names} first.")

    # Single write chokepoint: reject any write that introduces or changes UI_A/UI_B into a duplicate pair.
    ui_touched = any(
        roles.get(r) != raw_layer.get(r)
        or (bool(orig_profile and r in orig_profile.get("roles", [])) != bool(profile and r in profile.get("roles", [])))
        for r in ("UI_A", "UI_B")
    )
    if ui_touched:
        proposed = _simulate_scope_data(settings, data, scope, roles, profile)
        if _ui_pair_collides_for_data(settings, proposed, scope):
            raise SettingsError("UI_A 和 UI_B 必须使用两个不同的模型，以保留双模对比。",
                                "UI_A and UI_B must use two distinct models to preserve dual-model comparison.")

    # Freeze the actual previous choices, including followed versions. Undo
    # must restore those choices even if newer evidence has since arrived.
    previous = data.setdefault("previous", {})
    if keep_previous:
        pass
    elif not roles and not profile and action == "save":
        previous.pop(key, None)
    elif next_previous is not None:
        previous[key] = next_previous
    else:
        previous[key] = dict(roles=layers[scope], profile=old)
    if profile:
        data.setdefault("profiles", {})[key] = profile
    else:
        data.get("profiles", {}).pop(key, None)
    if scope == "global":
        data["global"] = roles
    elif roles:
        data[scope + "s"][key] = roles
    else:
        data[scope + "s"].pop(key, None)
