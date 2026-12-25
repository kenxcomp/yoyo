"""Unit tests of the Coordinator Hub modules: checked records, rules, view model, digest and scan processes."""
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from sidebar_support import CLEANUP, DISPATCHER, TASK, WORKER, SidebarFixture, git_snapshot

from communication import (
    continuation, drift, group_commands, group_receipts, group_store, groups, reconcile, store, transport,
)
from communication.contracts import digest
from coordinator_hub import checks, health, inputs, markdown, panel, pending, repository, scan, screening, view
from sidebar import records
from webpanel import loopback

QUARTER = 15 * 60
MARGIN = 60
URL = "https://github.com/sample/shop/pull/7"
STOPPED = "自动处理已停下，需要查看原因"
FAILED = "任务遇到问题，已停下"
CONFLICT = "收到了互相矛盾的任务结果，需要核对"
UNSENT = "有一条消息长时间没有送达"
UNSYNCED = "任务进度长时间没有同步"
UNUSED_RESULT = "任务结果还没有更新到进度中"
NEWS = "任务有新进展，但还没有同步"
HELD = "有一个请求没有完成，需要查看"
SLOW = "有一个请求长时间没有处理完"
PARTIAL = "repo：部分记录暂时无法读取"
UNKNOWN = "repo：有一项状态暂时无法识别"


class HubFixture(SidebarFixture):
    """Real records from the writers in communication/, read through repository.scan and view.build."""

    # The same writers as in SidebarFixture, called in this process to keep the suite fast.

    def bootstrap(self, *, lead="lead", dispatcher=DISPATCHER, target="main", stream=None, link=""):
        gid = groups.bootstrap(self.repo, target_ref=target, lead_thread=lead, project="project-1", stream=stream,
                               lead_link=link, inherit_prefs=False)["groupId"]
        if dispatcher:
            groups.bind_dispatcher(self.repo, group_id=gid, dispatcher_thread=dispatcher)
            self.acknowledge(gid)
        return gid

    def claim(self, gid, command):
        return group_commands.claim(self.repo, group_id=gid, dispatcher_thread=DISPATCHER, epoch=1, command_id=command)

    def complete(self, gid, command):
        return group_commands.complete(self.repo, group_id=gid, command_id=command, dispatcher_thread=DISPATCHER,
                                       epoch=1)

    def ask(self, gid, did, summary, options, **fields):
        return group_commands.notify(self.repo, {
            "version": 1, "groupId": gid, "epoch": 1, "taskId": TASK, "notificationId": f"n-{did}",
            "kind": "decision.required", "terminal": False, "decisionId": did, "summary": summary,
            "options": options, "recommendation": options[0], **fields}, dispatcher_thread=DISPATCHER)

    def hub(self, *, later=0, texts=(), repo=None):
        lines = []
        repository.scan(str(repo or self.repo), lines.append)
        found = scan.assemble((repo or self.repo).name, lines)
        return view.build({"finishedAt": time.time() + later, "repositories": [found]}, list(texts))

    def row(self, **options):
        rows = self.hub(**options)["coordinators"]
        self.assertEqual(len(rows), 1, rows)
        return rows[0]

    def group(self, gid):
        return group_store.find_group(self.repo, group_id=gid)

    def group_file(self, gid):
        return next(path for path in (self.repo / ".git/t3-project-groups-v1/groups").glob("*.json")
                    if json.loads(path.read_text())["groupId"] == gid)

    @contextmanager
    def edit(self, path):
        data = json.loads(path.read_text())
        yield data
        path.write_text(json.dumps(data))

    @contextmanager
    def edit_group(self, gid):
        with self.edit(self.group_file(gid)) as data:
            yield data

    def edit_flow(self, gid):
        return store.transaction(self.repo, f"group-{gid}", TASK)

    def flow_file(self, gid):
        return self.repo / ".git/t3-flow-v1" / (digest([f"group-{gid}", TASK]) + ".json")

    def receipts(self, prefix=""):
        return sorted((self.repo / ".git/t3-project-groups-v1/receipts").glob(prefix + "*.json"))

    def acknowledge(self, gid):
        """Settle every message, so that only the condition under test remains."""
        with self.edit_group(gid) as data:
            for item in data["outbox"]:
                item["acked"] = True

    def started(self, **flow):
        """A group whose Worker has a worktree and one bound run, with no unsent message."""
        gid = self.bootstrap()
        command = {"request": "request-1", "stage": 2, "op": "stage.resume", "channel": "message"}
        self.launch_v2_record(gid, **{"run": "run-1", "command": command, "direct": False, **flow})
        self.acknowledge(gid)
        self.checkout()
        return gid

    def checkout(self, **state):
        """The real worktree of the task with its workflow state. Returns its HEAD."""
        if not self.worktree.exists():
            self.run_process(["git", "worktree", "add", "-q", "-b", "feat/task", self.worktree], self.repo)
        self.state_file = self.repo / ".git/worktrees" / self.worktree.name / "t3-workflow-state.json"
        self.state_file.write_text(json.dumps({
            "worktreeRoot": str(self.worktree), "gitCommonDir": str(self.repo / ".git"),
            "taskBranch": "feat/task", "stage": "stage2-implementing",
            "taskMeta": {"taskThreadId": WORKER, "taskTitle": "Checkout page"},
            "crState": {}, "updatedAt": group_store.now_iso(), **state}))
        self.state_file.chmod(0o600)
        return self.run_process(["git", "rev-parse", "HEAD"], self.worktree).strip()

    def event(self, gid, name="stage.completed", *, stage=2, head=None, **extra):
        with self.edit_flow(gid) as record:
            request = record["command"]["request"]
        return {"v": 1, "event": name, "task": TASK, "request": request, "stage": stage,
                "head": head or self.run_process(["git", "rev-parse", "HEAD"], self.repo).strip(),
                "evidenceRef": {"stage.completed": {1: "plan", 2: "calibration"}.get(stage),
                                "task.completed": "delivery"}.get(name, "incident"), **extra}

    def result(self, gid, name="stage.completed", *, direct=None, **event):
        with self.edit_flow(gid) as record:
            flow = dict(record)
        scope = {"group_id": gid, "group_scope_id": f"group-{gid}", "task_id": TASK,
                 "request_id": flow["command"]["request"], "worker_thread": WORKER, "record": flow}
        payload = self.event(gid, name, **event)
        if direct:
            return continuation.publish_human_direct_event(self.repo, op_key=direct, event=payload, **scope)
        return continuation.publish_normal_result(self.repo, event=payload, **scope)

    def gate(self, gid, receipt="receipt-1", run="run-9", did="gate"):
        self.ask(gid, did, "Apply the result?", ["Apply", "Reject"], originKind="dispatcher-gate", originRunId=run,
                 **({"originReceiptId": receipt} if receipt else {}))

    def pause(self, gid, did="pause", **origin):
        self.ask(gid, did, "Which colour?", ["Red", "Blue"], originKind="worker-pause", **origin)

    def marker(self, gid, *keys, **fields):
        directory = group_store.ensure_private_dir(group_store.hook_state_dir(self.repo), create=True)
        group_store.atomic_write_json(directory / f"drift-{gid}-worker-{TASK}.json", {
            "version": 1, "groupId": gid, "role": "worker", "taskId": TASK, "threadId": WORKER,
            "debts": [{"debtCode": "worker_milestone_unreported", "debtKeys": list(keys)}],
            "recordedAt": "2026-01-02T03:04:05Z", **fields})

    def drift_codes(self, gid):
        report = drift.compute_group_drift(self.repo, self.group(gid))
        return {item["code"] for item in report["groupDrifts"]} | {
            item["code"] for task in report["taskDrifts"].values() for item in task["drifts"]}

    def questions(self, **options):
        return len(self.hub(**options)["decisions"])


