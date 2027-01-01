"""Saved host answers about the Worker of a task, as evidence for the read-only drift scan.

An answer proves something only for a limited time and a limited scope. This module checks both once for each task and
returns one observation: `idle`, `gone`, `busy` or `unknown`. The result is advice for a diagnosis. It never proves the
origin of a receipt, and it never permits a transition or a signal.

The host readers are imported inside the functions, because `sidebar` and `autonomous` import the drift scan.
"""
from collections import namedtuple
from datetime import datetime, timezone
import os
import re
import stat
import sys

from . import host_response
from .contracts import decode, require
from .group_store import normalize_worktree_path
from .host_response import is_text

MAX_BYTES, MAX_ROWS, MAX_ERRORS = 8 << 20, 2000, 20
# The seconds for which a capture is fresh, and the clock difference that it may have to this machine.
MAX_AGE, MAX_SKEW = 120, 5

READ, LIST = "t3_thread_read", "t3_thread_list"
IDLE, GONE, BUSY, UNKNOWN = "idle", "gone", "busy", "unknown"
EQUAL, LATER = "equal", "later"

UNVERIFIED_TIME = "unverified_capture_time"
STALE_GENERATION, UNORDERABLE = "stale_run_generation", "unorderable_run_id"
INVALID_ENVIRONMENT = "invalid_environment_value"
CONFLICTING_ANCHOR, CONFLICTING_LINK = "conflicting_environment_anchor", "conflicting_environment_link"
CONFLICTING_ANSWERS = "conflicting_answers"
# The stamp of an answer whose `observedAt` is an explicit null. It is a broken time, not a missing one.
_NULL_STAMP = object()

_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|\+00:00)")

# What the scan knows itself about the Worker of a task. `environments` are the concrete IDs that its records name.
Local = namedtuple("Local", "worker project worktree environments has_invalid_environment")
# `relation` is the order of the last host run to the bound one. `reason` tells why an unknown state is an error, and
# without a reason there is no evidence at all. `defects` are the answers about this Worker that could not be read.
Observation = namedtuple("Observation", "state relation reason latest_run status observed_at time source defects",
                         defaults=(None,) * 7 + ((),))


class Unusable(ValueError):
    """A whole input that cannot be used. The text is one of a few fixed reasons."""


