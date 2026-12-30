"""Saved host results: reads, thread listings, envelopes, inventories and computed coverage.

A file that cannot be used is never an empty result. Loaders raise ValueError and the callers here
count the file as missing evidence.
"""
from pathlib import Path

from communication import host_response
from communication.contracts import decode, require

from . import layout

ROW_FIELDS = ("threadId", "projectId", "title", "status", "settled", "pinned", "group", "latestRunId",
              "waitingForInput", "pendingBackgroundTasks", "relationshipToParent", "archived")
# A title is only shown, so a rename between two listings is not a conflict.
COMPARED_FIELDS = tuple(name for name in ROW_FIELDS if name not in ("title", "group"))


def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def parse(raw):
    try:
        return decode(raw)
    except (ValueError, RecursionError):
        raise ValueError("invalid JSON") from None


def load(path):
    try:
        raw = Path(path).read_bytes()
    except (OSError, ValueError):
        raise ValueError("unreadable file") from None
    return parse(raw)


def project_row(row):
    """Keep the fields of a decoded row that the planner uses."""
    return {name: row[name] for name in ROW_FIELDS}


def parse_row(raw, project=None):
    """A raw row of a page of `project`. A field that proves nothing is null."""
    return project_row(host_response.listing_row(raw, project))


def _stored_row(raw):
    """A row of an envelope. It was decoded before, so an absent field stays unknown."""
    return project_row(host_response.listing_row(raw, stored=True))


def group_id(row):
    return row["group"]["id"] if row["group"] else None


def is_same(a, b):
    """Whether two rows of one thread say the same."""
    return group_id(a) == group_id(b) and all(a[name] == b[name] for name in COMPARED_FIELDS)


def read_thread(path):
    """The `thread` object of a saved read, or None when the file is not a usable read."""
    try:
        data = load(path)
        return host_response.header(data.get("thread") if isinstance(data, dict) else None)
    except ValueError:
        return None


def _is_page(value):
    return isinstance(value, dict) and isinstance(value.get("threads"), list) and "version" not in value


def _rows_of(pages):
    """The rows of raw pages. A plain array of rows is one page that names no project."""
    projects = [host_response.page_project(page) for page in pages]
    return [parse_row(raw, project) for page, project in zip(pages, projects) for raw in page["threads"]]


def _refused(data):
    """Every thread that a file names. The file cannot be used, so nothing may use another row of these threads."""
    pages = [data] if isinstance(data, dict) else data if isinstance(data, list) else []
    rows = [item for page in pages if isinstance(page, dict)
            for item in (page["threads"] if isinstance(page.get("threads"), list) else [page])]
    named = data.get("refusedThreads") if isinstance(data, dict) else None
    found = [row.get("threadId") for row in rows if isinstance(row, dict)]
    return {name for name in [*found, *(named if isinstance(named, list) else ())] if is_text(name)}


def _pages_complete(pages, project, rows):
    totals = [page.get("total") for page in pages]
    return (pages[-1].get("nextCursor", "") is None and type(totals[0]) is int
            and all(type(t) is int and t == totals[0] for t in totals)
            and all(page.get("projectId") in (None, project) for page in pages)
            and len({row["threadId"] for row in rows}) == totals[0])


def make_envelope(raw, environment, project):
    """Turn raw host output into an envelope. Return it with an error text, or None."""
    rows, complete, error, data = [], False, None, None
    try:
        data = parse(raw)
        pages = [data] if _is_page(data) else data
        require(isinstance(pages, list), "unknown listing shape")
        if pages and all(_is_page(page) for page in pages):
            rows = _rows_of(pages)
            complete = _pages_complete(pages, project, rows)
        else:
            rows = _rows_of([{"threads": pages}])
            complete = True
    except ValueError as exc:
        rows, complete, error = [], False, str(exc)
    refused = sorted(_refused(data)) if error else []
    return {"version": 1, "environmentId": environment, "projectId": project,
            "complete": complete and all(row["projectId"] == project for row in rows), "threads": rows,
            **({"refusedThreads": refused} if refused else {})}, error


def parse_envelope(data):
    require(isinstance(data, dict) and type(data.get("version")) is int and data["version"] == 1
            and is_text(data.get("environmentId")) and is_text(data.get("projectId"))
            and isinstance(data.get("complete"), bool) and isinstance(data.get("threads"), list), "invalid envelope")
    refused = data.get("refusedThreads", [])
    # An unusable listing leaves only the names of its threads.
    require(isinstance(refused, list) and all(map(is_text, refused)) and not (refused and data["threads"]),
            "invalid refusedThreads")
    rows = [_stored_row(raw) for raw in data["threads"]]
    complete = data["complete"] and not refused and all(row["projectId"] == data["projectId"] for row in rows)
    return {**data, "threads": rows, "complete": complete}