class LiveGateTest(HubFixture):
    """D1: a gate with a receipt outlives the cleanup until exact evidence ends it."""

    def test_a_gate_on_a_settled_task_needs_exact_evidence(self):
        gid = self.bootstrap()
        self.gate(gid)
        self.gate(gid, receipt=None, did="no-receipt")
        self.pause(gid)
        self.cleaned(gid, local_v2=True)
        shown = [item["original"]["question"] for item in self.hub()["decisions"]]
        self.assertEqual(shown, ["Apply the result?"])
        for ended in ({"rejectedReceipts": [{"receiptId": "receipt-1"}]}, {"receipt": "receipt-1"},
                      {"sidecarReceiptId": "receipt-1"}, {"history": [{"request": "r", "receipt": "receipt-1"}]},
                      {"history": [{"request": "r", "sidecarReceiptId": "receipt-1"}]},
                      {"settledPublications": [{"receiptId": "receipt-1", "prUrl": URL, "head": "a" * 40}]},
                      {"continuationAudit": [{"receiptId": "receipt-1"}]}):
            with self.subTest(ended=ended):
                with self.edit_flow(gid) as record:
                    before = dict(record)
                    record.update(ended)
                self.assertEqual(self.questions(), 0)
                with self.edit_flow(gid) as record:
                    record.clear()
                    record.update(before)
        self.assertEqual(self.questions(), 1)

    def test_consumption_by_request_is_not_evidence(self):
        gid = self.started()
        receipt = self.result(gid)["receiptId"]
        self.gate(gid, receipt=receipt)
        with self.edit_flow(gid) as record:
            record["history"] = [{"request": record["command"]["request"], "run": "run-1", "receipt": "other"}]
            record["command"]["request"] = "next-request"
        with self.edit_group(gid) as data:
            data["tasks"][TASK].update(status="settled", cleanupIntent={
                "commandId": CLEANUP, "settled": True, "settledAt": "2099-01-01T00:00:00Z"})
        self.assertEqual(self.questions(), 1)

    def test_the_answer_of_a_live_gate_keeps_its_health_rules(self):
        gid = self.bootstrap()
        self.gate(gid)
        self.cleaned(gid, local_v2=True)
        self.acknowledge(gid)
        self.submit(gid, "confirm", "reconcile.confirm", confirmDecisionId="gate", receiptId="receipt-1",
                    payloadDigest="b" * 64, observedRunId="run-9", expectedHeadSha="a" * 40)
        self.assertEqual(self.questions(), 0)
        self.acknowledge(gid)
        self.assertEqual(self.row()["state"], "running")
        self.assertEqual(self.row(later=QUARTER + MARGIN)["problems"], [SLOW])
        with self.edit_group(gid) as data:
            # Recorded times have whole seconds. Without this, the order of settlement and answer depends on the clock.
            settled = data["tasks"][TASK]["cleanupIntent"]["settledAt"]
            data["commands"]["confirm"].update(status="held", createdAt=settled)
        self.assertEqual((self.questions(), self.row()["problems"]), (1, [HELD]))
        with self.edit_flow(gid) as record:
            record["rejectedReceipts"] = [{"receiptId": "receipt-1"}]
        self.assertEqual((self.questions(), self.row()["state"]), (0, "idle"))


class StopMarkerTest(HubFixture):
    """D8: a marker counts while its own debt is live, and only a matching receipt discharges it."""

    def test_only_a_matching_receipt_that_was_not_rejected_discharges_a_milestone(self):
        gid = self.started()
        head = self.checkout(stage="stage2-calibrated")
        self.marker(gid, f"milestone:stage2-calibrated:{head}")
        rejected = self.result(gid)
        with self.edit_flow(gid) as record:
            record["rejectedReceipts"] = [{"receiptId": rejected["receiptId"],
                                           "payloadDigest": rejected["payloadDigest"]}]
        self.assertEqual(self.row()["problems"], [STOPPED])
        self.assertIn("stop_breaker_tripped", self.drift_codes(gid))
        self.result(gid, direct="previous-stage", stage=1)
        self.result(gid, direct="other-head", head="c" * 40)
        self.assertEqual(self.row()["problems"], [STOPPED])
        self.result(gid, "blocked", direct="valid", summary="Needs a key")
        self.assertEqual(self.row()["problems"], [])
        self.assertNotIn("stop_breaker_tripped", self.drift_codes(gid))

    def test_a_milestone_of_another_stage_or_head_and_a_pr_debt_are_over(self):
        gid = self.started()
        head = self.checkout(stage="stage2-calibrated")
        for key in (f"milestone:stage1-planning:{head}", f"milestone:stage2-calibrated:{'d' * 40}",
                    f"pr:{URL}:{head}"):
            with self.subTest(key=key):
                self.marker(gid, key)
                self.assertEqual(self.row()["problems"], [])

    def test_a_cleanup_debt_is_live_until_its_receipt_exists(self):
        gid = self.started(event="task.completed")
        self.submit(gid, CLEANUP, "task.settle", workerThreadId=WORKER, payload={"worktreePath": str(self.worktree)})
        self.claim(gid, CLEANUP)
        self.freeze(gid)
        self.acknowledge(gid)
        self.marker(gid, f"cleanup:{CLEANUP}", commandId=CLEANUP)
        self.assertEqual(self.row()["problems"], [STOPPED])
        self.assertIn("stop_breaker_tripped", self.drift_codes(gid))
        group_receipts.write_cleanup_receipt(
            self.repo, group_id=gid, command_id=CLEANUP, worker_thread=WORKER,
            receipt_data={"worktreePath": str(self.worktree), "gitStatusClean": True, "removedWorktrees": [],
                          "deletedBranches": [], "diskFreeSummary": "80 GiB free"})
        self.assertEqual(self.row()["problems"], [])
        self.assertNotIn("stop_breaker_tripped", self.drift_codes(gid))
        self.assertEqual(self.row(later=QUARTER + MARGIN)["problems"][0], SLOW)
        self.assertIn(UNUSED_RESULT, self.row(later=QUARTER + MARGIN)["problems"])


class ScreeningTest(unittest.TestCase):
    """D14: the example table of design section 10."""

    HIDDEN = {
        "请查看/Users/sample/a.md": "请查看（路径）",
        "See /项目/资料/a.md": "See （路径）",
        "读取.trellis/tasks/sample/prd.md": "读取（路径）",
        "/api/src/main.py": "（路径）",
        "/Users/sample/My Files/说明 文档.md 之后": "（路径）",
        "Open /My Projects/setup.md": "Open （路径）", "/My Projects/shop/notes": "（路径）",
        "请查看/My Projects/setup.md": "请查看（路径）", "请查看 /My Projects/说明.文档": "请查看 （路径）",
        "/My Projects/a.7z": "（路径）",
        "see ./notes/a.md": "see （路径）", "see ../a": "see （路径）", "~/a": "（路径）",
        "open C:\\Temp\\a": "open （路径）", "open \\\\host\\a": "open （路径）",
        "See https://example.com/a now": "See （链接） now",
        "Rotate ghp_abc123": "Rotate （已隐藏）", "github_pat_11AA": "（已隐藏）", "sk-abc123": "（已隐藏）",
        "xoxb-1-2": "（已隐藏）", "AKIAABCDEFGH": "（已隐藏）",
        "token=abc": "token=（已隐藏）", "password: hunter2 next": "password: （已隐藏） next",
        "commit 0123456789abcdef0123456789abcdef01234567 done": "commit （已隐藏） done",
    }
    KEPT = ("登录/注册/找回密码", "支持 登录/注册", "feat/coordinator-hub", "release/1.2", "/t3-coordinator-hub",
            "/api/state", "/api/v1/users/{id}", "调用/api/state 接口", "my-very-long-sample-repository-2026",
            "是否把登录页面的按钮颜色改成蓝色并且在2小时后重新发布一次呢",
            "src/sample/a.py", "资料/项目/说明",
            "Add /t3-coordinator-hub to release/1.2", "修复 /t3-coordinator-hub 和 feat/hub 的冲突",
            "支持 登录/注册 和 找回/重置.完成", "调用/api/state 和 feat/hub")

    def test_example_table(self):
        for text, expected in self.HIDDEN.items():
            with self.subTest(text=text):
                self.assertEqual(screening.screen(text), expected)
                with self.assertRaises(inputs.InputError):
                    inputs.validate({"version": 1, "roots": [], "texts": [
                        {"key": "0" * 64, "question": "说明 " + text, "recommendation": "好"}]})
        for text in self.KEPT:
            with self.subTest(text=text):
                self.assertEqual(screening.screen(text), text)


class FailureTest(HubFixture):
    """D20: a failed run is a problem until this exact failure is answered or the task ends."""

    def failed(self):
        gid = self.started(event="blocked", receipt="receipt-2", authorizedBy={"commandId": "launch"})
        self.pause(gid, originRunId="run-1", originReceiptId="receipt-2")
        self.acknowledge(gid)
        return gid

    def test_only_an_answer_to_this_failure_hides_it(self):
        gid = self.failed()
        self.assertEqual(self.row()["problems"], [FAILED])
        self.submit(gid, "answer", "task.resolve", decisionId="pause", choice="Red")
        self.acknowledge(gid)
        self.assertEqual((self.row()["problems"], self.questions()), ([], 0))
        with self.edit_flow(gid) as record:
            started_by = record.pop("authorizedBy")
        with self.subTest("a launch or a stage advance records no command"):
            self.assertEqual(self.row()["problems"], [])
        with self.edit_flow(gid) as record:
            record["authorizedBy"] = started_by
        for change in ({"authorizedBy": {"commandId": "answer"}}, {"run": "run-2", "receipt": "receipt-3"}):
            with self.subTest(change=change):
                with self.edit_flow(gid) as record:
                    before = dict(record)
                    record.update(change)
                self.assertEqual(self.row()["problems"], [FAILED])
                with self.edit_flow(gid) as record:
                    record.clear()
                    record.update(before)
        with self.edit_group(gid) as data:
            data["commands"]["answer"]["status"] = "completed"
        self.assertEqual(self.row()["problems"], [FAILED])

    def test_the_failure_ends_with_the_next_request_and_with_the_task(self):
        gid = self.failed()
        with self.edit_flow(gid) as record:
            before = dict(record)
            for name in ("event", "run", "receipt"):
                record.pop(name)
        self.assertEqual(self.row()["problems"], [])
        with self.edit_flow(gid) as record:
            record.update(before)
        with self.edit_group(gid) as data:
            data["tasks"][TASK]["status"] = "settled"
        self.assertEqual(self.row()["problems"], [])


