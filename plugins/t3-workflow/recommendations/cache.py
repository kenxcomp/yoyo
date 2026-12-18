"""Content-addressed evidence. One CAS-protected pointer chooses the active version."""
from contextlib import contextmanager
from datetime import date
import fcntl
import hashlib
from itertools import combinations
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from urllib.parse import urlsplit

from .evidence import GROUPS, LIMIT, check, decode, fields, today, validate

HASH = re.compile(r"[a-f0-9]{64}")
TTL_DAYS = 7
COMPAT_ROLLBACK_FILE = "compat-rollback.json"


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False,
                      ensure_ascii=False).encode("utf-8")


def digest(obj):
    return hashlib.sha256(encode(obj)).hexdigest()


def fingerprint(models):
    # Access changes are evaluated at read time. Never snapshot subscription
    # details or copy unrelated fields from the host catalogue.
    return digest([
        [provider, model, spec.get("version"), spec.get("effortKey"), sorted(spec["efforts"]),
         spec.get("verifiedDefault", ""), sorted(spec["roles"]) if "roles" in spec else None]
        for (provider, model), spec in sorted(models.items())
    ])


def status(record, models):
    if (today() - date.fromisoformat(record["evidence"]["asOf"])).days >= TTL_DAYS:
        return "expired"
    return "ok" if record["catalog"] == fingerprint(models) else "drift"


def checked(version):
    check(isinstance(version, str) and HASH.fullmatch(version), "Invalid cache version")
    return version


def directory():
    parent = Path.home() / ".config/t3-workflow"
    root = parent / "recommendations"
    check(not parent.is_symlink() and not root.is_symlink(), "Unsafe cache path")
    if root.exists():
        info = root.stat()
        check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
              and not info.st_mode & 0o077, "Expected a private cache directory")
    return root