class Listings:
    """Merged thread rows by (environmentId, threadId). Different rows for one thread are a conflict.

    `refused` has each thread that an unusable file names. No other row can make up for it.
    """

    def __init__(self):
        self.rows = {}
        self.refused = set()
        self.complete = set()
        self.usable = False

    def _merge(self, environment, rows):
        self.usable = True
        for row in rows:
            known = self.rows.setdefault((environment, row["threadId"]), [])
            if not any(is_same(row, other) for other in known):
                known.append(row)

    def _refuse(self, environment, data):
        if is_text(environment):
            self.refused.update((environment, name) for name in _refused(data))

    def add_envelope(self, path):
        try:
            data = load(path)
        except ValueError:
            return
        self._add_envelope(data)

    def _add_envelope(self, raw):
        try:
            data = parse_envelope(raw)
        except ValueError:
            if isinstance(raw, dict):
                self._refuse(raw.get("environmentId"), raw)
            return
        self.refused.update((data["environmentId"], name) for name in data.get("refusedThreads", ()))
        # Without rows it still counts as a listing, so a thread that it does not name gets no call either.
        self._merge(data["environmentId"], data["threads"])
        if data["complete"]:
            self.complete.add((data["environmentId"], data["projectId"]))

    def add(self, path, environment):
        """Add any listing form. An array or a page belongs to `environment`."""
        try:
            data = load(path)
        except ValueError:
            return
        if isinstance(data, dict) and "version" in data:
            self._add_envelope(data)
            return
        pages = [data] if _is_page(data) else data
        try:
            require(isinstance(pages, list), "unknown listing shape")
            rows = _rows_of(pages if pages and all(map(_is_page, pages)) else [{"threads": pages}])
        except ValueError:
            self._refuse(environment, data)
            return
        self._merge(environment, rows)

    def lookup(self, key):
        """Return (row, None) or (None, reason code)."""
        if key in self.refused:
            return None, "listing_conflict"
        if not self.usable:
            return None, "listing_unavailable"
        rows = self.rows.get(key)
        if not rows:
            return None, "thread_not_listed"
        return (rows[0], None) if len(rows) == 1 else (None, "listing_conflict")

    def members(self, environment, group):
        """Every thread with any row in the sidebar group, conflicting ones included. An archived one is no member."""
        return sorted(key for key, rows in self.rows.items() if key[0] == environment
                      and any(group_id(row) == group for row in rows) and not self.is_archived(key))

    def is_archived(self, key):
        row = self.lookup(key)[0]
        return bool(row and row["archived"])

    def shown(self, key):
        return (self.rows.get(key) or [{}])[0]


def _parse_inventory(data):
    require(isinstance(data, dict) and is_text(data.get("environmentId"))
            and isinstance(data.get("complete"), bool) and isinstance(data.get("projects"), list), "invalid inventory")
    for project in data["projects"]:
        require(isinstance(project, dict) and is_text(project.get("id")), "invalid inventory project")
        require(project.get("workspaceRoot") is None or isinstance(project["workspaceRoot"], str),
                "invalid workspaceRoot")
    linked = data.get("linkedEnvironments")
    require(linked is None or isinstance(linked, list) and all(is_text(x) for x in linked),
            "invalid linkedEnvironments")
    return data


def load_inventories(paths):
    """Usable inventories. A lost one shows up in coverage as a missing environment."""
    found = []
    for path in paths:
        try:
            found.append(_parse_inventory(load(path)))
        except ValueError:
            continue
    return found


def workspace_roots(inventories):
    """Folders that this machine can open. A linked environment's paths belong to another machine."""
    roots = [p["workspaceRoot"] for i in inventories if i["environmentId"] == layout.LOCAL
             for p in i["projects"] if is_text(p.get("workspaceRoot"))]
    return list(dict.fromkeys(roots))


def coverage(inventories, listings):
    """Computed, never claimed: every project of this machine and every linked one needs a complete listing."""
    by_environment = {}
    for inventory in inventories:
        by_environment.setdefault(inventory["environmentId"], []).append(inventory)
    expected, missing = {layout.LOCAL, *by_environment}, set()
    for inventory in by_environment.get(layout.LOCAL, ()):
        if inventory.get("linkedEnvironments") is None:
            missing.add((layout.LOCAL, None))
        expected.update(inventory.get("linkedEnvironments") or ())
    # A refused thread can be in any sidebar group.
    missing.update((environment, None) for environment, _thread in listings.refused)
    for environment in expected:
        found = by_environment.get(environment, [])
        # Two inventories of one environment cannot both be the current one.
        if len(found) != 1 or not found[0]["complete"]:
            missing.add((environment, None))
        missing.update((environment, p["id"]) for i in found for p in i["projects"]
                       if (environment, p["id"]) not in listings.complete)
    ordered = sorted(missing, key=lambda x: (x[0] != layout.LOCAL, x[0], x[1] or ""))
    return {"complete": not missing, "missing": [{"environmentId": e, "projectId": p} for e, p in ordered]}
