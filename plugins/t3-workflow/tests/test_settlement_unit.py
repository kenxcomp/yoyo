"""Unit tests of `communication/settlement.py`: ownership, what a settlement closes, its readers and the held gates."""
from copy import deepcopy
import importlib.util
import io
import json
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sidebar_support import CLEANUP, DISPATCHER, LEAD, LOCAL, ROOT, TASK, WORKER, SidebarFixture
from test_retirement_plan_unit import UnitFixture

from communication import (
    continuation, drift, group_commands, group_receipts, group_store, reconcile, settlement, store,
    transport,
)
from policy import stop_debt
from retirement import admission, facts, gitfacts, ledger, phases, plan, settled
from sidebar import archive, records
from standing import group_engine

HEAD, PR, REQUEST = "a" * 40, "https://github.com/sample/repo/pull/7", "request-1"


class Ownership(unittest.TestCase):
    GROUP = {"commands": {"mine": {"taskId": TASK}, "other": {"taskId": "other"}, "none": {}}}

    def test_an_item_belongs_to_its_task_or_to_that_of_its_command(self):
        cases = [({"taskId": TASK}, TASK), ({"commandId": "mine"}, TASK), ({"taskId": TASK, "commandId": "mine"}, TASK),
                 ({"taskId": TASK, "commandId": "other"}, None), ({"taskId": TASK, "commandId": "none"}, TASK),
                 ({"taskId": TASK, "commandId": "gone"}, TASK), ({"commandId": "none"}, None),
                 ({"commandId": "gone"}, None), ({}, None)]
        for item, expected in cases:
            with self.subTest(item):
                self.assertEqual(settlement.owner(self.GROUP, item), expected)
        self.assertEqual(settlement.owner({}, {"taskId": TASK, "commandId": "gone"}), TASK)


class ReceiptState(unittest.TestCase):
    DATA = {"receiptId": "pub-1", "kind": "pr.published", "taskId": TASK, "prUrl": PR, "head": HEAD,
            "request": REQUEST, "payloadDigest": "d", "recordedAt": "then"}

    def entry(self, data=None, **fields):
        return {"supersededReceipts": [{"receiptId": "pub-1",
                                        "contentDigest": continuation.canonical_payload_digest(data or self.DATA), **fields}]}

    def test_id_and_whole_content_must_match(self):
        def state(entry, **fields):
            return settlement.receipt_state(entry, {**self.DATA, **fields}, {})
        for entry in (None, {}, {"supersededReceipts": None}, {"supersededReceipts": ["pub-1", {}]},
                      self.entry(receiptId="pub-2"), self.entry(contentDigest=None)):
            self.assertEqual(state(entry), "actionable")
        self.assertEqual(state(self.entry()), "superseded_stale")
        self.assertEqual(state(self.entry(), recordedAt="later"), "superseded_stale")
        for change in ({"head": "b" * 40}, {"stage": 3}, {"payloadDigest": "e"}):
            self.assertEqual(state(self.entry(), **change), "actionable")
        two = {"supersededReceipts": [*self.entry()["supersededReceipts"],
                                      *self.entry({**self.DATA, "stage": 3})["supersededReceipts"]]}
        self.assertEqual([state(two), state(two, stage=3), state(two, stage=2)],
                         ["superseded_stale", "superseded_stale", "actionable"])

    def test_the_flow_record_decides_first(self):
        settled = {"settledPublications": [{"receiptId": "pub-1"}]}
        self.assertEqual(settlement.receipt_state(self.entry(), self.DATA, settled), "consumed")
        self.assertEqual(settlement.receipt_state({}, self.DATA, {"command": {"request": "another"}}), "superseded_stale")
        self.assertEqual(settlement.receipt_state({}, self.DATA, {}, current_head="b" * 40), "superseded_stale")

    def test_a_receipt_without_an_id_uses_its_file_name(self):
        data = {key: value for key, value in self.DATA.items() if key != "receiptId"}
        self.assertEqual(settlement.receipt_state(self.entry(data), data, {}, receipt_id="pub-1"), "superseded_stale")
        self.assertEqual(settlement.receipt_state(self.entry(data), data, {}, receipt_id="pub-2"), "actionable")

    def test_the_group_record_check_knows_the_new_list(self):
        def check(rows):
            group = {"version": 1, "groupId": "g", "groupScopeId": "group-g", "targetRef": "refs/heads/main",
                     "leadThreadId": "lead", "project": "p", "epoch": 1, "tasks": {TASK: {"supersededReceipts": rows}}}
            records._check_group(group, group_path)
        group_path = group_store.group_path(ROOT, "refs/heads/main")
        check(self.entry()["supersededReceipts"])
        check([])
        for damaged in (None, {}, ["pub-1"], [{}], [{"receiptId": "pub-1"}], [{"receiptId": 7, "contentDigest": "d"}]):
            with self.assertRaises(ValueError):
                check(damaged)


class SettlementFixture(SidebarFixture):
    def setUp(self):
        super().setUp()
        self.gid = self.bootstrap()

    def group(self):
        return group_store.find_group(self.repo, group_id=self.gid)

    def edit(self, change):
        with group_store.group_transaction(self.repo, "refs/heads/main") as group:
            change(group)

    def edit_flow(self, change, task=TASK):
        with store.transaction(self.repo, f"group-{self.gid}", task) as record:
            change(record)

    def hold(self, name, op="task.steer", *, task=TASK, claimed=1, **fields):
        self.submit(self.gid, name, op, task=task, **{**({"summary": "Do this"} if op == "task.steer" else {}), **fields})
        self.edit(lambda group: group["commands"][name].update(status="held", claimedEpoch=claimed, holdReasons=["wait"]))

    def ask(self, name, *, task=TASK, **fields):
        self.edit(lambda group: (
            group.setdefault("decisions", {}).update({name: {
                "decisionId": name, "status": "open", "notificationId": f"n-{name}", "taskId": task, **fields}}),
            group["outbox"].append({
                "outboxId": f"ob-{name}", "kind": "notification.deliver", "acked": False, "epoch": 1,
                "frozenPayload": {"decisionId": name}})))

    def publish(self, name, *, task=TASK, **fields):
        path = continuation.pub_receipt_path(self.repo, self.gid, task, name)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = {"version": 2, "kind": "pr.published", "receiptId": path.stem, "groupId": self.gid, "taskId": task,
                "prUrl": PR, "head": HEAD, "request": REQUEST, "payloadDigest": "f" * 64, "recordedAt": "then", **fields}
        group_store.atomic_write_json(path, data)
        return path.stem

    def actionable(self):
        """The publications of the task that somebody still has to read."""
        entry, record = self.group()["tasks"][TASK], settlement.flow_record(self.repo, self.group(), TASK) or {}
        rows = drift._scan_group_sidecars_failsoft(self.repo, self.gid)["publications"]
        return [stem for _file, stem, data in rows if settlement.receipt_state(entry, data, record) == "actionable"]

    def outbox(self, **fields):
        return [row.get("state") for row in self.group()["outbox"]
                if all(row.get(key) == value for key, value in fields.items())]


