"""The only producer of facts about origin, pull requests and threads, for planning and for execution.

One order of reads serves both sides: `collect` fills a directory, and `load` reads it again. A read can lead to further
ones, so each side asks for them as it goes on.
"""
from dataclasses import dataclass, field
import os
from pathlib import Path

from autonomous import pr_evidence
from communication.contracts import require
from retirement import evidence
from sidebar.layout import LOCAL

from . import remote

GH_LIMIT = 100
GH_FIELDS = "url,state,baseRefName,headRefName,headRefOid,isCrossRepository"
ASKED = "asked.json"
TRIES = 3
OK = "ok"


@dataclass(frozen=True)
class Need:
    """What one command has to know. `threads` are read by name, and `usage` adds every active thread."""
    uses: tuple                         # the commands that a request serves
    branches: tuple = ()
    destination: remote.Destination = None
    origin: bool = False                # whether a saved observation of origin is needed
    threads: tuple = ()
    usage: bool = False


@dataclass
class Facts:
    """The usable answers. Something that is neither here nor in `missing` was asked for in vain."""
    collection: str = None
    missing: list = field(default_factory=list)
    origin: object = None               # remote.Origin, or remote.Unavailable for a failed observation
    pull_requests: dict = field(default_factory=dict)       # branch -> rows that have it as head or as base
    threads: dict = field(default_factory=dict)             # thread ID -> thread, or None for a deleted one
    active: tuple = None                # the IDs of all active threads

    def unknown(self, need):
        """What `need` asks for and nothing here answers, as (kind, subject)."""
        hosted = need.destination and need.destination.hosted
        found = [("pull requests", branch) for branch in need.branches if hosted and branch not in self.pull_requests]
        found += [("thread", name) for name in need.threads if name not in self.threads]
        if need.usage:
            found += [("active threads", "all projects")] if self.active is None else [
                ("thread", name) for name in self.active if name not in self.threads]
        return found


# ---- requests ----
def _origin():
    return "target_origin", "origin", None, None, None


def _gh(kind, destination, branch):
    options = ["--head", branch, "--state", "all"] if kind == "target_pr_head" else ["--base", branch, "--state", "open"]
    return kind, branch, None, None, [
        "gh", "pr", "list", "--repo", f"{destination.host}/{destination.repository}", *options,
        "--limit", str(GH_LIMIT + 1), "--json", GH_FIELDS]


def _pages(destination):
    return "target_pr_pages", destination.repository, "pull_request_list", {"state": "all", "limit": 100}, None


def _pull_request(url):
    call = pr_evidence._read_call(url)
    return "target_pr", url, call["tool"], call["args"], None


def _request(uses, kind, subject, tool, args, argv):
    return evidence._request(kind, LOCAL, subject, tool, args, argv, uses)


# ---- results ----
def _row(data, destination):
    """One pull request with everything that a decision needs."""
    require(isinstance(data, dict), "not a pull request")
    state = str(data.get("state")).lower()
    found = evidence._pull_request({**data, "state": "open" if state == "draft" else state}, destination.hosted)
    cross, home = data.get("isCrossRepository"), data.get("headRepository")
    require(cross is None or isinstance(cross, bool), "invalid isCrossRepository")
    # Only a text that names another repository proves a fork.
    fork = cross is True or isinstance(home, str) and bool(home) and home.lower() != destination.repository
    return {**found, "fork": fork}


def _read_gh(result, request, destination):
    require(isinstance(result, list), "not a list of pull requests")
    if len(result) > GH_LIMIT:
        raise evidence.Unusable("evidence_missing", "the list of pull requests is cut")
    rows, name = [_row(item, destination) for item in result], request["subject"]
    side = "branch" if request["kind"] == "target_pr_head" else "base"
    require(all(row[side] == name for row in rows), "a pull request of another branch")
    return rows


