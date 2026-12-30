"""The one verifier of host evidence, for `wip observe` and `group complete --worker-read` (I-4).

It only judges. The caller applies the judgment at the lease revision that was judged.
"""
from dataclasses import dataclass, field

from communication import host_response
from communication.contracts import require
from crossrepo import guard

from . import allocator, origins

TERMINAL = ("completed", "failed", "cancelled", "interrupted", "rolled_back")
MISSING_THREAD = "thread_not_found"


@dataclass
class Judgment:
    is_over: bool
    reason: str
    taken: list = field(default_factory=list)      # commands that need no further proof


def _held(reason, taken=()):
    return Judgment(False, reason, list(taken))


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def check_observation(data):
    """The closed shape of an observation. A malformed one fails, whatever it could prove."""
    require(isinstance(data, dict) and _is_text(data.get("environmentId")) and _is_text(data.get("threadId")),
            "invalid observation: environmentId and threadId are required")
    form = set(data) - {"environmentId", "threadId"}
    if form == {"run"}:
        run = data["run"]
        require(isinstance(run, dict) and set(run) == {"runId", "status", "idle"} and _is_text(run["runId"])
                and _is_text(run["status"]) and type(run["idle"]) is bool, "invalid observation: run")
    elif form == {"pages", "idle"}:
        require(isinstance(data["pages"], (list, dict)) and data["pages"] and type(data["idle"]) is bool,
                "invalid observation: pages")
    elif form == {"error"}:
        error = data["error"]
        require(isinstance(error, dict) and set(error) == {"_tag", "code", "message"}
                and all(isinstance(value, str) for value in error.values()), "invalid observation: error")
    else:
        require(False, "invalid observation: give exactly one of run, pages with idle, or error")
    return data


def _run_of(lease):
    """The bound run of a flow lease."""
    if lease["runId"]:
        return lease["runId"]
    record = origins.flow(lease["origin"])
    return record.get("run") if origins.holds(record, lease["request"]) else None


def _judge_run(lease, run_id, status, is_idle):
    if not lease["request"]:
        return _held("marked_run_required")
    if run_id != _run_of(lease):
        return _held("not_the_bound_run")
    if status not in TERMINAL or not is_idle:
        return _held("not_finished")
    return Judgment(True, "run_ended")


def proven_by_origin(lease):
    """Commands that the group record shows as rejected."""
    if lease["request"]:
        return []
    group = origins.group(lease["origin"])
    return [item["commandId"] for item in lease["commands"]
            if origins.command(group, item["commandId"]).get("status") == "rejected"]


def _messages(pages, thread):
    """The complete saved messages of this thread, or an error."""
    return guard._worker_messages(guard._saved_pages(pages), thread)


def _head(pages):
    """The thread header of the newest page, or an empty one."""
    page = pages[0].get("page") if isinstance(pages, list) and pages and isinstance(pages[0], dict) else pages
    head = page.get("thread") if isinstance(page, dict) else None
    return head if isinstance(head, dict) else {}


def _shown_idle(pages):
    """What the newest header says itself: idle, busy or damaged, or None for a header that leaves it open."""
    try:
        head = host_response.header(_head(pages))
    except ValueError:
        return False
    if head.get("activeRunId") is not None or head.get("pendingRequestCount", 0) != 0:
        return False
    return True if {"activeRunId", "pendingRequestCount"} <= head.keys() else None


def _judge_pages(lease, thread, pages, is_idle):
    taken = proven_by_origin(lease)
    if lease["commands"] and len(taken) == len(lease["commands"]) and not lease["request"]:
        return Judgment(True, "commands_rejected", taken)
    try:
        found = _messages(pages, thread)
        # The header is part of the same reading, so it wins over the flag of the caller.
        is_idle = is_idle and _shown_idle(pages) is not False
        if not is_idle or any(run.get("status") not in TERMINAL for run in found.runs.values()):
            return _held("not_idle", taken)
        if lease["request"]:
            run = _run_of(lease)
            return _judge_run(lease, run, found.runs.get(run, {}).get("status"), is_idle) if run else _held("no_bound_run")
        for item in lease["commands"]:
            if item["commandId"] in taken:
                continue
            if item["pending"]:
                return _held("unconfirmed_send", taken)
            if guard.marked_status(found, item["marker"], item["sender"]) not in TERMINAL:
                return _held("not_finished", taken)
    except origins.READ_ERRORS as exc:
        return _held(str(exc) if type(exc) is ValueError else "invalid_pages", taken)
    return Judgment(True, "marked_runs_ended")


def judge(lease, thread, observation):
    """Whether this evidence ends the lease. `thread` is the one recorded for it, or None."""
    if observation["environmentId"] not in ("local", lease["origin"]["environment"]):
        return _held("another_environment")
    if thread is None:
        return _held("no_recorded_thread")
    if observation["threadId"] != thread:
        return _held("another_thread")
    if "error" in observation:
        if observation["error"]["code"] != MISSING_THREAD:
            return _held("read_failed")
        if lease["state"] == "reserved" or any(item["pending"] for item in lease["commands"]):
            return _held("unconfirmed_send")
        # The host cancels every run of a thread that it deletes.
        return Judgment(True, MISSING_THREAD)
    if "run" in observation:
        run = observation["run"]
        return _judge_run(lease, run["runId"], run["status"], run["idle"])
    return _judge_pages(lease, thread, observation["pages"], observation["idle"])


def is_running(lease, thread, pages):
    """Whether the pages show a marked run of this lease as running, so that a steer can join it (I-7)."""
    if pages is None or not thread or lease["state"] != "active":
        return False
    try:
        found = _messages(pages, thread)
    except origins.READ_ERRORS:
        return False
    for item in lease["commands"]:
        try:
            if not item["pending"] and guard.marked_status(found, item["marker"], item["sender"]) == "running":
                return True
        except ValueError:
            continue
    return False


def shows_idle(pages):
    """The idle flag that saved pages carry themselves: no active run and no pending request in the newest page."""
    return _shown_idle(pages) is True


def close(registry, lease, judgment, *, observed=True):
    """Apply a judgment to the lease it was made for."""
    if judgment.is_over:
        allocator.release(registry, lease, observed=observed)
        return
    lease["suspect"] = True
    if judgment.taken:
        lease["commands"] = [item for item in lease["commands"] if item["commandId"] not in judgment.taken]
        lease["revision"] += 1