class Settle(SettlementFixture):
    """`settle_cleanup --confirm-organized` closes the leftovers in the same write."""

    def begin(self, **fields):
        self.run_id = self.begin_cleanup(self.gid, **fields)

    def settle(self):
        return self.settle_cleanup(self.gid, self.run_id, confirm=True)

    def leftovers(self):
        self.hold("held", claimed=0)
        self.hold("foreign", task="other")
        self.submit(self.gid, "queued", "task.steer", summary="Later")
        self.ask("mine")
        self.ask("other", task="other")
        self.ask("by-command", task=None, commandId="held")
        self.ask("unclear", commandId="foreign")
        self.edit(lambda group: group["decisions"].update(answered={"decisionId": "answered", "status": "resolved",
                                                                    "taskId": TASK}))
        return self.publish("1"), self.publish("2", head="b" * 40), self.publish("3", task="other")

    def test_everything_of_the_task_is_closed_and_nothing_else(self):
        for local_v2 in (False, True):
            with self.subTest(local_v2=local_v2):
                if local_v2:
                    self.setUp()
                self.begin(local_v2=local_v2)
                first, second, foreign = self.leftovers()
                before = self.group()
                result = self.settle()
                self.assertEqual((result["action"], result["closed"]), ("settled", {
                    "commands": ["held"], "decisions": ["by-command", "mine"], "receipts": sorted([first, second])}))
                self.assertEqual(result["deferred"], {"commands": [], "decisions": [], "receipts": []})
                group = self.group()
                at = group["tasks"][TASK]["cleanupIntent"]["settledAt"]
                self.assertEqual(group["commands"]["held"], {
                    **before["commands"]["held"], "status": "rejected", "rejectedReason": "superseded_by_settlement",
                    "rejectedAt": at, "supersededByCommandId": CLEANUP, "supersededFromStatus": "held"})
                for name in ("foreign", "queued", CLEANUP):
                    self.assertEqual(group["commands"][name], before["commands"][name])
                for name in ("mine", "by-command"):
                    self.assertEqual(group["decisions"][name], {
                        **before["decisions"][name], "status": "superseded", "resolvedAt": at,
                        "resolutionReason": "task-settled", "resolvedByCommandId": CLEANUP})
                for name in ("other", "unclear", "answered"):
                    self.assertEqual(group["decisions"][name], before["decisions"][name])
                rows = group["tasks"][TASK]["supersededReceipts"]
                self.assertEqual([(row["receiptId"], set(row)) for row in rows], [(name, {
                    "receiptId", "contentDigest", "kind", "reason", "supersededByCommandId", "supersededAt"})
                    for name in sorted([first, second])])
                self.assertEqual({(row["kind"], row["reason"], row["supersededByCommandId"], row["supersededAt"])
                                  for row in rows}, {("pr.published", "task-settled", CLEANUP, at)})
                self.assertEqual(self.outbox(commandId="held"), ["superseded"])
                self.assertEqual([self.outbox(outboxId=f"ob-{name}") for name in ("mine", "by-command", "other", "unclear")],
                                 [["superseded"], ["superseded"], [None], [None]])
                self.assertEqual(self.outbox(commandId="foreign"), self.outbox(commandId="queued"))
                self.assertEqual(self.actionable(), [foreign])

    def test_a_replay_changes_nothing(self):
        self.begin()
        self.settle()
        self.leftovers()
        before = self.group()
        self.assertEqual(self.settle(), {"action": "already_settled", "organizeRequired": False, "workerThreadId": WORKER})
        self.assertEqual(self.group(), before)

    def test_only_the_confirmed_settlement_closes(self):
        self.begin()
        self.hold("held")
        self.assertEqual(self.settle_cleanup(self.gid, self.run_id)["action"], "organize_once")
        self.assertEqual(self.group()["commands"]["held"]["status"], "held")

    def test_a_held_settling_command_stays(self):
        self.begin()
        self.edit(lambda group: group["commands"][CLEANUP].update(status="held"))
        self.assertEqual(self.settle()["closed"]["commands"], [])
        self.assertEqual(self.group()["commands"][CLEANUP]["status"], "held")

    def test_a_damaged_or_changed_publication_stays_actionable(self):
        self.begin()
        name = self.publish("1")
        damaged = self.publish("2", prUrl="no url")
        self.assertEqual(self.settle()["closed"]["receipts"], [name])
        self.assertEqual(self.actionable(), [])
        self.publish("1", stage=3)
        self.assertEqual(self.actionable(), [name])
        errors = drift._scan_group_sidecars_failsoft(self.repo, self.gid)["errors"]
        self.assertEqual([row["file"] for row in errors], [f"{damaged}.json"])

    def test_a_check_for_a_closed_publication_ends_with_it(self):
        self.begin(local_v2=True)
        name = self.publish("1")
        check = {"state": "waiting", "receiptId": name, "runId": "run"}
        self.edit(lambda group: group["tasks"][TASK].update(pendingContinuationCheck=check))
        self.settle()
        task = self.group()["tasks"][TASK]
        self.assertNotIn("pendingContinuationCheck", task)
        self.assertEqual([row["continuationCheck"] for row in task["supersededReceipts"]], [check])

    def test_a_check_for_another_receipt_stays(self):
        self.begin(local_v2=True)
        self.publish("1")
        check = {"state": "waiting", "receiptId": f"cont-{self.gid}-1", "runId": "run"}
        self.edit(lambda group: group["tasks"][TASK].update(pendingContinuationCheck=check))
        self.settle()
        task = self.group()["tasks"][TASK]
        self.assertEqual(task["pendingContinuationCheck"], check)
        self.assertNotIn("continuationCheck", task["supersededReceipts"][0])

    def convergence(self, **fields):
        self.edit_flow(lambda record: record.update(pendingGroupConvergence={"convergenceId": "conv", **fields}))

    def test_an_unfinished_convergence_keeps_its_items(self):
        self.begin(local_v2=True)
        for name in ("confirm", "answer", "free"):
            self.hold(name, "task.steer")
        self.edit(lambda group: (group["commands"]["confirm"].update(op="reconcile.confirm"),
                                 group["commands"]["answer"].update(op="task.resolve", decisionId="pause")))
        for name in ("pause", "gate", "worker", "new", "loose"):
            self.ask(name)
        kept, free = self.publish("1"), self.publish("2")
        self.convergence(receiptId=kept, confirmSettlement={
            "confirmCommandId": "confirm", "confirmDecisionId": "gate", "supersededWorkerDecisionId": "worker"},
            groupActions={"closeDecisions": [{"decisionId": "pause", "action": "superseded"}],
                          "notification": {"decisionId": "new"}})
        result = self.settle()
        self.assertEqual(result["closed"], {"commands": ["free"], "decisions": ["loose"], "receipts": [free]})
        self.assertEqual(result["deferred"], {"commands": ["answer", "confirm"],
                                              "decisions": ["gate", "new", "pause", "worker"], "receipts": [kept]})
        self.assertEqual(self.actionable(), [kept])

    def test_a_damaged_flow_record_closes_nothing(self):
        path = None
        for damage in ("{", "[]", "{}", '{"version": 2}', None):
            with self.subTest(damage):
                self.setUp()
                self.begin(local_v2=True)
                name = self.publish("1")
                self.hold("held")
                self.ask("mine")
                path = next((self.repo / ".git/t3-flow-v1").glob("*.json"))
                if damage is None:
                    self.convergence(groupActions="damaged")
                else:
                    path.write_text(damage)
                before = path.read_bytes()
                result = self.settle()
                self.assertEqual((result["action"], result["closed"], result["deferred"]), (
                    "settled", {"commands": [], "decisions": [], "receipts": []},
                    {"commands": ["held"], "decisions": ["mine"], "receipts": [name]}))
                group = self.group()
                self.assertEqual((group["commands"]["held"]["status"], group["decisions"]["mine"]["status"],
                                  group["tasks"][TASK]["status"]), ("held", "open", "settled"))
                self.assertEqual(path.read_bytes(), before)

    def test_without_a_flow_record_nothing_is_kept(self):
        self.begin(local_v2=True)
        directory = self.repo / ".git/t3-flow-v1"
        for path in directory.iterdir():
            path.unlink()
        directory.rmdir()
        self.hold("held")
        self.assertEqual(self.settle()["closed"]["commands"], ["held"])
        self.assertFalse(directory.exists())

    def test_a_record_without_its_lock_file_is_read(self):
        self.begin(local_v2=True)
        self.hold("held")
        self.hold("confirm")
        self.convergence(confirmSettlement={"confirmCommandId": "confirm"})
        lock = next((self.repo / ".git/t3-flow-v1").glob("*.json")).with_suffix(".lock")
        lock.unlink()
        result = self.settle()
        self.assertEqual((result["closed"]["commands"], result["deferred"]["commands"]), (["held"], ["confirm"]))
        self.assertFalse(lock.exists())

    def test_a_busy_flow_record_changes_nothing_and_can_be_repeated(self):
        self.begin(local_v2=True)
        self.hold("held")
        lock = next((self.repo / ".git/t3-flow-v1").glob("*.json")).with_suffix(".lock")
        before = self.group()
        with self.hold_locks([lock]):
            command = ["python3", "-B", ROOT / "scripts/t3-flow.py", "group", "settle-cleanup", "--group", self.gid,
                       "--command", CLEANUP, "--task", TASK, "--dispatcher", DISPATCHER, "--epoch", 1, "--run",
                       self.run_id, "--status", "completed", "--idle", "--confirm-organized"]
            failed = subprocess.run(list(map(str, command)), cwd=self.repo, text=True, capture_output=True, timeout=20)
            self.assertEqual((failed.returncode, failed.stderr.strip()),
                             (1, "t3-flow: dispatch busy, reconcile after the active operation"))
            with self.assertRaisesRegex(store.Busy, "dispatch busy"):
                group_receipts.settle_cleanup(
                    self.repo, group_id=self.gid, command_id=CLEANUP, task_id=TASK, dispatcher_thread=DISPATCHER,
                    epoch=1, run_id=self.run_id, run_status="completed", run_idle=True, confirm_organized=True)
        self.assertEqual(self.group(), before)
        self.assertEqual(self.settle()["closed"]["commands"], ["held"])