def _read_pages(result, _request_, destination):
    """[(URL, head branch, base branch)] of one complete page chain. Its rows show no head commit."""
    pages, rows, seen = [result] if isinstance(result, dict) else result, [], set()
    require(isinstance(pages, list) and pages, "no page of pull requests")
    for number, page in enumerate(pages, 1):
        require(isinstance(page, dict) and isinstance(page.get("pullRequests"), list)
                and {"nextCursor", "truncated"} <= page.keys() and isinstance(page["truncated"], bool),
                "invalid page of pull requests")
        cursor, is_last = page["nextCursor"], number == len(pages)
        if (cursor is None) != is_last or is_last and page["truncated"] or cursor in seen:
            raise evidence.Unusable("evidence_missing", "the list of pull requests is incomplete")
        require(is_last or isinstance(cursor, str) and cursor.strip(), "invalid cursor")
        seen.add(cursor)
        for row in page["pullRequests"]:
            require(isinstance(row, dict), "invalid pull request")
            key = pr_evidence.identity(row.get("url"))
            require(key is not None and key[:2] == destination.hosted, "a pull request of another repository")
            require(pr_evidence._state(row) and all(isinstance(row.get(name), str) and row[name]
                                                    for name in ("headBranch", "baseBranch")), "invalid pull request")
            rows.append((row["url"], row["headBranch"], row["baseBranch"]))
    return rows


def _read_pull_request(result, request, destination):
    row = _row(result, destination)
    require(pr_evidence.identity(row["url"]) == pr_evidence.identity(request["subject"]), "another pull request")
    return row


def _origin_result(network, main, destination):
    """The JSON form of one observation, also of a failed one."""
    try:
        found = remote.observe(network, main, destination)
    except remote.Unavailable as exc:
        return {"status": exc.code, "detail": str(exc)}
    return {"status": OK, "destination": found.destination, "routing": found.routing, "host": found.host,
            "repository": found.repository, "default": found.default, "tips": found.tips}


def _read_origin(result, _request_, destination):
    require(isinstance(result, dict) and isinstance(result.get("status"), str), "not an observation of origin")
    if result["status"] != OK:
        require(result["status"] in ("remote_unreachable", "remote_destination_ambiguous"), "unknown status")
        return remote.Unavailable(result["status"], str(result.get("detail")))
    found = remote.Origin(**{name: result[name] for name in ("destination", "routing", "host", "repository", "default",
                                                             "tips")})
    require(isinstance(found.default, (str, type(None))) and isinstance(found.tips, dict)
            and all(evidence._SHA.fullmatch(tip) for tip in found.tips.values()), "invalid observation of origin")
    if (found.destination, found.routing) != (destination.digest, destination.routing):
        raise evidence.Unusable("evidence_stale", "origin was configured in another way at that time")
    return found


READERS = {"target_origin": _read_origin, "target_pr_head": _read_gh, "target_pr_base": _read_gh,
           "target_pr_pages": _read_pages, "target_pr": _read_pull_request,
           "thread": evidence._read_thread, "active_children": evidence._read_active_children}


def live_thread(name):
    """(whether the CLI of the host answers now, the thread)."""
    request = evidence._thread((LOCAL, name))
    source = evidence._run(request["argv"])
    try:
        return (True, evidence.usable(evidence._read_thread, source[0], request, None)) if source else (False, None)
    except evidence.Unusable:
        return False, None


