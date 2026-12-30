"""Saved host answers for a rotation of the lead, and the one form of its refusals.

A file that cannot be used is never an empty answer: every reader here either proves a fact or names what is missing.
"""
import calendar
from pathlib import Path
import re
import sys
import time

from autonomous import pr_evidence
from autonomous.pr_evidence import is_busy  # noqa: F401 - the follow-up reads it with the other evidence
from autonomous.session import is_text
from sidebar import observations
from sidebar.placement import is_subagent

from . import host_response, state
from .contracts import decode, require
from .group_store import normalize_worktree_path
from .lead_turns import ordinal

MISSING, INVALID = "evidence_missing", "evidence_invalid"
GONE = "thread_not_found"
_TIME = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z")
_PULL_REQUEST = re.compile(r"https://([^/]+)(/.+?/(?:pull|pulls|pull-requests|merge_requests)/[0-9]+)(?:[/?#]|$)")
_LINK = re.compile(r"t3-thread://v2/([^/\s)]+)/")


def refuse(code, text, note=""):
    """Leave the command. The class stays plain, because `t3-flow.py` shows only the text of a plain refusal."""
    refusal = ValueError(f"lead-rotate refused: {code}: {text}{note}")
    refusal.code = code
    raise refusal


def check(ok, code, text):
    if not ok:
        refuse(code, text)


# ---- time ----
def iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def seconds(text):
    """The time of a host or record text, or None."""
    found = _TIME.fullmatch(text) if isinstance(text, str) else None
    try:
        return calendar.timegm(time.strptime(found[1], "%Y-%m-%dT%H:%M:%S")) if found else None
    except ValueError:
        return None


# ---- pull requests ----
def canonical_url(url):
    """The plain HTTPS address of a pull request, or None. A tab, a query or credentials never enter a record."""
    plain = re.sub(r"^https://[^/@]*@", "https://", url) if isinstance(url, str) else None
    if not pr_evidence.identity(plain):
        return None
    host, path = _PULL_REQUEST.match(plain).groups()
    return f"https://{host.lower()}{path}"


class PullRequests:
    """The linked pull requests of one thread by identity. `failure` says why the list is not proven."""

    def __init__(self):
        self.rows, self.failure = {}, None

    def add(self, row):
        url = canonical_url(row.get("url")) if isinstance(row, dict) else None
        if url:
            self.rows[pr_evidence.identity(url)] = {**row, "url": url}
        else:
            self.failure = INVALID

    @staticmethod
    def is_open(row):
        return str(row.get("state")).lower() in ("open", "draft")

    @staticmethod
    def is_ended(row):
        return str(row.get("state")).lower() in ("merged", "closed")


# ---- one file ----
class Answers:
    """The host answers of one file, each as (tool, arguments, result)."""

    def __init__(self, rows):
        self.rows = [(tool, {name: value for name, value in args.items() if value is not None}, result)
                     for tool, args, result in rows]

    def last(self, tool, wanted):
        """(whether it is there, the last result) of the answers to this tool whose arguments fit."""
        for name, args, result in reversed(self.rows):
            if name == tool and "environmentId" not in args and wanted(args):
                return True, result
        return False, None

    def _chain(self, tool, wanted, start, follow, option):
        """The pages of a read in order, and whether the chain has an end. `follow` gives the next cursor of a page."""
        pages, cursor, used = [], start, set()
        while True:
            there, page = self.last(tool, lambda args: wanted(args) and args.get(option) == cursor)
            if not there:
                return pages, False
            pages.append(page)
            used.add(cursor)
            cursor = follow(page) if isinstance(page, dict) else None
            if cursor is None:
                return pages, True
            if cursor in used:
                return pages, False

    # ---- threads ----
    def thread(self, thread):
        """(the `thread` object of the last read, None), or (None, the host's or our reason)."""
        there, result = self.last("t3_thread_read", lambda args: args.get("threadId") == thread
                                  and "beforePosition" not in args)
        if not there:
            return None, MISSING
        failure = pr_evidence.failure(result)
        if failure:
            return None, GONE if failure == GONE else MISSING
        row = result.get("thread") if isinstance(result, dict) else None
        try:
            host_response.header(row, "threadId", "status", "activeRunId", "pendingRequestCount")
        except ValueError:
            return None, INVALID
        return (row, None) if row["threadId"] == thread else (None, INVALID)

    def pages(self, thread):
        """The message pages of a thread, newest first."""
        return self._chain("t3_thread_read", lambda args: args.get("threadId") == thread
                           and "afterPosition" not in args, None, lambda page: page.get("earlierPosition"),
                           "beforePosition")

    def listed(self, project):
        """The canonical rows of the thread listing by ID, and whether no page is missing.

        A thread with an invalid row, a row of another project or two different rows has None.
        """
        pages, complete = self._chain("t3_thread_list", lambda args: args.get("projectId") == project, None,
                                      lambda page: page.get("nextCursor"), "cursor")
        rows = {}
        for page in pages:
            found = page.get("threads") if isinstance(page, dict) else None
            try:
                project_id = host_response.page_project(page)
                is_page = isinstance(found, list) and project_id in (None, project)
            except (AttributeError, ValueError):
                project_id, is_page = None, False
            complete = complete and is_page
            for raw in found if isinstance(found, list) else ():
                try:
                    require(is_page, "invalid listing page")
                    row = observations.parse_row(raw, project_id)
                    require(row["projectId"] == project, "a thread row of another project")
                except ValueError:
                    row = None
                name = raw.get("threadId") if isinstance(raw, dict) else None
                if is_text(name):
                    known = rows.setdefault(name, row)
                    rows[name] = row if row and known and observations.is_same(row, known) else None
                complete = complete and row is not None and rows[name] is not None
        return rows, complete

    # ---- pull requests and schedules ----
    def pull_requests(self, thread):
        found = PullRequests()
        pages, complete = self._chain("list_thread_pull_requests", lambda args: args.get("threadId") == thread
                                      and "states" not in args, None, lambda page: page.get("nextCursor"), "cursor")
        for page in pages:
            code = pr_evidence.failure(page)
            if code == GONE:
                return found
            if code or not isinstance(page, dict) or not isinstance(page.get("pullRequests"), list):
                found.failure = MISSING if code else INVALID
                return found
            for row in page["pullRequests"]:
                found.add(row)
        if not complete:
            found.failure = MISSING
        return found

    def schedules(self, handoff_id):
        """The scheduled tasks whose title names this handoff, or None when the list is not proven."""
        there, result = self.last("list_scheduled_tasks", lambda args: "scheduledTaskId" not in args)
        rows = result.get("tasks") if isinstance(result, dict) else None
        if not there or not isinstance(rows, list) or not all(
                isinstance(row, dict) and is_text(row.get("scheduledTaskId")) for row in rows):
            return None
        return [row for row in rows if handoff_id in str(row.get("title") or "")]

    # ---- calls that the caller made ----
    def refused_tool(self, *tools):
        return any(tool in tools and pr_evidence.failure(result) for tool, _args, result in self.rows)

    def archived_by_call(self, thread):
        """Whether the file has the host's own successful answer to the archive call."""
        there, result = self.last("t3_thread_organize", lambda args: args == {"action": "archive", "threadId": thread})
        return there and isinstance(result, dict) and not pr_evidence.failure(result)


