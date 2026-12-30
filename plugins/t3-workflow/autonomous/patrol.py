"""Transitions of the patrol schedule and their host calls.

One command decides every transition from the recorded operation and a schedule state that the host reported for it.
The intent of a pause is written before the final scan, and the scan is complete before the pause call is returned. So
work that arrives meanwhile is either seen by the scan, or its writer sees the intent and wakes the Dispatcher.
"""
import argparse
from copy import deepcopy
import sys
from pathlib import Path
from uuid import uuid4

from communication.contracts import decode, require
from communication.group_store import (
    autonomous_group_paths, file_lock, find_group, group_transaction, normalize_target_ref, now_iso, require_active_group,
)

from . import idle, pr_evidence, session
from .session import ACTIVE, IDLE_PAUSED, PAUSE, REBIND, reason


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _parse(argv):
    parser = _Parser(prog="t3-autonomous-patrol", description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("patrol-check", "resolve-pending"):
        command = commands.add_parser(name, allow_abbrev=False)
        for option in ("--group", "--target-ref", "--session", "--lead"):
            command.add_argument(option, required=True)
        if name == "patrol-check":
            command.add_argument("--file", help="the host answers with the request of the last answer, or - for stdin")
        else:
            command.add_argument("--id", required=True)
            command.add_argument("--evidence", required=True)
    return parser.parse_args(argv)


def _owned(group, args):
    """The active group of this caller. Everyone except the current lead is refused."""
    require_active_group(group, args.group)
    require(group["targetRef"] == normalize_target_ref(args.target_ref), "--target-ref does not match the project group")
    require(group["leadThreadId"] == args.lead, "only the current lead of the group may run this command")
    return group


class Check:
    """One `patrol-check` under the session lock."""

    def __init__(self, repo, args, group, path):
        self.repo, self.args, self.group, self.path = repo, args, group, path
        self.data = session.select(path, group, args.session)
        self.before = deepcopy(self.data)
        self.evidence = None
        self._scan = None

    # ---- facts ----
    @property
    def bound(self):
        return self.data["schedule"]["scheduledTaskId"]

    @property
    def operation(self):
        return session.operation(self.data)

    @property
    def scan(self):
        if self._scan is None:
            self._scan = idle.scan(self.repo, self.group, self.data)
        return self._scan

    @property
    def needs_former_leads(self):
        """A rebind of this ownership period was only answered after the former leads had ended."""
        found = self.operation
        answered = found and found["kind"] == REBIND and found["transfers"] == session.takeovers(self.group)
        return session.has_open_takeover(self.group, self.data) and not answered

    def _pause_snapshot(self, operation_id, digest):
        # A digest of its own, so that no other request can pass for the one that came with the pause call.
        return idle.digest([PAUSE, operation_id, digest])

    # ---- answers ----
    def _save(self):
        if self.data != self.before:
            session.save(self.path, self.data)
            self.before = deepcopy(self.data)

    def _answer(self, action, purpose, *, snapshot=None, counted=False, reasons=(), **fields):
        found = self.operation
        answer = {
            "action": action, "sessionId": self.data["sessionId"], "groupId": self.group["groupId"],
            "operationId": found["id"] if found else None, "patrolState": session.patrol_state(self.data),
            "request": session.request(purpose, snapshot=snapshot, operation_id=found["id"] if found else None),
            "reasons": list(reasons), **fields,
            "checkCommand": session.check_command(self.group["groupId"], self.group["targetRef"], self.data["sessionId"],
                                                  self.args.lead),
        }
        if counted:
            counts, items = self.scan.counts, dict(self.scan.items)
            if self.evidence:
                counts["openPullRequests"], items["openPullRequests"] = self.evidence.count, self.evidence.urls
            answer.update(counts=counts, items={name: rows for name, rows in items.items() if rows})
        return answer

    def _ownership_reads(self):
        """The state of the schedule, and of each turn that could still change it."""
        found = [{"tool": "list_scheduled_tasks", "args": {"scheduledTaskId": self.bound}}] if self.bound else []
        if self.needs_former_leads:
            found += [{"tool": "t3_thread_read", "args": {"threadId": thread}}
                      for thread in session.former_leads(self.group, self.data)]
        return found

    def _observe(self, purpose, *reasons):
        reads = self._ownership_reads()
        if self.scan.sources:
            reads += pr_evidence.reads(self.scan.sources)
            reads += [call for call in (self.evidence.further if self.evidence else []) if call not in reads]
        return self._answer("observe", purpose, snapshot=self.scan.digest, counted=True, reads=reads,
                            reasons=[*reasons, *self.scan.reasons, *(self.evidence.reasons if self.evidence else [])])

    # ---- the check table ----
    def run(self, seen):
        if seen is None:
            return self._rebind() if not self.bound and not self.needs_former_leads else self._observe("check")
        purpose = seen.request["purpose"]
        stale = self._stale(seen)
        if stale:
            return self._observe(purpose, stale)
        kind, schedule_id, schedule = seen.schedule() or (None, None, None)
        if kind is None and self.bound:
            return self._observe(purpose, reason("schedule_missing"))
        if kind == "error":
            return self._observe(purpose, reason("host_error", None, schedule_id))
        rebinding = self.operation and self.operation["kind"] == REBIND
        require(rebinding or not self.bound or schedule_id == self.bound,
                "the answer shows another schedule than the bound one; pass the state of the bound schedule. "
                "Delete a schedule that you just created")
        if self.needs_former_leads:
            # The follow-up of a confirmed rotation moves the watches after this check, so they cannot hold it up.
            strict = session.acceptance(self.group) is None
            blocked = list(filter(None, (seen.lead_reason(thread, strict=strict)
                                         for thread in session.former_leads(self.group, self.data))))
            if blocked:
                return self._answer("wait", purpose, reads=self._ownership_reads(), reasons=blocked)
        if rebinding and kind == "found" and schedule_id != self.bound:
            return self._adopt(schedule)
        if kind != "found" or not self.bound:
            return self._rebind()
        if schedule["boundThreadId"] != self.group["leadThreadId"]:
            return self._answer("takeover", "settle", reads=self._ownership_reads(), hostCall={
                "tool": "delete_scheduled_task", "args": {"scheduledTaskId": self.bound}})
        self._note_owner()
        return self._enabled(purpose, seen) if schedule["enabled"] else self._paused(purpose, seen)

    def _stale(self, seen):
        found = self.operation
        if seen.request["operationId"] != (found["id"] if found else None):
            return reason("operation_changed")
        if seen.age < 0:
            return reason("observation_future", pr_evidence.DIMENSION)
        return reason("observation_expired", pr_evidence.DIMENSION) if seen.age > pr_evidence.MAX_AGE else None

    def _note_owner(self):
        """The schedule was seen with the current lead, which ends a takeover."""
        if self.data["schedule"].get("transfers", 0) != session.takeovers(self.group):
            self.data["schedule"]["transfers"] = session.takeovers(self.group)
            if session.acceptance(self.group):
                # After a confirmed rotation the session also names its new Coordinator. Its scope key stays.
                self.data.update(coordinatorThreadId=self.group["leadThreadId"],
                                 coordinatorLink=self.group.get("leadLink") or "")

    def _run_patrols(self):
        """The host reported the schedule enabled. Nothing else removes an operation."""
        self.data.pop("patrolOperation", None)
        if "patrolState" in self.data:
            self.data["patrolState"] = ACTIVE

    def _new_operation(self, kind):
        self.data.update(patrolState=ACTIVE, patrolOperation={
            "id": "op-" + uuid4().hex[:12], "kind": kind, "issuedAt": now_iso(),
            "transfers": session.takeovers(self.group)})

    def _rebind(self):
        found = self.operation
        if not (found and found["kind"] == REBIND and found["transfers"] == session.takeovers(self.group)):
            self._new_operation(REBIND)
        self._save()
        label = self.data.get("scopeLabel") or self.group["targetRef"]
        return self._answer("rebind", "settle", reads=[], enabled=not session.keeps_pause(self.group, self.data),
                            title=f"Autonomous Mode Hourly Patrol ({label} / {self.data['sessionId']})")

    def _adopt(self, schedule):
        advice = "delete the schedule that you just created, or correct it, and run the check again"
        stays_paused = not schedule["enabled"] and session.keeps_pause(self.group, self.data)
        require(schedule["enabled"] or stays_paused, f"the new schedule is paused; {advice}")
        require(schedule["boundThreadId"] == self.group["leadThreadId"],
                f"the new schedule is not bound to the lead's own thread; {advice}")
        require(self.data["sessionId"] in (schedule.get("title") or ""),
                f"the title of the new schedule does not contain the session ID; {advice}")
        self.data["schedule"].update(scheduledTaskId=schedule["scheduledTaskId"], boundAt=now_iso())
        if isinstance(schedule.get("nextRunAt"), str):
            self.data["schedule"]["nextRunAt"] = schedule["nextRunAt"]
        self._note_owner()
        if stays_paused:
            # Bound before the proof is read, so the digest includes the new schedule. `_paused` settles or resumes it.
            self._new_operation(PAUSE)
            self._save()
            self._scan = None
            return self._observe("settle")
        self._run_patrols()
        self._save()
        return self._answer("active", "check")

    def _judge(self, seen):
        self.evidence = pr_evidence.evaluate(self.scan.sources, seen, self.scan.digest)
        return self.evidence

    def _paused(self, purpose, seen):
        found = self.operation
        if not found:
            self._save()
            return self._answer("paused_elsewhere", purpose)
        if found["kind"] == PAUSE and not self.scan.is_work:
            unchanged = seen.request["snapshot"] == self._pause_snapshot(found["id"], self.scan.digest)
            if not unchanged and not seen.has_pull_requests:
                self._save()
                return self._observe("settle")
            if unchanged or self._judge(seen).count == 0:
                self.data["patrolState"] = IDLE_PAUSED
                self._save()
                answer = self._answer("idle_paused", purpose, counted=True)
                answer["counts"]["openPullRequests"] = 0
                return answer
        self._save()
        return self._answer("resume", "settle", counted=True, hostCall=session.resume_call(self.data),
                            reasons=[*self.scan.reasons, *(self.evidence.reasons if self.evidence else [])])

    def _enabled(self, purpose, seen):
        if purpose == "settle":
            self._run_patrols()
            self._save()
            return self._answer("active", "check")
        if not self.scan.is_work:
            evidence = self._judge(seen)
            if evidence.count == 0:
                return self._pause()
            if not evidence.urls:
                self._run_patrols()
                self._save()
                return self._observe("check")
        return self._busy(self.scan.reasons + (self.evidence.reasons if self.evidence else []))

    def _busy(self, reasons):
        self._run_patrols()
        self._save()
        return self._answer("busy", "check", counted=True, reasons=reasons)

    def _pause(self):
        """Write the intent, then look a last time. Every grouped writer holds the group lock in shared or own mode."""
        proven = self.scan.digest
        with group_transaction(self.repo, self.group["targetRef"], stream=self.group.get("stream"), write=True) as group:
            _owned(group, self.args)
            require(session.takeovers(group) == session.takeovers(self.group),
                    "the ownership of the group has just changed; run the check again")
            self.group = group
            self._new_operation(PAUSE)
            self._save()
            self._scan = idle.scan(self.repo, group, self.data)
            if self.scan.is_work or self.scan.digest != proven:
                self.evidence = None
                changed = [] if self.scan.is_work else [reason("snapshot_changed", pr_evidence.DIMENSION)]
                return self._busy(self.scan.reasons + changed)
            counts = dict.fromkeys(idle.DIMENSIONS, 0)
            found = self.operation
            self.data.setdefault("idleHeartbeats", []).append({
                "operationId": found["id"], "at": now_iso(), "scheduledTaskId": self.bound, "counts": counts})
            self._save()
        return self._answer("pause", "settle", snapshot=self._pause_snapshot(found["id"], proven), counted=True,
                            hostCall={"tool": "schedule_task", "args": {"scheduledTaskId": self.bound, "enabled": False}})


def _load(source):
    raw = sys.stdin.buffer.read() if source == "-" else Path(source).read_bytes()
    try:
        return pr_evidence.Observation(decode(raw))
    except (UnicodeDecodeError, RecursionError):
        raise ValueError("--file is no valid JSON text") from None


def _resolve(data, args):
    """Close a Checklist B entry whose blocker has demonstrably ended."""
    evidence = args.evidence.strip()
    require(evidence, "--evidence needs the proof that the blocker has ended")
    rows = [row for row in data.get("pendingDecisions") or [] if isinstance(row, dict) and row.get("id") == args.id]
    require(len(rows) == 1, f"the session has no entry {args.id}; read the IDs with show")
    entry = rows[0]
    if entry.get("status") == "resolved":
        require(entry.get("resolutionEvidence") == evidence, f"{args.id} is already resolved with other evidence")
        return {"resolved": True, "changed": False, "pending": entry}
    entry.update(status="resolved", resolvedAt=now_iso(), resolutionEvidence=evidence)
    return {"resolved": True, "changed": True, "pending": entry}


def run(argv, repo="."):
    """The answer of one command. A refusal is a ValueError and writes nothing. No lock is held when this returns."""
    args = _parse(argv)
    seen = _load(args.file) if args.command == "patrol-check" and args.file is not None else None
    group = _owned(find_group(repo, group_id=args.group, strict=True), args)
    path, lock = autonomous_group_paths(repo, group["groupId"], group["targetRef"])
    session.select(path, group, args.session)
    with file_lock(lock, "autonomous_session"):
        group = _owned(find_group(repo, group_id=args.group, strict=True), args)
        if args.command == "patrol-check":
            return Check(repo, args, group, path).run(seen)
        data = session.select(path, group, args.session)
        answer = _resolve(data, args)
        if answer["changed"]:
            session.save(path, data)
        return answer
