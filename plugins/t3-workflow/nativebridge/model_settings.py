"""Model assignments, presets and the UI design policy (contract, section 9.5)."""
import profiles
import settings as owner
from communication.contracts import require
from policy import preferences

from . import LOCK_WAIT, Refused
from .contexts import hold_scope
from .operations import Plan, attempt

UI = ("uiDesign", "uiDesignPrompt")


def parse_catalog(value):
    """The models of one `orchestrator_capabilities` result."""
    require(isinstance(value, dict) and isinstance(value.get("providers"), list), "invalid catalog")
    return owner.catalog(value)


def _plain(value):
    """A route or list of routes without the internal name of its effort option."""
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return {name: value.get(name, "") for name in ("provider", "model", "effort")}


def _roles(layer):
    return {role: _plain(value) for role, value in layer.items()}


def _available(role, value, models, blocked):
    if role in blocked:
        return False
    for item in value if isinstance(value, list) else [value]:
        spec = models.get((item["provider"], item["model"]))
        if not owner.supported(spec, role) or role in spec["unauthorizedRoles"] or item["effort"] not in (
                spec["efforts"] or [""]):
            return False
    return True


def _effective(settings, data, base, layers, models):
    """{role: the value that applies, and where it comes from}. It assigns and stores nothing."""
    followed = profiles.active(data, settings.keys)
    blocked = {}
    if models is not None:
        # A followed profile is shown as it applies now, but only a dispatch makes that choice permanent.
        blocked = profiles.resolve(settings, data, layers, display=True)["blocked"]
    order = [("default", owner.DEFAULTS), ("plugin", {role: base["global"][role] for role in base["nativeRoles"]}),
             ("global", layers["global"]), ("plugin", base["project"]),
             *((scope, layers[scope]) for scope in owner.SCOPES[1:])]
    found = {}
    for origin, layer in order:
        for role in owner.DEFAULTS.keys() & layer.keys():
            found[role] = {
                "value": _plain(layer[role]), "origin": origin,
                "managed": origin in followed and role in followed[origin].get("roles", ()),
                "available": None if models is None else _available(role, layer[role], models,
                                                                    blocked.get(origin, ()))}
    return {role: found[role] for role in owner.DEFAULTS}


def _policy(settings):
    try:
        found = preferences.read_preferences(settings.keys)
    except (ValueError, OSError, RecursionError):
        return {"status": "damaged", "revision": None, "layers": {}, "effective": {}}
    return {"status": "ok", "revision": found["revision"], "effective": {name: found["effective"][name] for name in UI},
            "layers": {scope: {name: layer[name] for name in UI if name in layer}
                       for scope, layer in found["layers"].items()}}


def read(service, query):
    checkout = service.contexts.checkout(query["checkoutId"])
    scope = service.contexts.scope(checkout, query.get("threadId"))
    status, models = service.contexts.fact("catalog", checkout.key)
    data = {"scope": scope.view(), "catalogStatus": status, "catalog": [], "layers": {}, "effective": {},
            "presets": {}, "policy": None, "problems": []}
    settings = owner.Settings(checkout.path, scope.scope or "", query.get("taskId", ""), models=models)
    data["policy"] = _policy(settings)
    if data["policy"]["status"] != "ok":
        data["problems"].append({"scope": "policy", "code": "damaged"})
    try:
        saved, base = settings.load(), owner.legacy(settings.repo)
        checked = None if models is None else profiles.checked_catalog(models, saved)
        layers = settings.layers(saved)
        data.update(
            layers={name: _roles(layer) for name, layer in layers.items()},
            effective=_effective(settings, saved, base, dict(layers), checked),
            presets={name: _roles(roles) for name, roles in saved["presets"].items()},
            catalog=[{**{name: spec[name] for name in ("provider", "model", "label", "efforts", "defaultEffort")},
                      "access": spec["access"]} for spec in (checked or {}).values()])
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        return "damaged", data, None
    return "partial" if data["problems"] else "ok", data, owner.digest([saved, base])


# ---- writes ----
def query_of(call):
    return {name: call.target[name] for name in ("checkoutId", "threadId", "taskId") if call.target[name]}