class UnknownValueTest(HubFixture):
    """D21: a value that no rule knows is live and named in the notice, and never a problem."""

    def outbox(self, **fields):
        return {"outboxId": "ob-1", "kind": "notification.deliver", "targetThreadId": "lead", "epoch": 1,
                "acked": False, "createdAt": "2026-01-02T03:04:05Z", **fields}

    def check(self, gid):
        found = self.hub()
        row = found["coordinators"][0]
        self.assertEqual((row["state"], row["problems"], found["notices"]), ("running", [], [UNKNOWN]))
        with self.edit_group(gid) as data:
            data["outbox"].append(self.outbox())
        row = self.row()
        self.assertEqual((row["state"], row["problems"]), ("abnormal", [UNSENT]))

    def test_unknown_group_values(self):
        gid = self.started(event="task.completed")
        path = self.group_file(gid)
        original = path.read_bytes()
        items = {"command": lambda data: data["commands"]["launch"].update(status="parked"),
                 "kind": lambda data: data["outbox"].append(self.outbox(kind="carrier.pigeon")),
                 "state": lambda data: data["outbox"].append(self.outbox(state="lost")),
                 "refresh": lambda data: data["outbox"].append(
                     self.outbox(kind="dispatcher.refresh", state="lost", acked=True)),
                 "check": lambda data: data["tasks"][TASK].update(pendingContinuationCheck={"state": "paused"})}
        for name, change in items.items():
            with self.subTest(name=name):
                with self.edit_group(gid) as data:
                    change(data)
                self.check(gid)
                path.write_bytes(original)

    def test_unknown_event_and_stage(self):
        gid = self.started(event="task.paused")
        self.check(gid)
        with self.edit_group(gid) as data:
            data["outbox"].pop()
        with self.edit_flow(gid) as record:
            record["event"] = "task.completed"
        self.checkout(stage="stage9-unheard-of", updatedAt="2026-01-02T03:04:05Z")
        self.check(gid)


class DamagedValueTest(HubFixture):
    """D5: damage proves neither an exclusion nor a problem, and healthy facts stay visible."""

    def setUp(self):
        super().setUp()
        self.gid = self.started()
        self.pause(self.gid, did="healthy")
        self.acknowledge(self.gid)
        with self.edit_group(self.gid) as data:
            data["outbox"][0].update(acked=False, createdAt="2026-01-02T03:04:05Z")
        self.other = self.bootstrap(lead="lead-2", dispatcher="dispatcher-2", stream="second")

    def check(self, *, questions=1, problems=(UNSENT,)):
        found = self.hub()
        self.assertEqual(found["notices"], [PARTIAL])
        self.assertEqual(len(found["decisions"]), questions)
        rows = {tuple(row["problems"]) for row in found["coordinators"]}
        self.assertEqual(rows, {tuple(problems), ()})

    def test_healthy_records_give_no_notice(self):
        found = self.hub()
        self.assertEqual((found["notices"], len(found["decisions"])), ([], 1))

    def test_damaged_group_items(self):
        changes = {
            "outbox without id": lambda data: data["outbox"].append(
                {"kind": "command.wake", "targetThreadId": "x", "acked": True, "createdAt": "x"}),
            "outbox with a list": lambda data: data["outbox"].insert(0, {"outboxId": "a", "commandId": []}),
            "command": lambda data: data["commands"].update(bad=[]),
            "previous leads": lambda data: data.update(previousLeads="x"),
        }
        path = self.group_file(self.gid)
        original = path.read_bytes()
        for name, change in changes.items():
            with self.subTest(name=name):
                with self.edit_group(self.gid) as data:
                    change(data)
                self.check()
                path.write_bytes(original)

    def test_damaged_notifications_keep_the_question(self):
        for value in ([], {"n-healthy": {"kind": "ack"}}):
            with self.subTest(value=value):
                with self.edit_group(self.gid) as data:
                    data["notifications"] = value
                found = self.hub()
                self.assertEqual(found["notices"], [PARTIAL])
                self.assertIsNone(found["decisions"][0]["original"])
                self.assertEqual(found["decisions"][0]["recommendation"], "原文暂时无法读取，请打开 Coordinator 查看。")

    def test_damaged_convergence_excludes_nothing(self):
        self.gate(self.gid)
        self.acknowledge(self.gid)
        self.submit(self.gid, "confirm", "reconcile.confirm", confirmDecisionId="gate", receiptId="receipt-1",
                    payloadDigest="b" * 64, observedRunId="run-9", expectedHeadSha="a" * 40)
        self.acknowledge(self.gid)
        with self.edit_group(self.gid) as data:
            data["outbox"][0].update(acked=False)
            data["commands"]["confirm"]["status"] = "rejected"
            command_digest = data["commands"]["confirm"]["digest"]
        settlement = {"confirmCommandId": "confirm", "confirmCommandDigest": command_digest,
                      "confirmDecisionId": "gate", "supersededWorkerDecisionId": None}
        actions = {"closeDecisions": [{"decisionId": "healthy", "action": "superseded"}],
                   "rejectQueuedCommands": [], "notification": None}
        now = group_store.now_iso()

        def store_convergence(actions, settlement):
            with self.edit_flow(self.gid) as record:
                record["pendingGroupConvergence"] = {"convergenceId": "c", "groupActions": actions,
                                                     "confirmSettlement": settlement, "recordedAt": now}
        store_convergence(actions, settlement)
        self.assertEqual((self.questions(), self.hub()["notices"]), (0, []))
        for name in ("confirmCommandId", "confirmCommandDigest", "confirmDecisionId", "supersededWorkerDecisionId"):
            for value in ([], "wrong"):
                with self.subTest(name=name, value=value):
                    store_convergence(actions, {**settlement, name: value})
                    self.check(questions=1)
        for damaged in ([{"decisionId": [], "action": "superseded"}], [{"decisionId": "healthy", "action": "open"}],
                        "healthy", ["healthy"]):
            with self.subTest(actions=damaged):
                store_convergence({**actions, "closeDecisions": damaged}, settlement)
                self.check(questions=1)
        store_convergence([], settlement)
        self.check(questions=1)
        # A convergence closes Worker pauses only, so it cannot end the confirmation of a Dispatcher.
        store_convergence({**actions, "closeDecisions": [*actions["closeDecisions"],
                                                         {"decisionId": "gate", "action": "superseded"}]}, None)
        self.check(questions=1)
        self.assertEqual(self.hub()["decisions"][0]["original"]["question"], "Apply the result?")

    def test_damaged_flow_evidence_gives_no_false_conflict(self):
        first = self.result(self.gid)
        with self.edit_flow(self.gid) as record:
            record["history"] = [{"request": "old", "run": "old", "receipt": first["receiptId"]}]
            record["event"] = "stage.completed"
        continuation.record_conflict_marker(
            self.repo, group_id=self.gid, task_id=TASK, logical_key="key", existing_receipt_id=first["receiptId"],
            existing_digest="a", incoming_receipt_id="gone", incoming_digest="b", reason="test")
        self.assertEqual(self.hub()["notices"], [])
        self.assertNotIn(CONFLICT, str(self.hub()["coordinators"]))
        for change in ({"receipt": []}, {"sidecarReceiptId": 7}, {"run": {}}, {"request": 1}):
            with self.subTest(change=change):
                with self.edit_flow(self.gid) as record:
                    record["history"] = [{"request": "old", "run": "old", "receipt": first["receiptId"], **change}]
                self.check()

    def test_damaged_conflict_marker_proves_nothing(self):
        path, _entry = continuation.record_conflict_marker(
            self.repo, group_id=self.gid, task_id=TASK, logical_key="key", existing_receipt_id="one",
            existing_digest="a", incoming_receipt_id="two", incoming_digest="b", reason="test")
        self.assertIn(CONFLICT, str(self.hub()["coordinators"]))
        for name in ("existingReceiptId", "incomingReceiptId"):
            with self.subTest(name=name), self.edit(path) as data:
                data[name] = None
            self.check()

    def test_damaged_wake_evidence_gives_no_wake_problem(self):
        self.submit(self.gid, CLEANUP, "task.settle", workerThreadId=WORKER,
                    payload={"worktreePath": str(self.worktree)})
        self.claim(self.gid, CLEANUP)
        self.freeze(self.gid)
        self.acknowledge(self.gid)
        receipt = group_receipts.write_cleanup_receipt(
            self.repo, group_id=self.gid, command_id=CLEANUP, worker_thread=WORKER,
            receipt_data={"worktreePath": str(self.worktree), "gitStatusClean": True, "removedWorktrees": [],
                          "deletedBranches": [], "diskFreeSummary": "80 GiB free"})
        path = Path(receipt["receiptPath"])
        self.assertIn(UNUSED_RESULT, str(self.hub(later=QUARTER + MARGIN)["coordinators"]))
        original = path.read_bytes()
        for change in ({"status": []}, {"status": "odd"}, {"source": "odd"}, {"source": 3}):
            with self.subTest(change=change):
                with self.edit(path) as data:
                    data.update(change)
                found = self.hub(later=QUARTER + MARGIN)
                self.assertNotIn(UNUSED_RESULT, str(found["coordinators"]))
                self.assertEqual(found["notices"], [PARTIAL])
                path.write_bytes(original)
        # A number without a canonical form cannot be hashed. The question and the Coordinator stay.
        path.write_text(path.read_text().replace("80 GiB free", "x").replace('"x"', "1e999"))
        self.check(problems=())
        path.write_bytes(original)
        with patch.object(repository, "evaluate", side_effect=ValueError):
            found = self.hub()
        self.assertEqual((len(found["decisions"]), found["coordinators"][0]["state"], found["notices"]),
                         (1, "waiting", [PARTIAL]))
        wake = self.group(self.gid)
        expected = transport.canonical_wake_tuple(
            wake, task_id=TASK, receipt_id=path.stem, receipt_data=receipt["receipt"], is_cleanup=True)
        ack = Path(continuation.write_wake_ack(
            self.repo, group_id=self.gid, task_id=TASK, receipt_id=path.stem,
            receipt_digest=expected["receiptDigest"], target_thread=DISPATCHER, epoch=1,
            client_request_id=expected["clientRequestId"])["path"])
        self.assertEqual(self.hub(later=QUARTER + MARGIN)["notices"], [])
        self.assertNotIn(UNUSED_RESULT, str(self.hub(later=QUARTER + MARGIN)["coordinators"]))
        original = ack.read_bytes()
        for name in ("groupId", "taskId", "receiptId", "receiptDigest", "targetThreadId", "epoch", "clientRequestId"):
            with self.subTest(ack=name):
                with self.edit(ack) as data:
                    data[name] = ["damaged"]
                found = self.hub(later=QUARTER + MARGIN)
                self.assertNotIn(UNUSED_RESULT, str(found["coordinators"]))
                self.assertEqual(found["notices"], [PARTIAL])
                ack.write_bytes(original)


