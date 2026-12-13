"""Content-addressed evidence. One CAS-protected pointer chooses the active version."""
from contextlib import contextmanager
from datetime import date
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from urllib.parse import urlsplit

from .evidence import LIMIT, check, decode, fields, today, validate

HASH = re.compile(r"[a-f0-9]{64}")
TTL_DAYS = 7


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
