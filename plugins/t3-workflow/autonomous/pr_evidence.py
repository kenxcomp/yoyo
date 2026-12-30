"""Required pull request reads and the validation of their answers.

The complete list of open pull requests of the repository is the authority. The records only select its rows. A pull
request of another repository is not in that list, so each one needs its own read.
"""
import calendar
import os
from pathlib import Path
import re
import time

from communication import continuation, groups, host_response, settlement, state
from communication.contracts import decode, require
from communication.group_store import load_verified_frozen_command
from sidebar.archive import IDLE_STATUSES
from sidebar.layout import LOCAL as THIS_MACHINE

from .session import DAMAGED, collection, is_text, reason

DIMENSION = "openPullRequests"
MAX_AGE = 600
PAGE = {"state": "open", "limit": 100}
READS = ("pull_request_list", "list_thread_pull_requests", "pull_request_read")
_OPEN = ("open", "draft")
_STATES = (*_OPEN, "closed", "merged")
_URL = re.compile(r"https://(?P<host>[^/]+)/(?P<repository>[^/]+/.+?)/(?:-/)?"
                  r"(?:pull|pulls|pull-requests|merge_requests)/(?P<number>[0-9]+)(?:[/?#].*)?")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
_SNAPSHOT = re.compile(r"[0-9a-f]{64}")
_WATCH_TASK = "pull-request-watch:"


def identity(url):
    """(host, repository, number) of a pull request URL, or None. The tab or comment behind the number is ignored."""
    match = _URL.fullmatch(url) if isinstance(url, str) and continuation.is_valid_pr_url(url) else None
    return (match["host"].lower(), match["repository"].lower(), int(match["number"])) if match else None


def _read_call(url):
    match = _URL.fullmatch(url)
    return {"tool": "pull_request_read", "args": {"repository": match["repository"], "number": int(match["number"])}}


# ---- what the records name ----
class Sources:
    """Everything in the group's records that selects a pull request."""

    def __init__(self):
        self.threads, self.branches, self.urls, self.merged = [], set(), {}, set()
        self.repository, self.reasons = None, []

    def refuse(self, code, subject=None):
        """Note a damaged record once, also when several readers meet it."""
        found = reason(code, DIMENSION, subject)
        if found not in self.reasons:
            self.reasons.append(found)

    def add_url(self, url):
        key = identity(url)
        if key:
            self.urls.setdefault(key, url)
        else:
            self.refuse("record_unreadable", url if isinstance(url, str) else None)
        return key

    def add_thread(self, thread, environment=None):
        args = {"threadId": thread, **({"environmentId": environment} if environment else {})}
        if is_text(thread) and args not in self.threads:
            self.threads.append(args)

    def fingerprint(self):
        return [self.threads, sorted(self.branches), sorted(self.urls.values()), sorted(map(list, self.merged))]


def _named_urls(value):
    """Each `prUrl` in a record, at any depth. An empty one names nothing."""
    if isinstance(value, dict):
        for name, child in value.items():
            if name == "prUrl":
                if child not in (None, ""):
                    yield child
            else:
                yield from _named_urls(child)
    elif isinstance(value, list):
        for child in value:
            yield from _named_urls(child)


def _workflow_state(worktree):
    """The workflow state of a worktree. {} when the worktree is gone or has none."""
    if not is_text(worktree) or not os.path.lexists(Path(worktree) / ".git"):
        return {}
    path = Path(worktree) / state.git(worktree, "rev-parse", "--git-path", "t3-workflow-state.json")
    if not os.path.lexists(path):
        return {}
    data = decode(path.read_bytes())
    require(isinstance(data, dict) and isinstance(data.get("crState", {}), dict)
            and isinstance(data.get("taskBranch", ""), str), "damaged workflow state")
    return data


def _origin(repo):
    # Loaded here, because the workflow commands import this module for their hint and never load the retirement.
    from retirement.gitfacts import hosted_repository
    try:
        return hosted_repository(state.git(repo, "config", "--get", "remote.origin.url"))
    except ValueError:
        return None


