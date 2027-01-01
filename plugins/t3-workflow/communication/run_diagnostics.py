"""Read-only diagnosis of the managed test-gate run that a task worktree has recorded.

`policy/run_watch.py` enforces the limits of a living run and `policy/stale_run.py` ends a run. This module only reads
their record, asks `process_identity` about the recorded processes and names what the owner can do. It sends no signal
that ends a process and writes nothing.
"""
from collections import namedtuple
import re
import shlex
import time
import unicodedata

from policy import process_identity, stale_run
from policy.process_identity import OWNED_LIVE, PROVEN_GONE
from policy.process_identity import UNKNOWN as UNKNOWN_PROCESS
from policy.run_watch import LIMIT_SECONDS, LOCK_WAIT_SECONDS, MAX_SAFE_INT, STALLED, TIMED_OUT

from .contracts import digest, validate
from .host_response import is_text
from .worker_observations import Evidence, GONE, IDLE, utc_seconds

ORPHAN_TASK, RECEIPT_UNCERTAIN = "orphan_running_task", "orphan_receipt_uncertain"
TERMINATION_UNSETTLED, RUN_STALE = "test_gate_termination_unsettled", "test_gate_run_stale"
RUN_ORPHANED, RUN_STALLED = "test_gate_run_orphaned", "test_gate_run_stalled"
RUN_TIMED_OUT, HOLDER_STALLED = "test_gate_run_timed_out", "test_gate_lock_holder_stalled"
PROBE_ERROR, OBSERVATION_ERROR = "test_gate_probe_error", "worker_observation_error"
CODES = (ORPHAN_TASK, RECEIPT_UNCERTAIN, TERMINATION_UNSETTLED, RUN_STALE, RUN_ORPHANED, RUN_STALLED, RUN_TIMED_OUT,
         HOLDER_STALLED, PROBE_ERROR, OBSERVATION_ERROR)

# The time that a run gets to settle its own timeout before anybody else reports it.
GRACE = 30.0
UNCONFIRMED_CLAIM = 120.0
LEGACY_WALL = 1800.0
HEARTBEAT_TOLERANCE = 2.0
PROBE_SECONDS, BUDGET_SECONDS = 1.0, 5.0
WATCH_UTC, LEGACY_ESTIMATE = "watch_utc", "legacy_estimate"
KILLABLE, INSPECT = "owned-live-killable", "unknown-inspect"
TERMINATING, INCOMPLETE = "terminating", "incomplete"

# What a finding about a task can name. `run` is the bound run of the Worker, never the run of the gate.
Subject = namedtuple("Subject", "group_id task_id request run worktree")
# `is_probed` is False without a look at the processes. `is_deferred` means that the record changed after that look.
Process = namedtuple("Process", "status reused reason is_pending group_ended is_probed is_deferred",
                     defaults=(False, False, True, False))
# `is_owned` tells that the worktree has an active run that belongs to this task. `has_run` is None when unverified.
# `observation_predates_gate` means that the Worker was read before that run was claimed, so it says nothing about now.
Gate = namedtuple("Gate", "items has_run run_id is_owned observation_predates_gate", defaults=(None, False, False))


class _Snapshots:
    """The process system for one observation. It also remembers whether the process list could be read."""

    def __init__(self, system):
        self._system, self.is_readable = system, True

    def __getattr__(self, name):
        return getattr(self._system, name)

    def snapshot(self, timeout=None):
        found = self._system.snapshot(timeout)
        self.is_readable = bool(found)
        return found


class Scan:
    """What the tasks of one command share: the time, the saved answers and the budget for process lists."""

    def __init__(self, evidence=None, *, now=None, system=None, budget=BUDGET_SECONDS):
        self.evidence = evidence or Evidence()
        self.now = time.time() if now is None else now
        self.system = system or process_identity.SYSTEM
        self._left = budget
        self._reads = {}

    def request_read(self, thread):
        self._reads[thread] = {"tool": "t3_thread_read", "args": {"threadId": thread}}

    def thread_reads(self):
        return list(self._reads.values())

    def observe(self, run):
        """(Process, the reason why its evidence is missing or None)."""
        if self._left <= 0:
            reason = "probe_budget_exhausted"
            return Process(UNKNOWN_PROCESS, False, reason, is_probed=False), reason
        system, began = _Snapshots(self.system), self.system.monotonic()
        try:
            seen = process_identity.observe(run, members=stale_run.witness_members(run), system=system,
                                            timeout=min(PROBE_SECONDS, self._left))
        finally:
            self._left -= max(0.0, self.system.monotonic() - began)
        process = Process(seen.status, seen.reused, seen.reason, seen.is_pending, seen.group_ended)
        is_missing = seen.status == UNKNOWN_PROCESS and not system.is_readable
        return process, "process_list_unavailable" if is_missing else None


