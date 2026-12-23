"""Scoped workflow choices are separate from role overrides and model receipts."""
import fcntl
import os
from pathlib import Path
import re
import tempfile

from communication.contracts import decode, digest, encode, require

SCOPES = ("global", "project", "thread", "task")
TIERS = ("direct", "standard", "deep", "critical")
KNOWN_LAYER_KEYS = frozenset({"tier", "shadow"})
REQUIRED_TOP_KEYS = frozenset({"v", "metrics", "global_layer", "project", "thread", "task"})
KEY = re.compile("[0-9a-f]{64}")


def _path():
    return Path.home() / ".config/t3-workflow/strategy.json"


def _validate(layer):
    # Tolerate unknown keys (e.g. written by newer versions or feature branches) while
    # keeping strict validation on all known policy controls.
    require(isinstance(layer, dict) and all(isinstance(k, str) for k in layer), "invalid strategy layer")
    if "tier" in layer:
        require(layer["tier"] in ("auto", *TIERS), "invalid workflow strategy")
    if "shadow" in layer:
        require(type(layer["shadow"]) is bool, "invalid shadow toggle")


def _known_layer(layer):
    return {k: v for k, v in layer.items() if k in KNOWN_LAYER_KEYS}


def _read():
    path = _path()
    require(not path.parent.is_symlink() and not path.is_symlink(), "unsafe strategy path")
    try:
        data = decode(path.read_bytes())
    except FileNotFoundError:
        return dict(v=1, metrics=False, global_layer={}, project={}, thread={}, task={})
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


def metrics_enabled():
    if "T3_WORKFLOW_METRICS" in os.environ:
        return os.environ["T3_WORKFLOW_METRICS"] == "1"
    try:
        return _read()["metrics"]
    except (ValueError, OSError, RecursionError):
        return False


def _view(data, keys):
    layers = {"global": _known_layer(data["global_layer"])}
    effective = dict(tier=None, shadow=False)
    for scope in SCOPES[1:]:
        layers[scope] = _known_layer(data[scope].get(keys.get(scope, ""), {}))
    for layer in layers.values():
        effective.update(layer)
    if effective["tier"] == "auto":
        effective["shadow"] = True
    return dict(revision=digest([keys, data]), layers=layers, metrics=data["metrics"], effective=effective)


def read_preferences(keys):
    return _view(_read(), keys)


def save_preferences(keys, *, revision, scope, tier, shadow, metrics):
    require(scope in SCOPES and (scope == "global" or KEY.fullmatch(keys.get(scope, ""))),
            "missing scope identity")
    require(metrics is None or type(metrics) is bool, "invalid collection toggle")
    updates = {k: v for k, v in dict(tier=tier, shadow=shadow).items() if v is not None}
    _validate(updates)
    path = _path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not path.parent.is_symlink(), "unsafe strategy directory")
    fd = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _read()
        require(_view(data, keys)["revision"] == revision, "strategy changed, reload before saving")
        if metrics is not None:
            data["metrics"] = metrics
        existing = data["global_layer"] if scope == "global" else data[scope].get(keys[scope], {})
        preserved = {k: v for k, v in existing.items() if k not in KNOWN_LAYER_KEYS}
        merged = {**preserved, **updates}
        if scope == "global":
            data["global_layer"] = merged
        elif merged:
            data[scope][keys[scope]] = merged
        else:
            data[scope].pop(keys[scope], None)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            try:
                tmp.write(encode(data).encode())
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    return _view(data, keys)
