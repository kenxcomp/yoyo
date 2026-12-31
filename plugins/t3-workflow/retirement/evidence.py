"""Evidence requests, their strict loading and freshness, and the optional local collection."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

from autonomous.session import has_open_takeover, is_count
from communication import host_response
from communication.contracts import decode, digest, require
from communication.group_store import autonomous_group_paths, read_private_json
from sidebar import layout, observations, records

from . import gitfacts, listings, messages

LIMIT = timedelta(minutes=15)
SKEW = timedelta(seconds=60)
PR_FIELDS = "url,state,baseRefName,headRefName,headRefOid"
ALWAYS = ("preflight", "confirm", "next")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z")
_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_ABSENT = object()
_THREAD_FIELDS = ("archived", "settled", "status", "latestRunId", "activeRunId", "worktreePath", "pendingRequestCount",
                  "runCount")


class Unusable(ValueError):
    """Evidence that proves nothing, with its blocker code."""

    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def now():
    return datetime.now(timezone.utc)


def iso(at):
    return at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{at.microsecond // 1000:03d}Z"


def parse_time(value):
    require(isinstance(value, str) and _TIME.fullmatch(value), "invalid time")
    return datetime.fromisoformat(value.removesuffix("Z") + "+00:00")


def new_collection(thread):
    return {"version": 1, "id": uuid4().hex, "startedAt": iso(now()), "threadId": thread}


# ---- requests ----
def _request(kind, environment, subject, tool, args, argv=None, uses=ALWAYS):
    return {"id": f"{kind}-{digest([kind, environment, subject])[:12]}", "kind": kind, "environmentId": environment,
            "subject": subject, "tool": tool, "args": args, "argv": argv, "for": list(uses)}


def _at(environment, **args):
    return args if environment == layout.LOCAL else {**args, "environmentId": environment}


def _thread(key):
    environment, thread = key
    return _request("thread", environment, thread, "t3_thread_read", _at(environment, threadId=thread),
                    ["t3", "thread", "show", thread, "--json"] if environment == layout.LOCAL else None)


def _messages(key, uses):
    # The largest pages that the host allows, because a cut text is no evidence.
    args = _at(key[0], threadId=key[1], view="messages", limit=100, runLimit=50, maxCharsPerItem=20000)
    return _request("messages", *key, "t3_thread_read", args, uses=uses)


def _pull_requests(place):
    if place.urls:
        for url in place.urls:
            repository = "/".join(url.split("/")[3:5])
            yield _request("pr", layout.LOCAL, url, "pull_request_read",
                           {"repository": repository, "number": int(url.rstrip("/").rsplit("/", 1)[1])},
                           ["gh", "pr", "view", url, "--json", PR_FIELDS])
        return
    for base in place.search_bases:
        yield _request("pr_search", layout.LOCAL, f"{place.branch}...{base}", "pull_request_list",
                       # The host cannot search for a branch. An empty search result would look like "no pull request".
                       {"state": "all", "limit": 100},
                       ["gh", "pr", "list", "--head", place.branch, "--base", base, "--state", "all", "--limit", "100",
                        "--json", PR_FIELDS])


def _listing(environment, subject):
    chosen = {"allProjects": True} if subject == listings.ALL else {"projectId": subject}
    return _request("listing", environment, subject, "t3_thread_list",
                    _at(environment, **chosen, includeSubagents=True, limit=100))


def _active_children(environment):
    # One response is one consistent answer, so it needs the largest page that the host allows.
    return _request("active_children", environment, listings.ALL, "t3_thread_list",
                    _at(environment, allProjects=True, includeSubagents=True, statuses=list(listings.ACTIVE_STATUSES),
                        limit=1000))


def requests(scope, places, subjects, outstanding, summary):
    """Every host fact that the commands need, each once. `summary` is the stored final summary, if it was issued.

    `subjects` has the listings of each environment. They are replaced when the threads were read, see `_listings`.
    """
    own = (layout.LOCAL, scope.thread)
    found = [_request("identity", layout.LOCAL, scope.thread, "t3_thread_list", {"limit": 1}),
             _request("schedules", layout.LOCAL, scope.thread, "list_scheduled_tasks", {})]
    found += [_thread(key) for key in sorted(scope.owned_keys)]
    found += [_listing(environment, subject) for environment in sorted(subjects) for subject in subjects[environment]]
    found += [_active_children(environment) for environment in sorted(subjects)]
    for key in sorted(places):
        found += [row for row in _pull_requests(places[key]) if row not in found]
    step = outstanding["step"] if outstanding else None
    found.append(_messages(own, ("confirm", "next") if summary else ("confirm",)))
    if step == "send-cleanup":
        found.append(_messages((outstanding["environmentId"], outstanding["threadId"]), ("next",)))
    return found


def _listings(wanted, results):
    """The listing requests that fit the threads just read. `collect` and `load` share it, so both ask for the same."""
    guess, reads = {}, {}
    for request in wanted:
        environment, subject = request["environmentId"], request["subject"]
        if request["kind"] == "listing":
            guess.setdefault(environment, []).append(subject)
        elif request["kind"] == "thread":
            reads.setdefault(environment, []).append(results.get(("thread", environment, subject), ...))
    return [_listing(environment, subject) for environment, subjects in guess.items()
            for subject in listings.living(subjects, reads.get(environment, []))]


def _key(request):
    return request["kind"], request["environmentId"], request["subject"]


# ---- results ----
def _field(data, name, ok):
    value = data.get(name, _ABSENT)
    if value is _ABSENT:
        raise Unusable("evidence_missing", f"the field {name} is absent")
    require(ok(value), f"invalid {name}")
    return value


def _is(*types):
    return lambda value: type(value) in types


def _read_identity(result, request, _origin):
    require(isinstance(result, dict), "not a listing page")
    return _field(result, "currentThreadId", observations.is_text)


def _read_thread(result, request, _origin):
    """The thread, or None for one that the host has deleted."""
    require(isinstance(result, dict), "not a thread read")
    if result.get("_tag") == "OrchestratorMcpFailure" and result.get("code") == "thread_not_found":
        return None
    thread = _field(result, "thread", _is(dict))
    require(_field(thread, "threadId", _is(str)) == request["subject"], "the read shows another thread")
    try:
        host_response.header(thread, *_THREAD_FIELDS)
    except host_response.Missing as exc:
        raise Unusable("evidence_missing", str(exc)) from None
    # The number may be ahead of `runCount`: the host does not count every run that it numbered.
    if thread["latestRunId"] is not None and messages.ordinal(thread["latestRunId"]) is None:
        raise Unusable("evidence_missing", "the last run has no readable number")
    return thread


def _read_listing(result, request, _origin):
    return listings.read(result, request["subject"])


def _read_active_children(result, _request, _origin):
    return listings.read_active(result)


class Schedules(dict):
    """The bound thread of each listed schedule, with the titles beside them. No title names no session."""

    def __init__(self):
        super().__init__()
        self.titles = {}


def _read_schedules(result, request, _origin):
    require(isinstance(result, dict), "not a schedule list")
    found = Schedules()
    for task in _field(result, "tasks", _is(list)):
        require(isinstance(task, dict), "invalid schedule")
        name = _field(task, "scheduledTaskId", observations.is_text)
        require(name not in found, "a schedule is listed twice")
        found[name] = _field(task, "boundThreadId", _is(str, type(None)))
        found.titles[name] = task["title"] if isinstance(task.get("title"), str) else ""
    return found


def _either(data, *names):
    return _field(data, next((name for name in names if name in data), names[0]), observations.is_text)


def _pull_request(data, origin):
    require(isinstance(data, dict), "not a pull request")
    found = {"url": _field(data, "url", observations.is_text),
             "state": _field(data, "state", _is(str)).lower(), "base": _either(data, "baseRefName", "baseBranch"),
             "branch": _either(data, "headRefName", "headBranch"), "head": _either(data, "headRefOid", "headSha")}
    require(found["state"] in ("open", "closed", "merged"), "unknown pull request state")
    require(_SHA.fullmatch(found["head"]), "invalid head commit")
    require(gitfacts.hosted_repository(found["url"]) == origin, "a pull request of another repository")
    named = data.get("repository")
    require(named is None or isinstance(named, str) and named.lower() == origin[1], "a pull request of another repository")
    return found


def _read_pr(result, request, origin):
    found = _pull_request(result, origin)
    require(found["url"].rstrip("/").lower() == request["subject"].rstrip("/").lower(), "another pull request")
    return [found]


def _listed(pages, subject):
    """URLs of the rows of this branch and base in a complete `pull_request_list`. Its rows show no head commit."""
    require(all(isinstance(page["pullRequests"], list) for page in pages), "invalid pull request page")
    if any(_field(page, "nextCursor", _is(str, type(None))) is None for page in pages[:-1]) or pages[-1]["nextCursor"]:
        raise Unusable("evidence_missing", "the list of pull requests is incomplete")
    rows = [row for page in pages for row in page["pullRequests"]]
    return {_field(row, "url", observations.is_text) for row in rows
            if f"{_either(row, 'headBranch')}...{_either(row, 'baseBranch')}" == subject}


def _read_pr_search(result, request, origin):
    result = [result] if isinstance(result, dict) else result
    require(isinstance(result, list) and all(isinstance(row, dict) for row in result), "not a list of pull requests")
    pages = [row for row in result if "pullRequests" in row]
    found = [_pull_request(row, origin) for row in result if "pullRequests" not in row]
    if pages and _listed(pages, request["subject"]) - {pr["url"] for pr in found}:
        raise Unusable("evidence_missing", "a listed pull request was not read with pull_request_read")
    require(all(f"{pr['branch']}...{pr['base']}" == request["subject"] for pr in found),
            "a pull request of another branch or base")
    return found


def _read_messages(result, request, _origin):
    return messages.parse(result, request["subject"])


READERS = {"identity": _read_identity, "thread": _read_thread, "listing": _read_listing,
           "active_children": _read_active_children, "schedules": _read_schedules, "pr": _read_pr,
           "pr_search": _read_pr_search, "messages": _read_messages}


# ---- loading ----
def _load(path):
    try:
        require(not path.is_symlink(), "a symlink")
        return decode(path.read_bytes())
    except FileNotFoundError:
        raise Unusable("evidence_missing", "no evidence file") from None
    except (OSError, ValueError, RecursionError):
        raise Unusable("evidence_invalid", "unreadable JSON file") from None


def _collection(directory, thread, *, used=(), after=None):
    """The collection of the directory with its start time, or Unusable. `after` is the time of the last issued step."""
    data = _load(directory / "collection.json")
    try:
        require(isinstance(data, dict) and data.get("version") == 1 and observations.is_text(data.get("id"))
                and data.get("threadId") == thread, "invalid collection")
        started = parse_time(data.get("startedAt"))
        require(started <= now() + SKEW, "the collection starts in the future")
    except ValueError as exc:
        raise Unusable("evidence_invalid", str(exc)) from None
    if now() - started > LIMIT:
        raise Unusable("evidence_stale", "the collection is older than 15 minutes")
    if data["id"] in used:
        raise Unusable("evidence_stale", "the collection was already used")
    if after and started <= parse_time(after):
        raise Unusable("evidence_stale", "the collection started before the outstanding step was issued")
    return data, started


def envelope(directory, request, collection, started):
    """The host result in the file of this request, with every check that does not depend on its kind."""
    data = _load(directory / f"{request['id']}.json")
    try:
        require(isinstance(data, dict) and data.get("version") == 1 and data.get("collection") == collection["id"]
                and all(data.get(ours) == request[theirs] for ours, theirs in (
                    ("request", "id"), ("kind", "kind"), ("environmentId", "environmentId"), ("subject", "subject"))),
                "the file belongs to another request")
        observed = parse_time(data.get("observedAt"))
        require(observed <= now() + SKEW, "observed in the future")
        if observed < started:
            raise Unusable("evidence_stale", "observed before the collection started")
        if "result" not in data:
            raise Unusable("evidence_missing", "the file has no result")
        require(data.get("sha256") == digest(data["result"]), "the hash does not match")
    except Unusable:
        raise
    except (ValueError, RecursionError) as exc:
        raise Unusable("evidence_invalid", str(exc) if type(exc) is ValueError else "malformed result") from None
    return data["result"]


def usable(read, result, *args):
    """What a reader finds in a host result, or Unusable."""
    try:
        return read(result, *args)
    except Unusable:
        raise
    except listings.Incomplete as exc:
        raise Unusable("evidence_missing", str(exc)) from None
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
        # A field of an unexpected type can fail anywhere in a reader. The text of such an error may hold its value.
        raise Unusable("evidence_invalid", str(exc) if type(exc) is ValueError else "malformed result") from None


def _read(directory, request, collection, started, origin, fixed_totals):
    result = envelope(directory, request, collection, started)
    found = usable(READERS[request["kind"]], result, request, origin)
    if fixed_totals and request["kind"] == "listing":
        usable(listings.check_totals, result)
    return found


class Evidence:
    """Usable results of one directory, and one problem per request without a usable result."""

    def __init__(self):
        self.collection, self.results, self.problems, self.ids = None, {}, [], {}

    def get(self, kind, subject, environment=layout.LOCAL):
        return self.results.get((kind, environment, subject))

    def is_deleted(self, key):
        return self.results.get(("thread", *key), _ABSENT) is None

    def problem(self, code, kind, subject, text, environment=layout.LOCAL):
        self.results.pop((kind, environment, subject), None)
        self.problems.append((code, self.ids[kind, environment, subject], text))


def load(directory, wanted, command, thread, origin, *, used=(), after=None, fixed_totals=False):
    """`fixed_totals` keeps the listing rule of a run that was confirmed with it, see `facts.Local`."""
    found = Evidence()
    wanted = [request for request in wanted if command in request["for"]]
    found.ids = {_key(request): request["id"] for request in wanted}
    try:
        found.collection, started = _collection(Path(directory), thread, used=used, after=after)
    except Unusable as exc:
        found.problems = [(exc.code, request["id"], f"collection: {exc}") for request in wanted]
        return found

    def read(requests):
        for request in requests:
            key = _key(request)
            try:
                found.results[key] = _read(Path(directory), request, found.collection, started, origin, fixed_totals)
            except Unusable as exc:
                # Nobody can read the messages of a deleted thread. The thread requests come first.
                if request["kind"] != "messages" or not found.is_deleted(key[1:]):
                    found.problems.append((exc.code, request["id"], str(exc)))
    others = [request for request in wanted if request["kind"] != "listing"]
    read(others)
    listed = _listings(wanted, found.results)
    found.ids = {_key(request): request["id"] for request in [*others, *listed]}
    read(listed)
    return found


# ---- local collection ----
def _write(path, data):
    temporary = path.with_name(f".{path.name}.{uuid4().hex}")
    with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(temporary, path)


def _raw(path, started):
    """(result, observation time) of a saved host result, or None when it is unusable or older than the collection."""
    try:
        observed = datetime.fromtimestamp(path.lstat().st_mtime_ns // 1_000_000 / 1000, timezone.utc)
        return (_load(path), observed) if observed >= started else None
    except (OSError, Unusable):
        return None


def _run(argv):
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=60)
        return (decode(proc.stdout), now()) if proc.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError, RecursionError):
        return None


def save_result(directory, collection, request, result, observed):
    """Write the file of one host result. A title can be cut inside a surrogate pair, which has no UTF-8 form to hash."""
    result = decode(json.dumps(result, ensure_ascii=False).encode("utf-8", "replace"))
    _write(directory / f"{request['id']}.json", {
        "version": 1, "collection": collection["id"], "request": request["id"], "kind": request["kind"],
        "environmentId": request["environmentId"], "subject": request["subject"], "observedAt": iso(observed),
        "sha256": digest(result), "result": result})


def collect(directory, wanted, thread, origin, *, used=(), after=None, fixed_totals=False):
    """Fill the evidence directory. Nothing is sent to the host except the allowlisted local reads."""
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        collection, started = _collection(directory, thread, used=used, after=after)
    except Unusable:
        collection = new_collection(thread)
        started = parse_time(collection["startedAt"])
        _write(directory / "collection.json", collection)
    written, missing, reads = [], [], {}

    def read(request):
        return _read(directory, request, collection, started, origin, fixed_totals)

    def obtain(request):
        target = directory / f"{request['id']}.json"
        source = _raw(directory / "raw" / target.name, started)
        if source is None:
            try:
                read(request)
                return
            except Unusable:
                source = _run(request["argv"]) if request["argv"] else None
        if source is None:
            missing.append(request)
            return
        result, observed = source
        if request["kind"] == "messages" and isinstance(result, dict):
            result = [result]
        save_result(directory, collection, request, result, observed)
        written.append(request["id"])

    for request in wanted:
        if request["kind"] == "listing":
            continue
        obtain(request)
        if request["kind"] == "thread":
            try:
                reads[_key(request)] = read(request)
            except Unusable:
                pass  # The listings then stay those of the records.
    for request in _listings(wanted, reads):
        obtain(request)
    return {"collection": collection, "written": written, "missing": missing}


# ---- autonomous sessions ----
def _session_paths(cwd, scope):
    """(path, selection arguments, whether another owner is possible) of each session file of this unit.

    Files are named exactly. Another Coordinator's session is never opened.
    """
    for group in scope.groups:
        path = autonomous_group_paths(cwd, group["groupId"], group["targetRef"])[0]
        yield path, ["--group", group["groupId"], "--target-ref", group["targetRef"]], False
    base = autonomous_group_paths(cwd, "any", "refs/heads/any")[0].parent.with_name("sessions")
    slug = (re.sub(r"[^A-Za-z0-9._-]+", "-", scope.thread).strip("-") or "coord")[:32]
    key = f"{slug}-{hashlib.sha256(scope.thread.encode()).hexdigest()[:10]}"
    yield base / f"{key}.json", ["--coordinator", scope.thread], False
    yield base / "default.json", ["--coordinator", "default"], True


def sessions(cwd, scope):
    """([owned session], [(file name, error)])."""
    found, errors = [], []
    for path, select, shared in _session_paths(cwd, scope):
        try:
            if not os.path.lexists(path):
                continue
            data = read_private_json(path)
            require(isinstance(data, dict) and data.get("schemaVersion") == 1 and isinstance(data.get("enabled"), bool)
                    and observations.is_text(data.get("sessionId")) and isinstance(data.get("schedule"), dict)
                    and isinstance(data["schedule"].get("scheduledTaskId"), str)
                    and is_count(data["schedule"].get("transfers", 0)), "invalid session")
        except (OSError, ValueError, RecursionError) as exc:
            errors.append((path.name, records.error_text(exc)))
            continue
        if shared and data.get("coordinatorThreadId") != scope.thread:
            continue
        found.append({"id": data["sessionId"], "enabled": data["enabled"], "select": select,
                      "schedule": data["schedule"]["scheduledTaskId"],
                      "takeover": any(has_open_takeover(group, data) for group in scope.groups
                                      if group["groupId"] == data.get("groupId"))})
    return sorted(found, key=lambda row: row["id"]), errors


def foreign_schedules(sessions, schedules, thread):
    """(subject, record, evidence) of each schedule outside this thread that an enabled session has or can still get."""
    for session in (row for row in sessions if row["enabled"]):
        for schedule, bound in sorted((schedules or {}).items()):
            if bound != thread and (schedule == session["schedule"] or session["id"] in schedules.titles[schedule]):
                yield schedule, "schedules", f"it is bound to {bound or 'no thread'}"
        if session["takeover"]:
            yield session["id"], session["id"], "no patrol-check has seen the schedule since the lead changed"
