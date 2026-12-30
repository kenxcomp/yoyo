"""Saved T3 host results: project listings, linked environments and thread reads, and the selection of Repo B."""
import os
from pathlib import Path
import subprocess
import time

from communication import host_response
from communication.contracts import require
from sidebar.layout import LOCAL
from sidebar.observations import is_text, load as load_json
from sidebar.records import common_directory, error_text

CLOCK_SKEW = 60


def load(path, name):
    try:
        return load_json(path)
    except ValueError as exc:
        raise ValueError(f"{name}: {exc}") from None


def assignment(value, name):
    key, separator, path = value.partition("=")
    require(separator and key.strip() and path, f"{name} needs KEY=FILE")
    return key, path


# ---- listings ----
def _page_rows(pages):
    """{project ID: row} of a complete page chain, archived and deleted projects included."""
    require(isinstance(pages, list) and pages, "no project page")
    rows, expected, seen = {}, None, set()
    for number, item in enumerate(pages):
        page = item.get("page") if isinstance(item, dict) else None
        require(isinstance(page, dict) and "requestedCursor" in item and "nextCursor" in page
                and isinstance(page.get("projects"), list), "invalid project page")
        require(number == 0 or expected is not None, "a project page after the last one")
        require(type(item["requestedCursor"]) is type(expected) and item["requestedCursor"] == expected,
                "a project page is missing")
        expected = page["nextCursor"]
        require(expected is None or type(expected) in (int, str) and expected not in seen, "invalid or repeated cursor")
        seen.add(expected)
        for row in map(host_response.project, page["projects"]):
            require(rows.setdefault(row["id"], row) == row, f"two different rows for project {row['id']}")
    require(expected is None, "the last project page is missing")
    return rows


def _live(rows, archived):
    return [row for row in rows.values() if (archived or row["archivedAt"] is None) and row["deletedAt"] is None]


def _read_pages(pages, archived):
    return _live(_page_rows(pages), archived)


def _shape(row):
    """What a listing and a read of one project must agree in."""
    return (row["title"], row["workspaceRoot"], row["archivedAt"] is None, row["deletedAt"] is None)


def _add_read(rows, answer):
    """Take the full identity from one answer of `t3_project_read`. An answer without one changes nothing."""
    read = host_response.project(answer)
    name, identity = read["id"], read["repositoryIdentity"]
    require(name in rows, f"project {name} is not in the listing")
    known = rows[name]["repositoryIdentity"] or {}
    require(_shape(read) == _shape(rows[name])
            and (identity is None or identity.get("canonicalKey") == known.get("canonicalKey")),
            f"two different rows for project {name}")
    if host_response.remote_url(read):
        rows[name] = {**rows[name], "repositoryIdentity": identity}


def _is_read(entry):
    return isinstance(entry, dict) and entry.keys() == {"read"}


def projects(path, name, *, archived=False):
    """The live projects of one saved page chain with its `read` entries. `archived` keeps the archived ones too."""
    entries = load(path, name)
    try:
        require(isinstance(entries, list), "no project page")
        rows = _page_rows([entry for entry in entries if not _is_read(entry)])
        for entry in filter(_is_read, entries):
            _add_read(rows, entry["read"])
        return _live(rows, archived)
    except ValueError as exc:
        raise ValueError(f"{name}: {exc}") from None


def environment_links(path):
    """(own environment ID, linked IDs). Without a file both are unknown."""
    if path is None:
        return None, None
    data = load(path, "--environment-links")
    links = data.get("links") if isinstance(data, dict) else None
    require(isinstance(links, list) and is_text(data.get("environmentId"))
            and all(isinstance(row, dict) and is_text(row.get("environmentId")) for row in links),
            "--environment-links: invalid environment links")
    return data["environmentId"], {row["environmentId"] for row in links}


# ---- selection of Repo B ----
def _repository_of(root):
    require(os.path.isabs(root), "not an absolute path")
    return common_directory(root)


def inspect(rows):
    """({project ID: Git common directory or None}, the projects that cannot be read)."""
    found, unchecked = {}, []
    for row in rows:
        try:
            found[row["id"]] = _repository_of(row["workspaceRoot"])
        except (ValueError, OSError, subprocess.SubprocessError):
            unchecked.append({"projectId": row["id"], "workspaceRoot": row["workspaceRoot"]})
    return found, unchecked