class Readers(SettlementFixture):
    """Every reader of publications treats a closed one as finished."""

    def setUp(self):
        super().setUp()
        self.launch_v2_record(self.gid, event="task.completed")
        self.name = self.publish("1")

    def close(self):
        def change(group):
            settlement._close_receipts(group["tasks"][TASK], {self.name: [self.data()]}, CLEANUP, "now")
        self.edit(change)

    def data(self):
        return group_store.read_private_json(group_store.receipts_dir(self.repo) / f"{self.name}.json")

    def codes(self):
        found = drift.compute_group_drift(self.repo, self.group())["taskDrifts"][TASK]["drifts"]
        return {row["code"] for row in found} & {"unconsumed_publication_receipt", "worker_wake_unacked"}

    def test_drift_candidates_and_stop_debt(self):
        def seen():
            candidates = reconcile.list_candidates(self.repo, group_id=self.gid)["candidates"]
            debt = stop_debt._eval_worker_wake_unacked(self.repo, self.group(), {"taskId": TASK, "threadId": WORKER})
            return self.codes(), [row["receiptId"] for row in candidates], bool(debt)
        self.assertEqual(seen(), ({"unconsumed_publication_receipt", "worker_wake_unacked"}, [self.name], True))
        self.close()
        self.assertEqual(seen(), (set(), [], False))
        self.publish("1", stage=3)
        self.assertEqual(seen(), ({"unconsumed_publication_receipt", "worker_wake_unacked"}, [self.name], True))

    def reconcile(self):
        return reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id=TASK, dispatcher_thread=DISPATCHER, epoch=1, receipt_id=self.name,
            run_observation={"runId": "run-1"})

    def test_a_late_wake_reconciles_nothing(self):
        self.close()
        path = store._record_path(self.repo / ".git/t3-flow-v1", f"group-{self.gid}", TASK)
        before = self.group(), path.read_bytes()
        expected = {"action": "duplicate", "kind": "superseded_by_settlement", "receiptId": self.name, "outbox": None}
        self.assertEqual(self.reconcile(), expected)
        # The settlement can also end between the first look and the group lock.
        real, stale = reconcile.find_group, deepcopy(self.group())
        del stale["tasks"][TASK]["supersededReceipts"]
        with patch.object(reconcile, "find_group", return_value=stale), \
                patch.object(reconcile, "_check_pub_gate1_local"):
            self.assertEqual(self.reconcile(), expected)
        self.assertIs(reconcile.find_group, real)
        self.assertEqual((self.group(), path.read_bytes()), before)

    def test_a_changed_publication_is_reconciled_as_before(self):
        self.close()
        self.publish("1", stage=3)
        with patch.object(reconcile, "_check_pub_gate1_local", side_effect=ValueError("gate 1")), \
                self.assertRaisesRegex(ValueError, "gate 1"):
            self.reconcile()

    def test_no_delivery_wakes_anybody_for_a_closed_publication(self):
        spec = importlib.util.spec_from_file_location("t3_flow", ROOT / "scripts/t3-flow.py")
        flow = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(flow)

        def deliver(replayed):
            answer = {"receiptId": self.name, "payloadDigest": "f" * 64, "replayed": replayed,
                      "receiptState": "actionable", "record": self.data()}
            with patch.object(transport, "deliver_worker_wake", return_value={"status": "sent"}) as wake, \
                    patch("sys.stderr", io.StringIO()) as output:
                flow._emit_worker_delivery_meta(self.repo, group_id=self.gid, task_id=TASK, res=answer,
                                                wake_kind="publication", args=SimpleNamespace(deliver=True))
            meta = json.loads(output.getvalue().partition("=")[2])
            return wake.call_count, meta["receiptState"], meta["delivery"].get("reason")
        # The settlement can also end between the write of a new receipt and its first delivery.
        for state, expected in ((lambda: None, (1, "actionable", None)),
                                (self.close, (0, "superseded_stale", "receipt_superseded_stale")),
                                (lambda: self.publish("1", stage=3), (1, "actionable", None))):
            state()
            for replayed in (True, False):
                with self.subTest(replayed=replayed, expected=expected):
                    self.assertEqual(deliver(replayed), expected)