class PendingRuleTest(unittest.TestCase):
    """Each exclusion row of design section 5 beside its nearest shown case."""

    BEFORE, AFTER = "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"

    def task(self, *, settled_at=None, flow=None, unreadable=False):
        entry = {"transportMode": "local-v2", "status": "queued"}
        if settled_at:
            entry.update(status="settled", cleanupIntent={"settled": True, "settledAt": settled_at})
        return checks.Task(TASK, entry, {"run": "run-2", **(flow or {})}, unreadable)

    def shown(self, task=None, answers=(), **decision):
        return pending.is_pending("pick", {"status": "open", "createdAt": self.BEFORE, "taskId": TASK, **decision},
                                  task, list(answers))

    def test_status(self):
        for status in group_store.TERMINAL_DECISION_STATUSES:
            self.assertFalse(self.shown(status=status))
        for status in ("open", "postponed", None):
            self.assertTrue(self.shown(status=status))

    def test_answers(self):
        for status in ("queued", "claimed", "permit_committed", "dispatched", "completed"):
            self.assertFalse(self.shown(answers=[{"status": status}]))
        for status in ("held", "reconcile_required", "rejected", "parked"):
            self.assertTrue(self.shown(answers=[{"status": status}]))
        self.assertTrue(pending.names({"op": "plan.approve", "decisionId": "pick"}, "pick"))
        for command in ({"op": "plan.approve", "taskId": TASK}, {"op": "task.steer", "decisionId": "pick"},
                        {"op": "reconcile.confirm", "decisionId": "pick"}, {"op": "task.resolve", "decisionId": "x"}):
            self.assertFalse(pending.names(command, "pick"))

    def test_settlement(self):
        self.assertFalse(self.shown(self.task(settled_at=self.AFTER)))
        self.assertFalse(self.shown(self.task(settled_at=self.BEFORE)))
        for settled_at in ("2025-12-31T23:59:59Z", "yesterday", "2026-01-02T00:00:00", "2026-01-02T00:00:00+02:00"):
            self.assertTrue(self.shown(self.task(settled_at=settled_at)), settled_at)
        self.assertTrue(self.shown(self.task(settled_at=self.AFTER), createdAt=None))
        self.assertTrue(self.shown(self.task(settled_at=self.AFTER, unreadable=True)))
        self.assertTrue(self.shown(self.task(settled_at=self.AFTER, flow={"pendingGroupConvergence": {}})))
        missing_flow = self.task(settled_at=self.AFTER)
        missing_flow.flow = None
        self.assertTrue(self.shown(missing_flow))
        self.assertTrue(self.shown(None))

    def test_worker_moved_on(self):
        origin = {"originKind": "worker-pause", "originRunId": "run-1", "originReceiptId": "receipt-1",
                  "originRequest": "request-1"}
        archived = [{"request": "request-1", "run": "run-1", "receipt": "receipt-1"}]
        moved = {"history": archived, "command": {"request": "request-1"}}
        self.assertFalse(self.shown(self.task(flow=moved), **origin))
        # A human-direct continuation asks its new question with the archived request.
        self.assertTrue(self.shown(self.task(flow=moved), **{
            **origin, "originRunId": "run-2", "originReceiptId": "receipt-2"}))
        for change in ({"run": None}, {"run": "run-1"}, {"receipt": "receipt-1"}, {"sidecarReceiptId": "receipt-1"},
                       {"history": []}):
            self.assertTrue(self.shown(self.task(flow={**moved, **change}), **origin), change)
        for kind in ("dispatcher-gate", None):
            self.assertTrue(self.shown(self.task(flow=moved), **{**origin, "originKind": kind}))
        only_request = {"originKind": "worker-pause", "originRequest": "request-1"}
        self.assertTrue(self.shown(self.task(flow=moved), **only_request))
        self.assertFalse(self.shown(self.task(flow={**moved, "command": {"request": "request-2"}}), **only_request))

    def test_closing_now(self):
        conv = {"groupActions": {"closeDecisions": [{"decisionId": "pick"}]}}
        self.assertFalse(self.shown(self.task(flow={"pendingGroupConvergence": conv})))
        conv = {"groupActions": {"closeDecisions": [{"decisionId": "other"}]}}
        self.assertTrue(self.shown(self.task(flow={"pendingGroupConvergence": conv})))

    def test_only_utc_times_count(self):
        self.assertEqual(pending.utc_time("1970-01-01T00:01:00Z"), 60)
        self.assertEqual(pending.utc_time("1970-01-01T00:01:00+00:00"), 60)
        for value in (None, 60, "", "Z", "1970-01-01", "1970-01-01T00:01:00", "1970-01-01T00:01:00+01:00"):
            self.assertIsNone(pending.utc_time(value), value)


