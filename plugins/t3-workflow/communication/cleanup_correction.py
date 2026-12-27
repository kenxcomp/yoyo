"""The correction of a cleanup receipt that the settlement refused.

An attempt has one active receipt at most. A refused one is renamed before the next attempt is committed, so no reader
of `cleanup-*` ever sees a receipt of an earlier attempt. `phase` is the only place that derives the state from the
attempt in the group record and the two file names.
"""
from contextlib import contextmanager, suppress
import os
import shlex
from uuid import uuid4

from buildoutputs import reconcile, scan

from .contracts import ROOT, digest, require, validate
from .group_store import (
    LOCAL_MODES, file_lock, group_transaction, load_frozen_command, lock_rank_guard, now_iso, read_private_json,
    receipts_dir, wait_flock,
)

MAX_ATTEMPTS = 3
STATE_LOCK_SECONDS = 2
ENDED = ("failed", "cancelled", "interrupted")
REPORTED, WAITING, REFUSING = "reported", "waiting", "refusing"
FLOW = shlex.quote(str(ROOT / "scripts/t3-flow.py"))
STATE = shlex.quote(str(ROOT / "scripts/t3-workflow-state.sh"))


# ---- state ----
def attempt_of(intent):
    return intent.get("correctionAttempt", 0)


def marker_of(intent):
    """The marker of the message that the current attempt answers."""
    return intent["correction"]["correlationMarker"] if attempt_of(intent) else intent["correlationMarker"]


def history_runs(intent):
    return [row["runId"] for row in intent.get("cleanupRunHistory") or []]


def active_path(repo, group_id, command_id):
    return receipts_dir(repo) / f"cleanup-{group_id}-{command_id}.json"


def refused_path(repo, group_id, command_id, attempt):
    return receipts_dir(repo) / f"refused-cleanup-{group_id}-{command_id}-{attempt}.json"


def refused_receipts(repo, group_id, intent):
    """The refused receipts of all earlier attempts, the oldest first."""
    return [refused_path(repo, group_id, intent["commandId"], row["attempt"])
            for row in intent.get("cleanupRunHistory") or [] if row["receiptDigest"]]


def phase(repo, group_id, intent):
    """`reported` with an active receipt, `waiting` without one, or `refusing` between the rename and its commit."""
    has_active = os.path.lexists(active_path(repo, group_id, intent["commandId"]))
    if os.path.lexists(refused_path(repo, group_id, intent["commandId"], attempt_of(intent))):
        require(not has_active, "a refused and an active cleanup receipt exist for the same attempt")
        return REFUSING
    return REPORTED if has_active else WAITING


def is_superseded(repo, group, command_id):
    """Whether the settlement has refused the last receipt of this command and no newer one is stored."""
    intent = next(filter(None, (_intent(group, task_id, command_id) for task_id in group.get("tasks") or {})), None)
    found = intent and phase(repo, group["groupId"], intent)
    return found == REFUSING or found == WAITING and attempt_of(intent) > 0


def check_receipt(repo, group_id, intent, receipt):
    """Refuse a receipt that does not belong to the current attempt. The caller holds the group lock."""
    attempt = attempt_of(intent)
    require(receipt.get("correctionAttempt", 0) == attempt,
            f"the cleanup receipt needs correctionAttempt {attempt}" if attempt
            else "no correction is open for this cleanup")
    require(receipt.get("cleanupRunId") not in history_runs(intent), "the receipt names a refused cleanup run")
    require(phase(repo, group_id, intent) != REFUSING,
            "the receipt of this attempt is being refused; repeat settle-cleanup first")


def receipt_lock(repo, group_id, command_id):
    return file_lock(receipts_dir(repo) / f"cleanup-{group_id}-{command_id}.lock", "cleanup_receipt")


def _intent(group, task_id, command_id):
    intent = ((group.get("tasks") or {}).get(task_id) or {}).get("cleanupIntent") or {}
    return intent if intent.get("commandId") == command_id else None


# ---- the message ----
def _size(finding):
    if finding["allocatedBytes"] is None:
        return "size unknown"
    return f"{'' if finding['complete'] else 'at least '}{finding['allocatedBytes']} bytes"