class HeldGates(SettlementFixture):
    """Nobody carries a held command of a settled task forward, and the Dispatcher can always reject it."""
    TEXT = "command_of_settled_task"

    def setUp(self):
        super().setUp()
        self.launch_record(self.gid, status="completed")
        self.edit(lambda group: group["tasks"][TASK].update(cleanupIntent={"commandId": CLEANUP, "taskId": TASK,
                                                                           "settled": True}))

    def refused(self, call, *args, **fields):
        before = self.group()
        with self.assertRaisesRegex(ValueError, self.TEXT):
            call(self.repo, group_id=self.gid, dispatcher_thread=DISPATCHER, epoch=1, *args, **fields)
        self.assertEqual(self.group(), before)

    def test_the_dispatcher_leaves_a_hold_to_its_confirmation(self):
        # A rejection during a confirmed retirement is a foreign command change, which voids the confirmation.
        step = next(line for line in (ROOT / "skills/t3-branch-dispatcher/SKILL.md").read_text().splitlines()
                    if "A `held` command of a task whose cleanup is settled" in line)
        self.assertIn("Leave it as it is", step)
        self.assertIn("only when the Main Window asks for that or `freeze-cleanup` names it", step)

    def test_only_the_settled_cleanup_decides(self):
        group = {"tasks": {TASK: {"status": "running", "cleanupIntent": {"commandId": "settle", "settled": True}}}}

        def held(change=(), **fields):
            return group_store.is_settled_hold({**group, **dict(change)}, {
                "commandId": "c", "taskId": TASK, "status": "held", **fields})
        self.assertTrue(held())
        self.assertTrue(held(claimedEpoch=9, heldAt="later"))
        for fields in ({"status": "claimed"}, {"status": "queued"}, {"status": "rejected"}, {"commandId": "settle"},
                       {"taskId": "other"}, {"taskId": None}):
            self.assertFalse(held(**fields), fields)
        for task in ({}, {"status": "settled"}, {"cleanupIntent": None}, {"cleanupIntent": {"settled": False}},
                     {"cleanupIntent": {"settled": "yes"}}):
            self.assertFalse(held({"tasks": {TASK: task}}), task)

    def test_claim(self):
        self.hold("held", claimed=0)
        self.submit(self.gid, "new", "task.steer", summary="Later")
        self.edit(lambda group: group["outbox"].append({"outboxId": "r", "kind": "dispatcher.refresh", "epoch": 1,
                                                        "refreshSeq": 1, "state": "pending", "acked": False}))
        self.refused(group_commands.claim, command_id="held", claim_refresh_seq=1)
        found = group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread=DISPATCHER, epoch=1)
        self.assertEqual([row["commandId"] for row in found["claimed"]], ["new"])
        self.assertIn("held", [row["commandId"] for row in found["openCommands"]])
        self.assertEqual(self.group()["commands"]["held"]["claimedEpoch"], 0)

    def test_authorize(self):
        self.hold("held")
        with self.assertRaisesRegex(ValueError, self.TEXT):
            group_store.authorize_command(self.repo, self.group(), self.gid, "held", allowed_ops=("task.steer",),
                                          dispatcher_thread=DISPATCHER, epoch=1)
        self.edit(lambda group: group["commands"]["held"].update(status="claimed"))
        group_store.authorize_command(self.repo, self.group(), self.gid, "held", allowed_ops=("task.steer",),
                                      dispatcher_thread=DISPATCHER, epoch=1)

    def test_both_permits(self):
        self.hold("held")
        for fields in ({"authSource": "autonomous-policy", "permitCommittedAt": "then", "permitEpoch": 1},
                       {"authBasis": "standing-rule"},
                       {"authBasis": "standing-rule", "standingPermit": {"committedAt": "then", "epoch": 1}}):
            self.edit(lambda group, row=fields: group["commands"]["held"].update(row))
            self.refused(group_commands.permit, command_id="held")
            self.assertFalse(group_store.autonomous_group_paths(self.repo, self.gid, "refs/heads/main")[1].parent.exists())
        # The same check holds under the lock, also for the answer that a permit already has.
        existing = self.group()
        with self.assertRaisesRegex(ValueError, self.TEXT):
            group_engine.permit(self.repo, existing, command_id="held", dispatcher_thread=DISPATCHER, epoch=1)

    def test_verify_merge(self):
        self.hold("merge", "pr.merge", expectedHeadSha=HEAD, prNumber=7, prUrl=PR)
        before = self.group()
        for observation in ({}, {"prNumber": 7, "prUrl": PR, "prState": "merged", "mergedHeadSha": HEAD, "baseRef": "main"}):
            result = group_commands.verify_merge_gate(self.repo, group_id=self.gid, command_id="merge", epoch=1,
                                                      dispatcher_thread=DISPATCHER, pr_observation=observation)
            self.assertEqual(result, {"allowed": False, "action": "hold", "reasons": [self.TEXT], "expectedHeadSha": HEAD,
                                      "decisionAuditId": before["commands"]["merge"].get("decisionAuditId")})
        self.assertEqual(self.group(), before)

    def test_complete_only_rejects(self):
        self.hold("held", claimed=0)
        for status in ("completed", "dispatched", "held", "reconcile_required"):
            self.refused(group_commands.complete, command_id="held", status=status)
        result = group_commands.complete(self.repo, group_id=self.gid, command_id="held", dispatcher_thread=DISPATCHER,
                                         epoch=1, status="rejected")
        self.assertEqual(result["command"]["status"], "rejected")
        self.hold("free", task="other", claimed=0)
        with self.assertRaisesRegex(ValueError, "re-claim command"):
            group_commands.complete(self.repo, group_id=self.gid, command_id="free", dispatcher_thread=DISPATCHER,
                                    epoch=1, status="rejected")

    def freeze_again(self):
        return group_receipts.freeze_cleanup_intent(
            self.repo, group_id=self.gid, command_id="again", task_id=TASK, worker_thread=WORKER, epoch=1,
            expected_worktree=str(self.worktree), dispatcher_thread=DISPATCHER)

    def prepare_again(self):
        self.submit(self.gid, "again", "task.settle", workerThreadId=WORKER,
                    payload={"worktreePath": str(self.worktree)})
        self.claim(self.gid, "again")

    def test_a_settled_cleanup_is_not_replaced_while_it_holds_a_command(self):
        self.hold("held")
        self.prepare_again()
        before = self.group()
        with self.assertRaisesRegex(ValueError, f"{self.TEXT}.*reject held with"):
            self.freeze_again()
        self.assertEqual(self.group(), before)
        group_commands.complete(self.repo, group_id=self.gid, command_id="held", dispatcher_thread=DISPATCHER, epoch=1,
                                status="rejected")
        self.assertTrue(self.freeze_again()["frozen"])

    def test_the_refusal_names_the_convergence_of_a_hold(self):
        self.flow_record(f"group-{self.gid}", gid=self.gid)
        self.edit(lambda group: group["tasks"][TASK].update(transportMode="local-v2"))
        self.hold("confirm")
        self.hold("held")
        self.edit_flow(lambda record: record.update(pendingGroupConvergence={
            "convergenceId": "conv-7", "confirmSettlement": {"confirmCommandId": "confirm"}}))
        with self.assertRaises(ValueError) as raised:
            settlement.check_replaceable(self.repo, self.group(), TASK)
        text = str(raised.exception)
        self.assertIn("reject held with", text)
        self.assertIn("finish the convergence conv-7 of confirm with group reconcile --resume-convergence", text)
        self.assertNotIn("reject confirm", text)