class HealthRuleTest(HubFixture):
    """Each problem rule with its nearest false case, on records of the real writers."""

    LATER = {"later": QUARTER + MARGIN}

    def test_every_drift_code_has_a_rule(self):
        source = (ROOT / "communication/drift.py").read_text()
        codes = set(re.findall(r'"code": "([a-z_]+)"', source))
        self.assertEqual(len(codes), 18)
        self.assertEqual(codes, set(health.DRIFT_CODES))

    def test_messages_and_refresh(self):
        gid = self.started(event="task.completed")
        self.assertEqual(self.row()["state"], "idle")
        self.ask(gid, "pick", "Which one?", ["First", "Second"], kind="decision.required")
        with self.edit_group(gid) as data:
            data["decisions"]["pick"]["status"] = "resolved"
        self.assertEqual((self.row()["state"], self.row()["problems"]), ("running", []))
        self.assertEqual(self.row(later=QUARTER - MARGIN)["problems"], [])
        self.assertEqual(self.row(**self.LATER)["problems"], [UNSENT])
        self.acknowledge(gid)
        self.assertEqual(self.row(**self.LATER)["state"], "idle")
        with self.edit_group(gid) as data:
            data["outbox"].append({"outboxId": "ob-refresh", "kind": "dispatcher.refresh", "state": "pending",
                                   "epoch": 1, "targetThreadId": DISPATCHER, "acked": True,
                                   "createdAt": group_store.now_iso()})
        self.assertEqual((self.row()["state"], self.row(**self.LATER)["problems"]), ("running", [SLOW]))
        for change in ({"state": "claimed"}, {"state": "superseded"}, {"state": "pending", "epoch": 0}):
            with self.edit_group(gid) as data:
                data["outbox"][-1].update(change)
            self.assertEqual(self.row(**self.LATER)["state"], "idle", change)

    def test_open_commands(self):
        gid = self.started()
        self.submit(gid, "steer", "task.steer", summary="Use the new colour")
        self.acknowledge(gid)
        for status in group_store.OPEN_COMMAND_STATUSES:
            with self.subTest(status=status):
                with self.edit_group(gid) as data:
                    data["commands"]["steer"]["status"] = status
                now = [HELD] if status in ("held", "reconcile_required") else []
                self.assertEqual(self.row()["problems"], now)
                self.assertEqual(self.row(**self.LATER)["problems"], now or [SLOW])
        with self.edit_group(gid) as data:
            data["tasks"][TASK].update(status="settled", cleanupIntent={
                "commandId": CLEANUP, "settled": True, "settledAt": group_store.now_iso()})
        self.assertEqual(self.row(**self.LATER)["state"], "idle")

    def test_a_delayed_problem_needs_a_clock(self):
        gid = self.started()
        self.submit(gid, "steer", "task.steer", summary="Use the new colour")
        self.acknowledge(gid)
        with self.edit_group(gid) as data:
            data["commands"]["steer"]["createdAt"] = "soon"
        found = self.hub(**self.LATER)
        self.assertEqual((found["coordinators"][0]["state"], found["notices"]), ("running", [PARTIAL]))

    def test_convergence_counts_also_for_a_settled_task(self):
        gid = self.started()
        with self.edit_group(gid) as data:
            data["tasks"][TASK]["status"] = "settled"
        with self.edit_flow(gid) as record:
            record["pendingGroupConvergence"] = {
                "convergenceId": "c", "recordedAt": group_store.now_iso(), "confirmSettlement": None,
                "groupActions": {"closeDecisions": [], "rejectQueuedCommands": [], "notification": None}}
        self.assertEqual((self.row()["state"], self.row(**self.LATER)["problems"]), ("running", [UNSYNCED]))
        reconcile.resume_convergence(self.repo, group_id=gid, task_id=TASK, dispatcher_thread=DISPATCHER, epoch=1)
        self.assertEqual(self.row(**self.LATER)["state"], "idle")

    def test_continuation_check(self):
        gid = self.started()
        receipt = self.result(gid, direct="one")["receiptId"]
        no_news = "后续进展长时间没有更新"
        for state, now, later in (("waiting", [], no_news), ("terminal_error", ["后续进展无法确认，请查看任务"], None)):
            with self.subTest(state=state):
                with self.edit_group(gid) as data:
                    data["tasks"][TASK]["pendingContinuationCheck"] = {
                        "state": state, "receiptId": receipt, "updatedAt": group_store.now_iso()}
                self.assertEqual(self.row()["problems"], now)
                self.assertIn(later or now[0], self.row(**self.LATER)["problems"])
        with self.edit_flow(gid) as record:
            record.update(event="task.completed", receipt=receipt)
        self.assertEqual(self.row(**self.LATER)["state"], "idle")

    def test_a_check_of_an_outdated_publication_is_over(self):
        gid = self.started()
        head = self.checkout()
        with self.edit_flow(gid) as record:
            flow = dict(record)
        published = continuation.publish_pr_milestone(
            self.repo, group_id=gid, group_scope_id=f"group-{gid}", task_id=TASK, request_id="request-1",
            worker_thread=WORKER, stage=3, head=head, pr_url=URL, branch="feat/task", target_branch="main", record=flow)
        with self.edit_flow(gid) as record:
            record["event"] = "task.completed"
        with self.edit_group(gid) as data:
            data["tasks"][TASK]["pendingContinuationCheck"] = {
                "state": "waiting", "receiptId": published["receiptId"], "updatedAt": group_store.now_iso()}
        self.assertEqual(self.row()["state"], "running")
        with self.edit(Path(published["path"])) as data:
            data["head"] = "f" * 40
        for options in ({}, self.LATER):
            self.assertEqual((self.row(**options)["state"], self.row(**options)["statusText"]), ("idle", "已交付"))

    def test_the_answer_of_a_closed_decision_is_not_read(self):
        gid = self.started()
        self.pause(gid)
        self.submit(gid, "answer", "task.resolve", decisionId="pause", choice="Red")
        self.acknowledge(gid)
        with self.edit_group(gid) as data:
            data["decisions"]["pause"]["status"] = "resolved"
            data["commands"]["answer"]["status"] = "completed"
        next((self.repo / ".git/t3-project-groups-v1/commands").glob("*-answer.json")).unlink()
        self.assertEqual((self.questions(), self.hub()["notices"]), (0, []))

    def test_unused_results(self):
        gid = self.started()
        receipt = self.result(gid)
        self.assertEqual((self.row()["problems"], self.row(**self.LATER)["problems"]), ([], [UNUSED_RESULT]))
        with self.edit_flow(gid) as record:
            record.update(event="stage.completed", receipt="token", sidecarReceiptId=receipt["receiptId"])
        self.assertEqual(self.row(**self.LATER)["problems"], [])

    def test_publications_need_an_accepted_worktree(self):
        gid = self.started()
        head = self.checkout()
        with self.edit_flow(gid) as record:
            flow = dict(record)
        published = continuation.publish_pr_milestone(
            self.repo, group_id=gid, group_scope_id=f"group-{gid}", task_id=TASK, request_id="request-1",
            worker_thread=WORKER, stage=3, head=head, pr_url=URL, branch="feat/task", target_branch="main", record=flow)
        self.assertEqual(self.row(**self.LATER)["problems"], [UNUSED_RESULT])
        with self.edit(Path(published["path"])) as data:
            data["head"] = "f" * 40
        self.assertEqual(self.row(**self.LATER)["problems"], [])
        with self.edit(Path(published["path"])) as data:
            data["head"] = head
        self.state_file.unlink()
        self.assertEqual(self.row(**self.LATER)["problems"], [])

    def test_worktree_news(self):
        gid = self.started(event="stage.completed")
        self.checkout(stage="completed")
        self.assertEqual((self.row()["problems"], self.row(**self.LATER)["problems"]), ([], [NEWS]))
        with self.edit_flow(gid) as record:
            record["event"] = "task.completed"
        self.assertEqual(self.row(**self.LATER)["state"], "idle")
        self.checkout(stage="completed", crState={"publishStatus": "published", "prUrl": URL})
        self.assertEqual((self.row()["state"], self.row(**self.LATER)["problems"]), ("running", [NEWS]))
        with self.edit_flow(gid) as record:
            record["reportedPublication"] = {"prUrl": URL, "head": "0" * 40}
        self.assertEqual(self.row(**self.LATER)["state"], "idle")

    def test_conflict_ends_when_one_side_is_used(self):
        gid = self.started()
        one, two = (self.result(gid, "blocked", direct=name, summary=name)["receiptId"] for name in ("one", "two"))
        continuation.record_conflict_marker(
            self.repo, group_id=gid, task_id=TASK, logical_key="key", existing_receipt_id=one, existing_digest="a",
            incoming_receipt_id=two, incoming_digest="b", reason="test")
        self.assertEqual(self.row()["problems"], [CONFLICT])
        self.assertIn("receipt_conflict", self.drift_codes(gid))
        with self.edit_flow(gid) as record:
            record["rejectedReceipts"] = [{"receiptId": two}]
        self.assertEqual(self.row()["problems"], [])

    def test_a_cleanup_receipt_waits_for_its_acknowledgment(self):
        gid = self.started(event="task.completed")
        self.submit(gid, CLEANUP, "task.settle", workerThreadId=WORKER, payload={"worktreePath": str(self.worktree)})
        self.claim(gid, CLEANUP)
        self.freeze(gid)
        receipt = group_receipts.write_cleanup_receipt(
            self.repo, group_id=gid, command_id=CLEANUP, worker_thread=WORKER,
            receipt_data={"worktreePath": str(self.worktree), "gitStatusClean": True, "removedWorktrees": [],
                          "deletedBranches": [], "diskFreeSummary": "80 GiB free"})
        self.acknowledge(gid)
        self.assertEqual(self.row()["statusText"], "正在清理收尾")
        self.assertIn(UNUSED_RESULT, self.row(**self.LATER)["problems"])
        stem = Path(receipt["receiptPath"]).stem
        expected = transport.canonical_wake_tuple(self.group(gid), task_id=TASK, receipt_id=stem,
                                                  receipt_data=receipt["receipt"], is_cleanup=True)
        continuation.write_wake_ack(self.repo, group_id=gid, task_id=TASK, receipt_id=stem, epoch=1,
                                    receipt_digest=expected["receiptDigest"], target_thread=DISPATCHER,
                                    client_request_id=expected["clientRequestId"])
        self.assertNotIn(UNUSED_RESULT, self.row(**self.LATER)["problems"])
        groups.bind_dispatcher(self.repo, group_id=gid, dispatcher_thread="next-dispatcher", rotate=True,
                               old_dispatcher_dead_evidence="ended")
        self.acknowledge(gid)
        self.assertIn(UNUSED_RESULT, self.row(**self.LATER)["problems"])