class _Collector:
    def __init__(self, repo, group, flows, receipts):
        self.repo, self.group, self.flows, self.receipts = repo, group, flows, receipts
        self.found = Sources()

    def merges(self):
        """The payload of each merge command, and the ones that a verified merge has completed."""
        for name, row in sorted(collection(self.group, "commands", dict).items()):
            if row.get("op") != "pr.merge":
                continue
            try:
                frozen = load_verified_frozen_command(self.repo, self.group["groupId"], name, row.get("digest"))
            except DAMAGED:
                self.found.refuse("record_unreadable", name)
                continue
            for url in _named_urls(frozen):
                key = self.found.add_url(url)
                if key and row.get("status") == "completed" and row.get("reconciledMergedAt"):
                    self.found.merged.add(key)
            yield row.get("taskId"), frozen

    def task(self, task_id, entry, owned):
        flow = self.flows.get(task_id) or {}
        task = groups.overlay_v2_task(entry, flow)
        intent = task.get("cleanupIntent") or {}
        named = [entry, flow, *owned]
        for worktree in dict.fromkeys(filter(None, (task.get("worktreePath"), intent.get("expectedWorktree")))):
            try:
                current = _workflow_state(worktree)
            except DAMAGED:
                self.found.refuse("worktree_unreadable", task_id)
                continue
            named.append({"branch": current.get("taskBranch"), "prUrl": current.get("crState", {}).get("prUrl")})
        branches = {row["branch"] for row in named if is_text(row.get("branch"))}
        urls = [url for row in named for url in _named_urls(row)]
        self.found.branches |= branches
        for url in urls:
            self.found.add_url(url)
        if settlement.is_closed(task) and (branches or urls):
            return
        environment = task.get("environmentId") or intent.get("environmentId")
        linked = environment not in (None, "", THIS_MACHINE, self.group.get("environment"))
        for thread in (task.get("workerThreadId"), task.get("remoteThreadId"), intent.get("workerThreadId")):
            self.found.add_thread(thread, environment if linked else None)

    def collect(self):
        group, found = self.group, self.found
        found.repository = _origin(self.repo)
        found.add_thread(group["leadThreadId"])
        found.add_thread(group.get("activeDispatcherThreadId"))
        for row in collection(group, "previousLeads", list):
            found.add_thread(row.get("threadId"))
        merges = list(self.merges())
        owned = [*((row.get("taskId"), row) for row in collection(group, "notifications", dict).values()),
                 *((row.get("taskId"), row) for row in self.receipts), *merges]
        for task_id, entry in sorted(collection(group, "tasks", dict).items()):
            self.task(task_id, entry, [row for owner, row in owned if owner == task_id])
        for url in _named_urls([group, *self.receipts]):
            found.add_url(url)
        return found


def collect(repo, group, flows, receipts):
    """The sources of a group without local work. A damaged record becomes a reason."""
    collector = _Collector(repo, group, flows, receipts)
    try:
        return collector.collect()
    except DAMAGED:
        collector.found.refuse("record_unreadable")
        return collector.found


def reads(sources):
    """The pull request reads of one check. The caller adds the further pages itself."""
    return [{"tool": "pull_request_list", "args": dict(PAGE)},
            *({"tool": "list_thread_pull_requests", "args": args} for args in sources.threads),
            *(_read_call(url) for key, url in sorted(sources.urls.items())
              if key[:2] != sources.repository and key not in sources.merged)]


# ---- the answers of the host ----
def failure(result):
    """The code of a host error, or None."""
    if isinstance(result, dict) and result.get("_tag") == "OrchestratorMcpFailure":
        return str(result.get("code"))
    return None


def _only_watches(row):
    """Whether the thread waits for nothing but its own pull requests. The host then shows it as `waiting`."""
    tasks = row.get("pendingBackgroundTasks")
    return (row["status"] == "waiting" and isinstance(tasks, list) and bool(tasks)
            and all(isinstance(task, dict) and str(task.get("taskId")).startswith(_WATCH_TASK) for task in tasks))