class Reaching(unittest.TestCase):
    """Which open items name a Worker, and whether they belong to one of its own tasks."""
    KEY, OTHER = (LOCAL, WORKER), (LOCAL, "worker-2")

    def repository(self, commands=(), decisions=(), envelopes=()):
        group = {"groupId": "g", "commands": dict(commands), "decisions": dict(decisions)}
        uses = [SimpleNamespace(group=group, task_id=task, threads={key}, bindings={key})
                for task, key in ((TASK, self.KEY), ("other", self.OTHER))]
        return SimpleNamespace(groups=[group], uses=uses, machine_names=set(), envelopes={
            ("g", name): {"command": {}, "payload": {"note": thread}} for name, thread in envelopes})

    def reach(self, repository, key=KEY, **fields):
        return [(row.code, row.item_id, row.task_id, row.own) for row in archive.reaching(repository, key, **fields)]

    def test_commands(self):
        def command(task, status="held"):
            return {"taskId": task, "status": status}
        found = self.repository({"mine": command(TASK), "queued": command(TASK, "queued"), "done": command(TASK, "completed"),
                                 "theirs": command("other"), "names-me": command("other"), "nobody": command(None)},
                                envelopes=[("names-me", WORKER), ("nobody", WORKER), ("done", WORKER)])
        self.assertEqual(self.reach(found), [
            ("open_command", "mine", TASK, True), ("open_command", "names-me", "other", False),
            ("open_command", "nobody", None, False), ("open_command", "queued", TASK, True)])
        self.assertNotIn("mine", [row[1] for row in self.reach(found, exempt=("g", "mine"))])
        self.assertEqual([row[1] for row in self.reach(found, self.OTHER)], ["names-me", "theirs"])

    def test_decisions(self):
        commands = {"mine": {"taskId": TASK, "status": "completed"}, "theirs": {"taskId": "other", "status": "completed"}}
        found = self.repository(commands, {
            "by-task": {"status": "open", "taskId": TASK}, "by-command": {"status": "open", "commandId": "mine"},
            "closed": {"status": "superseded", "taskId": TASK}, "theirs": {"status": "open", "taskId": "other"},
            "both": {"status": "open", "taskId": TASK, "commandId": "theirs"}, "nobody": {"status": "open"}})
        # Two tasks claim the last one, so it belongs to neither and still reaches the Workers of both.
        self.assertEqual(self.reach(found), [("open_decision", "both", None, False), ("open_decision", "by-command", TASK, True),
                                             ("open_decision", "by-task", TASK, True)])
        self.assertEqual(self.reach(found, self.OTHER), [("open_decision", "both", None, False),
                                                         ("open_decision", "theirs", "other", True)])