def answers_of(data):
    """The answers of `prepare` and `accept`, which have no request."""
    rows = data.get("answers") if isinstance(data, dict) else None
    check(isinstance(rows, list) and all(isinstance(row, dict) and is_text(row.get("tool")) and "result" in row
                                         and isinstance(row.get("args", {}), dict) for row in rows),
          INVALID, "--file needs `answers`, a list of host answers with tool, args and result")
    return Answers([(row["tool"], row.get("args", {}), row["result"]) for row in rows])


def observation(data, handoff_id):
    """(the answers of a follow-up file, None), or (None, the code why its request is not the present one)."""
    try:
        seen = pr_evidence.Observation(data)
    except (ValueError, TypeError) as exc:
        refuse(INVALID, str(exc))
    if seen.request["operationId"] != handoff_id:
        return None, "handoff_replaced"
    if not 0 <= seen.age <= pr_evidence.MAX_AGE:
        return None, "observation_expired"
    return Answers(seen.answers), None


# ---- messages ----
def messages(pages, thread):
    """The items of a page chain, oldest first, and the runs by ID. Raises ValueError for a broken chain.

    The retirement has a richer reader. The workflow commands never load that package.
    """
    items, runs, before = [], {}, None
    for number, page in enumerate(pages):
        require(isinstance(page, dict) and isinstance(page.get("items"), list) and isinstance(page.get("thread"), dict)
                and page["thread"].get("threadId") == thread, "invalid message page")
        require(number or page.get("hasMore") is False, "the newest message page is missing")
        for item in page["items"]:
            require(isinstance(item, dict) and type(item.get("position")) is int and isinstance(item.get("type"), str)
                    and isinstance(item.get("runId"), (str, type(None))), "invalid message item")
        positions = [item["position"] for item in page["items"]] + ([items[0]["position"]] if items else [])
        require(all(a < b for a, b in zip(positions, positions[1:])), "message pages overlap or are out of order")
        before = page.get("earlierPosition")
        # The host leaves the field out on the oldest page, and then only position 0 proves the start of the thread.
        require(type(before) is int or before is None and ("earlierPosition" in page or positions[:1] == [0]),
                "invalid earlierPosition")
        items = [host_response.message(item, thread) for item in page["items"]] + items
        for run in page.get("recentRuns") or []:
            require(isinstance(run, dict) and isinstance(run.get("runId"), str), "invalid run")
            runs.setdefault(run["runId"], run)
    return items, runs


def text_of(item):
    return item["text"] if isinstance(item.get("text"), str) else ""