class WorktreeTest(HubFixture):
    """A workflow state is used only if it is proven to belong to this task."""

    def setUp(self):
        super().setUp()
        self.gid = self.started(event="task.completed", completedPublication={"prUrl": URL, "head": "0" * 40})
        self.newer = URL[:-1] + "8"
        self.checkout(stage="completed", crState={"publishStatus": "published", "prUrl": self.newer})

    def rejected(self):
        found = self.hub()
        self.assertEqual(found["notices"], [PARTIAL])
        self.assertEqual((found["coordinators"][0]["state"], found["coordinators"][0]["pr"]["text"]), ("idle", "PR #7"))

    def test_the_live_worktree_names_the_pull_request(self):
        row = self.row()
        self.assertEqual((row["pr"], row["title"]), ({"text": "PR #8", "url": self.newer}, "Task"))

    def test_foreign_states_are_not_used(self):
        original = self.state_file.read_bytes()
        for change in ({"worktreeRoot": "/elsewhere"}, {"gitCommonDir": "/elsewhere"}, {"taskBranch": "feat/other"},
                       {"taskMeta": {"taskThreadId": "other"}}, {"taskMeta": []}, {"stage": 3}):
            with self.subTest(change=change):
                with self.edit(self.state_file) as data:
                    data.update(change)
                self.rejected()
                self.state_file.write_bytes(original)
        self.state_file.chmod(0o644)
        self.rejected()
        self.state_file.unlink()
        target = self.tmp / "state.json"
        target.write_bytes(original)
        target.chmod(0o600)
        self.state_file.symlink_to(target)
        self.rejected()

    def test_a_switched_and_a_detached_worktree(self):
        self.run_process(["git", "checkout", "-q", "-b", "feat/other"], self.worktree)
        self.rejected()
        self.run_process(["git", "checkout", "-q", "--detach"], self.worktree)
        self.rejected()

    def test_damaged_review_state_keeps_the_other_fields(self):
        with self.edit(self.state_file) as data:
            data.update(crState=[], stage="stage3-cr-pr")
        self.rejected()

    def test_different_recorded_addresses_give_no_link(self):
        self.state_file.unlink()
        with self.edit_flow(self.gid) as record:
            record["reportedPublication"] = {"prUrl": self.newer, "head": "0" * 40}
        self.assertEqual(self.row()["pr"], {"text": "PR 信息不一致，请打开 Coordinator 查看", "url": None})


class ViewTest(unittest.TestCase):
    """Row state, representative task, order and links from plain facts."""

    NOW = 1_800_000_000

    def stamp(self, minutes):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.NOW - 60 * minutes))

    def task(self, name, **facts):
        return {"id": name, "unreadable": False, "closed": False, "open": False, "settled": False, "settledAt": None,
                "createdAt": self.stamp(100), "delivered": False, "cleaning": False, "running": False, "isV2": True,
                "event": None, "track": None, "title": name, "branch": f"feat/{name}", "prUrls": [], **facts}

    def group(self, *tasks, gid="g-1", problems=(), decisions=(), live=False, **facts):
        return {"groupId": gid, "stream": "", "targetRef": "refs/heads/release/1.2", "leadLink": None,
                "leadThreadId": "lead", "environment": "local", "updatedAt": self.stamp(5), "dispatcher": "bound",
                "live": live, "tasks": list(tasks), "decisions": list(decisions),
                "health": {"live": live, "problems": list(problems), "tasks": []}, **facts}

    def decision(self, name="pick", minutes=5, task=None, **facts):
        return {"id": name, "key": digest(name), "createdAt": self.stamp(minutes), "task": task,
                "original": {"question": "Q", "options": ["A", "B"], "recommendation": "A"}, **facts}

    def problem(self, sentence="问题", minutes=20, task=None, immediate=False):
        return {"sentence": sentence, "since": self.stamp(minutes), "task": task, "immediate": immediate}

    def build(self, *groups, texts=(), coverage="ok", unknown=False):
        repository = {"name": "shop", "key": "a" * 64, "coverage": coverage, "unknown": unknown, "groups": list(groups)}
        return view.build({"finishedAt": self.NOW, "repositories": [repository]}, texts)

    def row(self, *tasks, **facts):
        return self.build(self.group(*tasks, **facts))["coordinators"][0]

    def test_states_and_their_order(self):
        hidden = self.task("hidden", unreadable=True)
        rows = self.build(
            self.group(gid="idle"), self.group(hidden, gid="unknown"),
            self.group(gid="old", live=True, updatedAt=self.stamp(9)), self.group(gid="new", live=True),
            self.group(gid="asked", decisions=[self.decision("a", 5)]),
            self.group(gid="asked-first", decisions=[self.decision("b", 50)]),
            self.group(gid="bad", problems=[self.problem()], decisions=[self.decision("c")]))["coordinators"]
        self.assertEqual([row["state"] for row in rows],
                         ["abnormal", "waiting", "waiting", "running", "running", "unknown", "idle"])
        self.assertEqual([row["id"] for row in rows[1:5]],
                         [digest([1, "a" * 64, gid]) for gid in ("asked-first", "asked", "new", "old")])
        self.assertEqual(rows[5]["statusText"], "暂时无法确认进度")
        self.assertEqual((rows[6]["title"], rows[6]["statusText"], rows[6]["track"]), ("release/1.2", "空闲", None))

    def test_representative_task(self):
        live = self.task("live", open=True, running=True, track=2)
        opened = self.task("opened", open=True, createdAt=self.stamp(1))
        hidden = self.task("hidden", unreadable=True, prUrls=None)
        delivered = self.task("delivered", delivered=True, event="task.completed", prUrls=[URL], track=3)
        settled = self.task("settled", settled=True, closed=True, settledAt=self.stamp(9))
        newest = self.task("newest", settled=True, closed=True, settledAt=self.stamp(2))
        everything = [settled, newest, delivered, hidden, opened, live]
        self.assertEqual(self.row(*everything, problems=[self.problem(task="settled")])["title"], "settled")
        self.assertEqual(self.row(*everything, decisions=[self.decision(task="delivered")])["title"], "delivered")
        expected = ("live", "opened", "hidden", "delivered", "newest", "settled")
        for number, title in enumerate(expected):
            left = [task for task in everything if task["id"] in expected[number:]]
            self.assertEqual(self.row(*left)["title"], title)
        row = self.row(live, opened)
        self.assertEqual((row["statusText"], row["others"], row["track"], row["branch"]),
                         ("正在实现与测试 · 另有 1 项", ["opened"], 2, "feat/live"))
        self.assertEqual(self.row(opened)["statusText"], "等待开始")
        self.assertEqual(self.row(hidden)["pr"]["text"], "暂时无法确认")
        self.assertEqual((self.row(delivered)["statusText"], self.row(delivered)["pr"]),
                         ("已交付", {"text": "PR #7", "url": URL}))

    def test_problems_are_ordered_and_not_repeated(self):
        row = self.row(problems=[self.problem("后来", 20), self.problem("最早", 90), self.problem("后来", 30),
                                 self.problem("还早", 14)])
        self.assertEqual((row["problems"], row["statusText"]), (["最早", "后来"], "最早"))

    def test_waiting_time_and_order(self):
        minutes = {"none": (None, "等待时长未知"), "now": (0.5, "刚刚提出"), "59": (59, "已等待 59 分钟"),
                   "60": (60, "已等待 1 小时"), "day": (24 * 60, "已等待 1 天"), "future": (-5, "等待时长未知")}
        decisions = [self.decision(name, wait or 0, **({} if wait is not None else {"createdAt": "x"}))
                     for name, (wait, _text) in minutes.items()]
        found = self.build(self.group(decisions=decisions))["decisions"]
        self.assertEqual([item["waitedText"] for item in found],
                         [minutes[name][1] for name in ("day", "60", "59", "now", "future", "none")])

    def test_texts(self):
        text = {"key": digest("pick"), "question": "用哪个颜色？", "recommendation": "红色"}
        group = self.group(decisions=[self.decision()])
        shown = self.build(group, texts=[text])["decisions"][0]
        self.assertEqual((shown["question"], shown["recommendation"], shown["explained"]),
                         ("用哪个颜色？", "建议：红色", True))
        shown = self.build(group, texts=[{**text, "key": "0" * 64}])["decisions"][0]
        self.assertEqual((shown["recommendation"], shown["explained"]), (view.NOT_EXPLAINED, False))
        lost = self.group(decisions=[self.decision(original=None)])
        shown = self.build(lost, texts=[text])["decisions"][0]
        self.assertEqual((shown["recommendation"], shown["explained"]), (view.NO_ORIGINAL, False))

    def test_notices_and_status(self):
        self.assertEqual((self.build()["notices"], self.build()["partial"]), ([], False))
        self.assertEqual(self.build(unknown=True)["notices"], ["shop：有一项状态暂时无法识别"])
        self.assertEqual(self.build(unknown=True, coverage="partial")["notices"], ["shop：部分记录暂时无法读取"])
        failed = self.build(coverage="failed")
        self.assertEqual((failed["status"], failed["notices"]), ("unavailable", ["shop：暂时无法读取"]))
        self.assertEqual(self.build(coverage="none")["status"], "ready")

    def test_coordinator_link(self):
        link = "t3-thread://v2/env-1/mcp%3Alaunch%3Aabc"
        cases = {
            (f"[Lead]({link})", "local"): link, (f"[Lead [1]]({link})", ""): link, (f"[Lead]({link})", "env-1"): link,
            (f"[Lead]({link})", "env-2"): None, (link, "local"): None, (f"[Lead]({link}) more", "local"): None,
            # The form that T3 itself writes for a launched thread.
            ("[Lead](t3-thread://v2/env-1/mcp:launch:abc)", "local"): "t3-thread://v2/env-1/mcp:launch:abc",
            ("[Lead](t3-thread://v2/env-1/mcp:launch:abc)", "env-1"): "t3-thread://v2/env-1/mcp:launch:abc",
            ("[Lead](t3-thread://v2/env-1/mcp:launch:other)", "local"): None,
            ("[Lead](t3-thread://v2/env-1/mcp%3alaunch%3aabc)", "local"): None,
            (f"[Lead]({link}?a=1)", "local"): None, (f"[Lead]({link}/x)", "local"): None,
            (f"[Lead]({link}#x)", "local"): None, ("[Lead](t3-thread://v1/env-1/mcp%3Alaunch%3Aabc)", "local"): None,
            (f"[a](t3-thread://v2/e/t) [b]({link})", "local"): None, (None, "local"): None,
        }
        for (value, environment), expected in cases.items():
            with self.subTest(value=value, environment=environment):
                self.assertEqual(view.thread_link(value, "mcp:launch:abc", environment), expected)
        self.assertIsNone(view.thread_link(f"[Lead]({link})", "another", "local"))
        escaped = "thread:delegated:command%3Amcp%3At3-cr%253Ahub"
        self.assertEqual(view.thread_link(f"[Lead](t3-thread://v2/env-1/{escaped})", escaped, "env-1"),
                         "t3-thread://v2/env-1/" + escaped)
        self.assertIsNone(view.thread_link("[Lead](t3-thread://v2/env/..)", "..", "local"))

    def test_only_exact_github_addresses_are_links(self):
        for url in (URL + "?a=1", URL + "/files", "http" + URL[5:], "https://me@github.com/sample/shop/pull/7",
                    "https://github.com:443/sample/shop/pull/7", "https://example.com/sample/shop/pull/7"):
            self.assertIsNone(self.row(self.task("a", open=True, prUrls=[url]))["pr"]["url"], url)

    def test_a_lone_surrogate_can_be_sent(self):
        state = self.build(self.group(decisions=[self.decision(original={
            "question": "\ud800", "options": [], "recommendation": "x"})], stream="\udc00"))
        json.dumps(state, ensure_ascii=False).encode("utf-8")

    def test_pages(self):
        group = self.group(decisions=[self.decision(str(number), number) for number in range(45)])
        result = {"finishedAt": self.NOW, "repositories": [
            {"name": "shop", "key": "a", "coverage": "ok", "unknown": False, "groups": [group]}]}
        pages = [view.pending_page(result, offset) for offset in (0, 20, 40, 60)]
        self.assertEqual([(len(page["decisions"]), page["remaining"]) for page in pages], [(20, 25), (20, 5), (5, 0), (0, 0)])
        self.assertEqual(pages[0]["decisions"][0]["key"], digest("44"))