# ---- the record ----
def _is_count(value, least=0, most=MAX_SAFE_INT):
    return type(value) is int and least <= value <= most


def _has_members(intent):
    rows = intent.get("members")
    return isinstance(rows, list) and all(
        isinstance(row, dict) and _is_count(row.get("pid"), 1) and is_text(row.get("start")) for row in rows)


def _broken_field(run):
    """The first field of an active run that breaks its identity, or None."""
    if not isinstance(run, dict):
        return "activeRun"
    checks = {"runId": is_text, "pid": _is_count, "pgid": _is_count,
              "startedAt": lambda value: utc_seconds(value) is not None}
    optional = {"runnerStart": is_text, "groupStart": is_text, "commandSummary": lambda value: isinstance(value, str),
                "cancel": lambda value: isinstance(value, dict) and _has_members(value)}
    return next((name for name, is_valid in {**checks, **optional}.items()
                 if (name in checks or name in run) and not is_valid(run.get(name))), None)


class Watch:
    """The usable part of `activeRun.watch`. A broken field disables only what depends on it. `errors` has the broken
    fields by reason."""

    def __init__(self, run, now):
        raw = run.get("watch")
        self.now, self.is_legacy, self.errors = now, raw is None, {}
        self.raw = raw if isinstance(raw, dict) else {}
        self.claimed = utc_seconds(run["startedAt"])
        self.started = self.progress = self.heartbeat_until = self.quiet = self.wall = self.termination = None
        self.holder_stalled_at = None
        self.is_unstarted = self.is_timed = False
        if self.is_legacy:
            return
        if not isinstance(raw, dict):
            self._refuse("watch")
            return
        self._read()

    def _refuse(self, field, reason="invalid_watch"):
        self.errors.setdefault(reason, []).append(field)

    def _moment(self, name):
        """The time of an optional field, or None. A time in the future would hold back a deadline for ever."""
        if name not in self.raw:
            return None
        moment = utc_seconds(self.raw[name])
        if moment is None or moment > self.now + GRACE:
            self._refuse(name)
            return None
        return moment

    def _number(self, name, **limits):
        if _is_count(self.raw.get(name), **limits):
            return self.raw[name]
        self._refuse(name)
        return None

    def _read(self):
        raw = self.raw
        self.quiet = self._number("quietTimeoutSeconds", most=LIMIT_SECONDS)
        self.wall = self._number("wallTimeoutSeconds", most=LIMIT_SECONDS)
        if raw.get("activity") not in ("running", "lock-wait"):
            self._refuse("activity")
        for name, is_valid in (("progressAfterLastLockWait", lambda value: type(value) is bool),
                               *((name, is_text) for name in ("quietSource", "wallSource")),
                               *((name, _is_count) for name in ("lockWaitProtectedMs", "lockWaitedSeconds",
                                                                "holderStalledCount")),
                               ("lastHolderStalledPid", lambda value: _is_count(value, 1))):
            if name in raw and not is_valid(raw[name]):
                self._refuse(name)
        self.started = self._moment("executionStartedAt")
        self.progress = self._moment("lastProgressAt")
        self._moment("lastOutputAt")
        if self._moment("lastHolderStalledAt") is not None:
            self.holder_stalled_at = raw["lastHolderStalledAt"]
        self._read_heartbeat()
        self._read_termination()
        if "executionStartedAt" not in raw:
            self.is_unstarted = not {"lastProgressAt", "lastOutputAt", "lastLockWaitAt"} & raw.keys()
            if not self.is_unstarted:
                self._refuse("executionStartedAt")
        broken = {field for fields in self.errors.values() for field in fields}
        if broken & {"activity", "lastProgressAt"}:
            self.quiet = None
        self.is_timed = self.started is not None and "termination" not in broken

    def _read_heartbeat(self):
        """The watch writes both fields of a heartbeat together, so an expiry alone proves nothing."""
        raw = self.raw
        if not {"lastLockWaitAt", "lockWaitExpiresAt"} & raw.keys():
            return
        beat = utc_seconds(raw.get("lastLockWaitAt"))
        until = utc_seconds(raw["lockWaitExpiresAt"]) if "lockWaitExpiresAt" in raw else None
        if (beat is None or beat > self.now + GRACE or "lockWaitExpiresAt" in raw
                and (until is None or abs(until - beat - LOCK_WAIT_SECONDS) > HEARTBEAT_TOLERANCE)):
            self._refuse("lastLockWaitAt" if "lastLockWaitAt" in raw else "lockWaitExpiresAt", "invalid_watch_heartbeat")
            return
        self.heartbeat_until = until if until is not None else beat + LOCK_WAIT_SECONDS

    def _read_termination(self):
        found = self.raw.get("termination")
        if "termination" not in self.raw:
            return
        moment = utc_seconds(found.get("triggeredAt")) if isinstance(found, dict) else None
        if (moment is None or moment > self.now + GRACE or found.get("phase") not in (TERMINATING, INCOMPLETE)
                or found.get("status") not in (STALLED, TIMED_OUT) or not _has_members(found)):
            self._refuse("termination")
            return
        self.termination = {"phase": found["phase"], "status": found["status"], "triggeredAt": found["triggeredAt"]}
        self.is_termination_overdue = found["phase"] == INCOMPLETE or self.now - moment > GRACE

    def overdue(self):
        """[(deadline, code, basis)] of each limit that is exceeded beyond the grace, the earliest first."""
        if self.is_legacy:
            limits = [(self.claimed + LEGACY_WALL, RUN_TIMED_OUT, LEGACY_ESTIMATE)]
        elif not self.is_timed:
            return []
        else:
            limits = [(self.started + self.wall, RUN_TIMED_OUT, WATCH_UTC)] if self.wall else []
            # The end of a heartbeat counts for every activity. The two clocks of the watch can disagree a little.
            is_protected = self.heartbeat_until is not None and self.now <= self.heartbeat_until
            if self.quiet and not is_protected:
                base = max(moment for moment in (self.started, self.progress, self.heartbeat_until)
                           if moment is not None)
                limits.append((base + self.quiet, RUN_STALLED, WATCH_UTC))
        # The sort is stable, so the wall limit wins a tie.
        return sorted((limit for limit in limits if self.now > limit[0] + GRACE), key=lambda limit: limit[0])

    def details(self):
        """The plain facts of the watch. Text is short and printable, and nested values stay out."""
        names = ("activity", "quietTimeoutSeconds", "wallTimeoutSeconds", "lockWaitProtectedMs",
                 "progressAfterLastLockWait", "executionStartedAt", "lastOutputAt", "lastProgressAt", "lastLockWaitAt",
                 "lockWaitExpiresAt", "lockWaitedSeconds", "lastHolderStalledAt", "holderStalledCount",
                 "lastHolderStalledPid")
        return {name: self.raw[name] for name in names if name in self.raw and (
            type(self.raw[name]) in (int, bool) or is_text(self.raw[name]) and len(self.raw[name]) <= 40
            and self.raw[name].isprintable())}

    def holder(self):
        """The warnings of the build guard about the process that holds the lock, or {}."""
        pid, count = self.raw.get("lastHolderStalledPid"), self.raw.get("holderStalledCount")
        found = {"lastHolderStalledPid": pid if _is_count(pid, 1) else None,
                 "holderStalledCount": count if _is_count(count, 1) else None,
                 "lastHolderStalledAt": self.holder_stalled_at}
        waited = self.raw.get("lockWaitedSeconds")
        found = {name: value for name, value in found.items() if value is not None}
        return {**found, "lockWaitedSeconds": waited} if found and _is_count(waited) else found


