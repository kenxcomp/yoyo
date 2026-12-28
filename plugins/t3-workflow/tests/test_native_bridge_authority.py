"""Route authority and settlement confirmation boundaries."""
import json

from native_bridge_support import BridgeCase, OwnerBridge, RetryCase, inventory, isolated_fixture
from retirement_support import RetirementFixture
from settlement_support import SettlementSupport
from sidebar_support import TASK, WORKER


class SettlementCase(SettlementSupport, RetirementFixture, OwnerBridge, BridgeCase):
    def setUp(self):
        super().setUp()
        self.configure_bridge(self.tmp / "native-bridge")
        self.bridge_env["T3_AUTONOMOUS_STATE_DIR"] = str(self.tmp / "autonomous")

    def settle_target(self, gid, task=TASK):
        self.register(self.repo)
        groups = self.get("groups", groupId=gid)["data"]["groups"]
        group, = groups
        return {"repositoryId": group["repositoryId"], "groupId": gid, "taskId": task}

    def settle_prepare(self, target):
        code, _, result = self.action("groups", "settle.prepare", target)
        self.assertEqual(code, 200, result)
        return result["data"]

    def settle_instruction(self, target, confirmation):
        return self.action("groups", "settle.instruction", target, expected=confirmation["expected"],
                           confirmation=confirmation["confirmation"]["id"])


class Cleanup(SettlementCase):
    def test_changed_inputs_after_submit_delete_nothing(self):
        self.connect_owner()
        for change in ("add", "head", "retain"):
            with self.subTest(change=change):
                task, worker_id = f"sample-{change}", f"sample-worker-{change}"
                dispatcher = f"sample-dispatcher-{change}"
                gid = self.unit(lead=f"sample-lead-{change}", dispatcher=dispatcher, extra=("--stream", change))
                worker = self.member(gid, task=task, worker=worker_id, dispatcher=dispatcher,
                                     state=True, v2=True)
                child = self.child(worker, name=f"sample-child-{change}")
                target = self.settle_target(gid, task)
                prepared = self.settle_prepare(target)
                preview = self.bridge_command("settle-preview", "--repo", self.repo, "--group", gid,
                                              "--task", task, outcome="preview")
                self.assertEqual(prepared["preview"]["digest"], preview["digest"])
                result = self.settle_instruction(target, prepared)
                self.assertEqual(result[0], 200, result[2])
                command = "sample-settlement"
                self.submit_command(gid, command, "task.settle", task=task, workerThreadId=worker_id,
                                    payload={"worktreePath": str(worker), "inputDigest": preview["digest"]})
                if change == "add":
                    self.child(worker, name="sample-added")
                elif change == "head":
                    self.commit(child, "later.txt", "Changed since submission\n")
                else:
                    slots = json.loads(self.workflow_file(worker).read_text())["ownership"]["replaySlots"]
                    slot, = slots
                    self.workflow_state("upsert-replay", "--json", json.dumps({**slot, "disposition": "retain"}),
                                        at=worker)
                refs = self.git("show-ref")
                receipt = self.worker_cleanup(worker, preview["digest"])
                self.assertFalse(receipt["gitStatusClean"])
                self.assertEqual(receipt["removedWorktrees"], [])
                self.assertEqual(receipt["deletedBranches"], [])
                self.assertTrue(child.is_dir())
                self.assertEqual(self.git("show-ref"), refs)

    def test_lead_takeover_after_the_preview(self):
        gid = self.unit()
        path = self.member(gid, state=True, v2=True)
        self.connect_owner()
        target = self.settle_target(gid)
        prepared = self.settle_prepare(target)
        self.bootstrap(lead="sample-new-lead", dispatcher=None, extra=("--takeover",))
        before = inventory(path)
        self.assert_http_error(self.settle_instruction(target, prepared), 409, "state_changed")
        self.assertEqual(inventory(path), before)


class Boundary(SettlementCase):
    def setUp(self):
        super().setUp()
        self.clock()

    def test_confirmations_are_bound_and_used_once(self):
        gid = self.unit()
        self.member(gid, state=True, v2=True)
        self.member(gid, task="sample-other-task", worker="sample-other-worker", state=True, v2=True)
        self.connect_owner()
        target = self.settle_target(gid)
        prepared = self.settle_prepare(target)
        other = {**target, "taskId": "sample-other-task"}
        self.settle_prepare(other)  # The substituted target itself must be valid.
        self.assert_http_error(self.settle_instruction(other, prepared), 409, "confirmation_invalid")
        original = self.lease
        second = self.issue("another-consumer")
        self.assertTrue(second["ok"])
        self.lease = second["lease"]
        self.assert_http_error(self.settle_instruction(target, prepared), 409, "confirmation_invalid")
        self.lease = original
        result = self.settle_instruction(target, prepared)
        self.assertEqual(result[0], 200, result[2])
        self.assert_http_error(self.settle_instruction(target, prepared), 409, "confirmation_invalid")
        prepared = self.settle_prepare(target)
        self.jump(30)
        self.assertTrue(self.control("lease.renew", instanceId=self.discovery["instanceId"],
                                     lease=self.lease)["ok"])
        self.jump(61)
        self.assert_http_error(self.settle_instruction(target, prepared), 409, "confirmation_invalid")

        with isolated_fixture(RetryCase) as retry:
            _, session = retry.retry_fixture()
            target = retry.retry_target()
            params = {"kind": "adopt", "sessionId": session["id"], "winnerId": "c1", "keepOthers": True}
            status, _, body = retry.action("retry", "adopt.prepare", target, params)
            self.assertEqual(status, 200, body)
            prepared = body["data"]
            before = retry.store.load()
            for changes in ({"winnerId": "c2"}, {"keepOthers": False}):
                with self.subTest(changes=changes):
                    result = retry.write_action("retry", "adopt.confirm", target, prepared["expected"],
                                                {**params, **changes}, confirmation=prepared["confirmation"]["id"])
                    retry.assert_http_error(result, 409, "confirmation_invalid")
                    self.assertEqual(retry.store.load(), before)
            original = retry.write_action("retry", "adopt.confirm", target, prepared["expected"], params,
                                          confirmation=prepared["confirmation"]["id"])
            self.assertEqual(original[0], 200, original[2])

    def test_no_route_commands_claims_or_merges(self):
        self.start_bridge()
        self.pair()
        repo = self.repo
        self.registered_checkout(repo)
        before = inventory(repo)
        for module, action in (("groups", "command.submit"), ("groups", "task.settle"),
                               ("groups", "merge.approve"), ("hub", "item.claim"),
                               ("hub", "reply.accept")):
            with self.subTest(module=module, action=action):
                self.assert_http_error(self.action(module, action, {}), 400, "invalid_request")
        for path in ("/v1/commands", "/v1/merge", "/v1/git", "/v1/shell"):
            with self.subTest(path=path):
                self.assert_http_error(self.http("POST", path, payload={}), 404, "unknown_route")
        self.assertEqual(inventory(repo), before)
