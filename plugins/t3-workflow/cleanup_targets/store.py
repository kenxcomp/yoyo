"""The private records of one repository: prompts, selections and operations. A damaged one is never replaced."""
from contextlib import contextmanager
import os
import re

from communication.contracts import digest, require
from communication.group_store import atomic_write_json, ensure_private_dir, read_private_json, wait_flock

DIRECTORY = "t3-cleanup-targets-v1"
PROMPTS, SELECTIONS, ADMISSIONS, OPERATIONS = "prompts", "selections", "admissions", "operations"
FOLDERS = (PROMPTS, SELECTIONS, ADMISSIONS, OPERATIONS)
_NAME = re.compile(r"[a-z0-9-]{1,80}")


class Damaged(ValueError):
    """A record exists and cannot be trusted."""


def _sync(directory):
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _seal(data):
    return digest({key: value for key, value in data.items() if key != "seal"})


class Store:
    def __init__(self, common):
        self.root = common / DIRECTORY

    @contextmanager
    def lock(self, folder):
        """The exclusive lock of a folder. Nobody holds it during a network call or while waiting."""
        for path in (self.root, *(self.root / name for name in FOLDERS)):
            missing = not os.path.lexists(path)
            ensure_private_dir(path, create=missing)
            if missing:
                _sync(path.parent)
        descriptor = os.open(self.root / f"{folder}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "r+") as handle:
            wait_flock(handle, "cleanup targets")
            yield

    def write(self, folder, name, data):
        """Replace one record durably. The caller holds the lock or owns the record."""
        data = {key: value for key, value in data.items() if key != "seal"}
        atomic_write_json(self.root / folder / f"{name}.json", {**data, "seal": _seal(data)})
        _sync(self.root / folder)

    def read(self, folder, name):
        """The record, or None when there is none."""
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            return None
        path = self.root / folder / f"{name}.json"
        try:
            if not os.path.lexists(path):
                return None
            for directory in (self.root, path.parent):
                ensure_private_dir(directory)
            data = read_private_json(path)
            # The seal finds damage. It is no protection against the owner of the account.
            require(isinstance(data, dict) and data.get("version") == 1 and data.get("seal") == _seal(data)
                    and data.get("operationId" if folder == OPERATIONS else "id") == name, "damaged record")
        except (ValueError, OSError, RecursionError) as exc:
            raise Damaged(f"damaged record {folder}/{name}.json") from exc
        return data

    def names(self, folder):
        directory = self.root / folder
        if not os.path.lexists(directory):
            return []
        return [name[:-5] for name in sorted(os.listdir(directory)) if name.endswith(".json")]
