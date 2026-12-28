"""Which repositories and checkouts the bridge may use, and the short-lived T3 facts of a renderer.

A repository comes in only through the control socket or the sealed Kerrigan state. HTTP uses opaque handles.
"""
from collections import namedtuple
from contextlib import contextmanager
import copy
import hashlib
import hmac
import os
from pathlib import Path
import threading
import time

from communication.contracts import require
from communication.group_store import repo_groups_lock, scan_groups
from crossrepo.host import _read_pages
from inquiry.wire import is_text
from kerrigan import store as hub_store, wire
from kerrigan.inbox import source_of
from retirement import gitfacts
from sidebar import layout, records

from . import Refused, is_busy, paths

FILE, MAX_REPOSITORIES, MAX_CHECKOUTS, MAX_THREADS = "contexts.json", 200, 100, 200
CATALOG_SECONDS, RUN_SECONDS, RECORD_LIMIT = 5 * 60, 60, 2000
ROLES = ((records.LEAD, "lead"), (records.DISPATCHER, "dispatcher"), (records.RETIRED, "dispatcher"))
# A resolved checkout ID.
Checkout = namedtuple("Checkout", "common path threads projects key")


def locate(path):
    """(top folder, common Git directory) of a checkout, or None outside one."""
    require(is_text(path, 4096) and os.path.isabs(path), "not an absolute path")
    if not os.path.isdir(path):
        raise FileNotFoundError(path)
    common = records.common_directory(path)
    top = gitfacts.git(path, "rev-parse", "--show-toplevel", ok=(0, 128))[1].strip("\n") if common else ""
    return (os.path.realpath(top), str(common)) if top else None


def branch_of(path, common):
    try:
        head = (gitfacts.git_directory(path, Path(common)) / "HEAD").read_text().strip()
    except (OSError, ValueError):
        return None
    name = head.removeprefix("ref: refs/heads/")
    return name if name != head and name != ".invalid" else None


class Scope:
    """What the group records say about a thread: its settings scope, its role, and the lead of its group."""

    def __init__(self, thread, repository):
        self.thread, self.role, self.scope, self.link = thread, "none", thread, None
        found = repository.index.of((layout.LOCAL, thread), *(kind for kind, _role in ROLES)) if thread else ()
        # An active lead decides before an old role of the same thread.
        for kind, role in ROLES:
            group = next((item.group for item in found if item.kind == kind), None)
            if group:
                self.role, self.scope = role, group["groupScopeId"]
                self.link = source_of(repository.common, group)["link"]
                return

    def view(self):
        return {"threadId": self.thread, "threadScope": self.scope, "role": self.role}