class DigestTest(ViewTest):
    """The Markdown of a view model."""

    def test_limits_and_counts(self):
        tasks = [self.group(self.task("a", open=True), gid=f"g-{number}") for number in range(14)]
        asked = self.group(gid="asked", decisions=[self.decision(str(number)) for number in range(13)])
        text = markdown.render(self.build(asked, *tasks, self.group(gid="idle")))
        self.assertEqual(text.count(view.NO_TEXT), 10)
        self.assertIn("另有 3 项待答复未列出", text)
        self.assertIn("另有 3 个协调器未列出", text)
        self.assertIn("1 个空闲协调器", text)
        # Markdown joins lines without a hard break: three in each question, one in each row.
        self.assertEqual(text.count("  \n  "), 10 * 3 + 12)
        long = [self.group(self.task("长" * 900, open=True), gid=f"g-{number}") for number in range(12)]
        text = markdown.render(self.build(*long))
        self.assertLessEqual(len(text), markdown.CHARACTERS)
        self.assertRegex(text, "另有 [0-9]+ 个协调器未列出")

    def test_a_short_entry_does_not_replace_a_more_important_one(self):
        self.assertEqual(markdown._whole_entries(["a" * 5, "b" * 50, "c"], 10, 20), (["a" * 5], 2, 14))

    def test_empty_results(self):
        text = markdown.render(self.build())
        self.assertIn(view.ALL_DONE, text)
        self.assertIn(view.NO_ROWS, text)
        for coverage in ("partial", "failed"):
            text = markdown.render(self.build(coverage=coverage))
            self.assertIn(view.EMPTY_PARTIAL, text)
            self.assertIn(view.NO_ROWS_PARTIAL, text)
            self.assertNotIn(view.NO_ROWS, text)

    def test_hostile_text_is_plain(self):
        for raw, expected in (("[a](b)", "\\[a\\](b)"), ("<b>&amp;", "\\<b\\>\\&amp;"), ("@sample", "＠sample"),
                              ("www.example.com", "www\\.example.com"), ("- item", "\\- item"), ("1. item", "1\\. item"),
                              ("# a\n\n`b`", "\\# a \\`b\\`"), ("a\u202eb", "a b")):
            self.assertEqual(markdown.line(raw), expected)


# The digest cases reuse the fact builders of ViewTest, but not its tests.
for _name in [name for name in dir(ViewTest) if name.startswith("test_")]:
    setattr(DigestTest, _name, None)


class InputTest(unittest.TestCase):
    TEXT = {"key": "0" * 64, "question": "用哪个颜色？", "recommendation": "红色"}

    def refused(self, value):
        with self.assertRaises(inputs.InputError) as caught:
            inputs.validate(value)
        self.assertNotIn("sample", str(caught.exception))

    def test_shape(self):
        value = {"version": 1, "roots": ["/work/sample"], "texts": [self.TEXT]}
        self.assertEqual(inputs.validate(value), value)
        self.assertEqual(inputs.validate({"version": 1, "roots": []})["texts"], [])
        for change in ({"version": True}, {"version": 2}, {"roots": None}, {"roots": ["sample"]},
                       {"roots": ["/a\0sample"]}, {"roots": ["/a\nsample"]}, {"roots": ["/" + "a" * 4096]},
                       {"roots": ["/a"] * 201}, {"sample": 1}, {"texts": [self.TEXT, self.TEXT]},
                       {"texts": [{**self.TEXT, "sample": 1}]}):
            with self.subTest(change=str(change)[:60]):
                self.refused({**value, **change})

    def test_texts(self):
        for text in ("", "English only", "两\n行", "方\u202e向", "好" * 121, "见 /Users/sample/a.md", None, "\ud800好"):
            with self.subTest(text=text):
                self.refused({"version": 1, "roots": [], "texts": [{**self.TEXT, "question": text}]})
        inputs.validate({"version": 1, "roots": [], "texts": [{**self.TEXT, "question": "好" * 120}]})

    def test_the_escaped_form_has_the_same_limit(self):
        # Outside the basic plane one character has 4 bytes, and 12 in the form that `open` sends to the server.
        root = "/" + "\U00020000" * 4000
        count = next(n for n in range(1, 201) if len(json.dumps({"version": 1, "roots": [root] * n, "texts": []}))
                     > inputs.BYTE_LIMIT)
        inputs.validate({"version": 1, "roots": [root] * (count - 1)})
        raw = json.dumps({"version": 1, "roots": [root] * count}, ensure_ascii=False).encode()
        self.assertLess(len(raw), inputs.BYTE_LIMIT)
        with self.assertRaises(inputs.InputError):
            inputs.read(io.BytesIO(raw))
        for raw in (b" " * (inputs.BYTE_LIMIT + 1), b"{", b"\xff", b"[" * 100000, b'{"version":1,"version":1}'):
            with self.assertRaises(inputs.InputError):
                inputs.read(io.BytesIO(raw))