def utc_seconds(text):
    """Seconds since the epoch of a UTC timestamp, or None."""
    if not isinstance(text, str) or not _TIME.fullmatch(text):
        return None
    whole, _, rest = text.removesuffix("Z").removesuffix("+00:00").partition(".")
    try:
        moment = datetime.strptime(whole, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return moment.timestamp() + (float("0." + rest) if rest else 0.0)


# ---- input ----
class Answer:
    """One host answer. `threads` are the threads that it is about and `defect` tells why it cannot be read."""

    def __init__(self, source, position, tool, args, result, stamp=None, *, threads=(), defect=None):
        self.source, self.position, self.tool = source, position, tool
        self.args, self.result, self.stamp = args, result, stamp
        self.threads, self.defect = {thread for thread in threads if is_text(thread)}, defect
        self.time = utc_seconds(stamp)
        self.rows = {}

    @property
    def failure(self):
        from autonomous.pr_evidence import failure
        return failure(self.result)


def _read_input(path, limit):
    try:
        if path == "-":
            raw = sys.stdin.buffer.read(limit + 1)
        else:
            # Without O_NONBLOCK a FIFO would stop the scan here.
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            handle = os.open(path, flags)
            if not stat.S_ISREG(os.fstat(handle).st_mode):
                os.close(handle)  # Python refuses to open a directory from a descriptor.
                raise Unusable("not_a_regular_file")
            with os.fdopen(handle, "rb") as file:
                raw = file.read(limit + 1)
    except (OSError, TypeError):
        raise Unusable("unreadable_input") from None
    if len(raw) > limit:
        raise Unusable("input_too_large")
    return raw


def _decode_read(answer):
    answer.threads |= {name for name in (answer.args.get("threadId"),) if is_text(name)}
    if answer.failure:
        answer.defect = None if answer.threads else "unattributed_host_failure"
        return
    thread = answer.result.get("thread") if isinstance(answer.result, dict) else None
    if isinstance(thread, dict) and is_text(thread.get("threadId")):
        answer.threads.add(thread["threadId"])
    try:
        host_response.header(thread, "threadId", "status")
    except ValueError:
        answer.defect = "malformed_thread_read"


def _decode_list(answer):
    """The answer, and one more for each row that cannot be read."""
    page = answer.result
    if answer.failure or not isinstance(page, dict) or not isinstance(page.get("threads"), list):
        answer.defect = "malformed_thread_list"
        return [answer]
    try:
        project = host_response.page_project(page)
    except ValueError:
        answer.defect = "malformed_thread_list"
        return [answer]
    found = [answer]
    for raw in page["threads"]:
        try:
            row = host_response.listing_row(raw, project)
            answer.rows.setdefault(row["threadId"], []).append(row)
        except ValueError:
            name = raw.get("threadId") if isinstance(raw, dict) else None
            found.append(Answer(answer.source, answer.position, LIST, answer.args, None, answer.stamp, threads=(name,),
                                defect="malformed_thread_row"))
    answer.threads |= answer.rows.keys()
    return found


def _decoded(answer):
    if answer.defect is None and answer.tool == READ:
        _decode_read(answer)
    elif answer.defect is None and answer.tool == LIST:
        return _decode_list(answer)
    return [answer]


def _stamp_of(row, data):
    """The time that the answer, or else its envelope, gives. None means that neither names one."""
    for owner in (row, data):
        if "observedAt" in owner:
            return _NULL_STAMP if owner["observedAt"] is None else owner["observedAt"]
    return None


def _answers_of(data, source):
    """The answers of one input: a timestamped envelope, a raw thread read or a raw page of the thread listing."""
    if not isinstance(data, dict):
        raise Unusable("unknown_format")
    if "answers" not in data:
        if data.get("_tag") == "OrchestratorMcpFailure":
            raise Unusable("unattributed_host_failure")
        tool = READ if "thread" in data else LIST if "threads" in data else None
        if tool is None:
            raise Unusable("unknown_format")
        return [Answer(source, 0, tool, {}, data)]
    if not isinstance(data["answers"], list):
        raise Unusable("invalid_envelope")
    found = []
    for position, row in enumerate(data["answers"]):
        args = row.get("args") if isinstance(row, dict) else None
        args = {} if args is None else args
        if not (isinstance(row, dict) and is_text(row.get("tool")) and "result" in row and isinstance(args, dict)):
            named = args.get("threadId") if isinstance(args, dict) else None
            found.append(Answer(source, position, None, {}, None, threads=(named,), defect="invalid_answer"))
        elif row["tool"] in (READ, LIST):
            found.append(Answer(source, position, row["tool"], args, row["result"], _stamp_of(row, data)))
    return found


def _size(answer):
    rows = answer.result.get("threads") if answer.tool == LIST and isinstance(answer.result, dict) else None
    return 1 + len(rows) if isinstance(rows, list) else 1


def load(paths):
    """The Evidence of the file options. `-` is the standard input and can be there once."""
    paths = list(paths or ())
    require(paths.count("-") <= 1, "--thread-observations accepts - at most once")
    evidence, bytes_left, rows_left = Evidence(), MAX_BYTES, MAX_ROWS
    for source, path in enumerate(paths):
        try:
            raw = _read_input(path, bytes_left)
            bytes_left -= len(raw)
            try:
                data = decode(raw)
            except (ValueError, RecursionError):
                raise Unusable("invalid_json") from None
            answers = _answers_of(data, source)
            size = sum(map(_size, answers))
            if size > rows_left:
                raise Unusable("too_many_rows")
            rows_left -= size
        except Unusable as exc:
            evidence.errors.append({"source": source, "reason": str(exc)})
            continue
        for answer in answers:
            evidence.add(_decoded(answer))
    return evidence


# ---- environment ----
def parse_env_field(value):
    """("local", None), ("concrete", ID) or ("invalid", None). A wrong type never means this machine."""
    if value is None:
        return "local", None
    if not isinstance(value, str):
        return "invalid", None
    name = value.strip()
    return ("local", None) if name in ("", "local") else ("concrete", name)


def _host_field(record):
    """The parsed environment of a flow record, whose `host` is absent or a list that begins with it."""
    host = record.get("host")
    if host is None:
        return "local", None
    return parse_env_field(host[0]) if isinstance(host, list) and host else ("invalid", None)


def local_of(group, record, worker, worktree):
    from .lead_evidence import environment_of
    fields = [parse_env_field(group.get("environment")), _host_field(record),
              *(parse_env_field(environment_of({"link": group.get(name)})) for name in ("leadLink", "dispatcherLink"))]
    return Local(worker, group.get("project"), worktree, {name for kind, name in fields if kind == "concrete"},
                 any(kind == "invalid" for kind, _ in fields))


def _scope_problem(answer, local, links):
    """Why this read says nothing about the local Worker, or None. `links` are the environments of the group's reads."""
    from .lead_evidence import GONE as NOT_FOUND, environment_of
    kind, named = parse_env_field(answer.args.get("environmentId"))
    if local.has_invalid_environment or kind == "invalid":
        return INVALID_ENVIRONMENT
    if len(local.environments) > 1:
        return CONFLICTING_ANCHOR
    failure = answer.failure
    thread = {"threadId": answer.args.get("threadId")} if failure else answer.result["thread"]
    if thread["threadId"] != local.worker or answer.args.get("threadId", local.worker) != local.worker:
        return "thread_mismatch"
    anchor = next(iter(local.environments), None)
    shown = parse_env_field(environment_of(thread))[1]
    if named not in (None, anchor) or anchor and shown not in (None, anchor):
        return "environment_mismatch"
    if failure:
        return None if failure == NOT_FOUND else "host_failure"
    project, path = thread.get("projectId"), thread.get("worktreePath")
    is_same_project = project == local.project if project is not None else None
    is_same_path = (normalize_worktree_path(path) == normalize_worktree_path(local.worktree)
                    if is_text(path) and is_text(local.worktree) else None)
    if is_same_project is False:
        return "project_mismatch"
    if is_same_path is False:
        return "worktree_mismatch"
    if shown and not anchor:
        if len(links) > 1:
            return CONFLICTING_LINK
        if not (is_same_project or is_same_path):
            return "unverified_environment_link"
    return None


# ---- run order ----
def _page_rows(recent):
    """([(run ID, ordinal or None, status, whether it was started)], whether the page contradicts itself)."""
    from sidebar.archive import IDLE_STATUSES
    from .lead_turns import ordinal
    if recent is None:
        return [], False
    if not isinstance(recent, list):
        return [], True
    rows, is_broken = [], False
    for raw in recent:
        if not isinstance(raw, dict) or not is_text(raw.get("runId")):
            is_broken = True
            continue
        suffix, supplied, status = ordinal(raw["runId"]), raw.get("ordinal"), raw.get("status")
        is_number, started = type(supplied) is int, raw.get("startedAt")
        is_broken |= ("ordinal" in raw and not is_number or is_number and suffix not in (None, supplied)
                      or status not in IDLE_STATUSES or started is not None and utc_seconds(started) is None)
        rows.append((raw["runId"], suffix if suffix is not None else supplied if is_number else None, status,
                     started is not None))
    numbers = [row[1] for row in rows if row[1] is not None]
    # A strictly falling list is ordered for every pair, also across rows without a number.
    is_broken |= any(a <= b for a, b in zip(numbers, numbers[1:])) or len({row[0] for row in rows}) < len(rows)
    return rows, is_broken


def classify_run_order(latest, bound, archived, recent):
    """(EQUAL or LATER, None), or (None, reason) when the last host run is no proof for the bound one.

    `recent` is the newest-first page of runs, or None. The host moves `latestRunId` back when a queued run is cancelled
    before its start, so only such a run can be newer than the latest one.
    """
    from .lead_turns import ordinal
    rows, is_contradictory = _page_rows(recent)
    places = {row[0]: place for place, row in enumerate(rows)}
    at_latest, at_bound = places.get(latest), places.get(bound)

    def number_of(run, place):
        number = ordinal(run)
        return rows[place][1] if number is None and place is not None else number

    latest_number, bound_number = number_of(latest, at_latest), number_of(bound, at_bound)
    for place, (run, number, status, was_started) in enumerate(rows):
        if run == latest or status == "cancelled" and not was_started:
            continue
        is_newer = latest_number is not None and number is not None and number > latest_number
        is_above = place < at_latest if at_latest is not None else None in (latest_number, number)
        is_contradictory |= is_newer or is_above
    is_contradictory |= None not in (at_latest, at_bound) and at_bound < at_latest

    has_numbers = None not in (latest_number, bound_number)
    if (not is_text(latest) or latest in archived
            or not is_contradictory and has_numbers and latest_number < bound_number):
        return None, STALE_GENERATION
    if is_contradictory or not is_text(bound):
        return None, UNORDERABLE
    if latest == bound:
        return EQUAL, None
    if (latest_number > bound_number if has_numbers
            else None not in (at_latest, at_bound) and at_latest < at_bound):
        return LATER, None
    return None, UNORDERABLE


# ---- one answer ----
def _time_problem(answer, now):
    if answer.stamp is None:
        return UNVERIFIED_TIME
    if answer.time is None:
        return "invalid_observed_at"
    age = now - answer.time
    return "future_observation" if age < -MAX_SKEW else "stale_observation" if age > MAX_AGE else None


def _shows_work(row):
    from sidebar.archive import IDLE_STATUSES
    return bool(row.get("status") is not None and row["status"] not in IDLE_STATUSES or row.get("activeRunId")
                or row.get("pendingRequestCount") or row.get("waitingForInput") or row.get("blockedOnThreadWait")
                or row.get("pendingBackgroundTasks"))


def _has_liveness(thread):
    """Whether the header has the fields that prove an idle thread. The host leaves out each flag that is not set, but
    a null proves nothing."""
    try:
        host_response.header(thread, "activeRunId", "pendingRequestCount")
    except ValueError:
        return False
    count = thread["pendingRequestCount"]
    return thread["activeRunId"] is None and type(count) is int and count == 0 and all(
        thread.get(name, ()) is not None for name in ("waitingForInput", "blockedOnThreadWait", "pendingBackgroundTasks"))


def _listed(answer, local, now):
    """A listing can only show work. An idle row is no proof and no error."""
    kind, named = parse_env_field(answer.args.get("environmentId"))
    if kind == "invalid" or named is not None and named not in local.environments:
        return None
    problem = _time_problem(answer, now)
    if problem in (None, UNVERIFIED_TIME) and any(map(_shows_work, answer.rows[local.worker])):
        return Observation(BUSY)
    return Observation(UNKNOWN, reason=problem) if problem == UNVERIFIED_TIME else None


def _assess(answer, local, links, bound_run, archived, now):
    """The Observation of one readable answer, or None when it has nothing to say."""
    if answer.tool == LIST:
        return _listed(answer, local, now)
    problem = _scope_problem(answer, local, links)
    if problem:
        return Observation(UNKNOWN, reason=problem)
    problem = _time_problem(answer, now)
    thread = None if answer.failure else answer.result["thread"]
    if thread and problem in (None, UNVERIFIED_TIME) and _shows_work(thread):
        return Observation(BUSY)
    if problem:
        return Observation(UNKNOWN, reason=problem)
    seen = dict(observed_at=answer.stamp, time=answer.time, source=answer.source)
    if thread is None:
        return Observation(GONE, GONE, status="thread_not_found", **seen)
    if not _has_liveness(thread):
        return Observation(UNKNOWN, reason="missing_liveness_evidence")
    latest = thread.get("latestRunId")
    relation, problem = classify_run_order(latest, bound_run, archived, answer.result.get("recentRuns"))
    if problem:
        return Observation(UNKNOWN, reason=problem)
    return Observation(IDLE, relation, None, latest, thread["status"], **seen)


def _combine(found):
    """One observation from all answers about a Worker. Work that any usable answer shows is a veto."""
    usable = [seen for seen in found if seen.state in (IDLE, GONE)]
    problems = [seen for seen in found if seen.state == UNKNOWN]
    vetoes = [seen for seen in problems if seen.reason in (STALE_GENERATION, UNORDERABLE, CONFLICTING_LINK)]
    is_busy = any(seen.state == BUSY for seen in found)
    if usable and (is_busy or len({seen.state for seen in usable}) > 1):
        return Observation(UNKNOWN, reason=CONFLICTING_ANSWERS)
    if is_busy:
        return Observation(BUSY)
    if usable and not vetoes:
        return max(usable, key=lambda seen: seen.time)
    return (vetoes or problems or [Observation(UNKNOWN)])[-1]


class Evidence:
    """All answers of one command. `errors` are the inputs that could not be read at all."""

    def __init__(self):
        self.errors, self._answers, self._by_thread, self._attached = [], [], {}, set()

    def add(self, answers):
        for answer in answers:
            self._answers.append(answer)
            for thread in answer.threads:
                self._by_thread.setdefault(thread, []).append(answer)

    def links(self, workers):
        """The concrete environments that the reads of these Workers show in their links."""
        from .lead_evidence import environment_of
        found = {parse_env_field(environment_of(answer.result["thread"]))[1] for worker in workers
                 for answer in self._by_thread.get(worker, ())
                 if answer.tool == READ and answer.defect is None and not answer.failure}
        return found - {None}

    def observe(self, local, *, links, bound_run, archived, now):
        """The Observation of this Worker. Its unreadable answers count as reported by the caller from now on."""
        answers = self._by_thread.get(local.worker, ()) if is_text(local.worker) else ()
        broken = [answer for answer in answers if answer.defect]
        self._attached |= {id(answer) for answer in broken}
        found = [_assess(answer, local, links, bound_run, archived, now) for answer in answers if not answer.defect]
        seen = _combine([item for item in found if item])
        return seen._replace(defects=tuple(sorted({answer.defect for answer in broken})))

    def unattached_errors(self):
        """The input errors that no task has reported, at most MAX_ERRORS."""
        rows = self.errors + [{"source": answer.source, "answer": answer.position, "reason": answer.defect}
                              for answer in self._answers if answer.defect and id(answer) not in self._attached]
        rows.sort(key=lambda row: (row["source"], row.get("answer", -1)))
        return rows[:MAX_ERRORS]
