"""Read-side orphan diagnostics through the Project Group interfaces."""
import argparse
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

# Support unittest's direct file invocation as well as discovery.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from observation_support import ObservationFixture, ROOT, inventory

from communication import continuation, group_cli, group_store, reconcile, store
from communication.contracts import digest, validate
from policy import process_identity
from sidebar import records

WORKER = "worker-A"
RUN = f"run:thread:{WORKER}:ordinal:2"
ARCHIVED_RUN = f"run:thread:{WORKER}:ordinal:1"
ARCHIVED_REQUEST = "archived-request"
ENV = "env-sample-1"
GATE = "a39a44df-5cc4-4501-afcd-b47a6c9bea02"
ORPHAN = "orphan_running_task"
WORKER_ERROR = "worker_observation_error"
UNCERTAIN = "orphan_receipt_uncertain"
PROBE_ERROR = "test_gate_probe_error"
STALE, GATE_ORPHAN, STALLED, TIMEOUT = (
    "test_gate_run_stale", "test_gate_run_orphaned", "test_gate_run_stalled", "test_gate_run_timed_out",
)
UNSETTLED, HOLDER = "test_gate_termination_unsettled", "test_gate_lock_holder_stalled"
ADVISORIES = {ORPHAN, WORKER_ERROR, UNCERTAIN, PROBE_ERROR, STALE, GATE_ORPHAN, STALLED,
              TIMEOUT, UNSETTLED, HOLDER}
PRIMARY = {STALE, GATE_ORPHAN, STALLED, TIMEOUT, UNSETTLED}