class RecordsContractTest(HubFixture):
    """repository.py and checks.py import private names of sidebar/records.py. This pins what they rely on."""

    def test_names_and_result_shapes(self):
        self.assertEqual(records.FLOW_DIR_NAME, "t3-flow-v1")
        self.assertEqual(records.common_directory(str(self.repo)), self.repo / ".git")
        self.assertIsNone(records.common_directory(str(self.tmp)))
        gid = self.started(event="task.completed")
        directory = self.group_file(gid).parent
        found, errors = records._read_directory(directory, records._check_group)
        self.assertEqual(([name for name, _data in found], errors), ([self.group_file(gid).name], []))
        self.assertEqual(found[0][1]["groupId"], gid)
        self.assertEqual(records._read_directory(self.tmp / "missing", records._check_group), ([], []))

        def refuse(_data, _path):
            raise ValueError("refused")
        self.assertEqual(records._read_directory(directory, refuse), ([], [(self.group_file(gid).name, "refused")]))
        self.assertEqual(records._read_directory(directory, refuse, wanted=lambda name: False), ([], []))
        flow = json.loads(self.flow_file(gid).read_text())
        self.assertIsNone(records._check_flow(flow, self.flow_file(gid)))
        with self.assertRaises(ValueError):
            records._check_flow({**flow, "task": "other"}, self.flow_file(gid))
        with self.assertRaises(ValueError):
            records._check_group({**found[0][1], "tasks": []}, self.group_file(gid))
        use = records.Use(None, {}, TASK, {"awaitingRemoteRecheck": True, "cleanupIntent": {"commandId": "c"},
                                           "pendingContinuationCheck": {"state": "waiting"}}, {})
        self.assertEqual([kind for kind, _detail in use.leftovers()],
                         ["remote_recheck", "continuation_check", "cleanup"])


class ScanTest(HubFixture):
    """Child processes: coverage, aliases, limits and cleanup."""

    def fake_git(self, body):
        directory = self.tmp / "bin"
        directory.mkdir(exist_ok=True)
        (directory / "git").write_text("#!/bin/sh\n" + body)
        (directory / "git").chmod(0o755)
        return patch.dict(os.environ, {"PATH": f"{directory}:{os.environ['PATH']}"})

    def sleepers(self):
        """Processes that a hanging fake git left behind."""
        output = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True).stdout
        return [row for row in output.splitlines() if str(self.tmp) in row and "ps -axo" not in row]

    def test_coverage_and_aliases(self):
        self.pause(self.started())
        (self.repo / "sub").mkdir()
        roots = [self.repo, self.repo / "sub", self.worktree, self.tmp, self.tmp / "missing", self.new_repo("empty")]
        before = git_snapshot(self.repo / ".git")
        with patch.dict(os.environ, {"GIT_DIR": str(self.tmp / "wrong")}):
            result = scan.Scanner(map(str, roots)).scan()
        self.assertEqual(git_snapshot(self.repo / ".git"), before)
        coverage = [found["coverage"] for found in result["repositories"]]
        self.assertEqual((sorted(coverage[:3]), coverage[3:]), (["none", "none", "ok"], ["none", "none", "none"]))
        self.assertEqual(len(view.build(result)["decisions"]), 1)

    def test_a_repository_without_groups_does_not_hide_a_failure(self):
        self.started()
        empty = self.new_repo("empty")
        (empty / ".git/t3-flow-v1").chmod(0o755)
        (self.repo / ".git/t3-project-groups-v1/groups").chmod(0o755)
        state = view.build(scan.Scanner([str(empty), str(self.repo)]).scan())
        self.assertEqual((state["status"], state["notices"]), ("unavailable", ["repo：暂时无法读取"]))

    def test_closed_groups_count_as_no_groups(self):
        gid = self.started()
        with self.edit_group(gid) as data:
            data["status"] = "closed"
        for name in ("t3-flow-v1", "t3-project-groups-v1/commands", "t3-project-groups-v1/receipts"):
            directory = self.repo / ".git" / name
            directory.mkdir(exist_ok=True)
            directory.chmod(0o755)
        found = scan.Scanner([str(self.repo)]).scan()["repositories"][0]
        self.assertEqual(found["coverage"], "none")
        self.assertEqual(self.hub()["notices"], [])
        (self.group_file(gid).parent / "broken.json").write_text("{")
        (self.group_file(gid).parent / "broken.json").chmod(0o600)
        self.assertEqual(self.hub()["notices"], ["repo：暂时无法读取"])

    def test_close_before_the_first_child_ends_the_scan_at_once(self):
        scanner = scan.Scanner([str(self.repo)] * 3)
        with patch.object(scanner, "_start", return_value=None):
            began = time.monotonic()
            result = scanner.scan()
        self.assertLess(time.monotonic() - began, 2)
        self.assertEqual({found["coverage"] for found in result["repositories"]}, {"failed"})

    def test_a_hanging_git_is_killed_and_the_next_scan_works(self):
        gid = self.started()
        scanner = scan.Scanner([str(self.repo)])
        with self.fake_git("sleep 60\n"), patch.object(scan, "CHILD_SECONDS", 1):
            result = scanner.scan()
        self.assertEqual(result["repositories"][0]["coverage"], "failed")
        self.assertEqual(self.sleepers(), [])
        self.assertEqual(len(scanner.scan()["repositories"][0]["groups"]), 1, gid)

    def test_slow_health_facts_keep_the_group(self):
        self.pause(self.started())
        with self.fake_git('[ "$#" = 2 ] && exec /usr/bin/git "$@"\nsleep 60\n'), \
                patch.object(scan, "CHILD_SECONDS", 1.5):
            state = view.build(scan.Scanner([str(self.repo)]).scan())
        self.assertEqual((len(state["decisions"]), state["notices"]), (1, [PARTIAL]))
        self.assertEqual(state["coordinators"][0]["state"], "waiting")

    def test_too_much_output_and_close(self):
        self.started()
        scanner = scan.Scanner([str(self.repo)])
        with patch.object(scan, "OUTPUT_BYTES", 10):
            self.assertIn(scanner.scan()["repositories"][0]["coverage"], ("partial", "failed"))
        with self.fake_git("sleep 60\n"):
            results = []
            threads = [threading.Thread(target=lambda: results.append(scanner.scan())) for _ in range(3)]
            for thread in threads:
                thread.start()
            while not scanner.children:
                time.sleep(0.01)
            scanner.close()
            for thread in threads:
                thread.join(5)
        self.assertGreaterEqual(len(results), 1)
        self.assertTrue(all(result is results[0] for result in results))
        self.assertEqual((scanner.children, self.sleepers()), (set(), []))
        scanner.close()
        with self.assertRaises(RuntimeError):
            scanner.scan()


class PanelTest(HubFixture):
    """The request table of design section 8."""

    def setUp(self):
        super().setUp()
        self.server = loopback.bind_server(panel.HubHandler)
        self.addCleanup(self.server.server_close)
        self.server.scanner, self.server.texts = scan.Scanner([str(self.repo)]), []
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, *headers, token=None, host=None):
        lines = [f"{method} {path} HTTP/1.1", f"Host: {host or self.server.host}", *headers]
        if token is not False:
            lines.append(f"X-Panel-Token: {token or self.server.token}")
        with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=5) as connection:
            connection.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
            reply = b"".join(iter(lambda: connection.recv(65536), b""))
        head, _, body = reply.partition(b"\r\n\r\n")
        return int(head.split()[1]), body

    def test_requests(self):
        own = f"Origin: http://{self.server.host}"
        for path in ("/", "/style.css", "/app.js"):
            self.assertEqual(self.request("GET", path, token=False)[0], 200)
        with patch.object(self.server.scanner, "scan", side_effect=AssertionError("no scan")):
            for expected, args, options in (
                    (403, ("GET", "/"), {"host": "example.com"}), (403, ("GET", "/", "Host: example.com"), {}),
                    (405, ("POST", "/api/state", own, "Content-Length: 99999"), {}), (405, ("POST", "/x"), {}),
                    (403, ("POST", "/x"), {"host": "example.com"}), (404, ("GET", "/favicon.ico"), {}),
                    (404, ("GET", "/api/state?x"), {}), (403, ("GET", "/api/state"), {"token": "wrong"}),
                    (403, ("GET", "/api/state"), {"token": False}),
                    (403, ("GET", "/api/state", "Origin: http://example.com"), {}),
                    (403, ("GET", "/api/state", own, own), {})):
                with self.subTest(args=args, options=options):
                    self.assertEqual(self.request(*args, **options)[0], expected)
        for headers in ((), (own,)):
            status, body = self.request("GET", "/api/state", *headers)
            self.assertEqual((status, json.loads(body)["status"]), (200, "ready"))

    def test_an_internal_error_has_a_fixed_text(self):
        with patch.object(self.server.scanner, "scan", side_effect=OSError(str(self.tmp))):
            status, body = self.request("GET", "/api/state")
        self.assertEqual((status, json.loads(body)["status"]), (200, "unavailable"))
        self.assertNotIn(str(self.tmp), body.decode())


if __name__ == "__main__":
    unittest.main()