def _message(repo, group_id, intent, marker, attempt, findings):
    """Everything that the Worker needs, also with an older skill text."""
    command, thread = intent["commandId"], intent["workerThreadId"]
    payload = (load_frozen_command(repo, group_id, command) or {}).get("payload") or {}
    is_report_only = isinstance(payload, dict) and "inputDigest" in payload
    lines = [marker, f"Correct the cleanup receipt of task {intent['taskId']} (group {group_id}, command {command}). "
                     f"This is correction {attempt}.",
             f"Worktree: {intent['expectedWorktree']}. Transport: {intent['transportMode']}.", "",
             "The settlement did not accept the last cleanup run. Findings:"]
    lines += [f"- {item['code']}: {item['path']} ({_size(item)})" for item in findings] or [
        "- The run left no usable receipt."]
    steps = {item["code"]: item["next"] for item in findings}
    if steps:
        lines += ["", "Possible next steps:"] + [f"- {code}: {' / '.join(step)}" for code, step in steps.items()]
    if is_report_only:
        lines += ["", "This run is report-only. Delete nothing, do not repeat check-inputs, and add or reopen no row. "
                      "Set the disposition of existing rows, and report large unregistered content as retained."]
    if intent["transportMode"] == "remote-legacy":
        publish = "Return the receipt JSON as your final reply. Only the Dispatcher stores it."
    else:
        publish = (f"Store it: python3 -B {FLOW} group cleanup-receipt --group {group_id} --command {command} "
                   f"--thread {thread} --file FILE --deliver")
    lines += ["", "Do this in the worktree:",
              f"1. python3 -B {FLOW} build-outputs prints the rows, the managed root and a draft for the receipt.",
              f"2. Set each row to what is on the disk: bash {STATE} upsert-build-output --json "
              '\'{"path": "…", "kind": "…", "disposition": "cleaned|retained"}\'',
              "3. Write a new receipt. It reports only what this run did and what is there now, with version, groupId, "
              "commandId, workerThreadId, status, worktreePath, gitStatusClean, removedWorktrees, deletedBranches and "
              f"diskFreeSummary, and with these fields: \"correctionAttempt\": {attempt}, \"buildOutputs\": "
              '[{"path", "disposition": "deleted|already_absent|retained", "reason" for each retained path, and '
              'optional "reclaimedBytes", "remainingBytes", "measurement": "complete|partial"}] with at most 4096 '
              'entries, and "buildOutputsOmitted" for the number of entries that do not fit.',
              f"4. python3 -B {FLOW} build-outputs --receipt FILE must print no findings.", f"5. {publish}"]
    return "\n".join(lines)


def answer(repo, group_id, intent):
    """The open correction, the same for every repeated call."""
    from policy.stop_guard import format_cleanup_bind_header
    opened = intent["correction"]
    header = format_cleanup_bind_header(repo, group_id=group_id, task_id=intent["taskId"], command_id=intent["commandId"])
    return {"action": "correct_receipt", "organizeRequired": False, "correctionAttempt": attempt_of(intent),
            "correlationMarker": opened["correlationMarker"], "clientRequestId": opened["clientRequestId"],
            "authorizedMessage": header + "\n" + opened["frozenMessageBody"],
            "workerThreadId": intent["workerThreadId"], "findings": opened["findings"]}


def is_replay(intent, run_id):
    """Whether a call names the refused run of a correction that has no run yet."""
    return bool(intent.get("cleanupRunHistory")) and intent.get("cleanupRunId") is None \
        and history_runs(intent)[-1] == run_id


def mark_other_repository(repo, group, intent):
    """Tell the worktree of a cross-repo task on this machine that its cleanup has started.

    Only registration reads the mark. Without it, the settlement still finds every output that was added too late.
    """
    from buildoutputs import register
    from crossrepo.guard import Declared
    if intent["transportMode"] not in LOCAL_MODES and _is_local(intent, Declared(repo, group, intent["taskId"])):
        with suppress(ValueError, OSError, KeyError, TypeError):
            register.mark_cleanup(intent["expectedWorktree"])


# ---- the check ----
def _is_local(intent, declared):
    from crossrepo.guard import LOCAL
    if intent["transportMode"] == "remote-legacy":
        return bool(declared.target) and declared.target["environmentId"] == LOCAL
    return intent["transportMode"] in LOCAL_MODES


def findings_of(repo, group, command_id, receipt):
    """The findings for a receipt that is about to be stored. Nothing here can prevent that."""
    from crossrepo.guard import Declared
    try:
        for task_id in group.get("tasks") or {}:
            intent = _intent(group, task_id, command_id)
            if intent and not intent.get("settled") and not intent.get("organizePending") \
                    and _is_local(intent, Declared(repo, group, task_id)):
                with scan.Scanner() as scanner:
                    return reconcile.check(scanner, intent["expectedWorktree"], receipt).findings
    except Exception:  # The settlement repeats the check and reports its errors.
        pass
    return []