def command_label(summary):
    """The program of a command and the number of its arguments. Each argument can be a secret, so none is shown."""
    try:
        words = shlex.split(summary or "")
    except ValueError:
        return "command"
    while words and re.match(r"[A-Za-z_]\w*=", words[0]):
        words.pop(0)
    name = words[0].rsplit("/", 1)[-1] if words else ""
    if not re.fullmatch(r"[A-Za-z0-9._+-]{1,64}", name):
        return "command"
    return f"{name} (+{len(words) - 1} arguments)" if len(words) > 1 else name


# ---- recovery ----
def board_command(subject):
    return (f'python3 -B "$FLOW" group board --group {shlex.quote(subject.group_id)} '
            f'--task {shlex.quote(subject.task_id)} --json')


def _abort(subject, run_id, *, kill):
    """The recovery fields for a run that its owner can end."""
    command = (f'python3 -B "$TEST_GATE" abort-run --cwd {shlex.quote(str(subject.worktree))} '
               f'--run-id {shlex.quote(run_id)}' + (" --kill" if kill else ""))
    text = ("Inspect the gate status and the Worker first. Only with an explicit authorization, and after a new check of "
            "the run and the checkout, end the run with: " if kill else
            "No process of the run is left. From the managed host of this worktree, close the record with: ")
    return {"recovery": text + command, "recoveryCommand": command}