def _names(row):
    identity = row["repositoryIdentity"] or {}
    found = [row["title"], os.path.basename(row["workspaceRoot"].rstrip("/")), identity.get("name"),
             identity.get("displayName"), identity.get("canonicalKey"), host_response.remote_url(row)]
    path = host_response.hosted_path(identity.get("canonicalKey")) if host_response.has_reduced_identity(row) else None
    if path:
        # The host takes the display name and the name from the same path.
        found += [path, path.rpartition("/")[2]]
    return {name.casefold() for name in found if isinstance(name, str)}


def _is_open(row, name):
    """Whether only the full identity can show that this row does not match the name.

    A canonical key hides the spelling of the remote: its URL, an escape in its path, and everything when the key has no
    hosted form.
    """
    return (host_response.has_reduced_identity(row) and name.casefold() not in _names(row)
            and (":" in name or "%" in name or name.startswith(("/", ".", "~"))
                 or host_response.hosted_path(row["repositoryIdentity"].get("canonicalKey")) is None))


def _identities_required(found):
    """`found` holds (environmentId, project ID) pairs."""
    return {"outcome": "evidence_required",
            "calls": [{"tool": "t3_project_read", "args": {
                "projectId": project, **({} if environment == LOCAL else {"environmentId": environment})}}
                      for environment, project in found],
            "missing": [{"projectId": project, "reason": "full_identity"} for _environment, project in found]}


def _shown(row):
    return {"projectId": row["id"], "title": row["title"], "workspaceRoot": row["workspaceRoot"]}


def ambiguous(found):
    """`found` holds (environmentId, output row) pairs."""
    return {"outcome": "ambiguous", "candidates": [{**row, "environmentId": environment} for environment, row in sorted(
        found, key=lambda pair: (pair[0] != LOCAL, pair[0], pair[1]["projectId"]))]}


class Selection:
    """The options that select Repo B, with every saved listing checked.

    `repo` is a checkout of Repo A. None means that there is no Repo A. Then the current folder is never looked at.
    """

    def __init__(self, args, repo="."):
        self.args = args
        self.own = None if repo is None else common_directory(repo)
        require(repo is None or self.own is not None, "run this command from a checkout of Repo A")
        self.rows = projects(args.projects, "--projects")
        this_machine, linked = environment_links(args.environment_links)
        self.listings = {}
        for value in args.linked_projects:
            environment, path = assignment(value, "--linked-projects")
            require(environment not in (LOCAL, this_machine, *self.listings), "--linked-projects: repeated or own environment")
            require(linked is None or environment in linked, f"environment {environment} is not linked")
            self.listings[environment] = projects(path, "--linked-projects")
        self.environment = None if args.environment in (None, LOCAL, this_machine) else args.environment
        require(self.environment is None or linked is None or self.environment in linked,
                f"environment {self.environment} is not linked")
        self.unlisted = sorted({*(linked or ()), *filter(None, [self.environment])} - self.listings.keys())

    def _missing(self, unchecked):
        return {"outcome": "not_registered", "unchecked": unchecked, "linkedUnchecked": self.unlisted}

    def _matches(self, row):
        """Whether a row matches by exact ID, exact path text or name. No path is opened."""
        if self.args.name is not None:
            return self.args.name.strip().casefold() in _names(row)
        return self.args.project == row["id"] if self.args.project is not None else self.args.path == row["workspaceRoot"]

    def _linked(self, environments, local=()):
        """The outcome of rows that matched without a look at any disk, or None."""
        found = [(LOCAL, _shown(row)) for row in local]
        found += [(name, _shown(row)) for name in environments for row in self.listings.get(name, ()) if self._matches(row)]
        if len(found) == 1 and self.args.name is None:
            environment, row = found[0]
            return {"outcome": "remote_only", "environmentId": environment, "projectId": row["projectId"],
                    "workspaceRoot": row["workspaceRoot"]}
        return ambiguous(found) if found else None

    def _open(self):
        """The projects in the searched listings that can still match the name."""
        searched = self.listings.items() if self.environment is None else [
            (self.environment, self.listings.get(self.environment, ()))]
        rows = [(LOCAL, row) for row in self.rows if self.environment is None]
        rows += [(environment, row) for environment, listed in searched for row in listed]
        return [(environment, row["id"]) for environment, row in rows if _is_open(row, self.args.name.strip())]

    def resolve(self):
        args = self.args
        unread = self._open() if args.name is not None else []
        if unread:
            return _identities_required(unread)
        if self.environment is not None:
            return self._linked([self.environment]) or self._missing([])
        if args.name is not None:
            return (self._linked(self.listings, [row for row in self.rows if self._matches(row)])
                    or self._missing(inspect(self.rows)[1]))
        chosen = next((row for row in self.rows if row["id"] == args.project), None)
        if args.project is not None and chosen is None:
            return self._linked(self.listings) or self._missing(inspect(self.rows)[1])
        root = chosen["workspaceRoot"] if chosen else os.path.abspath(args.path)
        try:
            repository = _repository_of(root)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            name = f"project {chosen['id']}" if chosen else "the given path"
            raise ValueError(f"{name} at {root} cannot be read: {error_text(exc)}") from None
        if self.own is not None and repository == self.own:
            return {"outcome": "same_repository"}
        exact = [chosen] if chosen else [
            row for row in self.rows if os.path.realpath(row["workspaceRoot"]) == os.path.realpath(root)]
        found, unchecked = inspect(self.rows)
        if repository is None:
            return {"outcome": "not_a_repository", "projectId": exact[0]["id"],
                    "workspaceRoot": exact[0]["workspaceRoot"]} if exact else self._missing(unchecked)
        rows = [row for row in self.rows if found.get(row["id"]) == repository]
        if not rows:
            return self._missing(unchecked)
        main = [row for row in rows if (Path(row["workspaceRoot"]) / ".git").resolve() == repository]
        preferred = exact or main or rows
        project = preferred[0] if len(preferred) == 1 else {}
        return {"outcome": "local", "repository": str(repository), "projectId": project.get("id"),
                "workspaceRoot": project.get("workspaceRoot"), "projects": [_shown(row) for row in rows],
                "unchecked": unchecked}


