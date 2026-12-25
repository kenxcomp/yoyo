"""Saved host results: reads, thread listings, envelopes, inventories and computed coverage.

A file that cannot be used is never an empty result. Loaders raise ValueError and the callers here
count the file as missing evidence.
"""
from pathlib import Path

from communication.contracts import decode, require

from . import layout

ROW_FIELDS = ("threadId", "projectId", "title", "status", "settled", "pinned", "group", "latestRunId",
              "waitingForInput", "pendingBackgroundTasks", "relationshipToParent")
# A title is only shown, so a rename between two listings is not a conflict.
COMPARED_FIELDS = tuple(name for name in ROW_FIELDS if name not in ("title", "group"))
_TEXT_FIELDS = ("projectId", "title", "status", "latestRunId", "relationshipToParent")
_FLAG_FIELDS = ("settled", "pinned", "waitingForInput")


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


def parse_row(raw):
    """Keep the fields that the planner uses. An absent field becomes null, which proves nothing."""
    require(isinstance(raw, dict) and is_text(raw.get("threadId")), "invalid thread row")
    row = {name: raw.get(name) for name in ROW_FIELDS}
    require(all(row[name] is None or isinstance(row[name], str) for name in _TEXT_FIELDS), "invalid thread row")
    require(all(row[name] is None or isinstance(row[name], bool) for name in _FLAG_FIELDS), "invalid thread row")
    require(row["pendingBackgroundTasks"] is None or isinstance(row["pendingBackgroundTasks"], list),
            "invalid thread row")
    group = row["group"]
    require(group is None or isinstance(group, dict) and is_text(group.get("id")), "invalid thread group")
    return row


def group_id(row):
    return row["group"]["id"] if row["group"] else None


def _same(a, b):
    return group_id(a) == group_id(b) and all(a[name] == b[name] for name in COMPARED_FIELDS)


def read_thread(path):
    """The `thread` object of a saved read, or None when the file is not a usable read."""
    try:
        data = load(path)
    except ValueError:
        return None
    thread = data.get("thread") if isinstance(data, dict) else None
    return thread if isinstance(thread, dict) else None


def _is_page(value):
    return isinstance(value, dict) and isinstance(value.get("threads"), list) and "version" not in value


def _pages_complete(pages, project, rows):
    totals = [page.get("total") for page in pages]
    return (pages[-1].get("nextCursor", "") is None and type(totals[0]) is int
            and all(type(t) is int and t == totals[0] for t in totals)
            and all(page.get("projectId") in (None, project) for page in pages)
            and len({row["threadId"] for row in rows}) == totals[0])


def make_envelope(raw, environment, project):
    """Turn raw host output into an envelope. Return it with an error text, or None."""
    rows, complete, error = [], False, None
    try:
        data = parse(raw)
        pages = [data] if _is_page(data) else data
        require(isinstance(pages, list), "unknown listing shape")
        if pages and all(_is_page(page) for page in pages):
            rows = [parse_row(raw_row) for page in pages for raw_row in page["threads"]]
            complete = _pages_complete(pages, project, rows)
        else:
            rows = [parse_row(raw_row) for raw_row in pages]
            complete = True
    except ValueError as exc:
        rows, complete, error = [], False, str(exc)
    return {"version": 1, "environmentId": environment, "projectId": project,
            "complete": complete and all(row["projectId"] == project for row in rows), "threads": rows}, error


def parse_envelope(data):
    require(isinstance(data, dict) and type(data.get("version")) is int and data["version"] == 1
            and is_text(data.get("environmentId")) and is_text(data.get("projectId"))
            and isinstance(data.get("complete"), bool) and isinstance(data.get("threads"), list), "invalid envelope")
    rows = [parse_row(raw) for raw in data["threads"]]
    complete = data["complete"] and all(row["projectId"] == data["projectId"] for row in rows)
    return {**data, "threads": rows, "complete": complete}


class Listings:
    """Merged thread rows by (environmentId, threadId). Different rows for one thread are a conflict."""

    def __init__(self):
        self.rows = {}
        self.complete = set()
        self.usable = False

    def _merge(self, environment, rows):
        self.usable = True
        for row in rows:
            known = self.rows.setdefault((environment, row["threadId"]), [])
            if not any(_same(row, other) for other in known):
                known.append(row)

    def add_envelope(self, path):
        try:
            data = parse_envelope(load(path))
        except ValueError:
            return
        self._merge(data["environmentId"], data["threads"])
        if data["complete"]:
            self.complete.add((data["environmentId"], data["projectId"]))

    def add(self, path, environment):
        """Add any listing form. An array or a page belongs to `environment`."""
        try:
            data = load(path)
            if isinstance(data, dict) and "version" in data:
                return self.add_envelope(path)
            require(isinstance(data, list) or _is_page(data), "unknown listing shape")
            rows = [parse_row(raw) for raw in (data["threads"] if _is_page(data) else data)]
        except ValueError:
            return None
        return self._merge(environment, rows)

    def lookup(self, key):
        """Return (row, None) or (None, reason code)."""
        if not self.usable:
            return None, "listing_unavailable"
        rows = self.rows.get(key)
        if not rows:
            return None, "thread_not_listed"
        return (rows[0], None) if len(rows) == 1 else (None, "listing_conflict")

    def members(self, environment, group):
        """Every thread with any row in the sidebar group, conflicting ones included."""
        return sorted(key for key, rows in self.rows.items()
                      if key[0] == environment and any(group_id(row) == group for row in rows))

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
    for environment in expected:
        found = by_environment.get(environment, [])
        # Two inventories of one environment cannot both be the current one.
        if len(found) != 1 or not found[0]["complete"]:
            missing.add((environment, None))
        missing.update((environment, p["id"]) for i in found for p in i["projects"]
                       if (environment, p["id"]) not in listings.complete)
    ordered = sorted(missing, key=lambda x: (x[0] != layout.LOCAL, x[0], x[1] or ""))
    return {"complete": not missing, "missing": [{"environmentId": e, "projectId": p} for e, p in ordered]}