def _inspect(subject, text="The owner of the recorded processes is not proven. "):
    return {"recovery": text + "Inspect the gate status, the Worker and the recorded processes in the worktree, and "
                               "scan this task again: " + board_command(subject)}


def _recovery(subject, run_id, process):
    if process.is_deferred:
        return _inspect(subject, "The record changed after the look at its processes. ")
    if process.group_ended:
        return _abort(subject, run_id, kill=False)
    return _abort(subject, run_id, kill=True) if process.status == OWNED_LIVE else _inspect(subject)


_HOLDER_TEXT = ("The build guard reports that the holder of its lock stands still. Inspect CoreSimulator, DTServiceHub "
                "and the repository that owns the holder. Never end the holder process from here and never bypass the "
                "lock.")


# ---- findings ----
def item(code, subject, **fields):
    return {"code": code, "taskId": subject.task_id, **fields}


def probe_error(subject, reason, **fields):
    return item(PROBE_ERROR, subject, reason=reason, **{"recovery": _inspect(subject, "")["recovery"], **fields})


def _early_read(subject, run, worker):
    """The error about a Worker that was read as ended before this run was claimed, or None."""
    claimed = utc_seconds(run.get("startedAt")) if isinstance(run, dict) else None
    if worker.state not in (IDLE, GONE) or claimed is None or worker.time >= int(claimed):
        return None
    rid = run.get("runId")
    return item(OBSERVATION_ERROR, subject, reason="observation_predates_gate_run",
                **({"gateRunId": rid} if is_text(rid) else {}))


def _primary(subject, run, watch, process, worker, common):
    """The one finding that explains the run best, or None."""
    run_id, termination = run["runId"], watch.termination
    eligibility = KILLABLE if process.status == OWNED_LIVE and not process.is_deferred else INSPECT
    if not process.is_deferred:
        if termination and watch.is_termination_overdue:
            recovery = ("group_ended_settle" if process.group_ended
                        else "owned_live_killable" if process.status == OWNED_LIVE else "unknown_inspect")
            return item(TERMINATION_UNSETTLED, subject, **common, terminationRecoveryClass=recovery,
                        **_recovery(subject, run_id, process))
        if process.status == PROVEN_GONE:
            return item(RUN_STALE, subject, **common, **_abort(subject, run_id, kill=False))
        # A claim without a process group is about to start its command.
        is_starting = process.is_pending and run["pgid"] == 0 and watch.now - watch.claimed <= GRACE
        is_ended = worker.state in (IDLE, GONE) and worker.time >= int(watch.claimed)
        if is_ended and process.is_probed and not is_starting:
            return item(RUN_ORPHANED, subject, **common, workerState=worker.state, latestRunRelation=worker.relation,
                        observedAt=worker.observed_at, abortEligibility=eligibility,
                        **_recovery(subject, run_id, process._replace(group_ended=False)))
    if termination:
        return None
    limits = watch.overdue()
    if not limits:
        return None
    (deadline, code, basis), others = limits[0], limits[1:]
    return item(code, subject, **common, basis=basis, abortEligibility=eligibility,
                overdueSeconds=int(watch.now - deadline), alsoOverdue=[other for _, other, _ in others],
                **_recovery(subject, run_id, process._replace(group_ended=False)))


