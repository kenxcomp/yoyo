"""Confirmations, and the journal that gives each direct write one effect (contract, section 5)."""
from collections import namedtuple
import os
import re
import secrets
import threading
import time

from communication.contracts import digest
from communication.group_store import now_iso

from . import STATUS, Refused, envelope, is_busy, paths, status_of

CONFIRM_SECONDS, MAX_CONFIRMATIONS = 60, 100
MAX_OPERATIONS, KEEP_DAYS, ENTRY_LIMIT = 10000, 30, 4 * 1024 * 1024
FOLDER, INSTANCE = "operations", re.compile(r"[0-9a-f]{32}")
NAME = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
SHOWN = ("operationId", "module", "action", "state", "result", "error", "leftovers", "offers")
FAILED = {"owner_failed": "The owner reported an error and undid its work.",
          "interrupted": "The service ended before the change was recorded."}
# States of an adoption that a later command can still change.
OPEN = ("interrupted", "uncertain")


def instruction(kind, thread=None, link=None, text=None, **completion):
    """What the user does next. Nothing has happened until a record shows the result that `completion` names."""
    return {"instruction": {"kind": kind, "threadId": thread, "link": link, "text": text},
            "completion": completion or None}


# ---- confirmations ----
def _bound(call, expected):
    return digest([call.module, call.action.partition(".")[0], call.target, call.params, expected])


def confirm(lease, call, expected, facts):
    """A confirmation of `expected`. `consume` returns `facts`, what else the user has seen, for a comparison."""
    now = time.monotonic()
    for name, (end, *_rest) in list(lease.confirmations.items()):
        if end <= now or len(lease.confirmations) >= MAX_CONFIRMATIONS:
            lease.confirmations.pop(name, None)
    name = secrets.token_urlsafe(24)
    lease.confirmations[name] = now + CONFIRM_SECONDS, _bound(call, expected), facts
    return {"id": name, "expiresInSeconds": CONFIRM_SECONDS}


def consume(lease, call):
    """Use the confirmation of a call. It works once, also when the call is refused afterwards.

    A call that does not fit leaves it usable."""
    if call.confirmation is None:
        raise Refused("confirmation_required")
    end, bound, facts = lease.confirmations.get(call.confirmation, (0, None, None))
    # Of several fitting calls at the same time, only the one that removes the entry goes on.
    if end <= time.monotonic() or bound != _bound(call, call.expected) or (
            lease.confirmations.pop(call.confirmation, None) is None):
        raise Refused("confirmation_invalid")
    return facts


# ---- the journal ----
# What an adapter prepared. `run(writing)` does the write and returns its result. `owner` is where `classify` finds
# the record later, `resources` are the IDs that the write creates or uses, and `lasting` tells whether the owner's
# record can still change the outcome.
Plan = namedtuple("Plan", "run owner resources keep_others lasting", defaults=({}, None, False))


class Writing:
    """The start checks of one operation."""

    def __init__(self, gate, lease):
        self.gate, self.lease, self.begun = gate, lease, 0

    def start(self, check=None):
        """The callback for one owner write. The owner calls it with all its locks held, before its first effect."""
        def begin():
            if check:
                check()
            self.gate.begin(self.lease)
            self.begun += 1
        return begin

    def end(self):
        for _ in range(self.begun):
            self.gate.done()


def reason_of(exc):
    """The short text of an owner, without the folders of this machine."""
    text = getattr(exc, "en", None) or str(exc.args[0] if isinstance(exc, KeyError) and exc.args else exc)
    return re.sub(r"(?<![\w.])/(?:[^\s/'\",;()]+/)+", "", " ".join(text.split()))[:300]


def attempt(run):
    """(state, result, error, data) of an owner write."""
    try:
        return "completed", run(), None, None
    except Refused as exc:
        return "refused", None, exc.error, exc.data
    except (ValueError, KeyError) as exc:
        refused = Refused("busy" if is_busy(exc) else "owner_refused")
        return "refused", None, refused.error, None if refused.code == "busy" else {"reason": reason_of(exc)}
    except Exception:
        return "failed", None, failure("owner_failed"), None


def failure(code):
    return {"code": code, "message": FAILED[code]}