# ---- the lead that prepares ----
def workspace_of(repo, thread):
    """The workspace for the next lead: the lead's own worktree of this repository, or the main checkout."""
    path = thread.get("worktreePath")
    if not is_text(path):
        return {"type": "root"}
    listed = [line.removeprefix("worktree ") for line in state.git(repo, "worktree", "list", "--porcelain").splitlines()
              if line.startswith("worktree ")]
    own = normalize_worktree_path(path) in map(normalize_worktree_path, listed[1:])
    return {"type": "existing_worktree", "worktreePath": path} if own else {"type": "root"}


def environment_of(thread):
    """The environment in the thread's link, or None. The host shows it nowhere else in a read."""
    found = _LINK.search(thread["link"]) if isinstance(thread.get("link"), str) else None
    return found[1] if found else None


def own_thread(answers, thread):
    row, reason = answers.thread(thread)
    check(row, MISSING if reason == GONE else reason, "the read of the caller's own thread is not usable")
    check(ordinal(row["activeRunId"]) is not None, INVALID, "the read of the caller's own thread shows no active run")
    return row


def first_position(answers, thread, run_id):
    """The position of the first item of this run."""
    pages, whole = answers.pages(thread)
    check(pages, MISSING, "the messages of the caller's own thread")
    try:
        items, _runs = messages(pages, thread)
    except ValueError as exc:
        refuse(INVALID, str(exc))
    first = next((item for item in items if item.get("runId") == run_id), None)
    # A run begins with the message that started it. Anything else means that an older page is missing.
    check(first and (whole or first["type"] == "user_message"), MISSING,
          "the message pages do not reach back to the first item of the active run")
    return first["position"]


def watched(answers, thread, limit):
    """The canonical URLs of the open pull requests that the thread watches."""
    found = answers.pull_requests(thread)
    check(found.failure is None, found.failure, "the pull requests of the caller's own thread are not complete")
    rows = [row for row in found.rows.values() if row.get("watching") is True and found.is_open(row)]
    check(len(rows) <= limit, "too_many_pull_requests", f"at most {limit} watched pull requests can be moved")
    return [row["url"] for row in rows]


# ---- the thread that accepts ----
def _is_main(repo, path):
    main = state.git(repo, "worktree", "list", "--porcelain").splitlines()[0].removeprefix("worktree ")
    return normalize_worktree_path(path) == normalize_worktree_path(main)


def _in_workspace(repo, record, thread):
    path, wanted = thread.get("worktreePath"), record["workspaceStrategy"]
    if wanted["type"] == "root":
        return path is None or is_text(path) and _is_main(repo, path)
    return is_text(path) and normalize_worktree_path(path) == normalize_worktree_path(wanted["worktreePath"])


def launched_thread(repo, answers, record, caller, message):
    """The caller's own thread, proven as the one that the former lead launched for this handoff."""
    there, listing = answers.last("t3_thread_list", lambda args: True)
    check(there and not pr_evidence.failure(listing), MISSING, "the thread listing that names the caller")
    check(isinstance(listing, dict) and is_text(listing.get("currentThreadId")), INVALID, "the thread listing")
    check(listing["currentThreadId"] == caller, "thread_foreign", "--lead is not the thread that calls")
    there, read = answers.last("t3_thread_read", lambda args: args.get("threadId") == caller
                               and args.get("afterPosition") == -1)
    check(there and not pr_evidence.failure(read), MISSING, "the read of the own thread from its first message")
    thread = own_thread(Answers([("t3_thread_read", {"threadId": caller}, read)]), caller)
    check({"projectId", "worktreePath", "relationshipToParent"} <= thread.keys()
          and is_text(thread.get("link")) and isinstance(read.get("items"), list)
          and all(isinstance(item, dict) for item in read["items"]), INVALID, "the read of the own thread")
    check(not is_subagent(thread), "thread_not_top_level", "only a top-level thread can lead")
    environment = environment_of(thread)
    check(thread["projectId"] == record["projectId"]
          and (None in (environment, record["environmentId"]) or environment == record["environmentId"])
          and _in_workspace(repo, record, thread), "thread_foreign",
          "the project, environment or workspace is not the one of the handoff")
    asked = [host_response.message(item, caller) for item in read["items"] if item.get("type") == "user_message"]
    first = next((item for item in asked if item.get("visibility") not in ("inherited", "synthetic")), None)
    check(first, MISSING, "the first message of the own thread")
    try:
        host_response.check_provenance(first)
    except ValueError as exc:
        refuse(INVALID, str(exc))
    check(first["textTruncated"] is False, MISSING, "the first message is cut; read it with maxCharsPerItem 20000")
    check(host_response.is_local(first, caller) and (
        first.get("createdBy"), first.get("creationSource"), first.get("senderThreadId"), text_of(first))
          == ("agent", "mcp", record["fromLeadThreadId"], message), "thread_foreign",
          "the former lead did not launch this thread for this handoff")
    return thread


def load(path):
    """The JSON value of a file option. `-` is the standard input."""
    try:
        raw = sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes()
    except OSError as exc:
        refuse(MISSING, f"--file cannot be read: {type(exc).__name__}")
    try:
        return decode(raw)
    except (ValueError, RecursionError):
        refuse(INVALID, "--file is no valid JSON text")