class LeftoverFixture(UnitFixture):
    """One group whose task is cleaned up and settled before its leftovers appear, as an older version left them."""

    def setUp(self):
        super().setUp()
        self.gid = self.unit()
        self.path = self.member(self.gid)
        self.settle(self.path)

    def settle(self, path, *, task=TASK, worker=WORKER):
        self.submit(self.gid, f"settle-{task}", "task.settle", task=task, workerThreadId=worker, payload={
            "worktreePath": str(path), "inputDigest": gitfacts.check_inputs(path, "0" * 64)["digest"]})
        self.dispatch(self.gid)

    def hold(self, name, *, task=TASK, status="held", **fields):
        self.submit(self.gid, name, "task.steer", task=task, summary="Do this", **fields)
        self.edit(self.gid, lambda group: group["commands"][name].update(status=status))

    def ask(self, name, *, task=TASK, **fields):
        self.edit(self.gid, lambda group: group.setdefault("decisions", {}).update({name: {
            "decisionId": name, "status": "open", "notificationId": f"n-{name}", "taskId": task, **fields}}))

    def open_unit(self):
        gitfacts.isolate_environment()
        return admission.load_unit(facts.Local(self.repo, LEAD), self.evidence(), "preflight", None)

    def named(self, code, name):
        return f"{code}:{self.gid}/{name}"


class Qualification(LeftoverFixture):
    def qualifies(self, task=TASK):
        unit = self.open_unit()
        return settled.qualifies(unit, unit.scope.groups[0], task)

    def test_only_a_settled_and_cleaned_task_without_unfinished_work(self):
        self.assertTrue(self.qualifies())
        self.assertFalse(self.qualifies("unknown"))
        cases = {
            "status": lambda task: task.update(status="completed"), "closed": lambda task: task.update(status="closed"),
            "unsettled": lambda task: task["cleanupIntent"].update(settled=False),
            "truthy": lambda task: task["cleanupIntent"].update(settled=1),
            "no run": lambda task: task["cleanupIntent"].pop("cleanupRunId"),
            "other binding": lambda task: task["cleanupIntent"].update(workerThreadId="another"),
            "recheck": lambda task: task.update(awaitingRemoteRecheck=True),
            "check": lambda task: task.update(pendingContinuationCheck={"state": "waiting", "receiptId": "cont-1"})}
        original = self.record(self.gid)
        for name, change in cases.items():
            with self.subTest(name):
                self.edit(self.gid, lambda group: change(group["tasks"][TASK]))
                self.assertFalse(self.qualifies())
            self.edit(self.gid, lambda group: group.update(deepcopy(original)))

    def test_an_unfinished_convergence_does_not_qualify(self):
        self.flow_record(f"group-{self.gid}", gid=self.gid, event="task.completed")
        self.edit(self.gid, lambda group: group["tasks"][TASK].update(transportMode="local-v2"))
        self.assertTrue(self.qualifies())
        self.edit_flow(f"group-{self.gid}", TASK, pendingGroupConvergence={"convergenceId": "conv"})
        self.assertFalse(self.qualifies())

    def test_work_after_the_cleanup_does_not_qualify(self):
        self.host.message(WORKER, "More work")
        self.host.finish(WORKER)
        self.assertFalse(self.qualifies())


