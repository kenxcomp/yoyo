"""The explicit repair of a damaged registry (I-11). It reads no origin record."""
import hashlib
import time

from communication.contracts import encode

from . import failure, storage


def _put_aside(directory):
    for name in (storage.REGISTRY, storage.MIRROR):
        raw = directory.read(name, storage.LIMIT)
        if raw is not None and storage._parse(raw)[0] is None:
            # Named by content, so a repeated repair keeps one copy.
            directory.publish(f"damaged-{hashlib.sha256(raw).hexdigest()[:16]}.json", raw)


def repair(*, accept_loss=False):
    with storage.locked(False) as directory:
        found = storage.read(directory) if directory else storage.Reading(storage.FRESH)
        if found.state == storage.UNSUPPORTED:
            storage.require_usable(found)
        if found.state != storage.DAMAGED:
            return {"outcome": "not_needed", "generation": (found.registry or {}).get("generation")}
        _put_aside(directory)
        if found.mirror is not None:
            storage._publish(directory, storage.REGISTRY, encode(found.mirror).encode())
            storage.write_mark(directory, found.mirror["generation"])
            return {"outcome": "restored", "generation": found.mirror["generation"]}
        if not accept_loss:
            raise failure("wip_registry_lost", "both copies are gone; a running Worker is not counted until its next "
                          "managed step and old tickets are not woken; pass --accept-lost-registry to accept this")
        generation = (found.marked or 0) + 1
        registry = storage.empty(generation, {
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time())), "generation": generation})
        storage.write(directory, registry)
        storage.write_mark(directory, generation)
        return {"outcome": "reset", "generation": generation}