# ---- one directory ----
class _Directory:
    """The files of one collection. Without a `producer` nothing is run or written."""

    def __init__(self, directory, need, producer=None):
        self.path, self.need, self.producer = Path(directory), need, producer
        self.collection, self.started, self.asked = None, None, self._asked()
        self.missing, self.written = [], []

    def _asked(self):
        try:
            data = evidence._load(self.path / ASKED)
            return data if isinstance(data, dict) and all(type(count) is int for count in data.values()) else {}
        except evidence.Unusable:
            return {}

    def open(self, thread=None):
        """The usable collection, or a new one when this side may write. `thread` binds it to one thread."""
        try:
            owner = thread or evidence._load(self.path / "collection.json").get("threadId")
            self.collection, self.started = evidence._collection(self.path, owner)
        except (evidence.Unusable, AttributeError):
            if self.producer:
                self.collection = evidence.new_collection(thread or (self.need.threads or ("cleanup-targets",))[0])
                self.started = evidence.parse_time(self.collection["startedAt"])
                evidence._write(self.path / "collection.json", self.collection)

    def _read(self, request):
        if self.collection is None:
            raise evidence.Unusable("evidence_missing", "no usable collection")
        result = evidence.envelope(self.path, request, self.collection, self.started)
        return evidence.usable(READERS[request["kind"]], result, request, self.need.destination)

    def _answer(self, request):
        try:
            return True, self._read(request)
        except evidence.Unusable:
            return False, None

    def _save(self, request, source):
        if source:
            evidence.save_result(self.path, self.collection, request, *source)
            self.written.append(request["id"])

    def _run(self, request):
        """The result of a local read, or None."""
        if request["kind"] == "target_origin":
            return self.producer(), evidence.now()
        return evidence._run(request["argv"]) if request["argv"] else None

    def ask(self, *fields, instead=False):
        """(whether there is a usable answer, the answer). `instead` leaves a failed request to another one."""
        request = _request(self.need.uses, *fields)
        if self.producer:
            self._save(request, evidence._raw(self.path / "raw" / f"{request['id']}.json", self.started))
        is_known, found = self._answer(request)
        if self.producer and (not is_known or isinstance(found, remote.Unavailable)):
            self._save(request, self._run(request))
            is_known, found = self._answer(request)
        if is_known:
            self.asked.pop(request["id"], None)
            return True, found
        if self.producer:
            self.asked[request["id"]] = self.asked.get(request["id"], 0) + 1
        if not instead and self.asked.get(request["id"], 0) < TRIES:
            self.missing.append(request)
        return False, None

    def was_asked(self, *fields):
        return _request(self.need.uses, *fields)["id"] in self.asked

    def close(self):
        if self.producer:
            evidence._write(self.path / ASKED, self.asked)


def _ask_pull_requests(files, facts):
    destination, unknown = files.need.destination, []
    for branch in files.need.branches:
        sides = [_gh(kind, destination, branch) for kind in ("target_pr_head", "target_pr_base")]
        answers = [files.ask(*side, instead=True) for side in sides]
        if all(is_known for is_known, _rows in answers):
            facts.pull_requests[branch] = _merged(rows for _known, rows in answers)
        elif any(files.was_asked(*side) for side in sides):
            unknown.append(branch)
        else:
            files.missing += [_request(files.need.uses, *side) for side, answer in zip(sides, answers) if not answer[0]]
    if not unknown:
        return
    # Without `gh` one complete list of the host replaces the search for each branch.
    is_known, listed = files.ask(*_pages(destination))
    for branch in unknown if is_known else ():
        answers = [files.ask(*_pull_request(url)) for url, *ends in listed if branch in ends]
        if all(read for read, _row_ in answers):
            facts.pull_requests[branch] = _merged([[row] for _known, row in answers])


def _merged(groups):
    """The rows of several lists, each pull request once."""
    return list({row["url"]: row for rows in groups for row in rows}.values())


def _gather(files):
    need, facts = files.need, Facts(files.collection and files.collection["id"])
    if need.origin and need.destination:
        _known, facts.origin = files.ask(*_origin())
    if need.destination and need.destination.hosted:
        _ask_pull_requests(files, facts)
    names = list(need.threads)
    if need.usage:
        call = evidence._active_children(LOCAL)
        is_known, rows = files.ask(call["kind"], call["subject"], call["tool"], call["args"], call["argv"])
        if is_known:
            facts.active = tuple(sorted(rows))
            names += facts.active
    for name in dict.fromkeys(names):
        call = evidence._thread((LOCAL, name))
        is_known, thread = files.ask(call["kind"], name, call["tool"], call["args"], call["argv"])
        if is_known:
            facts.threads[name] = thread
    # Two branches of one pull request need the same read.
    facts.missing = list({request["id"]: request for request in files.missing}.values())
    return facts


def load(directory, need, *, thread=None):
    files = _Directory(directory, need)
    files.open(thread)
    return _gather(files)


def collect(directory, need, network, main, *, thread=None):
    """Run the local reads, take over the results that the caller saved in `raw`, and name what is still missing."""
    path = Path(directory)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    files = _Directory(path, need, lambda: _origin_result(network, main, need.destination))
    files.open(thread)
    facts = _gather(files)
    files.close()
    return {"collection": files.collection, "written": files.written, "missing": facts.missing}


def requests(need):
    """What a first collection asks for, before any answer leads to further reads."""
    return _gather(_Directory(os.devnull, need)).missing
