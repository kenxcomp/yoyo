"""Coordinator Hub decision and progress rules through CLI and authenticated HTTP."""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from coordinator_hub_support import FALLBACK, OLD_MESSAGE, HubFixture, ago
from sidebar_support import DISPATCHER, ROOT, TASK, WORKER, group_commands, group_store, store
from communication import continuation, delivery, drift, group_outbox, reconcile, state, transport
from policy import dispatch, stop_guard


class HubRules(HubFixture):
    def test_settlement_hides_old_decision_but_keeps_later_question(self):
        gid = self.bootstrap()
        self.question(gid, "old")
        self.cleaned(gid, local_v2=True)
        self.question(gid, "later")
        path = self.group_file(gid)

        def age(group):
            group["decisions"]["old"]["createdAt"] = ago(80)
            group["tasks"][TASK]["cleanupIntent"]["settledAt"] = ago(40)

        with self.changed(path, age) as record:
            intent = record["tasks"][TASK]["cleanupIntent"]
            self.assertTrue(intent["settled"])
            self.assertLess(record["decisions"]["old"]["createdAt"], intent["settledAt"])
            self.assertGreater(record["decisions"]["later"]["createdAt"], intent["settledAt"])
            with self.subTest(settlement="valid"):
                pending = self.pending()["decisions"]
                self.assertEqual([row["question"] for row in pending], ["Choose later"])
            damage = lambda group: group["tasks"][TASK]["cleanupIntent"].update(settledAt="invalid")
            with self.subTest(settlement="damaged"), self.changed(path, damage):
                self.assertEqual([row["question"] for row in self.pending()["decisions"]],
                                 ["Choose old", "Choose later"])

    def test_open_answer_and_held_answer(self):
        gid = self.bootstrap()
        self.question(gid, "answered")
        self.question(gid, "unrelated")
        self.submit(gid, "answer", "task.resolve", decisionId="answered", choice="First")
        self.assertEqual(self.group(gid)["commands"]["answer"]["status"], "queued")
        path = group_store.command_file_path(self.repo, gid, "answer")
        self.assertEqual(json.loads(path.read_text())["command"]["decisionId"], "answered")
        with self.subTest(case="queued"):
            self.assertEqual([d["question"] for d in self.pending()["decisions"]], ["Choose unrelated"])
        with self.subTest(case="damaged envelope"), self.changed(
            path, lambda envelope: envelope["command"].update(decisionId="unrelated")
        ):
            self.assertCountEqual([d["question"] for d in self.pending()["decisions"]],
                                  ["Choose answered", "Choose unrelated"])
        self.claim(gid, "answer")
        group_commands.complete(self.repo, group_id=gid, command_id="answer",
                                dispatcher_thread=DISPATCHER, epoch=1, status="held")
        self.assertEqual(self.group(gid)["commands"]["answer"]["status"], "held")
        with self.subTest(case="held"):
            self.assertCountEqual([d["question"] for d in self.pending()["decisions"]],
                                  ["Choose answered", "Choose unrelated"])

    def test_exact_text_binding_and_new_decision_on_refresh(self):
        gid = self.bootstrap()
        self.question(gid, "original")
        pending = self.pending()
        self.assertEqual(pending["version"], 1)
        key = pending["decisions"][0]["key"]
        self.assertRegex(key, "^[0-9a-f]{64}$")
        texts = [{"key": key, "question": "应该采用哪个方案？", "recommendation": "先采用第一个。"}]
        body = self.input(texts=texts)
        self.assertIn("应该采用哪个方案？", self.hub("digest", body=body))
        with self.server(body) as panel:
            row, = panel.state(self)["decisions"]
            self.assertTrue(row["explained"])
            self.assertEqual(row["recommendation"], "建议：先采用第一个。")
            self.question(gid, "new")
            rows = {r["original"]["question"]: r for r in panel.state(self)["decisions"]}
            self.assertTrue(rows["Choose original"]["explained"])
            self.assertEqual(rows["Choose new"]["question"], FALLBACK)
            path = self.group_file(gid)
            with self.changed(path, lambda group: group["notifications"]["note-original"].update(summary="Changed question")):
                rows = {r["original"]["question"]: r for r in panel.state(self)["decisions"]}
                self.assertFalse(rows["Changed question"]["explained"])
                self.assertEqual(rows["Changed question"]["question"], FALLBACK)

    def test_pending_order_unknown_time_and_pages(self):
        gid = self.bootstrap()
        names = ["choice-%02d" % i for i in range(22)]
        for name in names:
            self.question(gid, name)
        path = self.group_file(gid)

        def age(record):
            for i, name in enumerate(names):
                record["decisions"][name]["createdAt"] = ago(60 - i)
            record["decisions"][names[-1]]["createdAt"] = "invalid"

        with self.changed(path, age):
            first = self.pending()
            second = self.pending("--offset", "20")
            self.assertEqual(first["remaining"], 2)
            self.assertEqual(second["offset"], 20)
            self.assertEqual(second["remaining"], 0)
            self.assertEqual([row["question"] for row in first["decisions"] + second["decisions"]],
                             ["Choose " + name for name in names])
            with self.server() as panel:
                self.assertEqual(panel.state(self)["decisions"][-1]["waitedText"], "等待时长未知")

    def test_D3_notification_stays_running_until_delivery_and_ages(self):
        gid = self.bootstrap()
        group = self.group(gid)
        result = group_commands.notify(self.repo, {
            "version": 1, "groupId": gid, "epoch": group["epoch"], "taskId": TASK,
            "notificationId": "update", "kind": "ack", "terminal": True,
            "summary": "A progress update",
        }, dispatcher_thread=DISPATCHER)
        self.assertTrue(result["notified"])
        self.check_message_clock(gid, "notification.deliver", "unacked_outbox_dispatcher")

    def test_D3_dispatcher_init_stays_running_until_delivery_and_ages(self):
        gid = self.bootstrap(dispatcher=None)
        self.flow("group", "bind-dispatcher", "--group", gid, "--dispatcher", DISPATCHER, "--no-send")
        self.check_message_clock(gid, "dispatcher.init", "unacked_outbox_lead")

    def check_message_clock(self, gid, kind, drift_code):
        path = self.group_file(gid)
        item, = [item for item in self.group(gid)["outbox"] if item["kind"] == kind]
        self.assertTrue(transport.is_actionable_outbox_debt(self.group(gid), item))
        self.assertIn(drift_code, [d["code"] for d in drift.compute_group_drift(
            self.repo, self.group(gid))["groupDrifts"]])
        # Drift reports delivery debt immediately. The Hub waits fifteen minutes.
        for minutes, state, problems in [(14, "running", []), (16, "abnormal", [OLD_MESSAGE])]:
            with self.subTest(minutes=minutes):
                def age(group):
                    next(o for o in group["outbox"] if o["outboxId"] == item["outboxId"])["createdAt"] = ago(minutes)
                with self.changed(path, age), self.server() as panel:
                    row, = panel.state(self)["coordinators"]
                    self.assertEqual((row["state"], row["problems"]), (state, problems))
        group_commands.pending_deliveries(self.repo, group_id=gid, ack_outbox_id=item["outboxId"])
        self.assertNotIn(drift_code, [d["code"] for d in drift.compute_group_drift(
            self.repo, self.group(gid))["groupDrifts"]])
        with self.subTest(case="delivered"), self.server() as panel:
            row, = panel.state(self)["coordinators"]
            self.assertEqual((row["state"], row["problems"]), ("idle", []))

    def confirmation(self, gid, receipt, run):
        observation = {"runId": run, "status": "completed", "idle": True,
                       "triggerSource": "user", "assistantMessages": ["No attestation"]}
        result = reconcile.reconcile_receipt(
            self.repo, group_id=gid, task_id=TASK, dispatcher_thread=DISPATCHER, epoch=1,
            receipt_id=receipt["receiptId"], run_observation=observation,
        )
        self.assertEqual(result["action"], "confirm_required")
        decision = result["confirmDecisionId"]
        self.assertEqual(self.group(gid)["decisions"][decision]["originReceiptId"], receipt["receiptId"])
        return decision, observation

    def queue_rejection(self, gid, decision, receipt, run, command):
        self.submit(gid, command, "reconcile.confirm", confirmDecisionId=decision,
                    receiptId=receipt["receiptId"], payloadDigest=receipt["payloadDigest"],
                    observedRunId=run, expectedHeadSha=receipt["event"]["head"], decision="reject")

    def reject(self, gid, receipt, observation, command):
        self.claim(gid, command)
        result = reconcile.reconcile_receipt(
            self.repo, group_id=gid, task_id=TASK, dispatcher_thread=DISPATCHER, epoch=1,
            receipt_id=receipt["receiptId"], run_observation=observation, confirm_command_id=command,
        )
        self.assertEqual(result["action"], "rejected_receipt")

    def test_D1_confirmation_survives_predecessor_advancement_and_cleanup(self):
        gid = self.bootstrap()
        path = self.live_flow(gid, event="decision.required")
        receipt = self.receipt(gid, path, "candidate", event="decision.required")
        decision, observation = self.confirmation(gid, receipt, "candidate-run")
        # Advance the predecessor and leave the confirmation receipt unapplied.
        scope = self.group(gid)["groupScopeId"]
        with store.transaction(self.repo, scope, TASK) as record:
            record["history"].append({"run": record["run"], "request": record["command"]["request"]})
            record.update(run="advanced-run", event="task.completed")
        disk = json.loads(path.read_text())
        self.assertFalse(continuation.is_receipt_rejected(disk, receipt_id=receipt["receiptId"]))
        self.assertNotEqual(disk["run"], receipt["record"]["priorBoundRun"])
        self.assertEqual(continuation.classify_receipt_state(receipt["record"], disk), "superseded_stale")

        def check(expected, case):
            with self.subTest(case=case):
                self.assertEqual(len(self.pending()["decisions"]), expected)

        cleanup = self.start_cleanup(gid)
        self.cleanup_receipt(gid, cleanup)
        self.assertEqual(self.settle_cleanup(gid, cleanup)["action"], "organize_once")
        check(1, "organize pending")
        self.assertEqual(self.settle_cleanup(gid, cleanup, confirm=True)["action"], "settled")
        self.assertEqual(self.group(gid)["decisions"][decision]["status"], "open")
        check(1, "settled but still rejectable")
        self.queue_rejection(gid, decision, receipt, "candidate-run", "held-confirm")
        check(0, "queued rejection")
        self.claim(gid, "held-confirm")
        group_commands.complete(self.repo, group_id=gid, command_id="held-confirm",
                                dispatcher_thread=DISPATCHER, epoch=1, status="held")
        check(1, "held rejection")
        self.queue_rejection(gid, decision, receipt, "candidate-run", "final-confirm")
        self.reject(gid, receipt, observation, "final-confirm")
        self.assertTrue(continuation.is_receipt_rejected(json.loads(path.read_text()), receipt_id=receipt["receiptId"]))
        check(0, "rejection recorded")

    def test_D8_rejected_stage_receipt_does_not_discharge_stop_marker(self):
        gid = self.bootstrap()
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        path = self.live_flow(gid, event="decision.required")
        head = json.loads(path.read_text())["command"]["head"]
        meta = dict(self.launch_payload()["meta"], taskThreadId=WORKER, workflowTier="single-track",
                    tddExemptReason="fixture", planDocRef="plan.md", modelConfig={"HOST": {"model": "fixture"}})
        workflow = ["bash", ROOT / "scripts/t3-workflow-state.sh"]
        self.run_process(workflow + ["init"], self.worktree,
                         data=json.dumps({"stage": "stage2-implementing", "taskMeta": meta}))
        self.run_process(workflow + ["record-calibration", "--json", json.dumps({
            "status": "passed", "alignmentSummary": "Matches fixture plan", "verifiedTests": ["fixture"],
        })], self.worktree)
        self.assertEqual(json.loads(self.run_process(workflow + ["show"], self.worktree))["stage"],
                         "stage2-calibrated")
        candidate = self.receipt(gid, path, "rejected", event="decision.required")
        did, observation = self.confirmation(gid, candidate, "rejected-run")
        self.queue_rejection(gid, did, candidate, "rejected-run", "reject-marker-receipt")
        self.reject(gid, candidate, observation, "reject-marker-receipt")
        self.assertTrue(continuation.is_receipt_rejected(json.loads(path.read_text()), receipt_id=candidate["receiptId"]))
        header = stop_guard.format_worker_bind_header(self.repo, group_id=gid, task_id=TASK,
                                                      request_id="sample-request")
        context = {"sessionId": "sample-stop", "cwd": str(self.worktree)}
        stop_guard.handle_prompt_bind(self.repo, harness="antigravity", payload={**context, "prompt": header})
        for turn in ("first-stop", "second-stop"):
            payload = {**context, "turnId": turn}
            first = stop_guard.handle_stop(self.repo, harness="antigravity", payload=payload)
            self.assertIn("worker_milestone_unreported", first.get("reason", ""))
            self.assertEqual(stop_guard.handle_stop(self.repo, harness="antigravity", payload=payload), {})
        marker, = group_store.hook_state_dir(self.repo).glob(f"drift-{gid}-worker-*.json")
        debt = "milestone:stage2-calibrated:" + head
        self.assertIn(debt, [key for item in json.loads(marker.read_text())["debts"] for key in item["debtKeys"]])
        sentence = "自动处理已停下，需要查看原因"

        def check(live, case):
            report = drift.compute_group_drift(self.repo, self.group(gid))
            codes = [d["code"] for task in report["taskDrifts"].values() for d in task["drifts"]]
            self.assertEqual("stop_breaker_tripped" in codes, live)
            with self.subTest(case=case):
                self.assertEqual(sentence in self.hub("digest"), live)

        with self.changed(marker, lambda record: record.update(recordedAt=ago(30))):
            check(True, "rejected current-stage receipt")
            record = json.loads(path.read_text())
            continuation.publish_pr_milestone(
                self.repo, group_id=gid, group_scope_id=record["groupScopeId"], task_id=TASK,
                request_id=record["command"]["request"], worker_thread=WORKER, stage=3, head=head,
                pr_url="https://github.com/example/copper/pull/7", branch="feat/task",
                target_branch="main", record=record,
            )
            check(True, "publication receipt at same HEAD")
            self.receipt(gid, path, "previous-stage", stage=1)
            check(True, "previous-stage receipt at same HEAD")
            self.receipt(gid, path, "current-stage")
            check(False, "accepted current-stage receipt at same HEAD")

    def test_D20_failed_task_ends_at_cleanup(self):
        gid = self.bootstrap()
        run = self.begin_cleanup(gid, local_v2=True)
        flow_path = self.flow_record(f"group-{gid}", gid=gid, event="failed")
        self.assertEqual(json.loads(flow_path.read_text())["event"], "failed")
        sentence = "任务遇到问题，已停下"
        with self.subTest(case="before confirmation"):
            self.assertIn(sentence, self.hub("digest"))
        self.assertEqual(self.settle_cleanup(gid, run, confirm=True)["action"], "settled")
        self.assertTrue(self.group(gid)["tasks"][TASK]["cleanupIntent"]["settled"])
        with self.subTest(case="after confirmation"):
            self.assertNotIn(sentence, self.hub("digest"))

    def test_D20_queued_recovery_does_not_mask_failure_of_its_own_request(self):
        gid = self.bootstrap()
        path = self.live_flow(gid, event="blocked")
        self.question(gid, "recover", originKind="worker-pause", originRunId="initial-run")
        sentence = "任务遇到问题，已停下"
        with self.subTest(case="blocked"):
            self.assertIn(sentence, self.hub("digest"))
        self.submit(gid, "recover", "task.resolve", decisionId="recover", choice="First")
        self.assertEqual(self.group(gid)["commands"]["recover"]["status"], "queued")
        with self.subTest(case="matching answer queued"):
            self.assertNotIn(sentence, self.hub("digest"))
        def prepare_next(record):
            record["history"].append({"run": record["run"], "request": record["command"]["request"]})
            record["command"]["request"] = "recovery-request"
            record.update(run=None, event=None)

        with self.subTest(case="next request prepared"), self.changed(path, prepare_next):
            self.assertNotIn(sentence, self.hub("digest"))
        self.claim(gid, "recover")
        group_commands.complete(self.repo, group_id=gid, command_id="recover",
                                dispatcher_thread=DISPATCHER, epoch=1, status="dispatched")
        self.assertEqual(self.group(gid)["commands"]["recover"]["status"], "dispatched")
        scope = self.group(gid)["groupScopeId"]
        with store.transaction(self.repo, scope, TASK) as record:
            record.update(event="failed", authorizedBy={"commandId": "recover"})
        disk = json.loads(path.read_text())
        self.assertEqual(disk["authorizedBy"]["commandId"], "recover")
        self.assertEqual(disk["run"], self.group(gid)["decisions"]["recover"]["originRunId"])
        with self.subTest(case="the dispatched answer itself failed"):
            self.assertIn(sentence, self.hub("digest"))

    def test_D8_cleanup_stop_marker_disappears_when_receipt_is_written(self):
        gid = self.bootstrap()
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        self.live_flow(gid, event="task.completed")
        run = self.start_cleanup(gid)
        header = stop_guard.format_cleanup_bind_header(self.repo, group_id=gid, task_id=TASK,
                                                       command_id="cleanup")
        context = {"sessionId": "cleanup-stop", "cwd": str(self.worktree)}
        stop_guard.handle_prompt_bind(self.repo, harness="antigravity", payload={**context, "prompt": header})
        payload = {**context, "turnId": "cleanup-turn"}
        first = stop_guard.handle_stop(self.repo, harness="antigravity", payload=payload)
        self.assertIn("cleanup-receipt", first.get("reason", ""))
        self.assertEqual(stop_guard.handle_stop(self.repo, harness="antigravity", payload=payload), {})
        for live in (True, False):
            if not live:
                published = self.cleanup_receipt(gid, run)
                self.assertEqual(published["receipt"]["status"], "verified")
            report = drift.compute_group_drift(self.repo, self.group(gid))
            codes = [d["code"] for t in report["taskDrifts"].values() for d in t["drifts"]]
            self.assertEqual("stop_breaker_tripped" in codes, live)
            with self.subTest(receipt_written=not live):
                self.assertEqual("自动处理已停下，需要查看原因" in self.hub("digest"), live)

    def test_D21_unknown_outbox_beside_known_debt(self):
        gid = self.bootstrap()
        self.question(gid, "new-value")
        self.question(gid, "known-value")
        self.close_decisions(gid)
        self.bootstrap(lead="quiet-lead", dispatcher="quiet-dispatcher", extra=("--stream", "quiet"))
        path = self.group_file(gid)

        for field in ("kind", "state"):
            for known in (False, True):
                with self.subTest(field=field, known_debt=known):
                    def damage(record):
                        first, second = [o for o in record["outbox"] if o["kind"] == "notification.deliver"]
                        first.update({field: "future-value", "createdAt": ago(30)})
                        second.update(createdAt=ago(30))
                        if not known:
                            second.update(acked=True)
                    with self.changed(path, damage), self.server() as panel:
                        view = panel.state(self)
                        active, idle = view["coordinators"]
                        self.assertEqual(idle["state"], "idle")
                        self.assertEqual(active["state"], "abnormal" if known else "running")
                        self.assertEqual(active["problems"], [OLD_MESSAGE] if known else [])
                        self.assertEqual(view["notices"], ["repo：有一项状态暂时无法识别"])

    def test_D21_unknown_command_refresh_event_and_stage_never_mark_abnormal(self):
        gid = self.bootstrap()
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        flow_path = self.live_flow(gid)
        workflow = ["bash", ROOT / "scripts/t3-workflow-state.sh"]
        meta = dict(self.launch_payload()["meta"], taskThreadId=WORKER)
        self.run_process(workflow + ["init"], self.worktree, data=json.dumps({"taskMeta": meta}))
        worktree_git = self.run_process(["git", "rev-parse", "--absolute-git-dir"], self.worktree).strip()
        state_path = Path(worktree_git) / "t3-workflow-state.json"
        self.submit(gid, "steer", "task.steer", summary="Sample change")
        self.claim(gid, "steer")
        self.complete(gid, "steer")
        with group_store.group_transaction(self.repo, "main", write=True) as group:
            refresh = group_outbox.enqueue_refresh_outbox(group)
        group_commands.pending_deliveries(self.repo, group_id=gid, ack_outbox_id=refresh["outboxId"])
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread=DISPATCHER, epoch=1,
                             claim_refresh_seq=refresh["refreshSeq"])
        candidate = self.receipt(gid, flow_path, "awaiting-worker")
        waiting = reconcile.reconcile_receipt(
            self.repo, group_id=gid, task_id=TASK, dispatcher_thread=DISPATCHER, epoch=1,
            receipt_id=candidate["receiptId"], run_observation={"runId": "candidate-run", "status": "running"},
        )
        self.assertEqual(waiting["action"], "await_run_completion")
        self.assertEqual(self.group(gid)["tasks"][TASK]["pendingContinuationCheck"]["state"], "waiting")
        self.question(gid, "independent")
        self.close_decisions(gid)
        cases = [
            ("command", self.group_file(gid),
             lambda group: group["commands"]["steer"].update(status="future-status", createdAt=ago(40))),
            ("refresh", self.group_file(gid),
             lambda group: next(o for o in group["outbox"] if o["outboxId"] == refresh["outboxId"]).update(
                 state="future-state", createdAt=ago(40))),
            ("event", flow_path, lambda flow: flow.update(event="future-event", updatedAt=ago(40))),
            ("stage", state_path, lambda state: state.update(stage="future-stage", updatedAt=ago(40))),
            ("continuation check", self.group_file(gid),
             lambda group: group["tasks"][TASK]["pendingContinuationCheck"].update(
                 state="future-check", updatedAt=ago(40))),
        ]

        def age_known(group):
            note = next(o for o in group["outbox"] if o["kind"] == "notification.deliver")
            self.assertTrue(transport.is_actionable_outbox_debt(group, note))
            note["createdAt"] = ago(40)

        for field, path, damage in cases:
            for known in (False, True):
                with self.subTest(field=field, known=known):
                    extra = self.changed(self.group_file(gid), age_known) if known else nullcontext()
                    with extra, self.changed(path, damage), self.server() as panel:
                        view = panel.state(self)
                        row, = view["coordinators"]
                        self.assertEqual(row["state"], "abnormal" if known else "running")
                        self.assertEqual(row["problems"], [OLD_MESSAGE] if known else [])
                        self.assertEqual(view["notices"], ["repo：有一项状态暂时无法识别"])

    def test_drift_parity_merges_result_and_wake_and_silences_late_conflict(self):
        gid = self.bootstrap()
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        path = self.live_flow(gid)
        meta = dict(self.launch_payload()["meta"], taskThreadId=WORKER)
        self.run_process(["bash", ROOT / "scripts/t3-workflow-state.sh", "init"], self.worktree,
                         data=json.dumps({"taskMeta": meta}))
        record = json.loads(path.read_text())
        request = record["command"]["request"]
        result = continuation.publish_normal_result(
            self.repo, group_id=gid, group_scope_id=record["groupScopeId"], task_id=TASK,
            request_id=request, worker_thread=WORKER, record=record,
            event={"v": 1, "event": "blocked", "stage": 2, "task": TASK, "request": request,
                   "evidenceRef": "incident", "summary": "Sample blocker", "head": record["command"]["head"]},
        )
        receipt = result["record"]
        self.assertEqual(continuation.classify_receipt_state(
            receipt, record, receipt_id=result["receiptId"]), "actionable")
        continuation.record_late_conflict(
            self.repo, group_id=gid, task_id=TASK, logical_key=receipt["logicalKey"],
            receipt_id="rejected-sample", payload_digest=result["payloadDigest"],
            reason="Rejected receipt replay",
        )
        report = drift.compute_group_drift(self.repo, self.group(gid))
        actual = {d["code"] for d in report["taskDrifts"][TASK]["drifts"]}
        self.assertTrue({"unconsumed_result_receipt", "worker_wake_unacked",
                         "late_receipt_conflict"} <= actual)
        # A normal result without its wake is one unfinished update. A late conflict is
        # historical audit data about a rejected receipt and adds no problem.
        for minutes in (14, 16):
            with self.subTest(minutes=minutes):
                with self.changed(Path(result["path"]), lambda r: r.update(recordedAt=ago(minutes))):
                    with self.server() as panel:
                        row, = panel.state(self)["coordinators"]
                        expected = ["任务结果还没有更新到进度中"] if minutes == 16 else []
                        self.assertEqual(row["problems"], expected)
                        self.assertEqual(row["state"], "abnormal" if expected else "running")

    def health_worktree(self, *, event=None):
        gid = self.bootstrap()
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        flow = self.live_flow(gid, event=event)
        workflow = ["bash", ROOT / "scripts/t3-workflow-state.sh"]
        meta = dict(self.launch_payload()["meta"], taskThreadId=WORKER, publishAuthorized=True)
        self.run_process(workflow + ["init"], self.worktree, data=json.dumps({"taskMeta": meta}))
        directory = self.run_process(["git", "rev-parse", "--absolute-git-dir"], self.worktree).strip()
        return gid, flow, workflow, Path(directory) / "t3-workflow-state.json"

    def drift_codes(self, gid):
        report = drift.compute_group_drift(self.repo, self.group(gid))
        return {d["code"] for d in report["groupDrifts"]} | {
            d["code"] for task in report["taskDrifts"].values() for d in task["drifts"]
        }

    def assert_health(self, sentence, marked, *, state=None):
        with self.server() as panel:
            row, = panel.state(self)["coordinators"]
            self.assertEqual(sentence in row["problems"], marked, row["problems"])
            if state is not None:
                self.assertEqual(row["state"], state)

    def test_parity_continuation_publication_and_conflict_receipts(self):
        gid, flow, _, _ = self.health_worktree()
        first = self.receipt(gid, flow, "first-candidate")
        record = json.loads(flow.read_text())
        pr = "https://github.com/example/copper/pull/71"
        publication = continuation.publish_pr_milestone(
            self.repo, group_id=gid, group_scope_id=record["groupScopeId"], task_id=TASK,
            request_id=record["command"]["request"], worker_thread=WORKER, stage=3,
            head=record["command"]["head"], pr_url=pr, branch="feat/task",
            target_branch="main", record=record,
        )
        # Drift reports an actionable receipt immediately and reports a separate wake.
        # The Hub delays reporting and merges receipt and wake into one user-visible problem.
        sentence = "任务结果还没有更新到进度中"
        for result, code in ((first, "unconsumed_continuation_receipt"),
                             (publication, "unconsumed_publication_receipt")):
            for minutes in (14, 16):
                with self.subTest(code=code, minutes=minutes):
                    with self.changed(Path(result["path"]), lambda r: r.update(recordedAt=ago(minutes))):
                        self.assertIn(code, self.drift_codes(gid))
                        self.assert_health(sentence, minutes == 16,
                                           state="abnormal" if minutes == 16 else "running")
        second = self.receipt(gid, flow, "second-candidate")
        self.assertEqual(first["record"]["logicalKey"], second["record"]["logicalKey"])
        marker, _ = continuation.record_conflict_marker(
            self.repo, group_id=gid, task_id=TASK, logical_key=first["record"]["logicalKey"],
            existing_receipt_id=first["receiptId"], existing_digest=first["payloadDigest"],
            incoming_receipt_id=second["receiptId"], incoming_digest=second["payloadDigest"],
            reason="Two conflicting candidate reports",
        )
        problem = "收到了互相矛盾的任务结果，需要核对"
        for minutes in (0, 16):
            with self.subTest(code="receipt_conflict", minutes=minutes):
                with self.changed(marker, lambda r: r.update(recordedAt=ago(minutes))):
                    self.assertIn("receipt_conflict", self.drift_codes(gid))
                    self.assert_health(problem, True, state="abnormal")

    def test_parity_worktree_milestone_new_pr_and_reported_pr_at_new_head(self):
        gid, flow, workflow, worktree_state = self.health_worktree()
        first_pr = "https://github.com/example/copper/pull/71"
        replacement = "https://github.com/example/copper/pull/72"

        def patch_worktree(updates):
            self.run_process(workflow + ["patch", "--json", json.dumps(updates)], self.worktree)

        def check_clock(code, sentence):
            for minutes in (14, 16):
                with self.subTest(code=code, minutes=minutes):
                    with self.changed(worktree_state, lambda r: r.update(updatedAt=ago(minutes))):
                        self.assertIn(code, self.drift_codes(gid))
                        self.assert_health(sentence, minutes == 16,
                                           state="abnormal" if minutes == 16 else "running")

        sentence = "任务有新进展，但还没有同步"
        patch_worktree({"stage": "completed"})
        check_clock("worktree_milestone_unreported", sentence)
        scope = self.group(gid)["groupScopeId"]
        with store.transaction(self.repo, scope, TASK) as record:
            record["event"] = "task.completed"
        self.assertNotIn("worktree_milestone_unreported", self.drift_codes(gid))

        def publish_link(url):
            patch_worktree({"crState": {"publishStatus": "published", "prUrl": url}})

        publish_link(first_pr)
        check_clock("worktree_pr_published_unreported", sentence)
        record = json.loads(flow.read_text())

        def report_pr(url, head):
            record = json.loads(flow.read_text())
            version = continuation.publish_pr_milestone(
                self.repo, group_id=gid, group_scope_id=scope, task_id=TASK,
                request_id=record["command"]["request"], worker_thread=WORKER, stage=3,
                head=head, pr_url=url, branch="feat/task", target_branch="main", record=record,
            )
            result = reconcile.reconcile_receipt(
                self.repo, group_id=gid, task_id=TASK, dispatcher_thread=DISPATCHER, epoch=1,
                receipt_id=version["receiptId"],
                run_observation={"runId": record["run"], "status": "completed", "idle": True},
                publication={"head": head, "remoteHead": head, "url": url, "branch": "feat/task", "base": "main"},
            )
            self.assertEqual(result["action"], "published")

        report_pr(first_pr, record["command"]["head"])
        self.run_process(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                          "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "follow-up"],
                         self.worktree)
        # A new commit on the same reported PR is normal. Drift pairs each PR with its HEAD.
        with self.subTest(case="new HEAD on reported PR"):
            with self.changed(worktree_state, lambda r: r.update(updatedAt=ago(16))):
                self.assertIn("worktree_pr_published_unreported", self.drift_codes(gid))
                self.assert_health(sentence, False)
        publish_link(replacement)
        check_clock("worktree_pr_published_unreported", sentence)
        new_head = self.run_process(["git", "rev-parse", "HEAD"], self.worktree).strip()
        report_pr(replacement, new_head)
        for item in self.group(gid)["outbox"]:
            if item["kind"] == "notification.deliver" and not item["acked"]:
                group_commands.pending_deliveries(self.repo, group_id=gid, ack_outbox_id=item["outboxId"])
        self.assertNotIn("worktree_pr_published_unreported", self.drift_codes(gid))
        with self.subTest(case="replacement reported and delivered"):
            self.assert_health(sentence, False, state="idle")

    def test_parity_continuation_check_states_and_obsolete_check(self):
        gid, flow, _, _ = self.health_worktree()
        receipt = self.receipt(gid, flow, "next-run")
        args = dict(group_id=gid, task_id=TASK, dispatcher_thread=DISPATCHER, epoch=1,
                    receipt_id=receipt["receiptId"])
        headline = "后续进展长时间没有更新"
        attention = "后续进展无法确认，请查看任务"
        for state, extra in [
            ("waiting", {"status": "running"}),
            ("wait_timeout_no_next", {"status": "running", "waitOutcome": "timeout_no_next"}),
            ("host_wait_unsupported", {"status": "running", "hostSupportsWait": False}),
            ("terminal_error", {"status": "failed"}),
        ]:
            reconcile.reconcile_receipt(self.repo, **args, run_observation={"runId": "next-run", **extra})
            self.assertEqual(self.group(gid)["tasks"][TASK]["pendingContinuationCheck"]["state"], state)
            self.assertIn("pending_continuation_check", self.drift_codes(gid))
            for minutes in (14, 16):
                with self.subTest(state=state, minutes=minutes):
                    with self.changed(Path(receipt["path"]), lambda r: r.update(recordedAt=ago(minutes))):
                        self.assert_health(headline if state == "waiting" else attention,
                                           state != "waiting" or minutes == 16)
        # Drift reports the stored marker even after its receipt becomes stale.
        # The Hub reports only a check that could still produce progress.
        with store.transaction(self.repo, self.group(gid)["groupScopeId"], TASK) as record:
            record["run"] = "newer-run"
        self.assertEqual(continuation.classify_receipt_state(receipt["record"], json.loads(flow.read_text())),
                         "superseded_stale")
        self.assertIn("pending_continuation_check", self.drift_codes(gid))
        with self.subTest(case="obsolete"):
            self.assert_health(attention, False)

    def test_command_and_refresh_clocks_and_settled_exclusions(self):
        gid = self.bootstrap()
        self.launch_v2_record(gid, event="task.completed")
        self.question(gid, "response")
        group_path = self.group_file(gid)
        output = self.run_process(
            ["bash", ROOT / "scripts/t3-autonomous-state.sh", "enable", "--group", gid,
             "--target-ref", "refs/heads/main", "--coordinator", self.group(gid)["groupScopeId"],
             "--target-branch", "main", "--allow-merge-targets", "main"], self.repo,
        )
        session, = [line.split("=", 1)[1] for line in output.splitlines() if line.startswith("SESSION_ID=")]
        self.submit(gid, "answer", "task.resolve", decisionId="response", choice="First",
                    authSource="autonomous-policy", evidenceRef="auto:AD-001",
                    autonomousSessionId=session, decisionAuditId="AD-001")
        waiting = "有一个请求长时间没有处理完"
        held = "有一个请求没有完成，需要查看"
        command_args = dict(group_id=gid, command_id="answer", dispatcher_thread=DISPATCHER, epoch=1)
        for status in ("queued", "claimed", "permit_committed", "dispatched", "held", "reconcile_required"):
            if status == "claimed":
                self.claim(gid, "answer")
            elif status == "permit_committed":
                group_commands.permit(self.repo, **command_args)
            elif status in ("dispatched", "held", "reconcile_required"):
                group_commands.complete(self.repo, **command_args, status=status)
            self.assertEqual(self.group(gid)["commands"]["answer"]["status"], status)
            for when in (ago(14), ago(16), "invalid"):
                with self.subTest(status=status, created=when):
                    with self.changed(group_path,
                                      lambda g: g["commands"]["answer"].update(createdAt=when)):
                        with self.server() as panel:
                            view = panel.state(self)
                            row, = view["coordinators"]
                            if status in ("held", "reconcile_required"):
                                self.assertIn(held, row["problems"])
                            else:
                                self.assertEqual(waiting in row["problems"], when != "invalid" and when < ago(15))
                                if when == "invalid":
                                    self.assertTrue(view["partial"])
                                    self.assertNotEqual(row["state"], "abnormal")
        run = self.start_cleanup(gid)
        self.cleanup_receipt(gid, run)
        self.settle_cleanup(gid, run)
        self.assertEqual(self.settle_cleanup(gid, run, confirm=True)["action"], "settled")
        for status in ("held", "reconcile_required"):
            with self.subTest(settled=True, status=status):
                group_commands.complete(self.repo, **command_args, status=status)
                self.assert_health(held, False)
        with group_store.group_transaction(self.repo, "main", write=True) as group:
            refresh = group_outbox.enqueue_refresh_outbox(group)
        group_commands.pending_deliveries(self.repo, group_id=gid, ack_outbox_id=refresh["outboxId"])
        for minutes in (14, 16):
            with self.subTest(refresh="acknowledged", minutes=minutes):
                def age_refresh(group):
                    item = next(o for o in group["outbox"] if o["outboxId"] == refresh["outboxId"])
                    self.assertTrue(item["acked"])
                    self.assertEqual(item["state"], "pending")
                    item["createdAt"] = ago(minutes)
                with self.changed(group_path, age_refresh):
                    self.assert_health(waiting, minutes == 16)
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread=DISPATCHER, epoch=1,
                             claim_refresh_seq=refresh["refreshSeq"])
        with self.subTest(refresh="claimed"):
            self.assert_health(waiting, False)

    def test_parity_convergence_clock_and_resumption_on_settled_task(self):
        gid, flow, _, _ = self.health_worktree(event="task.completed")
        sentence = "任务进度长时间没有同步"
        for scenario in ("live", "settled"):
            run_id = "candidate-" + scenario
            command = "reject-" + scenario
            receipt = self.receipt(gid, flow, scenario, event="decision.required")
            decision, observation = self.confirmation(gid, receipt, run_id)
            if scenario == "settled":
                run = self.start_cleanup(gid)
                self.cleanup_receipt(gid, run)
                self.assertEqual(self.settle_cleanup(gid, run)["action"], "organize_once")
                self.assertEqual(self.settle_cleanup(gid, run, confirm=True)["action"], "settled")
            self.queue_rejection(gid, decision, receipt, run_id, command)
            self.claim(gid, command)
            with self.assertRaisesRegex(RuntimeError, "simulated crash after flow commit"):
                reconcile.reconcile_receipt(
                    self.repo, group_id=gid, task_id=TASK, dispatcher_thread=DISPATCHER, epoch=1,
                    receipt_id=receipt["receiptId"], run_observation=observation, confirm_command_id=command,
                    _simulate_crash_after_flow=True,
                )
            # Drift flags a frozen convergence immediately; the Hub waits and still
            # tracks this cross-file bookkeeping after the task itself is settled.
            for minutes in (14, 16):
                with self.subTest(scenario=scenario, minutes=minutes):
                    with self.changed(flow, lambda r: r["pendingGroupConvergence"].update(recordedAt=ago(minutes))):
                        self.assertIn("pending_group_convergence", self.drift_codes(gid))
                        self.assert_health(sentence, minutes == 16,
                                           state="abnormal" if minutes == 16 else "running")
            resumed = reconcile.resume_convergence(self.repo, group_id=gid, task_id=TASK,
                                                   dispatcher_thread=DISPATCHER, epoch=1)
            self.assertTrue(resumed["resumed"])
            self.assertNotIn("pending_group_convergence", self.drift_codes(gid))
            with self.subTest(scenario=scenario, case="resumed"):
                self.assert_health(sentence, False)

    def test_pending_implicit_approval_future_time_and_missing_task(self):
        gid = self.bootstrap()
        flow_path = self.live_flow(gid, stage=1, event="decision.required")
        head = json.loads(flow_path.read_text())["command"]["head"]
        self.question(gid, "plan", pauseKind="plan-approval")
        self.question(gid, "product", pauseKind="product-decision")
        self.question(gid, "missing", task="missing-task")
        self.question(gid, "gate", originKind="dispatcher-gate")
        self.submit(gid, "other-launch", "task.launch", task="other-task",
                    transportMode="local-v2", payload=self.launch_payload())
        self.submit(gid, "approve-same", "plan.approve", expectedHeadSha=head)
        self.submit(gid, "approve-other", "plan.approve", task="other-task", expectedHeadSha=head)
        self.assertIsNone(self.group(gid)["commands"]["approve-same"]["decisionId"])
        self.assertNotIn("missing-task", self.group(gid)["tasks"])

        def edit(record):
            record["decisions"]["gate"].update(status="future-status", createdAt="2099-01-01T00:00:00Z")
            for offset, name in enumerate(("plan", "product", "missing")):
                record["decisions"][name]["createdAt"] = ago(90 - offset)

        with self.changed(self.group_file(gid), edit):
            with self.subTest(surface="pending"):
                self.assertEqual([row["question"] for row in self.pending()["decisions"]],
                                 ["Choose plan", "Choose product", "Choose missing", "Choose gate"])
            with self.subTest(surface="api"), self.server() as panel:
                self.assertEqual(panel.state(self)["decisions"][-1]["waitedText"], "等待时长未知")

    def test_text_key_binds_each_decision_and_notification_field(self):
        gid = self.bootstrap()
        note = self.question(
            gid, "original", originKind="worker-pause", originRunId="sample-run",
            originRequest="sample-request", originReceiptId="sample-result",
            originEvent="decision.required", commandId="sample-command", pauseKind="plan-approval",
            stage=1, state="blocked", prUrl="https://github.com/example/copper/pull/83",
            expectedHeadSha=self.run_process(["git", "rev-parse", "HEAD"], self.repo).strip(),
            expectedPlanGuard="sample-plan-guard",
        )
        group = self.group(gid)
        decision = group["decisions"]["original"]
        page, = self.pending()["decisions"]
        key = page["key"]
        text = {"key": key, "question": "应该采用哪个方案？", "recommendation": "先采用第一个。"}
        body = self.input(texts=[text])

        def alternate(field, value):
            if field == "kind":
                return "milestone"
            if field == "createdAt":
                return ago(5)
            if field == "expectedHeadSha":
                return "a" * 40
            if field == "originKind":
                return "dispatcher-gate"
            if field == "originEvent":
                return "blocked"
            if field == "pauseKind":
                return "product-decision"
            if isinstance(value, bool):
                return not value
            if isinstance(value, int):
                return value + 1
            if isinstance(value, list):
                return ["Different choice", "Other choice"]
            return "different-" + value if isinstance(value, str) else "different"

        with self.subTest(case="exact key"):
            self.assertIn(text["question"], self.hub("digest", body=body))
        for container, identifier, record in [
            ("decisions", "original", decision), ("notifications", note["notificationId"], note),
        ]:
            for field, original in record.items():
                with self.subTest(container=container, field=field):
                    replacement = alternate(field, original)
                    self.assertNotEqual(original, replacement)
                    with self.changed(self.group_file(gid),
                                      lambda g: g[container][identifier].update({field: replacement})):
                        result = self.hub("digest", body=body)
                        self.assertNotIn(text["question"], result)
                        self.assertIn(FALLBACK, result)
        other = self.new_repo("other")
        other_gid = self.bootstrap(repo=other)
        group_store.atomic_write_json(self.group_file(other_gid, other), group)
        self.assertEqual(self.group(gid, other)["decisions"]["original"], decision)
        self.assertEqual(self.group(gid, other)["notifications"][note["notificationId"]], note)
        self.assertNotEqual(state.project_key(other), state.project_key(self.repo))
        with self.subTest(case="different repository"):
            output = self.hub("digest", body=self.input([other], [text]))
            self.assertNotIn(text["question"], output)
            self.assertIn(FALLBACK, output)

    def test_pending_same_request_pause_identity_and_prepared_run(self):
        gid, flow, _, _ = self.health_worktree()
        args = dict(group_id=gid, task_id=TASK, dispatcher_thread=DISPATCHER, epoch=1)
        observations = []
        for name, run in [("first-pause", "pause-run-1"), ("second-pause", "pause-run-2")]:
            candidate = self.receipt(gid, flow, name, event="decision.required")
            attestation = continuation.format_report_attestation(gid, candidate["receiptId"],
                                                                   candidate["payloadDigest"])
            result = reconcile.reconcile_receipt(
                self.repo, **args, receipt_id=candidate["receiptId"],
                run_observation={"runId": run, "status": "completed", "idle": True,
                                 "triggerSource": "user", "assistantMessages": [attestation]},
            )
            self.assertEqual(result["action"], "hold")
            disk = json.loads(flow.read_text())
            observations.append((disk["run"], disk["command"]["request"], candidate["receiptId"]))
        old, current = observations
        self.assertEqual(old[1], current[1])
        self.assertNotEqual(old[0], current[0])
        self.question(gid, "legacy-old-open", originKind="worker-pause", originRunId=old[0],
                      originRequest=old[1], originReceiptId=old[2])
        self.question(gid, "legacy-current-open", originKind="worker-pause", originRunId=current[0],
                      originRequest=current[1], originReceiptId=current[2])
        self.assertTrue(any(h.get("run") == old[0] for h in disk["history"]))
        with self.subTest(case="later bound pause"):
            questions = [row["question"] for row in self.pending()["decisions"]]
            self.assertIn("Choose legacy-current-open", questions)
            self.assertNotIn("Choose legacy-old-open", questions)

        def prepared(record):
            record.update(run=None, event=None, receipt=None, sidecarReceiptId=None)
            record["command"]["request"] = "next-prepared-request"

        with self.subTest(case="prepared without run"), self.changed(flow, prepared):
            self.assertIn("Choose legacy-old-open", [row["question"] for row in self.pending()["decisions"]])

    def test_decisions_beyond_text_capacity_remain_visible(self):
        gid = self.bootstrap()
        template = self.question(gid, "case-000")
        notes = [template]
        for i in range(1, 205):
            name = f"case-{i:03}"
            note = dict(template, decisionId=name, notificationId=f"note-{name}", summary=f"Choose {name}")
            group_commands.notify(self.repo, note, dispatcher_thread=DISPATCHER)
            notes.append(note)
        record = self.group(gid)
        self.assertEqual(len(record["decisions"]), 205)
        self.assertEqual(len(record["notifications"]), 205)
        pages = [self.pending("--offset", str(offset)) for offset in range(0, 200, 20)]
        texts = [{"key": row["key"], "question": "应该采用哪个方案？", "recommendation": "请先确认范围。"}
                 for page in pages for row in page["decisions"]]
        self.assertEqual(len(texts), 200)
        with self.subTest(surface="pending"):
            page = self.pending("--offset", "200")
            self.assertEqual(page["remaining"], 0)
            self.assertEqual([d["question"] for d in page["decisions"]],
                             [note["summary"] for note in notes[200:]])
        with self.subTest(surface="api"), self.server(self.input(texts=texts)) as panel:
            decisions = panel.state(self)["decisions"]
            self.assertEqual(len(decisions), 205)
            self.assertEqual(sum(row["explained"] for row in decisions), 200)
            self.assertEqual([row["question"] for row in decisions[200:]], [FALLBACK] * 5)

    def test_settled_gates_require_exact_application_or_rejection(self):
        gid, flow, _, _ = self.health_worktree(event="task.completed")
        self.question(gid, "without-receipt", originKind="dispatcher-gate")
        receipt = self.receipt(gid, flow, "cleanup-gate", event="decision.required")
        self.question(gid, "with-receipt", originKind="dispatcher-gate",
                      originReceiptId=receipt["receiptId"], originRequest=receipt["event"]["request"])
        with self.subTest(case="live task"):
            self.assertCountEqual([row["question"] for row in self.pending()["decisions"]],
                                  ["Choose without-receipt", "Choose with-receipt"])
        run = self.start_cleanup(gid)
        self.cleanup_receipt(gid, run)
        self.settle_cleanup(gid, run)
        self.assertEqual(self.settle_cleanup(gid, run, confirm=True)["action"], "settled")
        record = json.loads(flow.read_text())
        self.assertEqual(continuation.classify_receipt_state(receipt["record"], record), "actionable")

        def assert_questions(expected):
            self.assertEqual([row["question"] for row in self.pending()["decisions"]], expected)

        with self.subTest(case="actionable"):
            assert_questions(["Choose with-receipt"])
        with self.subTest(case="damaged receipt"), self.changed(
            Path(receipt["path"]), lambda r: r.update(event=[])
        ):
            assert_questions(["Choose with-receipt"])

        def consume_request(record):
            request = record["command"]["request"]
            record["history"].append({"run": record["run"], "request": request})
            record["run"] = "later-run"
            record["command"]["request"] = "later-request"

        with self.changed(flow, consume_request) as changed:
            self.assertEqual(continuation.classify_receipt_state(receipt["record"], changed), "consumed")
            with self.subTest(case="consumed only by request"):
                assert_questions(["Choose with-receipt"])
            with self.subTest(case="exact receipt applied"), self.changed(
                flow, lambda r: r["history"][-1].update(sidecarReceiptId=receipt["receiptId"])
            ):
                assert_questions([])

    def test_progress_order_representative_task_and_other_open_task(self):
        # The launch names the task. A later title in the workflow state does not replace it.
        title = "Launched title"
        launch = self.launch_payload()
        launch["meta"]["taskTitle"] = title
        with patch.object(self, "launch_payload", side_effect=lambda: deepcopy(launch)):
            active, flow, workflow, _ = self.health_worktree()
        pr = "https://github.com/example/copper/pull/81"
        self.run_process(workflow + ["patch", "--json", json.dumps({
            "taskMeta": {"taskTitle": "Later title"}, "crState": {"publishStatus": "published", "prUrl": pr},
        })], self.worktree)
        second = self.launch_payload()
        second["meta"]["taskTitle"] = "Second queued task"
        self.submit(active, "launch-second", "task.launch", task="second", transportMode="local-v2", payload=second)
        self.assertEqual(self.group(active)["tasks"]["second"]["status"], "queued")
        self.bootstrap(lead="idle", extra=("--stream", "idle-stream"))
        waiting = self.bootstrap(lead="waiting", extra=("--stream", "waiting-stream"))
        self.question(waiting, "decision")
        broken = self.bootstrap(lead="unknown", extra=("--stream", "unknown-stream"))
        broken_flow = self.launch_v2_record(broken, event="task.completed")
        urgent = self.bootstrap(lead="abnormal", dispatcher=None, extra=("--stream", "abnormal-stream"))
        self.flow("group", "bind-dispatcher", "--group", urgent, "--dispatcher", "urgent-dispatcher", "--no-send")
        closed = self.bootstrap(lead="closed", extra=("--stream", "closed-stream"))
        self.close(closed, lead="closed")
        self.assertEqual(self.group(closed)["status"], "closed")
        self.assertEqual(json.loads(flow.read_text())["command"]["stage"], 2)

        def age(group):
            next(o for o in group["outbox"] if not o["acked"])["createdAt"] = ago(30)

        with self.changed(self.group_file(urgent), age), self.changed(broken_flow, lambda r: r.update(run=[])):
            with self.subTest(cause="bound run"), self.server() as panel:
                view = panel.state(self)
                self.assertEqual([row["state"] for row in view["coordinators"]],
                                 ["abnormal", "waiting", "running", "unknown", "idle"])
                row = view["coordinators"][2]
                self.assertEqual((row["title"], row["branch"], row["pr"]["url"], row["track"]),
                                 (title, "feat/task", pr, 2))
                self.assertIn("另有 1 项", row["statusText"])
                self.assertIn("Second queued task", row["others"])
                self.assertNotIn("closed-stream", [item["title"] for item in view["coordinators"]])
            self.question(active, "choose-second", task="second")
            with self.subTest(cause="decision on second task"), self.server() as panel:
                rows = panel.state(self)["coordinators"]
                row, = [candidate for candidate in rows if candidate["title"] == "Second queued task"]
                self.assertEqual((row["state"], row["branch"], row["pr"]["url"], row["track"]),
                                 ("waiting", "feat/task", None, None))
            with self.subTest(cause="first task blocked"), self.changed(
                flow, lambda record: record.update(event="blocked")
            ), self.server() as panel:
                rows = panel.state(self)["coordinators"]
                row, = [candidate for candidate in rows if candidate["title"] == title]
                self.assertEqual((row["state"], row["branch"], row["pr"]["url"], row["track"]),
                                 ("abnormal", "feat/task", pr, 2))

    def test_parity_group_stop_and_kenotex_signals_do_not_mark_rows(self):
        gid = self.bootstrap(dispatcher=None)
        self.flow("group", "bind-dispatcher", "--group", gid, "--dispatcher", DISPATCHER, "--no-send")
        self.launch_v2_record(gid)
        token = stop_guard.format_lead_bind_token(self.repo, group_id=gid, lead_thread="lead",
                                                  nonce="sample-stop")
        context = {"sessionId": "sample-lead", "cwd": str(self.repo)}
        stop_guard.handle_lead_bind(self.repo, harness="antigravity",
                                    payload={**context, "toolResponse": f"T3_FLOW_BIND_TOKEN={token}"})
        payload = {**context, "turnId": "sample-turn"}
        self.assertIn("lead_outbox_unacked", stop_guard.handle_stop(
            self.repo, harness="antigravity", payload=payload).get("reason", ""))
        self.assertEqual(stop_guard.handle_stop(self.repo, harness="antigravity", payload=payload), {})

        class RecordedSignal:
            def query_task_signal(self, repo, group_id, task_id):
                return {"signalCompleted": True, "todoId": "sample-todo"}

        legacy = drift.compute_group_drift(self.repo, self.group(gid), kenotex_ctx=RecordedSignal())
        self.assertIn("stop_breaker_tripped_group", [d["code"] for d in legacy["groupDrifts"]])
        self.assertIn("kenotex_completed_without_report", [d["code"] for d in legacy["taskDrifts"][TASK]["drifts"]])
        # The group breaker duplicates delivery debt; external Kenotex signals are outside the Hub.
        for minutes in (14, 16):
            def age(group):
                next(o for o in group["outbox"] if o["kind"] == "dispatcher.init")["createdAt"] = ago(minutes)

            with self.subTest(minutes=minutes), self.changed(self.group_file(gid), age):
                with self.server() as panel:
                    row, = panel.state(self)["coordinators"]
                    self.assertEqual(row["problems"], [OLD_MESSAGE] if minutes == 16 else [])

    def test_direct_standard_and_queued_tasks_omit_stage_tracks(self):
        direct = self.bootstrap(lead="direct", extra=("--stream", "direct"))
        standard = self.bootstrap(lead="standard", extra=("--stream", "standard"))
        queued = self.bootstrap(lead="queued", extra=("--stream", "queued"))
        staged = self.bootstrap(lead="staged", extra=("--stream", "staged"))
        direct_launch = self.launch_payload()
        direct_launch["meta"].update(workflowTier="small-direct", taskTitle="Direct task")
        with patch.object(self, "launch_payload", side_effect=lambda: deepcopy(direct_launch)):
            direct_path = self.live_flow(direct, stage=1)
        self.assertTrue(json.loads(direct_path.read_text())["direct"])
        standard_launch = self.launch_payload()
        standard_launch["meta"].update(workflowTier="single-track", tddExemptReason="Small plan",
                                       taskTitle="Standard task")
        standard_launch.update(
            strategy="standard", plan=["Check fixture behaviour"],
            risk={"v": 1, "signals": [], "complexity": "low", "impact": "low",
                  "exposure": "low", "recoverability": "high", "uncertainty": "low"},
        )
        route, _ = dispatch.configure(deepcopy(standard_launch), {"tier": None, "shadow": False})
        with patch.object(self, "launch_payload", side_effect=lambda: deepcopy(standard_launch)):
            standard_path = self.live_flow(standard, stage=1)
        with store.transaction(self.repo, self.group(standard)["groupScopeId"], TASK) as flow:
            flow.update(route)
        self.assertIn("standard", json.loads(standard_path.read_text()))
        queued_launch = self.launch_payload()
        queued_launch["meta"]["taskTitle"] = "Queued task"
        self.submit(queued, "queued-launch", "task.launch", transportMode="local-v2", payload=queued_launch)
        staged_launch = self.launch_payload()
        staged_launch["meta"]["taskTitle"] = "Three-stage task"
        with patch.object(self, "launch_payload", side_effect=lambda: deepcopy(staged_launch)):
            self.live_flow(staged, stage=2)
        with self.server() as panel:
            tracks = {row["title"]: row["track"] for row in panel.state(self)["coordinators"]}
            self.assertEqual(tracks, {"Direct task": None, "Standard task": None,
                                      "Queued task": None, "Three-stage task": 2})

    def test_missing_worktree_does_not_select_one_of_two_recorded_pr_urls(self):
        gid = self.bootstrap()
        self.run_process(["git", "worktree", "add", "-qb", "feat/task", self.worktree], self.repo)
        launch = self.launch_payload()
        launch["meta"].update(workflowTier="small-direct", publishAuthorized=True,
                              coordinatorThreadId=DISPATCHER,
                              modelConfig={"_routing": {"version": 1, "task": TASK,
                                                        "project": state.project_key(self.repo),
                                                        "thread": self.group(gid)["groupScopeId"], "groupId": gid},
                                           "HOST": {"provider": "test", "model": "fixture"}})
        with patch.object(self, "launch_payload", side_effect=lambda: deepcopy(launch)):
            path = self.live_flow(gid, stage=1)
        record = json.loads(path.read_text())
        head = record["command"]["head"]
        first = "https://github.com/example/copper/pull/81"
        second = "https://github.com/example/copper/pull/82"
        workflow = ["bash", ROOT / "scripts/t3-workflow-state.sh"]
        self.run_process(workflow + ["init"], self.worktree, data=json.dumps({
            "stage": "completed", "taskMeta": dict(launch["meta"], taskThreadId=WORKER),
            "crState": {"publishStatus": "published", "prUrl": first, "verifiedSha": head},
        }))
        publication = {"url": first, "head": head, "remoteHead": head, "branch": "feat/task",
                       "base": "main", "targetHead": head}
        event = {"v": 1, "event": "task.completed", "head": head, "request": record["command"]["request"],
                 "stage": 1, "task": TASK, "evidenceRef": "delivery"}
        with store.transaction(self.repo, record["groupScopeId"], TASK) as disk:
            self.assertEqual(delivery.apply_event_transition(disk, event, publication=publication), "delivered")
            disk["event"] = event["event"]
        self.run_process(workflow + ["patch", "--json", json.dumps({"crState": {"prUrl": second}})],
                         self.worktree)
        version = continuation.publish_pr_milestone(
            self.repo, group_id=gid, group_scope_id=record["groupScopeId"], task_id=TASK,
            request_id=record["command"]["request"], worker_thread=WORKER, stage=1,
            head=head, pr_url=second, branch="feat/task", target_branch="main", record=json.loads(path.read_text()),
        )
        result = reconcile.reconcile_receipt(
            self.repo, group_id=gid, task_id=TASK, dispatcher_thread=DISPATCHER, epoch=1,
            receipt_id=version["receiptId"], publication=dict(publication, url=second),
            run_observation={"runId": record["run"], "status": "completed", "idle": True},
        )
        self.assertEqual(result["action"], "published")
        persisted = json.loads(path.read_text())
        self.assertEqual(persisted["completedPublication"]["prUrl"], first)
        self.assertEqual(persisted["reportedPublication"]["prUrl"], second)
        with self.subTest(case="worktree available"), self.server() as panel:
            row, = panel.state(self)["coordinators"]
            self.assertEqual(row["pr"]["url"], second)
        self.worktree.rename(self.tmp / "unavailable-worktree")
        with self.subTest(case="worktree unavailable"), self.server() as panel:
            row, = panel.state(self)["coordinators"]
            self.assertEqual(row["pr"], {"text": "PR 信息不一致，请打开 Coordinator 查看", "url": None})

    def test_parity_rejected_task_and_damaged_sources(self):
        gid, flow_path, _, _ = self.health_worktree()
        receipt = self.receipt(gid, flow_path, "actionable")
        receipt_path = Path(receipt["path"])
        for source, code, path, edit in [
            ("flow", "flow_read_error", flow_path, None),
            ("sidecar", "corrupt_sidecar", receipt_path, lambda r: r.update(event=[])),
            ("worktree", "worktree_probe_error", flow_path, lambda r: r.update(worker=str(self.tmp / "missing"))),
        ]:
            @contextmanager
            def corrupted():
                if edit is not None:
                    with self.changed(path, edit):
                        yield
                else:
                    healthy = path.read_bytes()
                    try:
                        path.write_text("{", encoding="utf-8")
                        yield
                    finally:
                        path.write_bytes(healthy)

            with corrupted():
                self.assertIn(code, self.drift_codes(gid))
                with self.subTest(source=source), self.server() as panel:
                    view = panel.state(self)
                    self.assertTrue(view["partial"])
                    self.assertEqual(len(view["notices"]), 1)
                    self.assertTrue(all(not row["problems"] for row in view["coordinators"]))
        # Drift's closed-task check omits rejected tasks; Hub scopes their debts out.
        rejected = self.bootstrap(lead="rejected", extra=("--stream", "rejected"))
        self.submit(rejected, "rejected-launch", "task.launch", transportMode="local-v2",
                    payload=self.launch_payload())
        self.claim(rejected, "rejected-launch")
        path = self.flow_record(self.group(rejected)["groupScopeId"], gid=rejected,
                                run="discarded-run", command=json.loads(flow_path.read_text())["command"])
        candidate = self.receipt(rejected, path, "discarded")
        group_commands.complete(self.repo, group_id=rejected, command_id="rejected-launch",
                                dispatcher_thread=DISPATCHER, epoch=1, status="rejected")
        self.assertEqual(self.group(rejected)["tasks"][TASK]["status"], "rejected")
        self.assertIn("unconsumed_continuation_receipt", self.drift_codes(rejected))
        with self.subTest(case="rejected"), self.changed(
            Path(candidate["path"]), lambda r: r.update(recordedAt=ago(16))
        ), self.server() as panel:
            rows = panel.state(self)["coordinators"]
            self.assertTrue(all("任务结果还没有更新到进度中" not in row["problems"] for row in rows))

    def test_parity_switched_worktree_and_removed_plan_stop_marker(self):
        gid, _, workflow, state_path = self.health_worktree()
        plan = self.worktree / "plan.md"
        plan.write_text("# Sample plan", encoding="utf-8")
        self.run_process(workflow + ["patch", "--json", '{"taskMeta":{"planDocRef":"plan.md"}}'],
                         self.worktree)
        token = stop_guard.format_worker_bind_header(self.repo, group_id=gid, task_id=TASK,
                                                     request_id="sample-request")
        context = {"sessionId": "plan-worker", "cwd": str(self.worktree)}
        stop_guard.handle_prompt_bind(self.repo, harness="antigravity", payload={**context, "prompt": token})
        turn = {**context, "turnId": "sample-stop"}
        self.assertIn("worker_milestone_unreported", stop_guard.handle_stop(
            self.repo, harness="antigravity", payload=turn).get("reason", ""))
        self.assertEqual(stop_guard.handle_stop(self.repo, harness="antigravity", payload=turn), {})
        self.assertIn("stop_breaker_tripped", self.drift_codes(gid))
        with self.subTest(case="plan exists"):
            self.assert_health("自动处理已停下，需要查看原因", True, state="abnormal")
        plan.unlink()
        self.assertNotIn("stop_breaker_tripped", self.drift_codes(gid))
        with self.subTest(case="plan removed"):
            # Hub judges the durable stage+HEAD debt without reopening plan paths.
            self.assert_health("自动处理已停下，需要查看原因", True, state="abnormal")
        self.run_process(workflow + ["patch", "--json", '{"stage":"completed"}'], self.worktree)
        self.run_process(["git", "switch", "-qc", "feat/switched"], self.worktree)
        # Drift reads the same state even on the wrong branch; Hub refuses it before opening.
        self.assertIn("worktree_milestone_unreported", self.drift_codes(gid))
        with self.subTest(case="switched"), self.changed(state_path, lambda r: r.update(updatedAt=ago(16))):
            with self.server() as panel:
                view = panel.state(self)
                self.assertTrue(view["partial"])
                row, = view["coordinators"]
                self.assertNotIn("任务有新进展，但还没有同步", row["problems"])

    def close_decisions(self, gid):
        group = self.group(gid)
        with group_store.group_transaction(self.repo, group["targetRef"], write=True) as record:
            for name in group["decisions"]:
                group_store.upsert_or_transition_decision(record, decision_id=name, action="resolved")


if __name__ == "__main__":
    unittest.main()