class Leftovers(LeftoverFixture):
    """Decisions of the preflight for leftovers, and the Worker that they reach."""

    def test_each_kind_has_one_decision_and_clears_its_worker(self):
        self.hold("held")
        self.ask("pick")
        receipt = self.publication(self.gid, "b" * 40)
        accept = [self.named("open_command", "held"), self.named("open_decision", "pick"),
                  self.named("receipt_unconsumed", receipt)]
        rows = self.rows()
        self.assertEqual({f"{code}:{name}": row["decisions"] for (code, name), row in rows.items()}, {
            accept[0]: ["abandon-at-close"], accept[1]: ["abandon-at-close"], accept[2]: ["acknowledge"],
            f"worker_reached:{WORKER}": ["retain"]})
        plan = self.clean(*accept)
        self.assertEqual([(row["step"], row["subject"]) for row in plan["dryRun"]["actions"]][:2],
                         [("archive-worker", WORKER), ("close-group", self.gid)])
        for missing in accept[:2]:
            with self.subTest(missing=missing):
                left = self.rows(*(name for name in accept if name != missing))
                self.assertEqual({f"{code}:{name}" for code, name in left}, {missing, f"worker_reached:{WORKER}"})

    def test_a_second_task_that_needs_a_cleanup_changes_nothing_for_a_held_command(self):
        self.hold("held")
        self.hold("queued", status="queued")
        self.member(self.gid, task="next", worker="worker-2")
        self.hold("next", task="next")
        rows = self.rows()
        self.assertEqual({name: row["decisions"] for (code, name), row in rows.items() if code == "open_command"}, {
            f"{self.gid}/held": ["abandon-at-close"], f"{self.gid}/next": [], f"{self.gid}/queued": []})

    def test_other_items_of_the_worker_keep_it_reached(self):
        accept = [self.named("open_command", "held")]
        self.hold("held")
        self.assertEqual(self.preflight(*accept)["verdict"], "clean")
        cases = {
            "status": (lambda: self.hold("queued", status="queued"), "open_command", "queued"),
            "envelope": (lambda: self.hold("names-me", task="unbound", workerThreadId=WORKER), "open_command", "names-me"),
            "two tasks": (lambda: (self.hold("theirs", task="unbound", status="completed"),
                                   self.ask("more", commandId="theirs")), "open_decision", "more")}
        original = self.record(self.gid)
        for name, (change, code, item) in cases.items():
            with self.subTest(name):
                change()
                rows = self.rows(*accept, self.named(code, item))
                self.assertIn(("worker_reached", WORKER), rows)
            self.edit(self.gid, lambda group: group.update(deepcopy(original)))

    def test_an_acceptance_that_no_blocker_offers_clears_nothing(self):
        self.hold("held")
        wrong = self.named("closed_group_item", "held")
        rows = self.rows(wrong)
        self.assertEqual(set(rows), {("open_command", f"{self.gid}/held"), ("worker_reached", WORKER),
                                     ("acceptance_invalid", wrong)})

    def test_an_unsettled_task_keeps_its_rules(self):
        self.edit(self.gid, lambda group: group["tasks"][TASK]["cleanupIntent"].pop("cleanupRunId"))
        self.hold("held")
        receipt = self.publication(self.gid, "b" * 40)
        rows = self.rows()
        self.assertEqual(rows["open_command", f"{self.gid}/held"]["decisions"], [])
        self.assertEqual(rows["receipt_unconsumed", f"{self.gid}/{receipt}"]["decisions"], [])

    def test_result_and_continuation_receipts_are_never_offered(self):
        event = {"v": 1, "task": TASK, "request": REQUEST, "stage": 1, "head": HEAD, "evidenceRef": "incident",
                 "event": "blocked", "summary": "Waits"}
        for kind, path in (("result", "result"), ("continuation", "cont")):
            file = group_store.receipts_dir(self.repo) / f"{path}-{self.gid}-x.json"
            group_store.atomic_write_json(file, {"version": 1, "kind": kind, "groupId": self.gid, "taskId": TASK,
                                                 "receiptId": file.stem, "event": event})
        found = {name: row["decisions"] for (code, name), row in self.rows().items() if code == "receipt_unconsumed"}
        self.assertEqual(found, {f"{self.gid}/{path}-{self.gid}-x": [] for path in ("result", "cont")})

    def test_a_closed_group_keeps_its_acknowledgment(self):
        self.hold("held")
        self.hold("queued", status="queued")
        receipt = self.publication(self.gid, "b" * 40)
        self.close(self.gid)
        held, queued, read = (self.named("closed_group_item", "held"), self.named("closed_group_item", "queued"),
                              self.named("receipt_unconsumed", receipt))
        self.assertEqual(set(self.rows(held, queued, read)), {("worker_reached", WORKER)})
        self.edit(self.gid, lambda group: group["commands"]["queued"].update(status="rejected"))
        self.assertEqual(self.preflight(held, read)["verdict"], "clean")

    def test_the_check_before_the_archive(self):
        self.hold("held")
        self.ask("pick")
        names = [self.named("open_command", "held"), self.named("open_decision", "pick")]

        def failures(*accepted):
            unit = self.open_unit()
            return phases.archive_failures(unit, unit.workers[LOCAL, WORKER], accepted)
        self.assertEqual(failures(), ["open_decision", "open_command"])
        self.assertEqual(failures(names[0]), ["open_decision"])
        self.assertEqual(failures(*names), [])
        self.assertEqual(failures(names[0], self.named("open_command", "pick")), ["open_decision"])
        self.hold("late")
        self.assertEqual(failures(*names), ["open_command"])
        self.edit(self.gid, lambda group: group["commands"].pop("late"))
        self.edit(self.gid, lambda group: group["commands"]["held"].update(status="claimed"))
        self.assertEqual(failures(*names), ["open_command"])
        self.edit(self.gid, lambda group: group["commands"]["held"].update(status="held"))
        # The run closes the group after the archive. The accepted names stay the same.
        self.close(self.gid)
        self.assertEqual(failures(*names), [])
        # One ID for a command and a decision is one name in a closed group, and nobody knows which one was shown.
        self.ask("held")
        self.assertEqual(failures(names[1], self.named("closed_group_item", "held")), ["open_decision", "open_command"])
        self.edit(self.gid, lambda group: group["decisions"]["held"].update(status="resolved"))
        self.assertEqual(failures(names[1], self.named("closed_group_item", "held")), [])

    def test_the_confirmed_run_archives_the_worker(self):
        self.hold("held")
        self.ask("pick")
        self.approve(self.named("open_command", "held"), self.named("open_decision", "pick"))
        steps, answer = self.drive()
        self.assertEqual(steps[:2], [("archive-worker", WORKER), ("close-group", self.gid)], answer)
        self.assertEqual(steps[-1][0], "archive-self")
        self.assertEqual(self.next("ok")["state"], "done")


class GroupChanges(unittest.TestCase):
    """What a confirmed run may find changed in a group beside the results of its own commands."""
    BEFORE = {"status": "active", "epoch": 1, "targetRef": "t", "dispatcher": "d", "commands": {}, "decisions": {"old": "open"},
              "tasks": {}, "bindings": {}, "flows": {}, "receipts": {"pub-1": "a"}}
    EXPECTED = {"ours": TASK}

    def changes(self, before=BEFORE, closed=frozenset(), **fields):
        return plan._group_changes(before, {**deepcopy(self.BEFORE), **fields}, self.EXPECTED, closed)

    def test_receipts(self):
        self.assertEqual(self.changes(), [])
        self.assertEqual(self.changes(receipts={}), [])
        self.assertEqual(self.changes(receipts={"pub-1": "b"}), ["receipts"])
        # A new receipt is a blocker of its own, and so is every one for a plan that has not stored them.
        self.assertEqual(self.changes(receipts={"pub-1": "a", "pub-2": "b"}), [])
        old = {key: value for key, value in self.BEFORE.items() if key != "receipts"}
        self.assertEqual(self.changes(old), [])

    def test_only_the_named_decisions_are_left_out(self):
        rows = {"old": "superseded", "new": "superseded"}
        self.assertEqual(self.changes(decisions=rows, closed={"old", "new"}), [])
        self.assertEqual(self.changes(decisions=rows, closed={"old"}), ["decisions"])
        self.assertEqual(self.changes(decisions=rows), ["decisions"])
        self.assertEqual(self.changes(decisions={}, closed={"new"}), ["decisions"])
        self.assertEqual(self.changes(commands={"old": ["task.steer", "rejected"]}, closed={"old"}), ["commands"])

    def test_which_decisions_the_own_settlement_has_closed(self):
        def closed(before=None, intent=None, **fields):
            row = {"taskId": TASK, "status": "superseded", "resolutionReason": "task-settled",
                   "resolvedByCommandId": "ours", **fields}
            group = {"commands": {"ours": {"taskId": TASK}, "other": {"taskId": "other"}}, "decisions": {"pick": row},
                     "tasks": {TASK: {"cleanupIntent": {"commandId": "ours", "settled": True, **(intent or {})}}}}
            return plan._settled_decisions(before or {}, group, self.EXPECTED)
        self.assertEqual(closed(), {"pick"})
        self.assertEqual(closed({"pick": "open"}), {"pick"})
        self.assertEqual(closed(taskId=None, commandId="ours"), {"pick"})
        for case in ({"before": {"pick": "resolved"}}, {"before": {"pick": None}}, {"status": "open"}, {"status": "resolved"},
                     {"resolutionReason": "other"}, {"resolvedByCommandId": "other"}, {"resolvedByCommandId": None},
                     {"taskId": "other"}, {"taskId": None}, {"commandId": "other"}, {"intent": {"commandId": "other"}},
                     {"intent": {"settled": False}}):
            with self.subTest(case):
                self.assertEqual(closed(**case), set())