# ---- thread reads ----
class Reads:
    """The saved `t3_thread_read` results, each used only while it is fresh."""

    def __init__(self, values, limit):
        self.files, self.limit = {}, limit
        for value in values:
            thread, path = assignment(value, "--read")
            require(thread not in self.files, f"--read: two files for thread {thread}")
            self.files[thread] = path

    def missing(self, thread):
        """Why there is no usable file for this thread, or None."""
        if thread not in self.files:
            return "read"
        try:
            age = time.time() - os.stat(self.files[thread]).st_mtime
        except OSError:
            raise ValueError(f"--read: unreadable file for thread {thread}") from None
        return None if -CLOCK_SKEW <= age <= self.limit else "stale"

    def thread(self, thread, *, project=True):
        """The thread, or None when the host said that it does not exist. `project=False` allows one without a project."""
        data = load(self.files[thread], "--read")
        require(isinstance(data, dict), "--read: not a thread read")
        if data.get("_tag") == "OrchestratorMcpFailure" and data.get("code") == "thread_not_found":
            return None
        row = data.get("thread")
        require(isinstance(row, dict) and row.get("threadId") == thread, f"--read: not a read of thread {thread}")
        try:
            host_response.header(row, "settled", "archived", "relationshipToParent")
            require(is_text(row.get("projectId")) or not project and row.get("projectId") is None, "no project")
        except ValueError as exc:
            raise ValueError(f"--read: incomplete read of thread {thread}: {exc}") from None
        return row


def inactive(row):
    """Why this thread takes no work, or None."""
    if row is None:
        return "deleted"
    return next((name for name in ("archived", "settled") if row[name]), None)


def read_call(thread, environment=LOCAL):
    args = {"threadId": thread, **({} if environment == LOCAL else {"environmentId": environment})}
    return {"tool": "t3_thread_read", "args": args}


def evidence_required(missing, environment=LOCAL):
    """`missing` maps thread IDs to a reason."""
    return {"outcome": "evidence_required", "calls": [read_call(thread, environment) for thread in missing],
            "missing": [{"threadId": thread, "reason": reason} for thread, reason in missing.items()]}
