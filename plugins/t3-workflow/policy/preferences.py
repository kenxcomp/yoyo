"""Scoped workflow choices are separate from role overrides and model receipts."""
from contextlib import contextmanager
try:
    import fcntl
except ImportError:
    fcntl = None
import os
from pathlib import Path
import re

from communication.contracts import decode, digest, encode, require
from platform_compat import (
    acquire_file_lock,
    atomic_write_bytes,
    ensure_anchor_dir,
    ensure_private_dir,
    is_symlink_or_reparse_point,
    is_windows,
    open_checked_lock_file,
    read_checked_bytes,
)

SCOPES = ("global", "project", "thread", "task")
TIERS = ("direct", "standard", "deep", "critical")
UI_DESIGN_MODES = ("dual-model", "external-handoff")
MAX_UI_PROMPT_LEN = 1000
KNOWN_LAYER_KEYS = frozenset({"tier", "shadow", "uiDesign", "uiDesignPrompt"})
REQUIRED_TOP_KEYS = frozenset({"v", "metrics", "global_layer", "project", "thread", "task"})
KEY = re.compile("[0-9a-f]{64}")
_UNSET = object()
# The cap is no part of the strategy: it stays out of KNOWN_LAYER_KEYS, and only its own readers validate it.
WIP_CAP = "wipCap"
WIP_DEFAULT, WIP_MAX = 3, 1024


def _anchor():
    return Path.home() / ".config"


def _path():
    return _anchor() / "t3-workflow" / "strategy.json"


def _validate_ui_prompt(value):
    require(isinstance(value, str), "invalid ui design prompt")
    require(len(value) <= MAX_UI_PROMPT_LEN, f"ui design prompt exceeds {MAX_UI_PROMPT_LEN} characters")
    require(not any((ord(c) < 32 and c not in ("\n", "\t")) or ord(c) == 127 for c in value),
            "invalid control character in ui design prompt")


def _validate(layer):
    # Tolerate unknown keys (e.g. written by newer versions or feature branches) while
    # keeping strict validation on all known policy controls.
    require(isinstance(layer, dict) and all(isinstance(k, str) for k in layer), "invalid strategy layer")
    if "tier" in layer:
        require(layer["tier"] in ("auto", *TIERS), "invalid workflow strategy")
    if "shadow" in layer:
        require(type(layer["shadow"]) is bool, "invalid shadow toggle")
    if "uiDesign" in layer:
        require(layer["uiDesign"] in UI_DESIGN_MODES, "invalid ui design mode")
    if "uiDesignPrompt" in layer:
        _validate_ui_prompt(layer["uiDesignPrompt"])


def _known_layer(layer):
    return {k: v for k, v in layer.items() if k in KNOWN_LAYER_KEYS}


def _read_raw():
    """Return the stored bytes, or None without a file. An unsafe path always raises."""
    path = _path()
    if is_windows():
        home = Path.home()
        anchor = _anchor()
        if (is_symlink_or_reparse_point(home) or is_symlink_or_reparse_point(anchor)
                or is_symlink_or_reparse_point(path.parent) or is_symlink_or_reparse_point(path)):
            raise ValueError("unsafe strategy path")
        try:
            return read_checked_bytes(
                path, anchor=anchor, private_leaf=False, allow_missing=True, reject_untrusted_write=True
            )
        except ValueError as exc:
            raise ValueError("unsafe strategy path") from exc
    require(not is_symlink_or_reparse_point(path.parent) and not is_symlink_or_reparse_point(path),
            "unsafe strategy path")
    try:
        return read_checked_bytes(path, anchor=None, private_leaf=False, allow_missing=True)
    except ValueError as exc:
        raise ValueError("unsafe strategy path") from exc


def _parse(raw, *, lenient_metrics=False):
    data = decode(raw)
    if lenient_metrics and isinstance(data, dict) and type(data.get("metrics")) is not bool:
        data["metrics"] = False
    require(isinstance(data, dict) and REQUIRED_TOP_KEYS <= set(data)
            and type(data["v"]) is int and data["v"] == 1 and type(data["metrics"]) is bool,
            "invalid strategy preferences")
    _validate(data["global_layer"])
    for scope in SCOPES[1:]:
        require(isinstance(data[scope], dict), "invalid strategy map")
        for key, layer in data[scope].items():
            require(KEY.fullmatch(key), "invalid scope key")
            _validate(layer)
    return data


def _read(*, lenient_metrics=False):
    raw = _read_raw()
    if raw is None:
        return dict(v=1, metrics=False, global_layer={}, project={}, thread={}, task={})
    return _parse(raw, lenient_metrics=lenient_metrics)


