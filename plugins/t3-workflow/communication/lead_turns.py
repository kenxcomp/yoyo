"""Host runs of the lead since it took over, in one sidecar for each group.

T3 numbers the runs of a thread, so the count is a difference of two ordinals and no tally: several reports in one run
change nothing, and a run without a report is covered by the next one. The sidecar is outside `groups/`, whose strict
scan reads every JSON file. A report never fails or changes the turn that sends it, and the board only reads.
"""
import re

from autonomous.session import acceptance, takeovers

from .contracts import decode, require
from .group_store import atomic_write_json, file_lock, find_group, groups_root, read_private_json
from .host_response import header

DEFAULT_THRESHOLD = 20
_NUMBER = re.compile(r"[1-9][0-9]{0,8}")
_ORDINAL = re.compile(r"ordinal:(\d+)$")
_NAMES = ("period", "baseline", "lastSeen", "remindedAt")


def ordinal(run_id):
    """The number at the end of a run ID, or None. The retirement has the same reader, but no command here loads it."""
    found = _ORDINAL.search(run_id) if isinstance(run_id, str) else None
    return int(found.group(1)) if found else None


# ---- configuration ----
def parse_threshold(value):
    """The number of the option, or None without it."""
    if value is None:
        return None
    number = int(value) if isinstance(value, str) and _NUMBER.fullmatch(value) else value
    require(type(number) is int and number >= 1, "invalid lead refresh threshold: it must be a positive integer")
    return number


def threshold(group):
    stored = group.get("leadRefreshThreshold")
    return stored if type(stored) is int and stored >= 1 else DEFAULT_THRESHOLD


# ---- the sidecar ----
def _path(repo, group):
    return groups_root(repo) / "lead-turns" / f"{group['groupId']}.json"


def _load(path):
    """The checked sidecar, or None without a file. Raises for a damaged one."""
    if not path.exists() and not path.is_symlink():
        return None
    data = read_private_json(path)
    require(isinstance(data, dict) and isinstance(data.get("leadThreadId"), str)
            and all(type(data.get(name)) is int and data[name] >= 0 for name in _NAMES)
            and data["lastSeen"] >= data["baseline"], "damaged turn count")
    return data


def _is_current(data, group):
    return bool(data) and (data["leadThreadId"], data["period"]) == (group["leadThreadId"], takeovers(group))


def _turns(data, group):
    return data["lastSeen"] - data["baseline"] if _is_current(data, group) else 0


def _counts(group, turns):
    limit = threshold(group)
    return {"leadTurnsSinceRotate": turns, "leadRefreshThreshold": limit, "leadRefreshDue": turns >= limit}


def board_fields(repo, group):
    """The three board fields. A missing, damaged or stale sidecar reads as 0."""
    try:
        turns = _turns(_load(_path(repo, group)), group)
    except (ValueError, OSError, RecursionError):
        turns = 0
    return _counts(group, turns)


def rotation_field(group):
    """The handoff on the board, as {"leadRotation": …}, or {} without one."""
    found = group.get("leadRotation")
    names = ("handoffId", "state", "expiresAt", "fromLeadThreadId", "fromLeadLink", "toLeadThreadId", "toLeadLink")
    return {"leadRotation": {name: found.get(name) for name in names}} if isinstance(found, dict) else {}


# ---- a report ----
def own_run(raw, lead):
    """The ordinal of the run that executes now, from the host's answer about the lead's own thread, or None."""
    try:
        thread = header(decode(raw).get("thread"), "threadId", "activeRunId")
        return ordinal(thread["activeRunId"]) if thread["threadId"] == lead else None
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def _first(group, seen):
    """The start of a count. The accepting run is excluded, and every later one counts, also if it was not reported."""
    accepted = acceptance(group)
    number = ordinal(accepted.get("runId")) if accepted else None
    baseline = seen - 1 if number is None else number
    return {"leadThreadId": group["leadThreadId"], "period": takeovers(group), "baseline": max(baseline, 0),
            "lastSeen": max(baseline, seen), "remindedAt": 0}


def _advance(group, known, seen, reset):
    """(the next sidecar, whether to remind now)."""
    data = {**known, "lastSeen": max(known["lastSeen"], seen)} if _is_current(known, group) else _first(group, seen)
    if reset:
        return {**data, "baseline": seen, "lastSeen": max(data["lastSeen"], seen), "remindedAt": 0}, False
    turns, limit = _turns(data, group), threshold(group)
    reached = turns - turns % limit
    remind = reached > data["remindedAt"]
    return {**data, "remindedAt": reached if remind else data["remindedAt"]}, remind


def _store(repo, group, lead, seen, reset):
    """(group, turns, reason, remind) of one report under the lock of the sidecar."""
    path = _path(repo, group)
    try:
        # A leaf lock that never waits. Its rank is the one of the other private hook files.
        with file_lock(path.with_suffix(".lock"), "hook_state", timeout=0):
            group = find_group(repo, group_id=group["groupId"], strict=False)
            reason = _refusal(group, lead)
            if reason:
                return group, 0, reason, False
            try:
                known = _load(path)
            except (ValueError, OSError, RecursionError):
                if not reset:
                    return group, 0, "sidecar_damaged", False
                known = None
            data, remind = _advance(group, known, seen, reset)
            if data != known:
                try:
                    if reset and path.is_symlink():
                        path.unlink()
                    atomic_write_json(path, data)
                except (ValueError, OSError):
                    return group, _turns(known, group), "write_failed", False
            return group, _turns(data, group), None, remind
    except (ValueError, OSError) as exc:
        return group, 0, "lock_busy" if getattr(exc, "is_lock_busy", False) else "write_failed", False


def _refusal(group, lead):
    if group is None:
        return "unknown_group"
    if group.get("status", "active") != "active":
        return "group_closed"
    return None if group["leadThreadId"] == lead else "not_lead"


def report(repo, *, group_id, lead, read, reset=False):
    """The answer of `group lead-turn`. `read` returns the raw host answer. Nothing here raises for bad evidence."""
    try:
        group = find_group(repo, group_id=group_id, strict=False)
    except (ValueError, OSError):
        group = None
    turns, remind, reason = 0, False, _refusal(group, lead)
    if reason is None:
        try:
            seen = own_run(read(), lead)
        except (OSError, ValueError):
            seen = None
        if seen is None:
            reason = "evidence_unusable"
        else:
            group, turns, reason, remind = _store(repo, group, lead, seen, reset)
    counts = board_fields(repo, group) if group and reason else _counts(group or {}, turns)
    return {"groupId": group_id, "recorded": reason is None, "reason": reason, **counts, "remind": remind}