class Contexts:
    def __init__(self, directory, secret):
        self.directory, self.secret, self.lock = directory, secret, threading.Lock()
        self.facts = {}
        data = paths.read_json(directory, FILE, 16 * 1024 * 1024) or {}
        rows = data.get("repositories") if data.get("schema") == 1 else None
        self.rows = [row for row in rows or [] if self._valid(row)][-MAX_REPOSITORIES:]

    @staticmethod
    def _valid(row):
        return isinstance(row, dict) and is_text(row.get("common"), 4096) and isinstance(row.get("checkouts"), list) \
            and all(isinstance(item, dict) and is_text(item.get("path"), 4096) and isinstance(item.get("threads"), list)
                    and isinstance(item.get("projects"), list) for item in row["checkouts"])

    def handle(self, kind, *names):
        raw = "\0".join((kind, *names)).encode("utf-8", "surrogateescape")
        return hmac.new(self.secret, raw, hashlib.sha256).hexdigest()[:32]

    # ---- registration ----
    def register(self, request):
        try:
            given = self.parse(request)
        except (ValueError, KeyError, TypeError, RecursionError):
            raise Refused("invalid_request", "The project pages or threads are not valid.") from None
        found, skipped = [], []
        for project, thread, title, path in given:
            try:
                place = locate(path)
                reason = None if place else "not_a_checkout"
            except (OSError, ValueError):
                reason = "unreadable"
            if reason:
                skipped.append({"projectId": project, "threadId": thread, "reason": reason})
            else:
                found.append((*place, project, title, thread))
        with self.lock:
            rows = copy.deepcopy(self.rows)
            for item in found:
                self._add(rows, *item)
            rows = rows[-MAX_REPOSITORIES:]
            if found:
                paths.write_json(self.directory, FILE, {"schema": 1, "repositories": rows})
                self.rows = rows
        return {"skipped": skipped, "repositories": [
            {"repositoryId": self.handle("repository", name), "name": wire.repository(name)}
            for name in dict.fromkeys(common for _path, common, *_rest in found)]}

    @staticmethod
    def parse(request):
        """[(project ID or None, thread ID or None, title or None, path)], the projects first."""
        require("projectPages" in request or "threads" in request, "nothing to register")
        rows = _read_pages(request["projectPages"], False) if "projectPages" in request else []
        threads = request.get("threads", [])
        require(isinstance(threads, list) and len(threads) <= MAX_THREADS and len(rows) <= 2000, "too many rows")
        for row in threads:
            require(isinstance(row, dict) and set(row) == {"threadId", "projectId", "checkout"}
                    and is_text(row["threadId"], 200) and is_text(row["checkout"], 4096)
                    and (row["projectId"] is None or is_text(row["projectId"], 200)), "invalid thread")
        return [*((row["id"], None, row["title"], row["workspaceRoot"]) for row in rows),
                *((row["projectId"], row["threadId"], None, row["checkout"]) for row in threads)]

    @staticmethod
    def _add(rows, path, common, project, title, thread):
        row = next((row for row in rows if row["common"] == common), {"common": common, "checkouts": []})
        # The repository and the checkout registered last stand last. The first ones leave when there are too many.
        rows[:] = [other for other in rows if other is not row] + [row]
        places = [item for other in rows for item in other["checkouts"]]
        for item in places:
            # A thread, and a project of a page, belong to the place that was registered last.
            if thread:
                item["threads"] = [name for name in item["threads"] if name != thread]
            else:
                item["projects"] = [known for known in item["projects"] if known["projectId"] != project]
        title = title or next((known["title"] for item in places for known in item["projects"]
                               if known["projectId"] == project), None)
        checkout = next((item for item in row["checkouts"] if item["path"] == path),
                        {"path": path, "projects": [], "threads": []})
        row["checkouts"] = [*(item for item in row["checkouts"] if item is not checkout), checkout][-MAX_CHECKOUTS:]
        if project and all(known["projectId"] != project for known in checkout["projects"]):
            checkout["projects"] = [*checkout["projects"], {"projectId": project, "title": title}][-MAX_THREADS:]
        if thread:
            checkout["threads"] = [*checkout["threads"], thread][-MAX_THREADS:]

    # ---- reading ----
    def _all(self):
        """[(common directory, checkouts)] of the registered repositories and those of the hub, newest first."""
        with self.lock:
            found = {row["common"]: row["checkouts"] for row in reversed(self.rows)}
        try:
            state = hub_store.read()
        except hub_store.Damaged:
            state = None
        for source in _hub_sources(state) if state else ():
            folder, name = os.path.split(source["repository"])
            found.setdefault(source["repository"], [{"path": folder, "projects": [], "threads": []}]
                             if name == ".git" else [])
        return [(common, [Checkout(common, item["path"], item["threads"], item["projects"],
                                   self.handle("checkout", common, item["path"])) for item in items])
                for common, items in found.items()]

    @staticmethod
    def _is_valid(checkout):
        """Whether the folder still is a checkout of this repository. It reads files only."""
        return gitfacts.git_directory(checkout.path, Path(checkout.common)) is not None

    def view(self):
        found = []
        for common, items in self._all():
            checkouts = [{"checkoutId": item.key, "name": Path(item.path).name, "branch": branch_of(item.path, common),
                          "projects": item.projects, "threads": item.threads} for item in filter(self._is_valid, items)]
            found.append({"repositoryId": self.handle("repository", common), "name": wire.repository(common),
                          "status": "ok" if checkouts else "missing", "checkouts": checkouts})
        return found

    def repositories(self):
        """[(repository ID, common directory, a valid checkout or None)]."""
        return [(self.handle("repository", common), common,
                 next((item.path for item in items if self._is_valid(item)), None)) for common, items in self._all()]

    def repository(self, name):
        found = next((row for row in self.repositories() if row[0] == name), None)
        if found is None or found[2] is None:
            raise Refused("unknown_context")
        return found

    def checkout(self, name):
        found = next((item for _common, items in self._all() for item in items if item.key == name), None)
        if found is None or not self._is_valid(found):
            raise Refused("unknown_context")
        return found

    def scope(self, checkout, thread, repository=None):
        """The Scope of a known thread. Every other one is refused."""
        repository = repository or records.load_repository(checkout.path, limit=RECORD_LIMIT)
        scope = Scope(thread, repository)
        if thread and thread not in checkout.threads and scope.role == "none":
            raise Refused("unknown_context", "This thread is not registered for the checkout.")
        return scope

    # ---- facts ----
    def add_facts(self, checkout, thread, catalog, runs):
        now, given = time.monotonic(), {"catalog": None, "runs": None}
        with self.lock:
            self.facts = {key: row for key, row in self.facts.items() if row[1] > now - 3600}
            if catalog is not None:
                self.facts["catalog", checkout.key] = catalog, now + CATALOG_SECONDS
                given["catalog"] = {"expiresInSeconds": CATALOG_SECONDS}
            if runs is not None:
                self.facts["runs", checkout.key, thread] = runs, now + RUN_SECONDS
                given["runs"] = {"expiresInSeconds": RUN_SECONDS}
        return given

    def fact(self, *key):
        """(`ok`, `missing` or `expired`, the value when it is usable)."""
        with self.lock:
            row = self.facts.get(key)
        if row is None:
            return "missing", None
        return ("ok", row[0]) if row[1] > time.monotonic() else ("expired", None)

    def need(self, *key):
        status, value = self.fact(*key)
        if status != "ok":
            raise Refused(f"facts_{status}")
        return value


def _hub_sources(state):
    rows = [row["source"] for kind in (hub_store.ITEMS, hub_store.REPLIES) for row in state[kind]]
    rows += [row["target"] for row in state[hub_store.REQUESTS] if row["target"]]
    return [*rows, *state["identities"].values()]


@contextmanager
def hold_scope(service, checkout, thread, expected):
    """The lock of the project groups around a write that depends on the role of a thread.

    Group creation and binding hold it for their whole duration, so the role cannot change before the write ends."""
    lock = repo_groups_lock(checkout.path)
    try:
        lock.__enter__()
    except (ValueError, OSError) as exc:
        raise Refused("busy" if is_busy(exc) else "records_damaged") from None
    try:
        try:
            scan_groups(checkout.path)
        except (ValueError, OSError):
            raise Refused("records_damaged") from None
        repository = records.load_repository(checkout.path)
        if repository.unreadable:
            raise Refused("records_damaged")
        scope = service.contexts.scope(checkout, thread, repository)
        if scope.role == "dispatcher":
            raise Refused("dispatcher_context", "Settings of this group belong to its lead.", {"link": scope.link})
        if scope.scope != expected:
            raise Refused("scope_changed", data={"scope": scope.view()})
        yield scope
    finally:
        lock.__exit__(None, None, None)