class ReceiptContent(LeftoverFixture):
    """An acknowledgment covers the content that the user saw."""

    def setUp(self):
        super().setUp()
        self.receipt = self.publication(self.gid, "b" * 40)
        self.name = self.named("receipt_unconsumed", self.receipt)

    def stored(self):
        return ledger.load(self.repo / ".git", LEAD)

    def replace(self, **fields):
        path = group_store.receipts_dir(self.repo) / f"{self.receipt}.json"
        group_store.atomic_write_json(path, {**json.loads(path.read_text()), **fields})

    def halted(self, answer, reason, *changes):
        self.assertEqual((answer["state"], answer["reason"]), ("halt", reason), answer)
        self.assertEqual([(row["subject"], row["field"]) for row in answer["changes"]], list(changes))

    def test_the_ledger_has_the_content_and_not_the_name(self):
        self.ask("pick")
        shown = self.approve(self.name, self.named("open_decision", "pick"))
        self.assertIn(self.name, shown["mustInclude"])
        stored = self.stored()["plan"]
        self.assertEqual(stored["accepted"], [self.named("open_decision", "pick")])
        [content] = stored["facts"]["groups"][self.gid]["receipts"].values()
        path = group_store.receipts_dir(self.repo) / f"{self.receipt}.json"
        self.assertEqual(content, continuation.canonical_payload_digest(json.loads(path.read_text())))
        steps, answer = self.drive()
        self.assertEqual(steps[-1][0], "archive-self", answer)

    def test_a_replaced_receipt_changes_the_plan(self):
        shown = self.clean(self.name)
        self.host.say(shown["code"])
        self.replace(recordedAt="later")
        self.assertEqual(self.clean(self.name)["digest"], shown["digest"])
        self.replace(head="c" * 40)
        self.assertEqual(self.confirm(shown, self.name)["reasons"], ["plan_changed"])

    def test_a_replaced_receipt_voids_the_run(self):
        self.approve(self.name)
        self.replace(head="c" * 40)
        self.halted(self.next(), "confirmation_void", (self.gid, "receipts"))

    def test_a_receipt_that_somebody_reads_is_no_change(self):
        self.approve(self.name)
        (group_store.receipts_dir(self.repo) / f"{self.receipt}.json").unlink()
        self.assertEqual(self.next()["action"]["step"], "archive-worker")

    def test_a_new_receipt_voids_the_run(self):
        self.approve(self.name)
        self.receipt = "pub-" + self.receipt.removeprefix("pub-").replace("a" * 16, "b" * 16)
        path = group_store.receipts_dir(self.repo) / f"{self.receipt}.json"
        group_store.atomic_write_json(path, {"version": 1, "kind": "pr.published", "groupId": self.gid, "taskId": TASK,
                                             "receiptId": path.stem, "prUrl": PR, "head": HEAD})
        self.halted(self.next(), "confirmation_void", (f"{self.gid}/{self.receipt}", "receipt_unconsumed"))

    def test_a_receipt_that_is_replaced_at_the_close_is_late(self):
        self.approve(self.name)
        _steps, answer = self.drive(until="close-group")
        self.replace(head="c" * 40)
        self.assertEqual(self.perform(answer["action"]), "ok")
        self.halted(self.next("ok"), "late_receipt")

    def test_a_reused_slot_compares_the_content_too(self):
        self.approve(self.name)
        _steps, answer = self.drive(until="close-group")
        self.assertEqual(self.perform(answer["action"]), "ok")
        self.bootstrap(lead="lead-2", dispatcher="dispatcher-2", extra=("--takeover",))
        for reason, change in (("slot_reused", {}), ("late_receipt", {"head": "c" * 40})):
            with self.subTest(reason):
                kept = self.stored()
                self.replace(**change)
                self.halted(self.next("ok"), reason)
                ledger.save(self.repo / ".git", LEAD, {**kept, "halt": None}, expected=self.stored()["revision"])

    def test_an_older_run_has_not_accepted_any_content(self):
        self.approve(self.name)
        data = self.stored()
        del data["plan"]["facts"]["groups"][self.gid]["receipts"]
        data["plan"]["accepted"].append(self.name)
        ledger.save(self.repo / ".git", LEAD, data, expected=data["revision"])
        self.halted(self.next(), "confirmation_void", (f"{self.gid}/{self.receipt}", "receipt_unconsumed"))


class QuestionInTheCleanup(LeftoverFixture):
    def start(self):
        """A second task is cleaned by the run. Its Worker asks something during that cleanup."""
        self.member(self.gid, task="next", worker="worker-2")
        self.approve()
        self.before_cleanup = lambda: self.ask("late", task="next")

    def test_the_own_settlement_may_close_it(self):
        self.start()
        steps, answer = self.drive()
        self.assertEqual(steps[-1][0], "archive-self", answer)
        self.assertEqual(self.record(self.gid)["decisions"]["late"]["status"], "superseded")

    def test_an_answer_by_somebody_else_still_voids_the_run(self):
        self.start()
        self.before_cleanup = lambda: self.ask("late", task="next", status="resolved")
        _steps, answer = self.drive()
        self.assertEqual((answer["reason"], answer["changes"]), (
            "confirmation_void", [{"subject": self.gid, "field": "decisions"}]))


if __name__ == "__main__":
    unittest.main()