class FirstSettlement:
    """The check of a finished cleanup run before the locks, and its result under them.

    A repeated call, a confirmation and a run that has not ended need no check. `check` is None for them.
    """

    def __init__(self, repo, group, declared, *, task_id, command_id, run_id, run_status, run_idle, confirm):
        self.repo, self.group, self.group_id = repo, group, group["groupId"]
        self.task_id, self.command_id, self.run_id = task_id, command_id, run_id
        self.check = self.facts = self.scanner = self.moved = None
        intent = _intent(group, task_id, command_id)
        if (not intent or confirm or intent.get("settled") or intent.get("organizePending") or not run_idle
                or intent.get("cleanupRunId") != run_id):
            return
        self.is_completed = run_status == "completed"
        if not self.is_completed and not (attempt_of(intent) and run_status in ENDED):
            return
        if phase(repo, self.group_id, intent) == REFUSING:
            self._restore(attempt_of(intent))
        receipt = self._read()
        if receipt is None and not attempt_of(intent):
            return
        self.facts = attempt_of(intent), receipt and digest(receipt)
        if not _is_local(intent, declared):
            self.check = reconcile.Check(intent["expectedWorktree"], "skipped", "remote")
            return
        self.scanner = scan.Scanner()
        try:
            self.check = reconcile.check(self.scanner, intent["expectedWorktree"], receipt or {})
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, kind, _exc, _trace):
        self.close()
        if kind is not None and self.moved is not None:
            # The group record was not written. If this fails too, the next settle-cleanup restores the name.
            with suppress(ValueError, OSError):
                self._restore(self.moved)

    def close(self):
        if self.scanner:
            self.scanner.__exit__()

    def _read(self):
        path = active_path(self.repo, self.group_id, self.command_id)
        if not os.path.lexists(path):
            return None
        receipt = read_private_json(path)
        validate("group-cleanup-receipt", receipt)
        return receipt

    def _restore(self, attempt):
        with group_transaction(self.repo, self.group["targetRef"], stream=self.group.get("stream")) as group:
            intent = _intent(group, self.task_id, self.command_id)
            if intent and attempt_of(intent) == attempt and phase(self.repo, self.group_id, intent) == REFUSING:
                with receipt_lock(self.repo, self.group_id, self.command_id):
                    os.rename(refused_path(self.repo, self.group_id, self.command_id, attempt),
                              active_path(self.repo, self.group_id, self.command_id))

    @contextmanager
    def state_lock(self):
        """The lock of the state script. Every write of the state is seen by the comparison or waits for the end."""
        if self.check is None or self.check.git_dir is None:
            yield
            return
        with lock_rank_guard("workflow_state"):
            fd = os.open(self.check.git_dir / "t3-workflow-state.lock",
                         os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, "r+") as handle:
                wait_flock(handle, "workflow_state", timeout=STATE_LOCK_SECONDS)
                yield

    def retry(self, reason):
        return {"action": "retry_settle", "organizeRequired": False, "reason": reason, "cleanupRunId": self.run_id}

    def refuse(self, intent, receipt, *, evidence=None):
        """The answer that ends this call, or None if the settlement may continue. All locks are held."""
        facts = attempt_of(intent), receipt and digest(receipt)
        if self.check is None or facts != self.facts:
            return self.retry("The cleanup receipt has just changed")
        if self.check.reason != "remote" and not self.check.is_current(self.scanner):
            return self.retry("The registered build outputs have just changed")
        findings = self.check.findings
        if receipt is not None and self.is_completed and not findings:
            (intent.get("correction") or {}).pop("exhausted", None)
            intent["buildOutputCheck"] = {
                "status": self.check.status, "reason": self.check.reason, "receiptDigest": facts[1],
                "checkedAt": now_iso(), **({"stateId": self.check.state_id} if self.check.state_id else {})}
            return None
        if facts[0] >= MAX_ATTEMPTS and evidence is None:
            intent["correction"].update(exhausted=True, findings=findings)
            return {"action": "correction_exhausted", "organizeRequired": False, "findings": findings,
                    "workerThreadId": intent["workerThreadId"]}
        require(evidence is None or (intent.get("correction") or {}).get("exhausted"),
                "--extend-correction needs an exhausted correction")
        self._open(intent, facts, findings, evidence)
        return answer(self.repo, self.group_id, intent)

    def _open(self, intent, facts, findings, evidence):
        attempt, receipt_digest = facts
        marker = f"[t3-cleanup:{self.group_id}:{self.command_id}:fix-{attempt + 1}]"
        body = _message(self.repo, self.group_id, intent, marker, attempt + 1, findings)
        if receipt_digest:
            with receipt_lock(self.repo, self.group_id, self.command_id):
                self.moved = attempt
                os.rename(active_path(self.repo, self.group_id, self.command_id),
                          refused_path(self.repo, self.group_id, self.command_id, attempt))
        intent.setdefault("cleanupRunHistory", []).append(
            {"runId": self.run_id, "attempt": attempt, "receiptDigest": receipt_digest})
        intent.update(cleanupRunId=None, correctionAttempt=attempt + 1, correction={
            "correlationMarker": marker, "clientRequestId": str(uuid4()), "findings": findings,
            "frozenMessageBody": body, "openedAt": now_iso(), **({"extendedBy": evidence} if evidence else {})})
        intent.pop("boundAt", None)