# Run the actual CLI with simulated process evidence, a clock that can advance
# without sleeping, and an optional receipt publication at the first state read.
INSTRUMENTED_CLI = r"""
import datetime, json, os, runpy, sys, time
from pathlib import Path

root, config, *args = sys.argv[1:]
sys.path.insert(0, root)
from policy import process_identity

plan = json.loads(config)
clock = plan.get("clock")
if clock is not None:
    gmtime = time.gmtime

    class FixedDatetime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock, tz)

        @classmethod
        def utcnow(cls):
            return cls.fromtimestamp(clock, datetime.timezone.utc).replace(tzinfo=None)

    datetime.datetime = FixedDatetime
    time.time = lambda: clock
    time.gmtime = lambda seconds=clock: gmtime(seconds)

original_monotonic = time.monotonic
elapsed = 0.0
time.monotonic = lambda: original_monotonic() + elapsed
def observe(run, **kwargs):
    global elapsed
    elapsed += min(kwargs.get("timeout") or 1, plan.get("probeSeconds", 0))
    settlement = plan.pop("settlement", None)
    if settlement:
        path = Path(settlement)
        data = json.loads(path.read_text())
        data["testGate"]["activeRun"] = None
        path.write_text(json.dumps(data), encoding="utf-8")
    proof = plan.get("proof", "owned-live")
    return process_identity.Observation(proof, False, (), "fixture_" + proof,
                                        False, plan.get("ended", False))

def guard_signal(original):
    def guarded(target, sig):
        if sig:
            # Report attempted signals even if application code catches the exception.
            print("Unexpected terminating signal:", sig, file=sys.stderr)
            raise AssertionError("read-only command tried to signal a process")
        return original(target, sig)
    return guarded

process_identity.observe = observe
os.kill, os.killpg = guard_signal(os.kill), guard_signal(os.killpg)
original_open = os.open
def open_with_publication(path, flags, *args, **kwargs):
    publication = plan.get("publication")
    fd = original_open(path, flags, *args, **kwargs)
    if publication and os.fspath(path) == publication["when"]:
        plan.pop("publication")
        target = Path(publication["path"])
        target.write_text(json.dumps(publication["data"]), encoding="utf-8")
        target.chmod(0o600)
    return fd

os.open = open_with_publication
script = str(Path(root) / "scripts/t3-flow.py")
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""


class WatchdogOrphanIntegrationTest(ObservationFixture):
    def setUp(self):
        super().setUp()
        self.boot()
        self.launch()
        self.prepare()
        self.flow("bind", *self.flow_flags(), "--thread", WORKER, "--run", RUN,
                  "--worker", self.worker, "--request", self.payload["clientRequestId"],
                  "--selection", self.file("selection", self.selection))
        meta = dict(self.brief["meta"], taskThreadId=WORKER, planDocRef="approved")
        result = self.run_command(["bash", ROOT / "scripts/t3-workflow-state.sh", "init"],
                                  cwd=self.worker, payload=json.dumps(dict(stage="stage2-implementing", taskMeta=meta)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.flow("group", "complete", *self.group_flags(self.launch_id))
        self.request = self.payload["clientRequestId"]
        self.record_path = self.flow_path()
        self.bound_record = json.loads(self.record_path.read_text())
        self.state_path = self.state_file(self.worker)
        self.initial_state = json.loads(self.state_path.read_text())
        self.now = datetime.now(timezone.utc).replace(microsecond=0)

    def state_file(self, worktree):
        return (worktree / self.git(worktree, "rev-parse", "--git-path", "t3-workflow-state.json")).resolve()

    def stamp(self, offset=0):
        return (self.now + timedelta(seconds=offset)).isoformat().replace("+00:00", "Z")

    def edit_group(self, **fields):
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as group:
            group.update(fields)

    def edit_record(self, **fields):
        self.record_path.write_text(json.dumps(dict(self.bound_record, **fields)), encoding="utf-8")

    def watch(self, started=-300, **fields):
        row = dict(quietTimeoutSeconds=60, wallTimeoutSeconds=3600, quietSource="cli", wallSource="cli",
                   activity="running", lockWaitProtectedMs=0, progressAfterLastLockWait=False)
        if started is not None:
            row.update(executionStartedAt=self.stamp(started), lastProgressAt=self.stamp(started))
        return dict(row, **fields)

    def active_run(self, watch, *, started=-300, gate_id=GATE):
        run = dict(runId=gate_id, pid=27181, pgid=27182, startedAt=self.stamp(started),
                   headSha=self.head, treeHash=self.git(self.worker, "rev-parse", "HEAD^{tree}"),
                   tier="task-full", suiteKey="sample-suite", commandHash="a" * 64,
                   commandSummary="pytest --token fixture-private-argument")
        if watch is not None:
            run["watch"] = watch
        return run

    def put_gate(self, watch, *, started=-300):
        row = self.active_run(watch, started=started)
        gate = dict(self.initial_state["testGate"], activeRun=row)
        self.state_path.write_text(json.dumps(dict(self.initial_state, testGate=gate)),
                                   encoding="utf-8")
        return row

    def read(self, latest=RUN, rows=None, **fields):
        result = json.loads((Path(__file__).parent / "fixtures/worker-read-idle.json").read_text())
        header = result["thread"]
        header.update(threadId=WORKER, latestRunId=latest, worktreePath=str(self.worker),
                      link=f"[Sample worker task](t3-thread://v2/{ENV}/{WORKER})")
        header.update(fields)
        result["recentRuns"] = (
            [dict(result["recentRuns"][0], runId=RUN, ordinal=2)] if rows is None else rows
        )
        return result

    def answer(self, result, *, env="local", at=None):
        answer = dict(tool="t3_thread_read", args=dict(threadId=WORKER, environmentId=env), result=result)
        if at is not None:
            answer["observedAt"] = self.stamp(at)
        return answer

    def envelope(self, *answers, at=None):
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        return self.file("worker-answers", dict(observedAt=now if at is None else self.stamp(at), answers=answers))

    def group_cli_result(self, op, *args, env=None, payload=None, instrument=None):
        flags = ["--group", self.group_id] if op in ("board", "reconcile") else []
        argv = ["group", op, *flags, "--json", *args]
        if instrument is None:
            return self.script("t3-flow.py", *argv, env=env, payload=payload)
        return self.run_command([sys.executable, "-B", "-c", INSTRUMENTED_CLI, ROOT,
                                 json.dumps(instrument), *argv], env=env, payload=payload)

    def scan(self, op="watchdog", *, observations=None, options=(), **kwargs):
        flags = ["--thread-observations", observations] if observations is not None else []
        result = self.group_cli_result(op, *options, *flags, **kwargs)
        self.assertNotIn("Unexpected terminating signal", result.stderr)
        return self.json_ok(result, f"group {op} must accept the requested read scope")

    def task_findings(self, report, op="watchdog", *, task=None):
        task = task or self.task
        if op == "reconcile":
            self.assertIn("diagnostics", report, "read-only reconciliation must project diagnostics")
            return [row for row in report["diagnostics"] if row.get("taskId") == task]
        if op == "board":
            summary = report["group"]["drift"]
        else:
            summary = next((row for row in report["groupsWithDrift"] if row["groupId"] == self.group_id), {})
        return summary.get("taskDrifts", {}).get(task, {}).get("drifts", [])

    def finding(self, rows, code, **fields):
        matches = [row for row in rows if row["code"] == code
                   and all(key in row and row[key] == value for key, value in fields.items())]
        self.assertEqual(len(matches), 1, f"expected one {code} with {fields}, got {rows}")
        return matches[0]

    def without(self, rows, *codes):
        self.assertTrue({row["code"] for row in rows}.isdisjoint(codes), rows)

    def assert_orphan(self, rows, *, latest=RUN, relation="equal", worker_state="idle", bound=RUN):
        return self.finding(rows, ORPHAN, taskId=self.task, workerThreadId=WORKER, workerState=worker_state,
                            runId=bound, observedLatestRunId=latest, latestRunRelation=relation, request=self.request)

    def gate_scan(self, watch, *, started=-300, proof="owned-live", observations=None):
        self.put_gate(watch, started=started)
        report = self.scan(observations=observations, instrument={"clock": self.now.timestamp(), "proof": proof})
        return self.task_findings(report)

    def archived_history(self):
        return [dict(request=ARCHIVED_REQUEST, run=ARCHIVED_RUN, receipt="archived-receipt")]

    def test_quiet_stall_requires_paired_heartbeat_and_survives_activity_flip(self):
        rows = self.gate_scan(self.watch(activity="lock-wait", lastLockWaitAt=self.stamp(-130),
                                         lockWaitExpiresAt=self.stamp(20)))
        self.without(rows, STALLED, PROBE_ERROR)
        for expiry, expected in ((20, False), (-89, False), (-90, False), (-91, True)):
            with self.subTest(expiry=expiry):
                rows = self.gate_scan(self.watch(lastLockWaitAt=self.stamp(expiry - 150),
                                                 lockWaitExpiresAt=self.stamp(expiry)))
                self.without(rows, PROBE_ERROR)
                if expected:
                    self.finding(rows, STALLED, gateRunId=GATE, basis="watch_utc")
                else:
                    self.without(rows, STALLED)
        rows = self.gate_scan(self.watch(lastLockWaitAt=self.stamp(-270), lockWaitExpiresAt=self.stamp(-120),
                                         lastProgressAt=self.stamp(-20)))
        self.without(rows, STALLED, PROBE_ERROR)
        rows = self.gate_scan(self.watch(lockWaitExpiresAt=self.stamp(86400)))
        self.finding(rows, PROBE_ERROR, reason="invalid_watch_heartbeat")
        self.finding(rows, STALLED, gateRunId=GATE, basis="watch_utc")

    def test_diagnostic_notification_id_tracks_recovery_eligibility_and_replays_idempotently(self):
        termination = dict(phase="incomplete", status="stalled", triggeredAt=self.stamp(-80),
                           activityAtTrigger="running", elapsedMs=220000, quietMs=220000,
                           lockWaitProtectedMs=0, progressAfterLastLockWait=False, members=[],
                           evidenceKind="verification", planningBaseline=False)
        self.put_gate(self.watch(termination=termination))
        suggestions = []
        for status, ended in (("unknown", False), ("owned-live", False), ("owned-live", True)):
            observation = process_identity.Observation(status, False, (), "fixture_" + status, False, ended)
            with patch.object(process_identity, "observe", return_value=observation):
                result = reconcile.list_candidates(self.repo, group_id=self.group_id)
                finding = self.finding(self.task_findings(result, "reconcile"), UNSETTLED, gateRunId=GATE)
                note = finding.get("notification")
                self.assertIsInstance(note, dict, "actionable diagnostics must suggest a notification")
                repeat = reconcile.list_candidates(self.repo, group_id=self.group_id)
                self.assertEqual(self.finding(self.task_findings(repeat, "reconcile"), UNSETTLED)["notification"],
                                 note)
            validate("group-notification", note)
            self.assertEqual({key: note[key] for key in ("groupId", "epoch", "taskId", "state", "originKind")},
                             dict(groupId=self.group_id, epoch=1, taskId=self.task, state=UNSETTLED,
                                  originKind="dispatcher-gate"))
            self.assertRegex(note["notificationId"], r"^diag-[a-f0-9]{16}$")
            self.assertNotIn(note["notificationId"], [item["notificationId"] for item in suggestions])
            self.assertNotIn(str(self.worker), note["summary"])
            args = ("group", "notify", "--file", "-", "--dispatcher", self.dispatcher)
            first = self.flow(*args, payload=json.dumps(note))
            second = self.flow(*args, payload=json.dumps(note))
            self.assertFalse(first["idempotent"])
            self.assertEqual(second, dict(first, idempotent=True))
            self.assertEqual(first["notification"], note)
            self.assertTrue(first["outbox"])
            suggestions.append(note)
        self.edit_group(epoch=2)
        refused = self.script("t3-flow.py", *args, payload=json.dumps(suggestions[-1]))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("epoch", refused.stderr.lower())

    def test_local_environment_matching_with_lead_link_anchor_and_args_env(self):
        gone = {"_tag": "OrchestratorMcpFailure", "code": "thread_not_found"}
        self.put_gate(self.watch())

        def scan_answer(result, env, *, invalid=None):
            report = self.scan(observations=self.envelope(self.answer(result, env=env)), instrument={})
            rows = self.task_findings(report)
            if invalid:
                self.finding(rows, WORKER_ERROR, reason=invalid)
                self.without(rows, ORPHAN, GATE_ORPHAN)
                self.finding(rows, STALLED)
            return rows

        for bad in (False, 0, [], {}):
            with self.subTest(host=bad):
                self.edit_record(host=bad)
                scan_answer(self.read(), "local", invalid="invalid_environment_value")
        self.edit_record(host=["local"])
        for response in (self.read(), gone):
            scan_answer(response, 42, invalid="invalid_environment_value")
        self.edit_group(environment=42)
        scan_answer(self.read(), "local", invalid="invalid_environment_value")
        scan_answer(gone, "local", invalid="invalid_environment_value")

        self.edit_group(environment="local", leadLink="", dispatcherLink="")
        rows = scan_answer(self.read(), ENV)
        self.finding(rows, WORKER_ERROR)
        self.without(rows, ORPHAN, GATE_ORPHAN)
        self.finding(rows, STALLED)

        alias = self.tmp / "worker-alias"
        alias.symlink_to(self.worker, target_is_directory=True)
        for anchor_field, thread in (("leadLink", "lead-A"), ("dispatcherLink", self.dispatcher)):
            with self.subTest(anchor=anchor_field):
                self.edit_group(leadLink="", dispatcherLink="")
                self.edit_group(**{anchor_field: f"[Owner](t3-thread://v2/{ENV}/{thread})"})
                self.assert_orphan(scan_answer(self.read(worktreePath=str(alias)), ENV))
                self.assert_orphan(scan_answer(gone, ENV), latest=None, relation="gone", worker_state="gone")
        self.edit_group(leadLink="[Lead](t3-thread://v2/env-other/lead-A)")
        scan_answer(self.read(), ENV, invalid="conflicting_environment_anchor")

    def test_run_order_matrix_is_mutually_exclusive_and_rejects_contradictions(self):
        later = f"run:thread:{WORKER}:ordinal:3"
        earlier = f"run:thread:{WORKER}:ordinal:0"
        self.edit_record(history=self.archived_history())

        def row(run, *, status="completed", **fields):
            return dict(runId=run, status=status, **fields)

        completed = row(RUN, ordinal=2, startedAt=self.stamp(-40))
        scenarios = (
            ("missing", RUN, None, [], "stale_run_generation"),
            ("archived", RUN, ARCHIVED_RUN, [row(ARCHIVED_RUN, ordinal=1)], "stale_run_generation"),
            ("numeric earlier", RUN, earlier, [], "stale_run_generation"),
            ("equal", RUN, RUN, [completed], "equal"),
            ("later", RUN, later, [row(later, ordinal=3), completed], "later"),
            ("contradictory ordinal", RUN, RUN, [row(RUN, ordinal=7)], "unorderable_run_id"),
            ("reversed positions", RUN, later, [completed, row(later, ordinal=3)], "unorderable_run_id"),
            ("opaque ordinals", "old", "new", [row("new", ordinal=2), row("old", ordinal=1)], "later"),
            ("opaque positions", "old", "new", [row("new"), row("old")], "later"),
            ("opaque insufficient order", "old", "new", [row("new")], "unorderable_run_id"),
            ("distinct equal ordinals", "old", "new", [row("new", ordinal=2), row("old", ordinal=2)],
             "unorderable_run_id"),
            ("cancelled rollback", RUN, RUN, [row(later, ordinal=3, status="cancelled", startedAt=None), completed],
             "equal"),
            ("newer completed", RUN, RUN, [row(later, ordinal=3, startedAt=self.stamp(-20)), completed],
             "unorderable_run_id"),
            ("newer active", RUN, RUN, [row(later, ordinal=3, status="running"), completed], "unorderable_run_id"),
            ("older active veto", RUN, RUN, [completed, row(ARCHIVED_RUN, ordinal=1, status="running")],
             "unorderable_run_id"),
        )
        for label, bound, latest, recent, expected in scenarios:
            with self.subTest(label):
                self.edit_record(run=bound, history=self.archived_history())
                report = self.scan(observations=self.envelope(self.answer(self.read(latest, recent))))
                rows = self.task_findings(report)
                if expected in ("equal", "later"):
                    self.without(rows, WORKER_ERROR)
                    self.assert_orphan(rows, latest=latest, relation=expected, bound=bound)
                else:
                    self.without(rows, ORPHAN)
                    self.finding(rows, WORKER_ERROR, reason=expected)

    def test_sibling_corrupt_group_scope_and_non_object_state_root_single_error(self):
        self.put_gate(self.watch())
        sibling = group_store.groups_dir(self.repo) / "corrupt-sibling.json"
        sibling.write_text("{broken", encoding="utf-8")
        sibling.chmod(0o600)
        report = self.scan(instrument={})
        self.finding(self.task_findings(report), STALLED, gateRunId=GATE)
        for op in ("board", "reconcile"):
            result = self.group_cli_result(op)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("corrupt project group file corrupt-sibling.json", result.stderr)
        sibling.unlink()
        for root in ([], None):
            self.state_path.write_text(json.dumps(root), encoding="utf-8")
            report = self.scan(instrument={})
            rows = self.task_findings(report)
            self.finding(rows, "worktree_probe_error", detail="invalid_state_root")
            self.without(rows, PROBE_ERROR)
            group, = report["groupsWithDrift"]
            self.assertEqual(report["totalDriftCount"], 1 + len(group["groupDrifts"]))
            self.assertEqual(len(rows), 1, rows)

    def result_sidecar(self, request, *, revision=False):
        if revision:
            return continuation.normal_result_revision_path(self.repo, self.group_id, self.task, request,
                                                            "deadbeef" * 8)
        return continuation.normal_result_path(self.repo, self.group_id, self.task, request)

    def receipt(self, path, request, *, nested_only=False, **fields):
        result = dict(version=1, groupId=self.group_id, taskId=self.task, workerThreadId=WORKER,
                      recordedAt=self.stamp(), receiptId=path.stem,
                      event=dict(v=1, stage=1, task=self.task, request=request, head=self.head,
                                 event="blocked", evidenceRef="incident", summary="Worker needs input"))
        if not nested_only:
            result["request"] = request
        return dict(result, **fields)

    def write_receipt(self, path, data):
        group_store.ensure_private_dir(path.parent, create=True)
        group_store.atomic_write_json(path, data)

    def test_partial_or_mismatched_predecessor_result_never_suppresses_orphan(self):
        self.edit_record(history=self.archived_history())
        active = self.result_sidecar(self.request)
        archived = self.result_sidecar(ARCHIVED_REQUEST)
        observation = self.envelope(self.answer(self.read()))
        matching = self.receipt(active, self.request, priorRequest=self.request, priorBoundRun=RUN, priorReceipt="")
        stale = self.receipt(archived, ARCHIVED_REQUEST, nested_only=True)
        scenarios = (
            ("mismatched modern", active, dict(matching, priorBoundRun=ARCHIVED_RUN), ORPHAN),
            ("partial modern", active, self.receipt(active, self.request, priorRequest=self.request), UNCERTAIN),
            ("matching modern", active, matching, None),
            ("legacy active", active, self.receipt(active, self.request), None),
            ("legacy active nested", active, self.receipt(active, self.request, nested_only=True), None),
            ("legacy archived nested", archived, stale, ORPHAN),
        )
        for label, path, data, result in scenarios:
            with self.subTest(case=label):
                validate("event", data["event"])
                self.write_receipt(path, data)
                try:
                    for op in ("watchdog", "board", "reconcile"):
                        rows = self.task_findings(self.scan(op, observations=observation), op)
                        if result == ORPHAN:
                            self.assert_orphan(rows)
                            self.without(rows, UNCERTAIN)
                        elif result == UNCERTAIN:
                            self.without(rows, ORPHAN)
                            self.finding(rows, UNCERTAIN, reason="partial_predecessor_metadata")
                        else:
                            self.without(rows, ORPHAN, UNCERTAIN, WORKER_ERROR)
                finally:
                    path.unlink()

        # Publish after the initial sidecar scan, just as the worktree state is
        # opened. A matching receipt is the positive control for the final read.
        for op in ("watchdog", "board", "reconcile"):
            for path, data, suppress in ((active, matching, True), (archived, stale, False)):
                with self.subTest(command=op, arrival=path.name):
                    publication = dict(when=str(self.state_path), path=str(path), data=data)
                    try:
                        report = self.scan(op, observations=observation, instrument={"publication": publication})
                        self.assertTrue(path.is_file(), "the concurrent receipt must have arrived during the scan")
                        rows = self.task_findings(report, op)
                        self.without(rows, UNCERTAIN)
                        if suppress:
                            self.without(rows, ORPHAN)
                        else:
                            self.assert_orphan(rows)
                    finally:
                        path.unlink(missing_ok=True)

    def test_per_answer_observed_at_prevents_batch_timestamp_refresh_and_enforces_skew_bounds(self):
        # Move the reader clock ahead so the age cases do not predate fixture setup.
        self.now += timedelta(minutes=3)
        self.put_gate(self.watch(), started=-300)
        fixed = {"clock": self.now.timestamp()}
        other_run = "run:thread:another-worker:ordinal:2"
        self.add_task("another-task", "another-worker")
        other_read = self.read(other_run, [dict(runId=other_run, ordinal=2, status="completed")],
                               threadId="another-worker", link=f"[Other Worker](t3-thread://v2/{ENV}/another-worker)")
        other = self.answer(other_read, at=0)
        other["args"]["threadId"] = "another-worker"
        cases = ((-121, False), (6, False), (-120, True), (-119, True), (0, True), (5, True))
        for offset, fresh in cases:
            with self.subTest(capture_offset=offset):
                observation = self.envelope(self.answer(self.read(), at=offset), other, at=0)
                report = self.scan(observations=observation, instrument=fixed)
                rows = self.task_findings(report)
                self.finding(self.task_findings(report, task="another-task"), ORPHAN, runId=other_run)
                if fresh:
                    self.assert_orphan(rows)
                    self.without(rows, WORKER_ERROR)
                else:
                    self.finding(rows, WORKER_ERROR)
                    self.without(rows, ORPHAN, GATE_ORPHAN)
                    self.finding(rows, STALLED)
        raw = self.read()
        for source, payload in ((self.file("raw-thread-read", raw), None), ("-", json.dumps(raw))):
            with self.subTest(source=source):
                rows = self.task_findings(self.scan(observations=source, payload=payload, instrument=fixed))
                self.finding(rows, WORKER_ERROR, reason="unverified_capture_time")
                self.without(rows, ORPHAN, GATE_ORPHAN)
                self.finding(rows, STALLED)

    def test_sanitized_git_env_blocks_git_dir_redirect_on_state_lookup(self):
        actual = self.put_gate(self.watch())
        decoy = self.repository("decoy")
        decoy_path = self.state_file(decoy)
        decoy_state = dict(self.initial_state, stage="completed",
                           testGate={"activeRun": dict(actual, runId="decoy-gate")})
        decoy_path.write_text(json.dumps(decoy_state), encoding="utf-8")
        poisoned = dict(self.env, GIT_DIR=str(decoy / ".git"), GIT_WORK_TREE=str(decoy))
        for op in ("watchdog", "board"):
            with self.subTest(command=op):
                rows = self.task_findings(self.scan(op, env=poisoned, instrument={}), op)
                self.without(rows, "worktree_milestone_unreported", "worktree_probe_error", PROBE_ERROR)
                self.finding(rows, STALLED, gateRunId=GATE, basis="watch_utc")
                report = self.scan(op, env=poisoned, instrument={"settlement": str(self.state_path)})
                self.assertIsNone(json.loads(self.state_path.read_text())["testGate"]["activeRun"])
                self.without(self.task_findings(report, op), *PRIMARY, PROBE_ERROR)
                self.put_gate(self.watch())

    def test_unreadable_archived_result_does_not_hide_current_orphan(self):
        self.edit_record(history=self.archived_history())
        observation = self.envelope(self.answer(self.read()))
        data_dir = group_store.ensure_private_dir(group_store.receipts_dir(self.repo), create=True)
        cont = data_dir / f"cont-{self.group_id}-{digest(self.task)[:16]}-damaged.json"
        archived = [self.result_sidecar(ARCHIVED_REQUEST, revision=revision) for revision in (False, True)]
        current = [self.result_sidecar(self.request, revision=revision) for revision in (False, True)]
        # A filename that can also be an archived baseline remains a possible
        # current revision, so active-slot membership must take priority.
        history = self.archived_history() + [dict(request=f"{self.request}-deadbeef", run="archived-collision")]
        self.edit_record(history=history)

        for file, uncertain in [(path, False) for path in archived] + [(path, True) for path in (*current, cont)]:
            with self.subTest(file=file.name):
                file.write_text("{broken", encoding="utf-8")
                file.chmod(0o600)
                try:
                    report = self.scan(observations=observation)
                    group, = report["groupsWithDrift"]
                    self.finding(group["groupDrifts"], "corrupt_sidecar", count=1)
                    rows = self.task_findings(report)
                    if uncertain:
                        self.finding(rows, UNCERTAIN)
                        self.without(rows, ORPHAN)
                    else:
                        self.without(rows, UNCERTAIN)
                        self.assert_orphan(rows)
                finally:
                    file.unlink()

    def test_captured_real_host_idle_response_and_missing_liveness_field(self):
        captured = self.read()
        # Keep the compact host response compact. Omission of the optional
        # false/empty wait fields is part of this compatibility case.
        for key in ("waitingForInput", "blockedOnThreadWait", "pendingBackgroundTasks"):
            self.assertNotIn(key, captured["thread"])
        self.put_gate(self.watch())
        observation = self.envelope(self.answer(captured))
        findings = []
        for op in ("watchdog", "reconcile"):
            rows = self.task_findings(self.scan(op, observations=observation, instrument={}), op)
            findings.append(self.assert_orphan(rows))
        self.assertEqual(findings[0], {key: val for key, val in findings[1].items() if key != "notification"})

        missing = deepcopy(captured)
        del missing["thread"]["activeRunId"]
        observation = self.envelope(self.answer(missing))
        for op in ("watchdog", "reconcile"):
            rows = self.task_findings(self.scan(op, observations=observation, instrument={}), op)
            self.without(rows, ORPHAN, GATE_ORPHAN)
            self.finding(rows, WORKER_ERROR)
            self.finding(rows, STALLED, gateRunId=GATE)

    def add_task(self, task, thread, *, group=None, scope=None, gate=None):
        """Copy a real launch into another persisted task slot for scan-volume fixtures."""
        group, scope = group or self.group_id, scope or self.scope
        original_group = group_store.find_group(self.repo, group_id=self.group_id)
        selected_group = group_store.find_group(self.repo, group_id=group)
        entry = dict(original_group["tasks"][self.task], taskId=task, workerThreadId=thread)
        rec = dict(self.bound_record, task=task, thread=thread,
                   run=f"run:thread:{thread}:ordinal:2")
        if gate is not None:
            worktree = self.tmp / task
            branch = f"fixture/{task}"
            self.git(self.repo, "worktree", "add", "-qb", branch, str(worktree), "main")
            entry.update(worktreePath=str(worktree), branch=branch)
            rec.update(worker=str(worktree), expectedRoot=str(worktree), branch=branch)
            state = deepcopy(self.initial_state)
            state.update(worktreeRoot=str(worktree), taskBranch=branch)
            state["testGate"]["activeRun"] = gate
            state["taskMeta"]["taskThreadId"] = thread
            state["taskMeta"]["modelConfig"]["_routing"].update(task=task)
            self.state_file(worktree).write_text(json.dumps(state), encoding="utf-8")
        rec.update(groupId=group, groupScopeId=scope, coordinator=scope)
        with store.transaction(self.repo, scope, task) as stored:
            stored.update(rec)
        with group_store.group_transaction(self.repo, selected_group["targetRef"], stream=selected_group["stream"],
                                           write=True) as stored:
            stored["tasks"][task] = entry

    def test_managed_gate_runs_unconfirmed_claim_stale_orphaned_stalled_timed_out_holder_and_budget_retry(self):
        for age in (120, 121):
            rows = self.gate_scan(self.watch(started=None), started=-age)
            self.without(rows, *PRIMARY)
            if age == 120:
                self.without(rows, PROBE_ERROR)
            else:
                self.finding(rows, PROBE_ERROR, reason="unconfirmed_claim_overdue")

        fresh = self.envelope(self.answer(self.read()), at=0)
        scenarios = (
            (STALE, self.watch(), -300, "proven-gone", fresh, dict(processStatus="proven-gone")),
            (GATE_ORPHAN, self.watch(), -300, "owned-live", fresh, dict(processStatus="owned-live")),
            (STALLED, self.watch(), -300, "owned-live", None, dict(basis="watch_utc")),
            (TIMEOUT, self.watch(wallTimeoutSeconds=60, activity="lock-wait", lastLockWaitAt=self.stamp(-20),
                                 lockWaitExpiresAt=self.stamp(130)), -300, "owned-live", None,
             dict(basis="watch_utc")),
            (TIMEOUT, None, -1831, "owned-live", None, dict(basis="legacy_estimate")),
        )
        for expected, watch, start, proof, observation, fields in scenarios:
            with self.subTest(code=expected, proof=proof, watch=watch):
                rows = self.gate_scan(watch, started=start, proof=proof, observations=observation)
                item = self.finding(rows, expected, gateRunId=GATE, **fields)
                self.without(rows, *(PRIMARY - {expected}))
                self.assertNotIn("fixture-private-argument", json.dumps(item))

        holder_pid = 48291
        rows = self.gate_scan(self.watch(activity="lock-wait", lastLockWaitAt=self.stamp(-20),
                                         lockWaitExpiresAt=self.stamp(130), lastHolderStalledPid=holder_pid,
                                         holderStalledCount=1, lastHolderStalledAt=self.stamp(-30)))
        holder = self.finding(rows, HOLDER)
        self.assertIn(holder_pid, (holder.get("lastHolderStalledPid"),
                                   (holder.get("watch") or {}).get("lastHolderStalledPid")))
        guidance = json.dumps(holder)
        self.assertNotIn("abort-run", guidance)
        self.assertNotRegex(guidance, rf"(?i)\bkill\s+(?:-\S+\s+)?{holder_pid}\b")
        self.without(rows, *PRIMARY)

        for index in range(7):
            task = f"task-budget-{index}"
            gate = self.active_run(self.watch(), gate_id=f"00000000-0000-4000-8000-{index:012}")
            self.add_task(task, f"worker-budget-{index}", gate=gate)
        instrument = {"probeSeconds": 1, "clock": self.now.timestamp(), "proof": "proven-gone"}
        selected = "task-budget-6"
        report = self.scan("board", instrument=instrument)
        budget = self.finding(self.task_findings(report, "board", task=selected), PROBE_ERROR,
                              reason="probe_budget_exhausted")
        self.assertIn(selected, json.dumps(budget))
        self.assertRegex(json.dumps(budget), r'group(?: |", ")board.+--task')
        retried = self.scan("board", options=("--task", selected), instrument=instrument)
        rows = self.task_findings(retried, "board", task=selected)
        self.finding(rows, STALE, gateRunId="00000000-0000-4000-8000-000000000006")
        self.without(rows, PROBE_ERROR)

    def test_list_thread_reads_unpaginated_autonomous_skip_readonly_and_backward_compat(self):
        for index in range(22):
            thread = WORKER if index < 2 else f"worker-many-{index:02}"
            self.add_task(f"task-many-{index:02}", thread)
        auto = self.flow("group", "bootstrap", "--target", "main", "--stream", "autonomous-case",
                         "--lead", "another-lead", "--project", "demo-project", "--no-send")
        gid = auto["groupId"]
        self.add_task("task-autonomous", "worker-autonomous", group=gid, scope=auto["groupScopeId"])
        session, _ = group_store.autonomous_group_paths(self.repo, gid, "refs/heads/main")
        session.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        group_store.atomic_write_json(session, dict(enabled=True, groupId=gid, targetRef="refs/heads/main"))

        report = self.scan(options=("--list-thread-reads",))
        expected = {WORKER, *(f"worker-many-{index:02}" for index in range(2, 22))}
        self.assertIn("threadReads", report)
        calls = report["threadReads"]
        self.assertEqual(len(calls), len(expected), calls)
        self.assertEqual({call["args"]["threadId"] for call in calls}, expected)
        self.assertEqual({call["tool"] for call in calls}, {"t3_thread_read"})
        self.assertEqual([group["groupId"] for group in report["skippedAutonomousGroups"]], [gid])
        self.assertNotIn("threadReads", self.scan())

        self.put_gate(self.watch())
        observation = self.envelope(self.answer(self.read()))
        before = inventory(self.tmp), inventory(self.home)
        for op in ("watchdog", "board", "reconcile"):
            with self.subTest(command=op):
                report = self.scan(op, observations=observation, instrument={})
                self.assert_orphan(self.task_findings(report, op))
                self.assertEqual((inventory(self.tmp), inventory(self.home)), before)
        for form in (("--task", self.task), ("--task", self.task, "--receipt-id", "sample-receipt"),
                     ("--task", self.task, "--resume-convergence")):
            result = self.group_cli_result("reconcile", "--dispatcher", self.dispatcher, "--epoch", "1", *form,
                                           "--thread-observations", observation)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("thread-observations", result.stderr)
            self.assertNotIn("unrecognized arguments", result.stderr)

        group = group_store.find_group(self.repo, group_id=self.group_id)
        receipt_only = reconcile.candidates_of(self.repo, group)
        self.assertNotIn("diagnostics", receipt_only)
        self.assertEqual(receipt_only["candidates"], [])
        watchdog_args = argparse.Namespace(group_op="watchdog", include_autonomous=False)
        board_args = argparse.Namespace(group_op="board", target=None, stream=None, all_streams=False,
                                        group=self.group_id, lead=None, task=None, page=1, page_size=20)
        reconcile_args = argparse.Namespace(group_op="reconcile", group=self.group_id, task=None,
                                            receipt_id=None, resume_convergence=False)
        proof = process_identity.Observation("owned-live", False, (), "fixture_owned-live")
        with patch.object(process_identity, "observe", return_value=proof):
            self.assertTrue(group_cli.dispatch_group(self.repo, watchdog_args)["readOnly"])
            self.assertTrue(group_cli.dispatch_group(self.repo, board_args)["found"])
            self.assertEqual(group_cli.dispatch_group(self.repo, reconcile_args)["candidates"], [])
        repository = records.load_repository(str(self.repo))
        with patch.object(process_identity, "observe", return_value=proof) as probe:
            summary = records.idle(repository, self.group_id, self.dispatcher, 1)
        probe.assert_not_called()
        self.assertIsInstance(summary["settle"], bool)
        self.assertTrue(ADVISORIES.issubset(records.ADVISORY_DRIFT), ADVISORIES - set(records.ADVISORY_DRIFT))
        self.assertEqual((inventory(self.tmp), inventory(self.home)), before)