def _change(settings, request, writing):
    try:
        return {"revision": settings.change(request, wait=LOCK_WAIT, start=writing.start(), revision_only=True)}
    except owner.Conflict:
        raise Refused("state_changed") from None


def _save_policy(settings, scope, choice, expected, writing):
    try:
        found = preferences.save_preferences(
            settings.keys, revision=expected, scope=scope, ui_design=choice["mode"], ui_design_prompt=choice["prompt"],
            wait=LOCK_WAIT, start=writing.start())
    except ValueError as exc:
        if "strategy changed" in str(exc):
            raise Refused("state_changed") from None
        raise
    return {"revision": found["revision"]}


def _save_both(settings, call, request, writing):
    """Two stores, each with its own check. A conflict in one part keeps the other."""
    choice, parts, failed = call.params["uiDesign"], {}, None
    for name, run in (("models", lambda: _change(settings, request, writing)),
                      ("uiDesign", lambda: _save_policy(settings, call.params["scope"], choice, choice["expected"],
                                                        writing))):
        state, result, error, data = attempt(run)
        parts[name] = {"state": state, "revision": result and result["revision"], "error": error}
        if error:
            failed = failed or (state, error, data)
    if all(part["error"] for part in parts.values()):
        state, error, data = failed
        if state == "failed":
            raise RuntimeError("no part was saved")
        raise Refused(error["code"], error["message"], data)
    return {"parts": parts}


def plan(service, call):
    target, params = call.target, call.params
    checkout, thread = service.contexts.checkout(target["checkoutId"]), target["threadId"]
    service.contexts.scope(checkout, thread)
    needs_models = call.action in ("save", "preset.save")
    models = service.contexts.need("catalog", checkout.key) if needs_models else None

    def run(writing):
        with hold_scope(service, checkout, thread, target["threadScope"]) as scope:
            settings = owner.Settings(checkout.path, scope.scope or "", target["taskId"] or "",
                                      params.get("scope"), models)
            if call.action == "uiDesign.save":
                return _save_policy(settings, params["scope"], params, call.expected, writing)
            request = {"action": {"save": "save", "preset.save": "preset"}.get(call.action, "delete"),
                       "revision": call.expected, **{name: params[name] for name in ("scope", "roles", "name")
                                                     if name in params}}
            if "uiDesign" in params:
                return _save_both(settings, call, request, writing)
            return _change(settings, request, writing)

    return Plan(run, {"repository": checkout.path, "scope": target["threadScope"], "task": target["taskId"]})


def classify(_service, entry):
    """(state, result, leftovers, offers) from the stored layers and presets."""
    where, params, action = entry["owner"], entry["params"], entry["action"]
    settings = owner.Settings(where["repository"], where["scope"] or "", where["task"] or "", params.get("scope"))
    parts = {}
    if action != "uiDesign.save":
        data = settings.load()
        name, wanted = params.get("name"), _roles(params.get("roles", {}))
        saved = _roles(settings.layers(data)[params["scope"]]) == wanted if action == "save" else (
            name in data["presets"] and _roles(data["presets"][name]) == wanted) if action == "preset.save" else (
                name not in data["presets"])
        parts["models"] = saved, owner.digest([data, owner.legacy(settings.repo)])
    choice = params if action == "uiDesign.save" else params.get("uiDesign")
    if choice:
        found = preferences.read_preferences(settings.keys)
        layers, scope = found["layers"], params["scope"]
        parts["uiDesign"] = layers[scope].get("uiDesign") == choice["mode"] and preferences.is_prompt_saved(
            layers, scope, choice["prompt"]), found["revision"]
    if not any(saved for saved, _revision in parts.values()):
        return "failed", None, [], []
    if len(parts) == 1:
        return "completed", {"revision": next(iter(parts.values()))[1]}, [], []
    # A part without its effect was not saved, and nothing says why.
    return "completed", {"parts": {name: {
        "state": "completed" if saved else "failed", "revision": revision if saved else None,
        "error": None if saved else Refused("internal", "This part was not saved.").error}
        for name, (saved, revision) in parts.items()}}, [], []