def is_busy(row, *, strict=False):
    """Whether a turn of the thread runs or is due. A watch is no turn, but with `strict` it counts as one."""
    return (row["activeRunId"] is not None or row["pendingRequestCount"] != 0
            or row["status"] not in IDLE_STATUSES and (strict or not _only_watches(row)))


def _seconds(value):
    require(isinstance(value, str) and _TIME.fullmatch(value), "--file: invalid request.issuedAt")
    return calendar.timegm(time.strptime(value, "%Y-%m-%dT%H:%M:%SZ"))


class Observation:
    """The checked form of `patrol-check --file`. The host answers in it are checked where they are used."""

    def __init__(self, data):
        require(isinstance(data, dict) and data.keys() == {"request", "answers"},
                "--file needs exactly the keys request and answers")
        self.request, answers = data["request"], data["answers"]
        require(isinstance(self.request, dict)
                and self.request.keys() == {"purpose", "issuedAt", "snapshot", "operationId"}
                and self.request["purpose"] in ("check", "settle")
                and isinstance(self.request["operationId"], (str, type(None)))
                and (self.request["snapshot"] is None
                     or isinstance(self.request["snapshot"], str) and _SNAPSHOT.fullmatch(self.request["snapshot"])),
                "--file: request is not the object of the last answer")
        self.age = time.time() - _seconds(self.request["issuedAt"])
        require(isinstance(answers, list) and all(
            isinstance(row, dict) and is_text(row.get("tool")) and isinstance(row.get("args", {}), dict)
            and "result" in row for row in answers), "--file: each answer needs tool, args and result")
        self.answers = [(row["tool"], row.get("args", {}), row["result"]) for row in answers]

    @property
    def has_pull_requests(self):
        return any(tool in READS for tool, _args, _result in self.answers)

    def find(self, tool, args):
        """(whether it was read, its last answer)."""
        for name, given, result in reversed(self.answers):
            if name == tool and {key: value for key, value in given.items() if value is not None} == args:
                return True, result
        return False, None

    def schedule(self):
        """The last reported state as (kind, schedule ID, schedule), or None. The kind is found, absent or error."""
        for tool, args, result in reversed(self.answers):
            if tool == "schedule_task":
                return _schedule(result, args.get("scheduledTaskId"), result)
            if tool == "list_scheduled_tasks" and is_text(args.get("scheduledTaskId")):
                rows = result.get("tasks") if isinstance(result, dict) else None
                if rows == []:
                    return "absent", args["scheduledTaskId"], None
                return _schedule(result, args["scheduledTaskId"],
                                 rows[0] if isinstance(rows, list) and len(rows) == 1 else None)
        return None

    def lead_reason(self, thread, *, strict):
        """Why the turn of a former lead is not proven to be over, or None. `strict` is the one of `is_busy`."""
        was_read, result = self.find("t3_thread_read", {"threadId": thread})
        if not was_read:
            return reason("read_missing", None, thread)
        code = failure(result)
        if code:
            return None if code == "thread_not_found" else reason("read_failed", None, thread)
        row = result.get("thread") if isinstance(result, dict) else None
        try:
            host_response.header(row, "status", "activeRunId", "pendingRequestCount")
            require(row.get("threadId", thread) == thread, "a read of another thread")
        except ValueError:
            return reason("read_invalid", None, thread)
        return reason("lead_active", None, thread) if is_busy(row, strict=strict) else None


def _schedule(result, wanted, row):
    code = failure(result)
    if code == "task_not_found" and is_text(wanted):
        return "absent", wanted, None
    ok = (not code and isinstance(row, dict) and is_text(row.get("scheduledTaskId"))
          and wanted in (None, row["scheduledTaskId"]) and isinstance(row.get("enabled"), bool)
          and isinstance(row.get("boundThreadId", 0), (str, type(None)))
          and isinstance(row.get("title"), (str, type(None))))
    return ("found", row["scheduledTaskId"], row) if ok else ("error", wanted, None)