def metrics_enabled():
    if "T3_WORKFLOW_METRICS" in os.environ:
        return os.environ["T3_WORKFLOW_METRICS"] == "1"
    try:
        return _read()["metrics"]
    except (ValueError, OSError, RecursionError):
        return False


def _view(data, keys):
    layers = {"global": _known_layer(data["global_layer"])}
    effective = dict(tier=None, shadow=False, uiDesign="dual-model", uiDesignPrompt="")
    for scope in SCOPES[1:]:
        layers[scope] = _known_layer(data[scope].get(keys.get(scope, ""), {}))
    for layer in layers.values():
        effective.update(layer)
    if effective["tier"] == "auto":
        effective["shadow"] = True
    return dict(revision=digest([keys, data]), layers=layers, metrics=data["metrics"], effective=effective)


def read_preferences(keys):
    return _view(_read(), keys)


def read_launch_preferences(keys):
    """Read the routing choices of a launch. An invalid metrics field only disables collection.

    Every other defect still fails, because a silent default could remove a selected strategy.
    """
    return _view(_read(lenient_metrics=True), keys)


def _write_atomic(path, data):
    atomic_write_bytes(
        path,
        encode(data).encode(),
        mode=0o600,
        private=True,
        anchor=_anchor() if is_windows() else None,
        replace_fn=os.replace,
    )


@contextmanager
def locked_strategy(wait=None):
    """The path of the strategy document under its lock. Read again and write inside of this block.

    wait: seconds until a held lock is reported as busy."""
    path = _path()
    if is_windows():
        try:
            anchor = ensure_anchor_dir(_anchor(), parent_must_not_be_reparse=True)
            ensure_private_dir(path.parent, create=True, anchor=anchor)
        except ValueError as exc:
            raise ValueError("unsafe strategy directory") from exc
        lock_ctx = open_checked_lock_file(
            path.with_suffix(".lock"), write=True, anchor=anchor, private_dir=True, create_dir=False
        )
    else:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(not is_symlink_or_reparse_point(path.parent), "unsafe strategy directory")
        lock_ctx = open_checked_lock_file(
            path.with_suffix(".lock"), write=True, anchor=None, private_dir=False, create_dir=False
        )
    with lock_ctx as lock:
        if wait is None:
            acquire_file_lock(lock, exclusive=True, blocking=True)
        else:
            from communication.group_store import wait_flock
            wait_flock(lock, "strategy", timeout=wait)
        yield path


def _prompt_value(layers, scope, prompt):
    """What a layer stores for a prompt. None means no entry, so the prompt of an outer scope applies."""
    if prompt is None:
        return None
    require(isinstance(prompt, str), "invalid ui design prompt")
    cleaned = prompt.replace("\r\n", "\n").replace("\r", "\n").strip()
    _validate_ui_prompt(cleaned)
    outer = next((layers[level]["uiDesignPrompt"] for level in reversed(SCOPES[:SCOPES.index(scope)])
                  if "uiDesignPrompt" in layers[level]), "")
    # An empty entry is only needed to hide a prompt of an outer scope.
    return cleaned if cleaned or outer else None


def is_prompt_saved(layers, scope, prompt):
    """Whether the layer has exactly the entry, or the missing entry, that saving this prompt leaves.

    A redundant empty entry does not count: it would hide a later prompt of an outer scope."""
    return layers[scope].get("uiDesignPrompt") == _prompt_value(layers, scope, prompt)


def save_preferences(keys, **changes):
    """Store the changes and return the new view. The arguments are those of `change_preferences`."""
    return _view(change_preferences(keys, **changes), keys)


def change_preferences(keys, *, revision, scope, tier=_UNSET, shadow=_UNSET, metrics=_UNSET,
                       ui_design=_UNSET, ui_design_prompt=_UNSET, wait=None, start=None):
    """Store the changes and return the saved document.

    wait: seconds until a held lock is reported as busy. start: called once under the lock, before the write."""
    require(scope in SCOPES and (scope == "global" or KEY.fullmatch(keys.get(scope, ""))),
            "missing scope identity")
    require(metrics is _UNSET or metrics is None or type(metrics) is bool, "invalid collection toggle")
    with locked_strategy(wait) as path:
        data = _read()
        require(_view(data, keys)["revision"] == revision, "strategy changed, reload before saving")
        layer = dict(data["global_layer"] if scope == "global" else data[scope].get(keys[scope], {}))
        if tier is not _UNSET:
            if tier is None:
                layer.pop("tier", None)
            else:
                layer["tier"] = tier
        if shadow is not _UNSET:
            if shadow is None:
                layer.pop("shadow", None)
            else:
                layer["shadow"] = shadow
        if ui_design is not _UNSET:
            if ui_design is None:
                layer.pop("uiDesign", None)
            else:
                layer["uiDesign"] = ui_design
        if ui_design_prompt is not _UNSET:
            prompt = _prompt_value(_view(data, keys)["layers"], scope, ui_design_prompt)
            if prompt is None:
                layer.pop("uiDesignPrompt", None)
            else:
                layer["uiDesignPrompt"] = prompt
        _validate(layer)
        if metrics is not _UNSET and metrics is not None:
            data["metrics"] = metrics
        if scope == "global":
            data["global_layer"] = layer
        elif layer:
            data[scope][keys[scope]] = layer
        else:
            data[scope].pop(keys[scope], None)
        if start:
            start()
        _write_atomic(path, data)
    return data