def read(name):
    fd = os.open(directory() / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        check(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
              and not info.st_mode & 0o077, "Expected a private regular file")
        return decode(stream)


def snapshot():
    # A failed pointer replacement can leave a complete but unpublished
    # object. Only a committed index can make an object visible to readers.
    try:
        index = read("active")
    except FileNotFoundError:
        return dict(active="", versions=[])
    fields(index, "active versions")
    current = checked(index["active"])
    published = index["versions"]
    check(isinstance(published, list) and current in published
          and published == sorted(set(checked(v) for v in published)), "Invalid cache index")
    return index


def active():
    return snapshot()["active"]


def versions():
    return snapshot()["versions"]


def load(version):
    record = read(checked(version))
    fields(record, "catalog evidence")
    check(digest(record) == version, "Cache checksum mismatch")
    checked(record["catalog"])
    validate(record["evidence"])
    return record


@contextmanager
def changing(expected):
    root = directory()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(directory() / "lock", os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        index = snapshot()
        check((index["active"] or "none") == expected, "Active version changed, preview again")
        yield root, index


def publish(root, name, value, *, replace=False):
    encoded = encode(value)
    check(len(encoded) <= LIMIT, "Cache entry too large")
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
        try:
            tmp.write(encoded)
            tmp.flush()
            os.fsync(tmp.fileno())
            path = root / name
            if replace:
                os.replace(tmp.name, path)
            else:
                try:
                    os.link(tmp.name, path)
                except FileExistsError:
                    check(load(name) == value, "Conflicting cache entry")
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _case_selectable(case):
    """Static resolvability floor: at least one eligible candidate (or valid distinct-family group) meets threshold (C11)."""
    if case.get("kind") == "leaderboard":
        min_score = case.get("minScore", 0)
        eligible = [
            c for c in (case.get("candidates") or [])
            if any((r.get("score") or 0) >= min_score for r in (c.get("ratings") or []))
        ]
    else:
        min_acc = case.get("minAccepted", 1)
        eligible = [
            c for c in (case.get("candidates") or [])
            if any((t.get("accepted") or 0) >= min_acc for t in (c.get("trials") or []))
        ]
    role = case.get("role")
    if role not in GROUPS:
        return bool(eligible)
    sizes = (3,) if role == "DESIGNERS" else (3, 2)
    for size in sizes:
        for members in combinations(eligible, size):
            if (len({(m.get("family") or "").casefold() for m in members}) == size
                    and len({(m.get("version") or "").casefold() for m in members}) == size):
                return True
    return False


def _record_roles(record):
    return {case["role"] for case in (record.get("evidence", {}).get("cases") or [])}


def _record_selectable_roles_by_problem(record):
    by_problem = {}
    for case in (record.get("evidence", {}).get("cases") or []):
        prob = case.get("problem")
        role = case.get("role")
        if prob and role and _case_selectable(case):
            by_problem.setdefault(prob, set()).add(role)
    return {k: sorted(v) for k, v in sorted(by_problem.items())}


def _is_expired(record):
    return (today() - date.fromisoformat(record["evidence"]["asOf"])).days >= TTL_DAYS


def is_compatible_without(record, removed_role):
    """True only if record has neither removed_role nor newer schema fields (like case.kind) rejected by legacy parsers."""
    if removed_role in _record_roles(record):
        return False
    cases = record.get("evidence", {}).get("cases") or []
    return all(isinstance(case, dict) and "kind" not in case for case in cases)


def read_compat_rollback():
    try:
        data = read(COMPAT_ROLLBACK_FILE)
    except FileNotFoundError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_compat_rollback(root, version):
    publish(root, COMPAT_ROLLBACK_FILE, {"version": 1, "lastCompatibleVersion": checked(version)}, replace=True)


@contextmanager
def locked_cache():
    root = directory()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(directory() / "lock", os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield root, snapshot()


def plan_compatible_restore(removed_role="DISPATCHER", *, models=None):
    """Inspect current cache & compat-rollback.json to determine valid non-expired legacy restore target (I-13, C11)."""
    idx = snapshot()
    all_versions = list(idx.get("versions") or [])
    active_ver = idx.get("active") or ""
    active_catalog = None
    if models is not None:
        active_catalog = fingerprint(models)
    elif active_ver:
        try:
            active_rec = load(active_ver)
            if not _is_expired(active_rec):
                active_catalog = active_rec.get("catalog")
        except (OSError, ValueError, TypeError):
            active_catalog = None
    compatible = []
    valid_non_expired = {}
    for ver in all_versions:
        try:
            rec = load(ver)
        except (OSError, ValueError, TypeError):
            continue
        if is_compatible_without(rec, removed_role):
            compatible.append(ver)
            if not _is_expired(rec):
                valid_non_expired[ver] = rec
    rollback_meta = read_compat_rollback()
    preferred = rollback_meta.get("lastCompatibleVersion")
    target = None
    if preferred and preferred in valid_non_expired:
        target = preferred
    elif valid_non_expired:
        # Pick the most recent asOf non-expired compatible version deterministically.
        target = max(valid_non_expired.keys(),
                     key=lambda v: (valid_non_expired[v]["evidence"]["asOf"], v))
    target_rec = valid_non_expired[target] if target else None
    catalog_drifted = bool(target_rec and active_catalog and target_rec.get("catalog") != active_catalog)
    if target_rec and not catalog_drifted:
        covered_by_problem = _record_selectable_roles_by_problem(target_rec)
        covered = sorted({r for roles in covered_by_problem.values() for r in roles})
    else:
        covered_by_problem = {}
        covered = []
    return {
        "targetVersion": target,
        "compatibleVersions": sorted(compatible),
        "coveredRoles": covered,
        "coveredByProblem": covered_by_problem,
        "catalogDrifted": catalog_drifted,
        "unlinked": target is None,
    }


def commit_compatible_restore_locked(plan):
    """Commit filtered 2-key <cache_dir>/active or unlink it while caller holds cache.lock (I-13)."""
    root = directory()
    target = plan["targetVersion"]
    compatible = sorted(set(plan["compatibleVersions"]))
    active_path = root / "active"
    if target is None:
        if active_path.exists() or active_path.is_symlink():
            check(not active_path.is_symlink(), "Unsafe cache active symlink")
            active_path.unlink(missing_ok=True)
        return {"unlinked": True, "active": "", "compatibleVersions": compatible}
    check(target in compatible, "Restore target missing from compatible versions")
    publish(root, "active", dict(active=target, versions=compatible), replace=True)
    return {"unlinked": False, "active": target, "compatibleVersions": compatible}


def activate(evidence, models, expected, reviewed=None):
    record = dict(catalog=fingerprint(models), evidence=validate(evidence))
    check(status(record, models) == "ok", "Expired evidence")
    for case in evidence["cases"]:
        for item in case["candidates"]:
            check(all(not urlsplit(s["url"]).hostname.endswith(".invalid")
                      for s in item["sources"]), "Synthetic sources cannot be activated")
    version = digest(record)
    if reviewed is not None:
        check(checked(reviewed) == version, "Evidence or catalogue changed, preview again")
    with changing(expected) as (root, index):
        # Record last 14-role compatible version in separate compat-rollback.json (never polluting `active`).
        if not is_compatible_without(record, "DISPATCHER") and index["active"]:
            try:
                prev_rec = load(index["active"])
                if is_compatible_without(prev_rec, "DISPATCHER"):
                    _write_compat_rollback(root, index["active"])
            except (OSError, ValueError, TypeError):
                pass
        elif is_compatible_without(record, "DISPATCHER"):
            _write_compat_rollback(root, version)
        publish(root, version, record)
        published = sorted(set(index["versions"]) | {version})
        publish(root, "active", dict(active=version, versions=published), replace=True)
    return version


def rollback(version, expected):
    with changing(expected) as (root, index):
        check(checked(version) in index["versions"], "Unknown published version")
        load(version)
        publish(root, "active", dict(index, active=version), replace=True)
    return version
