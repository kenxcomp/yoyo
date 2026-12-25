"""Compatibility and isolation tests at the shared workflow entry points."""

import json
import subprocess

from retirement_support import DISPATCHER, LEAD, TASK, WORKER, RetirementFixture
from sidebar_support import BACKGROUND, ROOT, TidyEvidence, call, git_snapshot
from communication import drift, group_receipts, group_store, groups
from communication.contracts import digest
from sidebar import records


class RetirementSharedTests(RetirementFixture):
    def _settled_command(self, *, lead_owned):
        gid = self.unit()
        path = self.member(gid)
        payload = {"worktreePath": str(path)}
        if lead_owned:
            payload.update(archiveBy="lead", inputDigest="0" * 64)
        self.submit(gid, "cleanup", "task.settle", workerThreadId=WORKER, payload=payload)
        job = self.start_settle(gid, "cleanup")
        self.host.finish(WORKER)
        group_receipts.write_cleanup_receipt(
            self.repo, group_id=gid, command_id="cleanup", worker_thread=WORKER,
            from_dispatcher=True, dispatcher_thread=DISPATCHER, epoch=1,
            receipt_data={"worktreePath": str(path), "cleanupRunId": job["run"],
                          "gitStatusClean": True, "removedWorktrees": [], "deletedBranches": [],
                          "diskFreeSummary": "80 GiB free"})
        self.settle_cleanup(gid, job["run"])
        self.host.call("t3_thread_organize", {"action": "settle", "threadId": WORKER}, DISPATCHER)
        self.settle_cleanup(gid, job["run"], confirm=True)
        self.host.thread(WORKER)["group"] = BACKGROUND
        self.host.thread(LEAD)["pinned"] = True
        self.host.thread(DISPATCHER)["group"] = BACKGROUND
        return gid, path

    def test_archive_worker_defers_to_lead_until_command_is_terminal(self):
        gid, path = self._settled_command(lead_owned=True)
        denied = self.archive(gid)
        self.assert_calls(denied, reason="archive_deferred")
        self.assertTrue(path.is_dir())
        self.assertFalse(self.host.thread(WORKER)["archived"])
        self.complete(gid, "cleanup")
        self.assert_calls(self.archive(gid), call("archive", WORKER))

    def test_tidy_does_not_archive_lead_owned_cleanup_while_open(self):
        gid, path = self._settled_command(lead_owned=True)
        evidence = TidyEvidence(self)
        open_plan = evidence.plan()
        self.complete(gid, "cleanup")
        closed_plan = evidence.plan()
        for output, expected in ((open_plan, False), (closed_plan, True)):
            self.assertEqual(any(row["kind"] == "archive" and row["threadId"] == WORKER
                                 for row in output["items"]), expected, output)
        self.assertTrue(path.is_dir())
        self.assertFalse(self.host.thread(WORKER)["archived"])

    def test_ordinary_archive_worker_and_tidy_still_offer_archive(self):
        gid, path = self._settled_command(lead_owned=False)
        self.complete(gid, "cleanup")
        self.assert_calls(self.archive(gid), call("archive", WORKER))
        self.assertTrue(any(row["kind"] == "archive" and row["threadId"] == WORKER
                            for row in TidyEvidence(self).plan()["items"]))
        self.assertTrue(path.is_dir())
        self.assertFalse(self.host.thread(WORKER)["archived"])

    def test_ordinary_group_close_remains_idempotent(self):
        gid = self.unit()
        for _ in range(2):
            self.flow("group", "close", "--group", gid, "--lead", LEAD)
            self.assertEqual(self.record(gid)["status"], "closed")

    def test_group_close_with_fresh_record_digest_succeeds(self):
        gid = self.unit()
        make_digest = getattr(groups, "record_digest", None)
        self.assertTrue(callable(make_digest), "missing public group record digest")
        digest = make_digest(self.repo, self.record(gid))
        self.flow("group", "close", "--group", gid, "--lead", LEAD, "--expect-record", digest)
        self.assertEqual(self.record(gid)["status"], "closed")

    def test_group_close_rejects_stale_record_digest_before_writing(self):
        gid = self.unit()
        before = git_snapshot(self.repo / ".git")
        process = subprocess.run(["python3", "-B", ROOT / "scripts/t3-flow.py", "group", "close",
                                  "--group", gid, "--lead", LEAD, "--expect-record", "0" * 64],
                                 cwd=self.repo, capture_output=True, text=True, timeout=20)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("record changed", process.stderr)
        self.assertEqual(git_snapshot(self.repo / ".git"), before)
        self.assertEqual(self.record(gid)["status"], "active")
        self.assertEqual(self.host.calls, [])

    def _rejected_path(self, name):
        gid = self.unit()
        path = self.new_repo(name) if name == "foreign" else self.tmp / name
        if name == "foreign":
            self.workflow(path)
            head = self.git("rev-parse", "HEAD", at=path)
        else:
            head = self.git("rev-parse", "HEAD")
        self.worktree = path
        self.launch_v2_record(gid)
        self.host.add(WORKER, worktreePath=str(path), branch="feat/task")
        receipt_id = "retirement-publication"
        receipts = group_store.ensure_private_dir(group_store.receipts_dir(self.repo), create=True)
        group_store.atomic_write_json(receipts / f"pub-{gid}-{digest(TASK)[:16]}-{receipt_id}.json", {
            "version": 2, "kind": "pr.published", "groupId": gid, "taskId": TASK,
            "receiptId": receipt_id, "head": head, "prUrl": "https://github.com/sample/repo/pull/23",
        })
        state = group_store.ensure_private_dir(group_store.hook_state_dir(self.repo), create=True)
        group_store.atomic_write_json(state / f"drift-{gid}-worker-retirement.json", {
            "taskId": TASK, "threadId": WORKER, "debts": [{
                "debtCode": "worker_milestone_unreported", "ownerRole": "worker",
                "debtKeys": [f"milestone:completed:{head}"],
            }],
        })
        self.flow("group", "notify", "--dispatcher", DISPATCHER, "--no-send", "--file", self.file({
            "version": 1, "groupId": gid, "epoch": 1, "taskId": TASK, "notificationId": "late",
            "kind": "milestone", "terminal": True, "summary": "Finished separate work",
        }))
        self.submit(gid, "pending-lead-wake", "task.launch", task="another-task",
                    transportMode="local-direct-legacy")
        return gid, path

    def _readers(self, gid):
        repository = records.load_repository(self.repo)
        group = repository.find(gid)
        self.assertIsNotNone(group)
        return repository, group

    def _check_report(self, output):
        serialized = json.dumps(output)
        self.assertIn("unconsumed_publication_receipt", serialized)
        self.assertIn("unacked_outbox_lead", serialized)

    def test_skip_worktree_preserves_receipt_and_outbox_in_shared_readers(self):
        gid, path = self._rejected_path("foreign")
        repository, group = self._readers(gid)
        with self.traced_git() as normal_reads:
            self._check_report(records.open_work(repository, group))
            self.assertIn("stop_breaker_tripped", json.dumps(drift.compute_group_drift(self.repo, group)))
        self.assertTrue(any(str(path) in line for line in normal_reads), normal_reads)
        readers = (
            (records.open_work, (repository, group)),
            (drift.compute_group_drift, (self.repo, group)),
        )
        for reader, args in readers:
            with self.subTest(reader=reader.__name__):
                from inspect import signature
                self.assertIn("skip_worktree", signature(reader).parameters)
                with self.traced_git() as reads:
                    self._check_report(reader(*args, skip_worktree={TASK}))
                    result = drift.compute_task_drift(
                        self.repo, group, TASK, group["tasks"][TASK], skip_worktree={TASK})
                    self.assertIn("unconsumed_publication_receipt", json.dumps(result))
                self.assertFalse(any(str(path) in line for line in reads), reads)

    def _preflight_rejected_path(self, name, code):
        gid, path = self._rejected_path(name)
        with self.traced_git() as ordinary:
            self._check_report(self.idle(gid)["openWork"])
        if name == "foreign":
            self.assertTrue(any(str(path) in line for line in ordinary), ordinary)
        scope = self.retire("scope", "--thread", LEAD)
        self.assertIn(scope.get("status"), {"ok", "blocked"}, scope)
        evidence = self.evidence(scope=scope)
        with self.traced_git() as reads:
            plan = self.preflight(evidence=evidence)
        self.assertEqual(plan["verdict"], "blocked", plan)
        codes = {row["code"] for row in plan["blockers"]}
        self.assertLessEqual({code, "receipt_unconsumed", "group_drift"}, codes)
        self.assertEqual(plan["dryRun"]["actions"], [])
        self.assertFalse(any(str(path) in line for line in reads), reads)
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.record(gid)["status"], "active")
        self.assertEqual(path.exists(), name == "foreign")

    def test_preflight_never_probes_foreign_worktree_with_active_breaker(self):
        self._preflight_rejected_path("foreign", "worktree_foreign")

    def test_preflight_never_probes_missing_worktree_with_breaker_marker(self):
        self._preflight_rejected_path("missing", "worktree_missing")

    def test_flow_cli_loads_without_importing_retirement(self):
        probe = """
import runpy
import sys

class RejectRetirement:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] == 'retirement':
            raise AssertionError(fullname)

sys.meta_path.insert(0, RejectRetirement())
script, *args = sys.argv[1:]
sys.argv = [script, *args]
sys.path.insert(0, __import__('os').path.dirname(script))
runpy.run_path(script, run_name='__main__')
"""
        result = self.run_process(["python3", "-B", "-c", probe, ROOT / "scripts/t3-flow.py",
                                   "group", "board"], self.repo)
        self.assertIsInstance(json.loads(result), dict)