def _wip_cap(layer):
    value = layer.get(WIP_CAP)
    require(value is None and WIP_CAP not in layer or type(value) is int and 0 <= value <= WIP_MAX, "invalid wip cap")
    return value


def read_wip_limits():
    """(global ceiling, {project key: ceiling}) for an admission. 0 removes a ceiling."""
    data = _read(lenient_metrics=True)
    configured = _wip_cap(data["global_layer"])
    projects = {key: _wip_cap(layer) for key, layer in data["project"].items() if WIP_CAP in layer}
    return WIP_DEFAULT if configured is None else configured, projects


def _wip_view(data, scope, project):
    configured = {"global": _wip_cap(data["global_layer"]), "project": _wip_cap(data["project"].get(project, {}))}
    return {"revision": digest([project, data]), "scope": scope, "configured": configured, "effective": {
        "global": WIP_DEFAULT if configured["global"] is None else configured["global"], "project": configured["project"]}}


def read_wip(scope, project):
    """`project` is a project key, or empty outside of a repository."""
    return _wip_view(_read(lenient_metrics=True), scope, project)


def save_wip(scope, project, value, revision):
    """Store the ceiling of one scope, or remove it with None. Every other field stays as it is."""
    require(scope in ("global", "project") and (scope == "global" or KEY.fullmatch(project)), "missing scope identity")
    require(value is None or type(value) is int and 0 <= value <= WIP_MAX, "invalid wip cap")
    with locked_strategy() as path:
        data = _read()
        require(_wip_view(data, scope, project)["revision"] == revision, "strategy changed, reload before saving")
        layer = data["global_layer"] if scope == "global" else data["project"].setdefault(project, {})
        layer.pop(WIP_CAP, None)
        if value is not None:
            layer[WIP_CAP] = value
        if scope == "project" and not layer:
            del data["project"][project]
        _write_atomic(path, data)
    return _wip_view(data, scope, project)


def copy_scope_layer_if_absent(scope, src_key, dst_key):
    """One-time copy of unbound thread strategy preferences into a new Project Group scope (I-2).

    Best effort: invalid stored content is skipped and left as it is, because it must not block a new group.
    Unsafe paths and I/O errors still raise.
    """
    if scope not in ("thread", "task") or not src_key or not dst_key or src_key == dst_key:
        return False
    require(bool(KEY.fullmatch(src_key) and KEY.fullmatch(dst_key)), "invalid scope key")
    path = _path()
    if is_windows():
        if (is_symlink_or_reparse_point(Path.home()) or is_symlink_or_reparse_point(_anchor())
                or is_symlink_or_reparse_point(path.parent) or is_symlink_or_reparse_point(path)):
            raise ValueError("unsafe strategy path")
        if not path.exists():
            return False
        try:
            anchor = ensure_anchor_dir(_anchor(), parent_must_not_be_reparse=True)
            ensure_private_dir(path.parent, create=False, anchor=anchor)
        except ValueError as exc:
            raise ValueError("unsafe strategy path") from exc
        lock_ctx = open_checked_lock_file(
            path.with_suffix(".lock"), write=True, anchor=anchor, private_dir=True, create_dir=False
        )
    else:
        if is_symlink_or_reparse_point(path.parent) or is_symlink_or_reparse_point(path):
            raise ValueError("unsafe strategy path")
        if not path.exists():
            return False
        lock_ctx = open_checked_lock_file(
            path.with_suffix(".lock"), write=True, anchor=None, private_dir=False, create_dir=False
        )
    with lock_ctx as lock:
        acquire_file_lock(lock, exclusive=True, blocking=True)
        raw = _read_raw()
        if raw is None:
            return False
        try:
            data = _parse(raw)
            encode(data).encode()  # Some decodable values, such as a lone surrogate, cannot be written back.
        except (ValueError, RecursionError):
            return False
        if dst_key in data[scope]:
            return False
        src_layer = data[scope].get(src_key)
        if not src_layer:
            return False
        data[scope][dst_key] = dict(src_layer)
        _write_atomic(path, data)
        return True