# ---- validation ----
class Evidence:
    """The open pull requests of the group, and why the answers do not prove a complete list."""

    def __init__(self):
        self.open, self.reasons, self.further = {}, [], []

    @property
    def count(self):
        return None if self.reasons else len(self.open)

    @property
    def urls(self):
        return sorted(self.open.values())

    def refuse(self, code, subject=None):
        self.reasons.append(reason(code, DIMENSION, subject))


def _state(row):
    """The state that the host reports, or None. A link can have none, because it repeats only the last known one."""
    state = row.get("state")
    return state.lower() if isinstance(state, str) and state.lower() in _STATES else None


def _rows(evidence, seen, tool, args, subject=None, *, are_links=False):
    """The valid rows of a complete page chain as (identity, row). Every gap in it is a reason.

    A link only selects a pull request, so its state is not even checked. Its pages may come without the page fields.
    """
    rows, cursor, used = [], None, set()
    while True:
        was_read, page = seen.find(tool, {**args, **({"cursor": cursor} if cursor else {})})
        if not was_read:
            evidence.refuse("pages_incomplete" if used else "read_missing", subject)
            return rows
        code = failure(page)
        if code:
            if not (code == "thread_not_found" and tool == "list_thread_pull_requests"):
                evidence.refuse("read_failed", subject)
            return rows
        fields = {"nextCursor": None, "truncated": False}
        known = isinstance(page, dict) and isinstance(page.get("pullRequests"), list) and (
            are_links or fields.keys() <= page.keys())
        fields.update({name: page[name] for name in fields if name in page} if known else {})
        if not known or not isinstance(fields["truncated"], bool) \
                or not (fields["nextCursor"] is None or is_text(fields["nextCursor"])):
            evidence.refuse("read_invalid", subject)
            return rows
        for row in page["pullRequests"]:
            key = identity(row.get("url")) if isinstance(row, dict) else None
            if key is None or not (are_links or _state(row)):
                evidence.refuse("read_invalid", subject)
            else:
                rows.append((key, row))
        used.add(cursor)
        cursor = fields["nextCursor"]
        if cursor is None:
            if fields["truncated"]:
                evidence.refuse("pages_incomplete", subject)
            return rows
        if cursor in used:
            evidence.refuse("pages_incomplete", subject)
            return rows


def _read_other(evidence, seen, key, url):
    """The state of one pull request of another repository."""
    call = _read_call(url)
    was_read, row = seen.find(call["tool"], call["args"])
    if not was_read:
        evidence.refuse("read_missing", url)
        evidence.further.append(call)
    elif failure(row):
        evidence.refuse("read_failed", url)
    elif not (isinstance(row, dict) and _state(row) and ("url" not in row or identity(row["url"]) == key)):
        evidence.refuse("read_invalid", url)
    elif _state(row) in _OPEN:
        evidence.open[key] = url


def evaluate(sources, seen, snapshot):
    """Judge the pull request answers of a file against the present records."""
    evidence = Evidence()
    if seen.request["snapshot"] != snapshot:
        evidence.refuse("snapshot_changed")
    listed = [(key, row) for key, row in _rows(evidence, seen, "pull_request_list", PAGE) if _state(row) in _OPEN]
    named = dict(sources.urls)
    for args in sources.threads:
        for key, row in _rows(evidence, seen, "list_thread_pull_requests", args, args["threadId"], are_links=True):
            named.setdefault(key, row["url"])
    # The rows show best which repository the host has listed. Without a row the remote of this checkout names it.
    own = {key[:2] for key, _row in listed} or {sources.repository}
    for key, row in listed:
        if not isinstance(row.get("headBranch"), str):
            evidence.refuse("read_invalid", row["url"])
        elif key in named or row["headBranch"] in sources.branches:
            evidence.open[key] = row["url"]
    for key, url in sorted(named.items()):
        if key[:2] not in own and key not in sources.merged:
            _read_other(evidence, seen, key, url)
    return evidence