def _assess(subject, run, process, missing, worker, now):
    """(the findings about the run, the errors of its evidence)."""
    watch = Watch(run, now)
    common = {"gateRunId": run["runId"], "runId": subject.run, "request": subject.request,
              "worktreePath": subject.worktree, "pid": run["pid"], "pgid": run["pgid"],
              "processStatus": process.status, "reused": process.reused, "reason": process.reason,
              "commandSummary": command_label(run.get("commandSummary")), "startedAt": run["startedAt"],
              "watch": None if watch.is_legacy else watch.details(), "termination": watch.termination}
    found = [_primary(subject, run, watch, process, worker, common)]
    holder = watch.holder()
    if holder:
        found.append(item(HOLDER_STALLED, subject, **{**common, **holder}, recovery=_HOLDER_TEXT))
    known = {"gateRunId": run["runId"], "processStatus": process.status}
    errors = [probe_error(subject, reason, fields=fields, **known) for reason, fields in watch.errors.items()]
    if watch.is_unstarted and now - watch.claimed > UNCONFIRMED_CLAIM and process.status != PROVEN_GONE:
        errors.append(probe_error(subject, "unconfirmed_claim_overdue", **known))
    if missing:
        errors.append(probe_error(subject, missing, **known))
    errors.append(_early_read(subject, run, worker))
    return [finding for finding in found if finding], [error for error in errors if error]


def _probe_view(run, now):
    """The run for the process proof. Members of a broken watch are no witnesses."""
    watch = run.get("watch")
    is_usable = watch is None or Watch(run, now).termination or isinstance(watch, dict) and "termination" not in watch
    return run if is_usable else {**run, "watch": None}


def _identity(run):
    return [run.get(name) for name in ("runId", "pid", "pgid", "startedAt", "runnerStart", "groupStart")]


def _intent(run):
    watch = run.get("watch")
    return [run.get("cancel"), watch.get("termination") if isinstance(watch, dict) else None]


def active_run(test_gate):
    return test_gate.get("activeRun") if isinstance(test_gate, dict) else None


def examine(scan, subject, test_gate, worker, *, check_owner, reread):
    """The Gate of one worktree.

    `check_owner` raises ValueError when the worktree does not belong to the task. `reread` returns the testGate of the
    same file again, and raises ValueError when it cannot be read.
    """
    run = active_run(test_gate)
    if run is None and (test_gate is None or isinstance(test_gate, dict)):
        return Gate([], False)
    try:
        check_owner()
    except ValueError as exc:
        return Gate([probe_error(subject, "ownership_mismatch", detail=str(exc)[:200])], None)
    field = _broken_field(run) if isinstance(test_gate, dict) else "testGate"
    if field:
        reason = "malformed_test_gate" if field == "testGate" else "malformed_active_run"
        early = _early_read(subject, run, worker) if field != "testGate" else None
        return Gate([probe_error(subject, reason, field=field), *([early] if early else [])], None, None,
                    run is not None, early is not None)
    process, missing = scan.observe(_probe_view(run, scan.now))
    found, errors = _assess(subject, run, process, missing, worker, scan.now)
    is_early = _early_read(subject, run, worker) is not None
    if not found:
        return Gate(errors, True, run["runId"], True, is_early)
    try:
        current = active_run(reread())
    except ValueError:
        return Gate(errors, None, None, True, is_early)
    if current is None:
        early = _early_read(subject, run, worker)
        return Gate([early] if early else [], False, None, False, is_early)
    if _broken_field(current) or _identity(current) != _identity(run):
        # No process of this run was probed, but its claim can still be later than the read of the Worker.
        early = _early_read(subject, current, worker) or _early_read(subject, run, worker)
        return Gate([early] if early else [], True, None, True, early is not None)
    if current != run:
        if _intent(current) != _intent(run):
            process = process._replace(is_deferred=True)
        found, errors = _assess(subject, current, process, missing, worker, scan.now)
    return Gate(found + errors, True, run["runId"], True, is_early)