class Journal:
    def __init__(self, directory, instance, modules):
        self.instance, self.modules, self.lock = instance, modules, threading.Lock()
        self.known, self.cleanups = {}, None
        self.root = paths.open_folder(directory, FOLDER, create=True)
        for name, folder in self._earlier():
            for item in folder.names():
                if folder.modified_ns(item) < (time.time() - KEEP_DAYS * 86400) * 1e9:
                    paths.remove(folder, item)
            if not folder.names():
                os.rmdir(name, dir_fd=self.root.fd)
        self.folder = paths.open_folder(self.root, instance, create=True)

    def _earlier(self):
        """(name, open folder) of every earlier instance."""
        for name in self.root.names():
            folder = paths.open_folder(self.root, name) if INSTANCE.fullmatch(name) and name != self.instance else None
            if folder:
                try:
                    yield name, folder
                finally:
                    paths.close(folder)

    def _find_earlier(self, name):
        if NAME.fullmatch(name):
            for _instance, folder in self._earlier():
                if f"{name}.json" in folder.names():
                    return paths.read_json(folder, f"{name}.json", ENTRY_LIMIT) or {}
        return None

    # ---- a write ----
    def _reserve(self, call):
        """The entry that this operation ID already has, or None when it is new and now taken."""
        name = call.operation
        with self.lock:
            entry = self.known.get(name)
            if entry is None:
                if self._find_earlier(name) is not None:
                    raise Refused("operation_expired")
                if len(self.known) >= MAX_OPERATIONS:
                    raise Refused("capacity", "This service has recorded too many operations. Start it again.")
                self.known[name] = {"operationId": name, "digest": call.digest, "module": call.module,
                                    "action": call.action, "state": "pending"}
            elif entry["digest"] != call.digest:
                raise Refused("operation_conflict")
        return entry

    def perform(self, service, lease, call, module):
        name, writing, saved = call.operation, Writing(service.gate, lease), False
        if self._reserve(call):
            return self.lookup(service, name)
        try:
            with service.work(call.spec.heavy):
                if call.spec.confirmation:
                    call.facts = consume(lease, call)
                plan = module.plan(service, call)
                entry = {**self.known[name], "instanceId": self.instance, "createdAt": now_iso(), "owner": plan.owner,
                         "resources": plan.resources, "params": call.params, "result": None, "error": None}
                if plan.keep_others is not None:
                    entry["keepOthers"] = plan.keep_others
                paths.write_json(self.folder, f"{name}.json", entry)
                self.known[name], saved = entry, True
                state, result, error, data = attempt(lambda: plan.run(writing))
                entry = {**entry, "state": state, "result": result, "error": error, "data": data}
                if state == "failed" or plan.lasting and state != "refused":
                    entry.update(_classified(module, service, entry, running=True))
                self._finish(entry, plan.lasting)
                try:
                    current = module.read(service, module.query_of(call))[1:]
                except Exception:
                    current = None
        except BaseException:
            if not saved:
                # Nothing is recorded, so the ID stays unused.
                with self.lock:
                    del self.known[name]
            raise
        finally:
            # The write counts as running until its result is on disk.
            writing.end()
        return self._answer(service, entry, current)

    def _finish(self, entry, lasting):
        dropped = () if lasting else ("params", "owner")
        entry = {name: value for name, value in entry.items() if name not in dropped}
        # The current state belongs to the first answer and is not kept.
        entry["data"] = {name: value for name, value in (entry["data"] or {}).items() if name != "current"} or None
        self.known[entry["operationId"]] = entry
        try:
            paths.write_json(self.folder, f"{entry['operationId']}.json", entry)
        except OSError:
            pass    # The effect is in the owner's record, which decides after a restart.

    # ---- a lookup ----
    def lookup(self, service, name):
        entry = self.known.get(name)
        ended = entry is None
        if ended:
            entry = self._find_earlier(name)
            if not entry:
                raise Refused("unknown_operation")
        if ended and entry["state"] == "pending" or entry["state"] in OPEN:
            entry = {**entry, **_classified(self.modules[entry["module"]], service, entry)}
        return self._answer(service, entry)

    @staticmethod
    def _answer(service, entry, current=None):
        operation = {**{name: None for name in SHOWN}, "leftovers": [], "offers": [], **{
            name: entry[name] for name in SHOWN if name in entry}}
        state, error, status, revision = entry["state"], operation["error"], 200, None
        data = {"operation": operation, **(entry.get("data") or {})}
        if current:
            data["current"], revision = current
        if state == "refused":
            status, shown = STATUS[error["code"]], status_of(error["code"])
        else:
            shown = {"completed": "ok", "pending": "pending", "failed": "error"}.get(state, "uncertain")
        return status, envelope(service, shown, data=data, revision=revision, error=error)

    # ---- the choice of an adoption ----
    def wants_cleanup(self, backup):
        """Whether the adoption with this backup came through the bridge and asked to remove the other worktrees."""
        def wanted(entry):
            return entry["resources"]["backupId"] if entry and entry.get("keepOthers") is False else None

        if not backup:
            return False
        with self.lock:
            if self.cleanups is None:
                self.cleanups = {wanted(paths.read_json(folder, name, ENTRY_LIMIT))
                                 for _instance, folder in self._earlier() for name in folder.names()} - {None}
            return backup in self.cleanups or backup in {wanted(entry) for entry in self.known.values()}


def _classified(module, service, entry, running=False):
    """The fields of an entry whose end is not recorded, or can still change, read from the owner's record.

    A classification only reads. It starts, repeats and removes nothing."""
    try:
        state, result, leftovers, offers = module.classify(service, entry)
    except Exception:
        if running:
            return {}
        raise Refused("records_damaged", "The record that decides this operation cannot be read.") from None
    error = failure("owner_failed" if entry["state"] == "failed" else "interrupted") if state == "failed" else None
    return {"state": state, "result": result, "error": error, "leftovers": leftovers, "offers": offers}
