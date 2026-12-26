"""Settlement closes its own leftovers and fences historical held commands."""

from hashlib import sha256
import json
import selectors
import subprocess

from retirement_support import DISPATCHER, ROOT, TASK, WORKER
from settlement_support import SettlementSupport
from sidebar_support import CLEANUP
from test_retirement_phases import RetirementExecutionFixture
from test_standing_group_rules import GroupCase


class SettlementTests(SettlementSupport, RetirementExecutionFixture):
    def cleanup_case(self, **options):
        gid = self.unit()
        path = self.tree(TASK)
        run = self.begin_cleanup(gid, **options)
        return gid, path, run

    def settlement_args(self, gid, run):
        return ("group", "settle-cleanup", "--group", gid, "--command", CLEANUP,
                "--task", TASK, "--dispatcher", DISPATCHER, "--epoch", 1, "--run", run,
                "--status", "completed", "--idle", "--confirm-organized")

    def receipt_replay_args(self, gid, run, receipt="publication"):
        observation = self.file({"runId": run, "status": "completed", "idle": True})
        return ("group", "reconcile", "--group", gid, "--task", TASK, "--dispatcher", DISPATCHER,
                "--epoch", 1, "--receipt-id", receipt, "--run-observation", observation)

    def assert_same_files_except(self, before, replacement):
        after = self.snapshot()
        self.assertEqual(set(after), set(before))
        self.assertEqual({path: data for path, data in after.items() if path != replacement},
                         {path: data for path, data in before.items() if path != replacement})

    def assert_closed_audit(self, gid, answer, original_hold, receipt=None):
        self.assertEqual(answer["action"], "settled", answer)
        group = self.record(gid)
        cmd = group["commands"]["held-steer"]
        with self.subTest(item="held command"):
            self.assertEqual({key: cmd.get(key) for key in (
                "status", "rejectedReason", "supersededByCommandId", "supersededFromStatus",
            )}, {
                "status": "rejected", "rejectedReason": "superseded_by_settlement",
                "supersededByCommandId": CLEANUP, "supersededFromStatus": "held",
            })
            self.assertTrue(cmd["rejectedAt"])
            self.assertEqual({key: cmd[key] for key in original_hold if key != "status"},
                             {key: value for key, value in original_hold.items() if key != "status"})
        with self.subTest(item="decision"):
            decision = group["decisions"]["own-question"]
            self.assertEqual((decision["status"], decision.get("resolutionReason"),
                              decision.get("resolvedByCommandId")), ("superseded", "task-settled", CLEANUP))
            self.assertTrue(decision["resolvedAt"])
        if receipt:
            with self.subTest(item="publication"):
                self.assertEqual(answer.get("closed"), {"commands": ["held-steer"],
                                 "decisions": ["own-question"], "receipts": ["publication"]})
                entry, = group["tasks"][TASK]["supersededReceipts"]
                sidecar = json.loads(receipt.read_bytes())
                encoded = json.dumps({key: value for key, value in sidecar.items() if key != "recordedAt"},
                                     sort_keys=True, separators=(",", ":")).encode()
                self.assertEqual(entry, {
                    "receiptId": "publication", "contentDigest": sha256(encoded).hexdigest(),
                    "kind": "pr.published", "reason": "task-settled", "supersededByCommandId": CLEANUP,
                    "supersededAt": cmd["rejectedAt"],
                })

    def test_ac5_audit_and_byte_identical_replay_for_local_and_legacy(self):
        for mode in ("local-v2", "local-direct-legacy", "remote-legacy"):
            with self.subTest(mode=mode):
                options = {"local_v2": mode == "local-v2"}
                if mode == "remote-legacy":
                    options["environment"] = "linked"
                gid, path, run = self.cleanup_case(**options)
                hold = self.hold(gid)
                self.question(gid, "own-question")
                self.submit_command(gid, "queued-steer", "task.steer", summary="Queued work")
                self.submit_command(gid, "claimed-steer", "task.steer", summary="Claimed work")
                self.claim(gid, "claimed-steer")
                self.member(gid, task="other", worker="other-worker")
                self.question(gid, "other-question", task="other")
                publication = self.publication(gid, path, head=self.git("rev-parse", "HEAD^", at=path))
                before_group = self.record(gid)
                before = self.snapshot()
                answer = self.flow(*self.settlement_args(gid, run))
                self.assert_same_files_except(before, self.group_file(gid).relative_to(self.repo / ".git"))
                after_group = self.record(gid)
                for command in ("queued-steer", "claimed-steer", CLEANUP):
                    self.assertEqual(after_group["commands"][command], before_group["commands"][command])
                self.assertEqual(after_group["decisions"]["other-question"], before_group["decisions"]["other-question"])
                self.assert_closed_audit(gid, answer, hold, publication)
                after = self.snapshot()
                self.assertEqual(self.flow(*self.settlement_args(gid, run))["action"], "already_settled")
                self.assertEqual(self.snapshot(), after)
            if mode != "remote-legacy":
                self.doCleanups()
                self.setUp()

    def test_d11_flow_directory_record_lock_absent_damaged_or_busy(self):
        for case in ("directory absent", "record absent", "lock absent", "damaged", "busy"):
            with self.subTest(case=case):
                gid, _, run = self.cleanup_case(local_v2=True)
                hold = self.hold(gid)
                self.question(gid, "own-question")
                record = self.flow_file(gid)
                lock = record.with_suffix(".lock")
                if case == "directory absent":
                    for path in record.parent.iterdir():
                        path.unlink()
                    record.parent.rmdir()
                elif case == "record absent":
                    record.unlink()
                elif case == "lock absent":
                    lock.unlink()
                elif case == "damaged":
                    record.write_bytes(b"{damaged")
                before = self.snapshot()
                if case == "busy":
                    with self.hold_locks([lock]):
                        result = self.flow_process(*self.settlement_args(gid, run))
                        self.assertNotEqual(result.returncode, 0, result.stdout)
                        self.assertEqual(self.snapshot(), before)
                    answer = self.flow(*self.settlement_args(gid, run))
                else:
                    answer = self.flow(*self.settlement_args(gid, run))
                self.assertEqual(answer["action"], "settled", answer)
                self.assert_same_files_except(before, self.group_file(gid).relative_to(self.repo / ".git"))
                if case == "damaged":
                    self.assertEqual(answer.get("deferred"), {"commands": ["held-steer"],
                                     "decisions": ["own-question"], "receipts": []})
                    self.assertEqual(self.record(gid)["commands"]["held-steer"], hold)
                    self.assertEqual(self.record(gid)["decisions"]["own-question"]["status"], "open")
                else:
                    self.assert_closed_audit(gid, answer, hold)
                    self.assertEqual(answer.get("deferred"), {"commands": [], "decisions": [], "receipts": []})
                after = self.snapshot()
                self.assertEqual(self.flow(*self.settlement_args(gid, run))["action"], "already_settled")
                self.assertEqual(self.snapshot(), after)
            if case != "busy":
                self.doCleanups()
                self.setUp()

    def publishable_cleanup(self):
        gid, path, run = self.cleanup_case(local_v2=True)
        self.workflow(path)
        record = json.loads(self.flow_file(gid).read_bytes())
        self.workflow_state("patch", "--file", self.file({
            "taskMeta": {"publishAuthorized": True, "modelConfig": {
                "HOST": {"provider": "test", "model": "fixture"},
                "_routing": {"version": 1, "task": TASK, "project": record["project"],
                             "thread": self.record(gid)["groupScopeId"], "groupId": gid},
            }},
            "crState": {"publishStatus": "published", "prUrl": "https://github.com/sample/repo/pull/31"},
        }), at=path)
        self.flow_record(f"group-{gid}", gid=gid, run=run,
                         command={"request": "synthetic-request", "stage": 3, "channel": "message"})
        return gid, path, run

    def assert_superseded_wake(self, result, before):
        self.assertEqual((result.get("action"), result.get("kind")), ("duplicate", "superseded_by_settlement"), result)
        self.assertIsNone(result.get("notification"))
        self.assertIsNone(result.get("outbox"))
        self.assertEqual(self.snapshot(), before)

    def test_d6_queued_publication_wake_is_a_read_only_duplicate(self):
        gid, path, run = self.publishable_cleanup()
        self.publication(gid, path, payloadDigest="a" * 64)
        self.flow(*self.settlement_args(gid, run))
        before = self.snapshot()
        self.assert_superseded_wake(self.flow(*self.receipt_replay_args(gid, run)), before)

    def test_d14_unchanged_sidecar_without_payload_digest_is_a_duplicate(self):
        gid, path, run = self.publishable_cleanup()
        self.publication(gid, path)
        self.flow(*self.settlement_args(gid, run))
        before = self.snapshot()
        self.assert_superseded_wake(self.flow(*self.receipt_replay_args(gid, run)), before)

    def test_d14_settlement_between_the_two_reconcile_checks(self):
        gid, path, run = self.publishable_cleanup()
        self.publication(gid, path)
        # Pause the real CLI at the OS group-lock boundary, after its read-only check.
        barrier = """\
import fcntl
import os
import runpy
import sys

lock_path, script, *args = sys.argv[1:]
original = fcntl.flock
lock_stat = os.stat(lock_path)
def flock(handle, flags):
    if flags & fcntl.LOCK_EX and os.path.samestat(os.fstat(handle.fileno()), lock_stat):
        print("at group lock", flush=True)
        if sys.stdin.readline() != "continue\\n":
            raise SystemExit(2)
    return original(handle, flags)

fcntl.flock = flock
sys.argv = [script, *args]
sys.path.insert(0, os.path.dirname(script))
runpy.run_path(script, run_name="__main__")
"""
        lock = self.group_file(gid).with_suffix(".lock")
        command = ["python3", "-B", "-c", barrier, lock, ROOT / "scripts/t3-flow.py",
                   *self.receipt_replay_args(gid, run)]
        with subprocess.Popen(list(map(str, command)), cwd=self.repo, text=True, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as reconcile:
            try:
                with selectors.DefaultSelector() as ready:
                    ready.register(reconcile.stdout, selectors.EVENT_READ)
                    self.assertTrue(ready.select(timeout=15), "reconcile never arrived at the group lock")
                line = reconcile.stdout.readline()
                self.assertEqual(line, "at group lock\n", reconcile.stderr.read() if not line else line)
                self.flow(*self.settlement_args(gid, run))
                before = self.snapshot()
                stdout, stderr = reconcile.communicate("continue\n", timeout=20)
                self.assertEqual(reconcile.returncode, 0, (stdout, stderr))
                self.assert_superseded_wake(json.loads(stdout), before)
            finally:
                if reconcile.poll() is None:
                    reconcile.kill()

    def command_attempt(self, gid, op, cmd, *args, epoch=1):
        return self.flow_process("group", op, "--group", gid, "--command", cmd,
                                 "--dispatcher", DISPATCHER, "--epoch", epoch, *args)

    def assert_refusal(self, gid, op, cmd, *args, epoch=1):
        before = self.snapshot()
        result = self.command_attempt(gid, op, cmd, *args, epoch=epoch)
        self.assertNotEqual(result.returncode, 0, (op, args, result.stdout))
        self.assertEqual(self.snapshot(), before, (op, args))

    def test_ac7_held_command_after_settlement_cannot_be_completed(self):
        gid, _, run = self.cleanup_case(local_v2=True)
        self.flow(*self.settlement_args(gid, run))
        self.complete(gid, CLEANUP)
        for status in ("completed", "dispatched", "held", "reconcile_required"):
            self.hold(gid, f"held-{status}")
            with self.subTest(status=status):
                self.assert_refusal(gid, "complete", f"held-{status}", "--status", status, "--no-send")
        self.hold(gid, "held-to-reject")
        self.assertEqual(self.group_flow(gid, "complete", "held-to-reject", "--status", "rejected",
                                         "--no-send")["command"]["status"], "rejected")

    def test_d4_committed_convergence_can_only_finish_through_recovery(self):
        gid, _, run = self.cleanup_case(local_v2=True)
        self.question(gid, "confirm", originKind="dispatcher-gate",
                      originReceiptId="frozen-publication", originRunId=run)
        session = self.session(gid)
        self.submit_command(gid, "held-confirm", "reconcile.confirm", confirmDecisionId="confirm",
                            receiptId="frozen-publication", payloadDigest="a" * 64, observedRunId=run,
                            expectedHeadSha=self.git("rev-parse", "HEAD"), decision="apply",
                            authSource="autonomous-policy", autonomousSessionId=session,
                            decisionAuditId="AD-702")
        self.claim(gid, "held-confirm")
        self.assertTrue(self.group_flow(gid, "permit", "held-confirm")["permitted"])
        self.group_flow(gid, "complete", "held-confirm", "--status", "held", "--no-send")
        record = self.flow_file(gid)
        flow = json.loads(record.read_bytes())
        # This is the durable state left by an older Dispatcher interrupted after its flow commit.
        flow["pendingGroupConvergence"] = {
            "convergenceId": "crash-after-flow", "receiptId": "frozen-publication",
            "confirmSettlement": {"confirmCommandId": "held-confirm", "confirmDecisionId": "confirm"},
            "groupActions": {"closeDecisions": [], "rejectQueuedCommands": [], "notification": None},
        }
        record.write_text(json.dumps(flow))
        self.flow(*self.settlement_args(gid, run))
        self.complete(gid, CLEANUP)
        for op, args in (
            ("claim", ()), ("permit", ()),
            *(("complete", ("--status", status, "--no-send"))
              for status in ("completed", "rejected", "held", "reconcile_required", "dispatched")),
        ):
            with self.subTest(op=op, args=args):
                self.assert_refusal(gid, op, "held-confirm", *args)
        self.submit_command(gid, "second-cleanup", "task.settle", workerThreadId=WORKER,
                            payload={"worktreePath": str(self.worktree)})
        self.claim(gid, "second-cleanup")
        group_file = self.group_file(gid)
        original = group_file.read_bytes()
        with self.subTest(op="freeze-cleanup"):
            try:
                self.assert_refusal(gid, "freeze-cleanup", "second-cleanup", "--task", TASK,
                                    "--worker-thread", WORKER, "--worktree", self.worktree)
            finally:
                # Test recovery independently if the old CLI replaced the intent above.
                if group_file.read_bytes() != original:
                    group_file.write_bytes(original)
        item, = [row for row in self.preflight()["blockers"]
                 if row["code"] == "open_command" and row["subject"] == f"{gid}/held-confirm"]
        self.assertEqual(item["decisions"], [])
        args = ("group", "reconcile", "--group", gid, "--task", TASK, "--dispatcher", DISPATCHER,
                "--epoch", 1, "--resume-convergence")
        self.assertTrue(self.flow(*args)["resumed"])
        self.assertEqual(self.record(gid)["commands"]["held-confirm"]["status"], "completed")
        before = self.snapshot()
        self.assertFalse(self.flow(*args)["resumed"])
        self.assertEqual(self.snapshot(), before)

    def test_ac5_waiting_publication_check_is_archived_with_its_receipt(self):
        gid, path, run = self.publishable_cleanup()
        receipt = self.publication(gid, path)
        args = list(self.receipt_replay_args(gid, run))
        args[-1] = self.file({"runId": run, "status": "running", "idle": False})
        waiting = self.flow(*args)
        self.assertEqual(waiting["action"], "await_run_completion", waiting)
        original = waiting["pendingContinuationCheck"]
        before = receipt.read_bytes()
        self.flow(*self.settlement_args(gid, run))
        task = self.record(gid)["tasks"][TASK]
        self.assertNotIn("pendingContinuationCheck", task)
        self.assertEqual(task["supersededReceipts"][0]["continuationCheck"], original)
        self.assertEqual(receipt.read_bytes(), before)

    def test_ac5_replaced_publication_with_stale_stored_digest_becomes_actionable(self):
        gid, path, run = self.publishable_cleanup()
        sidecar = self.publication(gid, path, payloadDigest="a" * 64)
        self.flow(*self.settlement_args(gid, run))
        closed = self.flow("group", "reconcile", "--group", gid)
        self.assertEqual(closed["candidates"], [], closed)
        self.commit(path, "new-head", "New publication content\n")
        self.publication(gid, path, payloadDigest="a" * 64)
        new = self.flow("group", "reconcile", "--group", gid)
        self.assertEqual([row["receiptId"] for row in new["candidates"]], ["publication"], new)
        self.assertEqual(new["errors"], [])
        self.assertTrue(sidecar.is_file())

    def test_b11_board_idle_drift_and_candidates_clear_after_settlement(self):
        gid, path, run = self.publishable_cleanup()
        self.hold(gid)
        self.question(gid, "own-question")
        self.publication(gid, path)
        self.flow(*self.settlement_args(gid, run))
        self.complete(gid, CLEANUP)
        before = self.snapshot()
        board = self.flow("group", "board", "--group", gid, "--json")["group"]
        with self.subTest(reader="board"):
            self.assertEqual(board["pendingCommands"], [])
            self.assertEqual(board["openDecisions"], [])
        with self.subTest(reader="drift"):
            self.assertFalse(board["drift"]["hasDrift"], board["drift"])
        with self.subTest(reader="idle"):
            idle = self.idle(gid)
            self.assertEqual(idle["openWork"], [], idle)
        with self.subTest(reader="candidates"):
            candidates = self.flow("group", "reconcile", "--group", gid)
            self.assertEqual(candidates["candidates"], [], candidates)
        self.assertEqual(self.snapshot(), before)

    def test_ac7_second_cleanup_refused_until_historical_hold_is_rejected(self):
        gid, path, run = self.cleanup_case(local_v2=True)
        self.flow(*self.settlement_args(gid, run))
        self.complete(gid, CLEANUP)
        self.hold(gid)
        self.submit_command(gid, "second-cleanup", "task.settle", workerThreadId=WORKER,
                            payload={"worktreePath": str(path)})
        self.claim(gid, "second-cleanup")
        freeze = ("--task", TASK, "--worker-thread", WORKER, "--worktree", path)
        before = self.snapshot()
        result = self.command_attempt(gid, "freeze-cleanup", "second-cleanup", *freeze)
        self.assertEqual(self.snapshot(), before, "refusal replaced the settled cleanup intent")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("held-steer", result.stderr)
        self.group_flow(gid, "complete", "held-steer", "--status", "rejected", "--no-send")
        self.assertTrue(self.group_flow(gid, "freeze-cleanup", "second-cleanup", *freeze)["frozen"])

    def test_ac7_bulk_claim_skips_an_older_epoch_hold_beside_pending_cleanup(self):
        gid, _, run = self.cleanup_case(local_v2=True)
        self.flow(*self.settlement_args(gid, run))
        self.complete(gid, CLEANUP)
        self.hold(gid)
        path = self.member(gid, task="pending", worker="pending-worker")
        self.submit_command(gid, "pending-cleanup", "task.settle", task="pending", workerThreadId="pending-worker",
                            payload={"worktreePath": str(path)})
        self.bind(gid, "replacement", extra=("--rotate", "--dead-evidence", "Synthetic prior Dispatcher ended"))
        result = self.flow("group", "claim", "--group", gid, "--dispatcher", "replacement", "--epoch", 2)
        self.assertEqual([row["commandId"] for row in result["claimed"]], ["pending-cleanup"], result)
        self.assertEqual(self.record(gid)["commands"]["held-steer"]["claimedEpoch"], 1)
        self.group_flow(gid, "freeze-cleanup", "pending-cleanup", "--task", "pending",
                        "--worker-thread", "pending-worker", "--worktree", path)

    def test_ac7_verify_merge_refuses_historical_held_merge(self):
        gid, path, run = self.cleanup_case(local_v2=True)
        self.flow(*self.settlement_args(gid, run))
        self.complete(gid, CLEANUP)
        head = self.git("rev-parse", "HEAD", at=path)
        url = "https://github.com/sample/repo/pull/31"
        self.hold(gid, "held-merge", op="pr.merge", expectedHeadSha=head, prNumber=31, prUrl=url)
        observation = self.file({"prNumber": 31, "prUrl": url, "baseBranch": "main",
                                 "prState": "merged", "mergedHeadSha": head})
        before = self.snapshot()
        result = self.group_flow(gid, "verify-merge", "held-merge", "--pr-observation", observation)
        self.assertEqual((result["action"], result.get("reasons")), ("hold", ["command_of_settled_task"]), result)
        self.assertEqual(self.snapshot(), before)

    def test_ac7_legacy_status_update_does_not_unlock_a_hold(self):
        gid, _, run = self.cleanup_case(environment="linked")
        self.flow(*self.settlement_args(gid, run))
        self.complete(gid, CLEANUP)
        self.hold(gid)
        self.bind_worker(gid, environment="linked", status="running")
        task = self.record(gid)["tasks"][TASK]
        self.assertEqual(task["status"], "running")
        self.assertTrue(task["cleanupIntent"]["settled"])
        self.assert_refusal(gid, "complete", "held-steer", "--status", "completed", "--no-send")

    def test_ac5_declared_cross_repo_closes_publication_and_preserves_bytes(self):
        gid = self.unit()
        _, path = self.declared_member(gid, environment="local")
        self.question(gid, "own-question")
        self.submit_command(gid, CLEANUP, "task.settle", workerThreadId=WORKER,
                            payload={"worktreePath": str(path)})
        job = self.start_settle(gid, CLEANUP)
        run = job["run"]
        self.host.finish(WORKER)
        receipt = self.publication(gid, path)
        data = {"worktreePath": str(path), "cleanupRunId": run, "gitStatusClean": True,
                "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "80 GiB free"}
        self.flow("group", "cleanup-receipt", "--group", gid, "--command", CLEANUP, "--thread", WORKER,
                  "--file", self.file(data), "--from-dispatcher", "--dispatcher", DISPATCHER, "--epoch", 1,
                  "--no-send")
        self.settle_cleanup(gid, run)
        before = self.snapshot()
        answer = self.flow(*self.settlement_args(gid, run))
        self.assert_same_files_except(before, self.group_file(gid).relative_to(self.repo / ".git"))
        self.assertEqual(answer.get("closed"), {"commands": [], "decisions": ["own-question"],
                                                "receipts": ["publication"]})
        self.assertEqual(self.record(gid)["decisions"]["own-question"]["status"], "superseded")
        self.assertTrue(receipt.exists())

    def test_b11_worker_replay_never_wakes_for_closed_publication(self):
        gid, path, run = self.publishable_cleanup()
        request = json.loads(self.flow_file(gid).read_bytes())["command"]["request"]
        self.publication(gid, path, request=request)
        self.flow(*self.settlement_args(gid, run))
        before = self.snapshot()
        result = subprocess.run(
            ["python3", "-B", str(ROOT / "scripts/t3-flow.py"), "result", "--request", request,
             "--thread", WORKER, "--receipt-id", "publication", "--no-send"],
            cwd=path, capture_output=True, text=True, timeout=25,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["receiptId"], "publication")
        prefix = "T3_FLOW_DELIVERY_JSON="
        delivery, = [json.loads(line.removeprefix(prefix)) for line in result.stderr.splitlines()
                     if line.startswith(prefix)]
        self.assertEqual(delivery["receiptState"], "superseded_stale", delivery)
        self.assertEqual(delivery["delivery"]["status"], "skipped", delivery)
        self.assertEqual(self.snapshot(), before)

    def test_ac5_decisions_use_command_ownership_and_leave_conflicting_owner_open(self):
        gid, _, run = self.cleanup_case(local_v2=True)
        hold = self.hold(gid)
        self.member(gid, task="another", worker="another-worker")
        self.question(gid, "command-only", commandId="held-steer")
        self.question(gid, "conflict", task="another", commandId="held-steer")
        record = self.group_file(gid)
        group = self.record(gid)
        # Older decision records could carry a command ID without a direct task ID.
        del group["decisions"]["command-only"]["taskId"]
        record.write_text(json.dumps(group))
        original_conflict = group["decisions"]["conflict"]
        result = self.flow(*self.settlement_args(gid, run))
        self.assertEqual(result.get("closed"), {"commands": ["held-steer"], "decisions": ["command-only"],
                                                "receipts": []})
        current = self.record(gid)
        self.assertEqual(current["decisions"]["conflict"], original_conflict)
        self.assertEqual(current["decisions"]["command-only"]["resolvedByCommandId"], CLEANUP)
        self.assertEqual(current["commands"]["held-steer"]["error"], hold["error"])

    def test_ac5_control_interruption_before_group_replace_leaves_record_intact(self):
        gid, _, run = self.cleanup_case(local_v2=True)
        self.hold(gid)
        self.question(gid, "own-question")
        before = self.snapshot()
        # Fail the real CLI's atomic publication just before the replace syscall.
        crash = """\
import os
import runpy
import sys

record, script, *args = sys.argv[1:]
original = os.replace
def replace(src, dst, *args, **kwargs):
    if os.fspath(dst) == record:
        raise OSError("injected interruption before group replacement")
    return original(src, dst, *args, **kwargs)

os.replace = replace
sys.argv = [script, *args]
sys.path.insert(0, os.path.dirname(script))
runpy.run_path(script, run_name="__main__")
"""
        cmd = ["python3", "-B", "-c", crash, self.group_file(gid), ROOT / "scripts/t3-flow.py",
               *self.settlement_args(gid, run)]
        result = subprocess.run(list(map(str, cmd)), cwd=self.repo, capture_output=True, text=True, timeout=25)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("t3-flow: OSError", result.stderr)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.flow(*self.settlement_args(gid, run))["action"], "settled")

    def test_b11_control_stop_guard_allows_the_settled_worker_to_stop(self):
        from policy.stop_guard import format_worker_bind_header

        gid, path, run = self.publishable_cleanup()
        request = json.loads(self.flow_file(gid).read_bytes())["command"]["request"]
        self.publication(gid, path, request=request)
        self.workflow_state("patch", "--json", '{"stage":"cleaned-up"}', at=path)
        header = format_worker_bind_header(self.repo, group_id=gid, task_id=TASK, request_id=request)
        args = ["python3", "-B", ROOT / "scripts/t3-reporting-guard.py", "hook",
                "--harness", "codex", "--cwd", path, "--event"]
        payload = {"session_id": "synthetic-worker", "cwd": str(path)}
        self.run_process([*args, "prompt-bind"], path, data=json.dumps({**payload, "prompt": header}))
        before = json.loads(self.run_process([*args, "stop"], path,
                                             data=json.dumps({**payload, "turn_id": "before"})))
        self.assertEqual(before.get("decision"), "block", before)
        self.assertIn("wakeAck", before["reason"])
        self.flow(*self.settlement_args(gid, run))
        after = json.loads(self.run_process([*args, "stop"], path,
                                            data=json.dumps({**payload, "turn_id": "after"})))
        self.assertEqual(after, {})

    def test_ac7_prior_autonomous_permit_cannot_be_replayed_for_a_settled_hold(self):
        gid, _, run = self.cleanup_case(local_v2=True)
        self.flow(*self.settlement_args(gid, run))
        self.complete(gid, CLEANUP)
        session = self.session(gid)
        self.submit_command(gid, "autonomous-steer", "task.steer", summary="Autonomous steering",
                            authSource="autonomous-policy", autonomousSessionId=session, decisionAuditId="AD-701")
        self.claim(gid, "autonomous-steer")
        self.assertTrue(self.group_flow(gid, "permit", "autonomous-steer")["permitted"])
        self.group_flow(gid, "complete", "autonomous-steer", "--status", "held", "--no-send")
        before = self.snapshot()
        result = self.command_attempt(gid, "permit", "autonomous-steer")
        self.assertEqual(self.snapshot(), before)
        if result.returncode == 0:
            self.assertFalse(json.loads(result.stdout)["permitted"], result.stdout)
        self.assertEqual(self.record(gid)["commands"]["autonomous-steer"]["status"], "held")

    def test_ac5_continuation_check_and_nonpublication_sidecars_remain_unchanged(self):
        gid, path, run = self.publishable_cleanup()
        record = self.flow_file(gid)
        request = json.loads(record.read_bytes())["command"]["request"]
        pub = self.publication(gid, path, request=request)
        event = {"v": 1, "event": "task.completed", "task": TASK, "request": request,
                 "stage": 3, "head": self.git("rev-parse", "HEAD", at=path), "evidenceRef": "delivery"}
        key = sha256(json.dumps(TASK).encode()).hexdigest()[:16]
        for prefix, kind in (("cont", "continuation"), ("result", "result")):
            # These are frozen sidecars from earlier Worker turns, before the cleanup.
            sidecar = pub.parent / f"{prefix}-{gid}-{key}-{prefix}-old.json"
            sidecar.write_text(json.dumps({"version": 2, "groupId": gid, "taskId": TASK,
                                          "receiptId": f"{prefix}-old", "kind": kind,
                                          "event": event, "request": request}))
            sidecar.chmod(0o600)
        group = self.record(gid)
        pending = {"state": "waiting", "receiptId": "cont-old", "runId": run, "epoch": 1}
        # An old Dispatcher may have left a continuation check beside the cleanup.
        group["tasks"][TASK]["pendingContinuationCheck"] = pending
        self.group_file(gid).write_text(json.dumps(group))
        before = self.snapshot()
        result = self.flow(*self.settlement_args(gid, run))
        self.assertEqual(result.get("closed"), {"commands": [], "decisions": [], "receipts": ["publication"]})
        self.assertEqual(self.record(gid)["tasks"][TASK]["pendingContinuationCheck"], pending)
        self.assert_same_files_except(before, self.group_file(gid).relative_to(self.repo / ".git"))

    def test_ac5_unfinished_convergence_reserves_only_its_items(self):
        gid, path, run = self.cleanup_case(local_v2=True)
        self.question(gid, "confirm", originKind="dispatcher-gate",
                      originReceiptId="reserved", originRunId=run)
        self.hold(gid, "held-confirm", op="reconcile.confirm", confirmDecisionId="confirm",
                  receiptId="reserved", payloadDigest="a" * 64, observedRunId=run,
                  expectedHeadSha=self.git("rev-parse", "HEAD", at=path))
        self.hold(gid)
        self.question(gid, "own-question")
        self.publication(gid, path)
        self.publication(gid, path, receipt="reserved")
        record = self.flow_file(gid)
        flow = json.loads(record.read_bytes())
        # An interrupted Dispatcher has committed the flow phase, but not the group phase.
        flow["pendingGroupConvergence"] = {
            "convergenceId": "in-flight", "receiptId": "reserved",
            "confirmSettlement": {"confirmCommandId": "held-confirm", "confirmDecisionId": "confirm"},
            "groupActions": {"closeDecisions": [], "rejectQueuedCommands": [], "notification": None},
        }
        record.write_text(json.dumps(flow))
        before = self.snapshot()
        result = self.flow(*self.settlement_args(gid, run))
        self.assertEqual(result.get("closed"), {"commands": ["held-steer"], "decisions": ["own-question"],
                                                "receipts": ["publication"]})
        self.assertEqual(result.get("deferred"), {"commands": ["held-confirm"], "decisions": ["confirm"],
                                                  "receipts": ["reserved"]})
        self.assertEqual(self.record(gid)["commands"]["held-confirm"]["status"], "held")
        self.assert_same_files_except(before, self.group_file(gid).relative_to(self.repo / ".git"))

    def test_ac5_non_shared_legacy_settlement_closes_its_leftovers(self):
        gid = self.unit()
        path = self.tree(TASK)
        self.submit_command(gid, "launch-unshared", "task.launch", transportMode="non-shared-legacy")
        self.claim(gid, "launch-unshared")
        self.complete(gid, "launch-unshared")
        self.host.add(WORKER, worktreePath=str(path), branch="feat/task")
        self.hold(gid)
        self.question(gid, "own-question")
        publication = self.publication(gid, path)
        original = publication.read_bytes()
        self.submit_command(gid, CLEANUP, "task.settle", workerThreadId=WORKER,
                            payload={"worktreePath": str(path)})
        job = self.start_settle(gid, CLEANUP)
        self.host.finish(WORKER)
        run = job["run"]
        data = {"worktreePath": str(path), "cleanupRunId": run, "gitStatusClean": True,
                "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "80 GiB free"}
        self.flow("group", "cleanup-receipt", "--group", gid, "--command", CLEANUP, "--thread", WORKER,
                  "--file", self.file(data), "--from-dispatcher", "--dispatcher", DISPATCHER, "--epoch", 1,
                  "--no-send")
        self.settle_cleanup(gid, run)
        result = self.flow(*self.settlement_args(gid, run))
        self.assertEqual((result["action"], result.get("closed")), ("settled", {
            "commands": ["held-steer"], "decisions": ["own-question"], "receipts": ["publication"],
        }))
        self.assertEqual(publication.read_bytes(), original)


class SettlementStandingPermitTests(GroupCase):
    def test_ac7_standing_permit_cannot_be_replayed_for_a_settled_hold(self):
        self.rule()
        self.pause()
        self.admit()
        self.assertTrue(self.permit()["permitted"])
        cli = ("python3", "-B", ROOT / "scripts/t3-flow.py", "group")
        owner = ("--group", self.gid, "--dispatcher", self.dispatcher, "--epoch", self.epoch)
        self.run_cmd(*cli, "complete", *owner, "--command", "c1", "--status", "held", "--no-send")
        cleanup = "--command", "synthetic-cleanup"
        body = self.tmp / "command.json"
        body.write_text(json.dumps({"version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
                                    "commandId": "synthetic-cleanup", "op": "task.settle", "taskId": "T1",
                                    "workerThreadId": "W1", "authSource": "user-confirmed",
                                    "evidenceRef": "test"}))
        payload = self.tmp / "payload.json"
        payload.write_text(json.dumps({"worktreePath": str(self.repo)}))
        self.run_cmd(*cli, "submit", "--file", body, "--payload", payload, "--no-send")
        self.run_cmd(*cli, "claim", *owner, *cleanup)
        self.run_cmd(*cli, "freeze-cleanup", *owner, *cleanup, "--task", "T1", "--worker-thread", "W1",
                     "--worktree", self.repo)
        run = "synthetic-cleanup-run"
        self.run_cmd(*cli, "bind-cleanup", *owner, *cleanup, "--task", "T1", "--run", run)
        receipt = self.tmp / "cleanup-receipt.json"
        receipt.write_text(json.dumps({"worktreePath": str(self.repo), "cleanupRunId": run,
                                       "gitStatusClean": True, "removedWorktrees": [], "deletedBranches": [],
                                       "diskFreeSummary": "80 GiB free"}))
        self.run_cmd(*cli, "cleanup-receipt", *owner, *cleanup, "--thread", "W1", "--file", receipt,
                     "--from-dispatcher", "--no-send")
        settle = ("settle-cleanup", *owner, *cleanup, "--task", "T1", "--run", run, "--status", "completed", "--idle")
        self.run_cmd(*cli, *settle)
        # The old record retains the held command after settlement. Put back exactly that record
        # when the current writer closes it, so both versions reach the permit replay gate.
        original = self.entry()
        self.run_cmd(*cli, *settle, "--confirm-organized")
        if self.entry()["status"] != "held":
            group_dir = self.repo / ".git/t3-project-groups-v1/groups"
            group_file, = group_dir.glob("*.json")
            group = self.record()
            group["commands"]["c1"] = original
            group_file.write_text(json.dumps(group))
        before = self.snapshot()
        proc = subprocess.run(list(map(str, (*cli, "permit", *owner, "--command", "c1"))),
                              cwd=self.repo, text=True, capture_output=True, timeout=25)
        if proc.returncode == 0:
            self.assertFalse(json.loads(proc.stdout)["permitted"], proc.stdout)
        self.assertEqual(self.snapshot(), before)