# ---- notification ----
def _termination_state(found):
    return [found["termination"]["phase"], found["termination"]["status"], found["terminationRecoveryClass"]]


_ABORT_TEXT = {KILLABLE: "The run is proven to be its own live process group, so an authorized abort can end it.",
               INSPECT: "The owner of its processes is not proven, so it can only be inspected."}
_SETTLE_TEXT = {"group_ended_settle": "Its process group has ended, so the record can be settled without a signal.",
                "owned_live_killable": _ABORT_TEXT[KILLABLE], "unknown_inspect": _ABORT_TEXT[INSPECT]}
_WORKER_TEXT = {IDLE: "idle", GONE: "gone from the host"}
_ORDER_TEXT = {"equal": "the bound run was its last one", "later": "a later run has followed the bound one",
               GONE: "no run can be read"}

# For each actionable code: the state that its recovery depends on, and its text as a function of the same values.
_ACTIONABLE = {
    ORPHAN_TASK: (
        lambda found: [found["workerState"], found["latestRunRelation"]],
        lambda state: f"The bound Worker is {_WORKER_TEXT[state[0]]} ({_ORDER_TEXT[state[1]]}), but its request has no "
                      "report. Read the Worker and its worktree before a decision about the open request."),
    TERMINATION_UNSETTLED: (
        _termination_state,
        lambda state: f"The timeout of its test-gate run ({state[1]}) is not settled (phase {state[0]}). "
                      + _SETTLE_TEXT[state[2]]),
    RUN_STALE: (
        lambda found: [found["reused"]],
        lambda state: "Its recorded test-gate run has no living process"
                      + (", and a recorded ID belongs to another process or boot" if state[0] else "")
                      + ". The record can be closed without a signal."),
    RUN_ORPHANED: (
        lambda found: [found["workerState"], found["abortEligibility"]],
        lambda state: f"Its Worker is {_WORKER_TEXT[state[0]]}, but its test-gate run is still recorded. "
                      + _ABORT_TEXT[state[1]]),
    **{code: (lambda found: [found["basis"], found["abortEligibility"]],
              lambda state, text=text: text + (" (estimated, because the record has no watch). "
                                               if state[0] == LEGACY_ESTIMATE else ". ") + _ABORT_TEXT[state[1]])
       for code, text in ((RUN_STALLED, "Its test-gate run is silent beyond the quiet limit"),
                          (RUN_TIMED_OUT, "Its test-gate run is beyond the wall limit"))},
    HOLDER_STALLED: (
        lambda found: [found.get("lastHolderStalledPid", "none")],
        lambda state: f"Its test-gate run waits for a build lock whose holder (PID {state[0]}) stands still. Inspect "
                      "CoreSimulator, DTServiceHub and the repository of the holder, and never end that process."),
}


def notification(group, found):
    """The `group notify` payload of an actionable finding, or None.

    The ID is a digest of everything that the payload depends on. So a repeated scan gives the same payload, and a
    change of the possible recovery gives a new ID.
    """
    if found["code"] not in _ACTIONABLE:
        return None
    state_of, text_of = _ACTIONABLE[found["code"]]
    state = state_of(found)
    task, request, run, gate_run = (found.get(name) for name in ("taskId", "request", "runId", "gateRunId"))
    identity = [group["groupId"], group.get("epoch"), task, request, run, gate_run, found["code"], state]
    names = "".join(f", {label} {value}" for label, value in (("request", request), ("Worker run", run),
                                                             ("gate run", gate_run)) if value)
    summary = "".join(char for char in f"Task {task}{names}: {text_of(state)}"
                      if unicodedata.category(char)[0] != "C")[:2000]
    payload = {"version": 1, "groupId": group["groupId"], "notificationId": "diag-" + digest(identity)[:16],
               "kind": "milestone", "terminal": True, "epoch": group.get("epoch"), "taskId": task, "summary": summary,
               "state": found["code"], "originKind": "dispatcher-gate"}
    for name, value in (("originRunId", run), ("originRequest", request)):
        try:
            validate("group-notification", {**payload, name: value})
            payload[name] = value
        except ValueError:
            pass  # An optional origin that does not fit the schema is left out.
    try:
        return validate("group-notification", payload)
    except ValueError:
        return None
