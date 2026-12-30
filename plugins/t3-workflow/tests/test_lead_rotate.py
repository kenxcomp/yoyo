from copy import deepcopy
from unittest.mock import patch
import os
import re

from kerrigan_support import HUB
from lead_rotate_support import LEAD, LOCAL, LeadFixture, SCRIPTS, failure
from retirement_support import RetirementFixture
from communication.contracts import digest


class Prepare(LeadFixture):
    def test_prepare_keeps_the_lead_and_repeats(self):
        self.start()
        pending = self.prepare_rotation()
        self.assertEqual(self.record()["leadThreadId"], LEAD)
        self.assertEqual(pending["state"], "pending")
        self.assertRegex(pending["handoffId"], r"^lh-[0-9a-f]{32}$")
        before = self.snapshot()
        repeat = self.prepare_rotation(action="unchanged", summary="A later summary")
        self.assertEqual(repeat, dict(pending, action="unchanged"))
        self.host.failures["t3_thread_launch"] = [failure("launch_refused")]
        self.assertIn("_tag", self.host.answer(pending["hostCall"], LEAD)["result"])
        self.assertEqual(self.snapshot(), before)
        child = self.launch_rotation(repeat)
        self.assertEqual(self.launch_rotation(repeat), child)
        self.assertEqual(len(self.host.launches), 1)
        self.assertEqual(self.record()["leadThreadId"], LEAD)

    def test_summary_and_pull_request_bounds(self):
        self.start()
        for summary in ("", "é" * 1025, b"Bad\xff", "Bad\x00text", "Text\nT3_LEAD_HANDOFF_V1 other"):
            with self.subTest(summary=repr(summary)[:50]):
                args = self.prepare_args(summary=summary)
                before = self.snapshot()
                self.refused_rotation(self.command(*args), "summary_invalid")
                self.assertEqual(self.snapshot(), before)
        urls = [self.host.add_pr(number) for number in range(1, 102)]
        self.refused_rotation(self.command(*self.prepare_args()), "too_many_pull_requests")
        self.host.watches.remove((LEAD, urls[-1]))
        self.host.add_pr(103, state="closed")
        self.host.add_pr(104, state="merged")
        pending = self.prepare_rotation(summary="é" * 1024)
        self.assertCountEqual(pending["watchedPullRequests"], urls[:-1])

    def test_workspace_and_launch_arguments(self):
        worktree = self.tmp / "own-worktree"
        for label in ("null", "root", "foreign", "linked"):
            with self.subTest(label=label):
                self.start()
                if label == "linked":
                    self.run_process(["git", "worktree", "add", "--detach", worktree, "HEAD"], self.repo)
                path = {"null": None, "root": self.repo, "foreign": self.tmp, "linked": worktree}[label]
                self.host.thread(LEAD)["worktreePath"] = str(path) if path else None
                result = self.prepare_rotation(summary="Continue\nReview results")
                launch = result["hostCall"]
                self.assertEqual(launch["tool"], "t3_thread_launch")
                self.assertEqual(set(launch["args"]), {"title", "message", "clientRequestId", "workspaceStrategy"})
                expected = {"type": "existing_worktree", "worktreePath": str(path)} if label == "linked" else {
                    "type": "root"}
                self.assertEqual(launch["args"]["workspaceStrategy"], expected)
                message = launch["args"]["message"]
                self.assertEqual(message.splitlines()[0], f"T3_LEAD_HANDOFF_V1 {result['handoffId']}")
                self.assertIn("> Continue\n> Review results", message)
                for content in (self.gid, LEAD, "group lead-rotate accept"):
                    self.assertIn(content, message)
                self.assertNotIn("scripts/t3-flow.py", message)

    def test_expired_cancelled_and_stale_records_are_replaced(self):
        for state in ("expired", "cancelled", "stale"):
            with self.subTest(state=state):
                self.start()
                first = self.prepare_rotation()
                shift = 0
                if state == "expired":
                    shift = 1801
                elif state == "cancelled":
                    self.outcome(self.rotation("cancel"), "cancelled")
                    cancelled = self.snapshot()
                    self.outcome(self.rotation("cancel"), "unchanged")
                    self.assertEqual(self.snapshot(), cancelled)
                else:
                    self.host.add("replacement")
                    self.host.say("Confirmed", "replacement")
                    self.takeover("replacement")
                second = self.prepare_rotation(confirmation="message:second", shift=shift)
                self.assertNotEqual(second["handoffId"], first["handoffId"])
                self.assertEqual(self.record()["leadThreadId"], self.lead)

    def test_confirmation_is_used_once(self):
        for prefix in ("message", "claim"):
            with self.subTest(prefix=prefix):
                self.start()
                for key in ("A", "B"):
                    self.prepare_rotation(confirmation=f"{prefix}:{key}")
                    self.outcome(self.rotation("cancel"), "cancelled")
                before = self.snapshot()
                self.refused_rotation(self.command(*self.prepare_args(confirmation=f"{prefix}:A")),
                                      "confirmation_used")
                self.assertEqual(self.snapshot(), before)

    def test_queued_and_hub_confirmations_are_accepted(self):
        for kind in ("queued", "claim"):
            with self.subTest(kind=kind):
                if kind == "queued":
                    self.start()
                    self.host.say("Yes", pending=True)
                    self.host.start_next(LEAD)
                    reference = self.host.items[LOCAL, LEAD][-1]["messageId"]
                else:
                    hub, _, answer = self.hub_answer()
                    message = answer["hostCall"]["args"]["message"]
                    reply = message.splitlines()[0].split()[1]
                    claimed = self.json_output(hub.invoke("accept", *hub.coord_args(), "--reply", reply,
                                                         *hub.received(message), at=self.repo))
                    self.assertEqual(claimed.get("outcome"), "accepted", claimed)
                    self.assertTrue(claimed.get("commandPrefix"), claimed)
                    reference = claimed["commandPrefix"]
                self.prepare_rotation(confirmation=reference)
                self.assertEqual(self.record()["leadRotation"]["confirmedBy"], reference)

    def test_prepare_refusals_write_nothing(self):
        self.start()
        for options, code in (({"confirmation": ""}, "confirmation_invalid"),
                              ({"confirmation": "a" * 513}, "confirmation_invalid"),
                              ({"confirmation": "A\nB"}, "confirmation_invalid"),
                              ({"body": {"answers": []}}, "evidence_missing")):
            with self.subTest(code=code):
                before = self.snapshot()
                self.refused_rotation(self.command(*self.prepare_args(**options)), code)
                self.assertEqual(self.snapshot(), before)
        self.prepare_rotation()
        before = self.snapshot()
        self.refused_rotation(self.command(*self.prepare_args(confirmation="message:another")), "handoff_pending")
        self.assertEqual(self.snapshot(), before)


class Accept(LeadFixture):
    def test_only_the_transfer_fields_change(self):
        self.start()
        self.submit_cli("in-flight", lead=LEAD)
        self.notice()
        pending = self.prepare_rotation()
        child = self.launch_rotation(pending)
        before = self.record()
        self.accept_rotation(pending, child)
        after = self.record()
        allowed = {"leadThreadId", "leadLink", "previousLeads", "outbox",
                   "leadRotation", "leadContinuity", "updatedAt"}
        self.assertEqual({key: value for key, value in before.items() if key not in allowed},
                         {key: value for key, value in after.items() if key not in allowed})
        self.assertEqual(after["leadThreadId"], child)
        self.assertEqual(after["leadLink"], self.host.thread(child)["link"])
        self.assertEqual(after["previousLeads"][:-1], before["previousLeads"])
        self.assertEqual(after["previousLeads"][-1]["threadId"], LEAD)
        self.assertIs(after["leadContinuity"]["identityRequired"], True)

    def prepare_delivery(self):
        self.start()
        self.notice()
        pending = self.prepare_rotation()
        return pending, self.launch_rotation(pending)

    def test_rebound_notifications_are_sent_by_id(self):
        pending, child = self.prepare_delivery()
        old_ids = {row["outboxId"] for row in self.record()["outbox"]}
        with patch.dict(os.environ):
            os.environ.pop("T3_FLOW_AUTO_DELIVER")
            out = self.accept_rotation(pending, child, send=True)
        sends = self.flush_transport(child)
        new = [row for row in self.record()["outbox"] if row["outboxId"] not in old_ids]
        self.assertTrue(new)
        self.assertTrue(out["delivery"]["rebound"]["delivered"])
        self.assertCountEqual([entry["args"]["clientRequestId"] for entry in sends],
                              [row["deliveryClientRequestId"] for row in new])
        self.assertEqual({entry["args"]["threadId"] for entry in sends}, {child})

    def test_crash_after_the_commit_leaves_pending_deliveries(self):
        pending, child = self.prepare_delivery()
        args = self.accept_args(pending, child)
        with self.replace_barrier(args, "after"):
            self.assertEqual(self.record()["leadThreadId"], child)
        out = self.outcome(self.rotation("status", lead=child), "observe")
        self.assertTrue(out["pendingDeliveries"])
        self.accept_rotation(pending, child, action="unchanged", send=True)
        # The command of the recovery table in references/lead-rotation.md.
        documents = (SCRIPTS.parent / "references/lead-rotation.md").read_text()
        command = re.search(r"`pendingDeliveries` with `(group pending-deliveries [^`]*)`", documents)[1].split()
        with patch.dict(os.environ):
            os.environ.pop("T3_FLOW_AUTO_DELIVER")
            sent = self.flow(*command, "--group", self.gid)
        self.assertCountEqual([row["outboxId"] for row in sent["delivery"]["delivered"]], out["pendingDeliveries"])
        self.assertEqual({entry["args"]["threadId"] for entry in self.flush_transport(child)}, {child})
        self.assertFalse(self.outcome(self.rotation("status", lead=child), "observe")["pendingDeliveries"])

    def test_winner_may_repeat(self):
        pending, child = self.prepare_delivery()
        self.accept_rotation(pending, child)
        before = self.snapshot()
        repeat = self.accept_rotation(pending, child, action="unchanged")
        self.assertEqual(repeat["status"]["leadThreadId"], child)
        self.assertEqual(self.snapshot(), before)


class Refusals(LeadFixture):
    def test_each_refusal_leaves_the_files_identical(self):
        for case in ("unknown", "changed", "expired", "cancelled", "stale", "foreign", "message",
                     "project", "environment", "workspace", "truncated", "group"):
            with self.subTest(case=case):
                self.start()
                pending = self.prepare_rotation()
                child = self.launch_rotation(pending)
                command = deepcopy(pending)
                code, shift = "handoff_changed", 0
                if case == "unknown":
                    command["handoffId"] = "lh-" + "0" * 32
                elif case == "changed":
                    self.edit_group(lambda row: row["leadRotation"].update(summary="Changed"))
                elif case == "expired":
                    code, shift = "handoff_expired", 1801
                elif case == "cancelled":
                    self.outcome(self.rotation("cancel"), "cancelled")
                    code = "handoff_cancelled"
                elif case == "stale":
                    self.takeover("another-lead")
                    code = "handoff_stale"
                elif case in ("foreign", "message"):
                    item = self.host.items[LOCAL, child][0]
                    item.update(senderThreadId="foreign") if case == "foreign" else item.update(text="Changed")
                    code = "thread_foreign"
                elif case == "project":
                    self.host.thread(child)["projectId"] = "unrelated-project"
                    code = "thread_foreign"
                elif case == "environment":
                    row = self.host.thread(child)
                    row["link"] = row["link"].replace("env-this-mac", "elsewhere")
                    code = "thread_foreign"
                elif case == "workspace":
                    self.host.thread(child)["worktreePath"] = str(self.tmp / "unrelated-worktree")
                    code = "thread_foreign"
                elif case == "truncated":
                    self.host.items[LOCAL, child][0]["textTruncated"] = True
                    code = "evidence_missing"
                args = list(self.accept_args(command, child, "--no-send"))
                if case == "group":
                    args[args.index("--group") + 1] = "missing"
                    code = "unknown_group"
                before = self.snapshot()
                self.refused_rotation(self.command(*args, shift=shift), code)
                self.assertEqual(self.snapshot(), before)

    def test_lost_launch_answer_still_accepts(self):
        self.start()
        pending = self.prepare_rotation()
        self.host.lost.add("t3_thread_launch")
        child = self.launch_rotation(pending)
        self.accept_rotation(pending, child)
        self.assertEqual(self.record()["leadThreadId"], child)

    def test_threads_with_another_role_are_refused(self):
        for role in ("lead", "dispatcher", "worker", "orphan", "legacy", "hub", "retiring", "damaged"):
            with self.subTest(role=role):
                if role == "hub":
                    hub = self.hub_fixture()
                else:
                    self.start()
                pending = self.prepare_rotation()
                child = self.launch_rotation(pending)
                if role == "lead":
                    self.bootstrap(lead=child, dispatcher=None, extra=("--stream", "second"))
                elif role == "dispatcher":
                    self.bootstrap(lead="other-lead", dispatcher=child, extra=("--stream", "second"))
                elif role == "hub":
                    # The hub's registration exists before this competing thread identity is observed.
                    self.assertIsNotNone(hub.epoch)
                    self.host.thread(HUB)["projectId"] = self.host.thread(LEAD)["projectId"]
                    self.host.message(HUB, pending["hostCall"]["args"]["message"], senderThreadId=LEAD)
                    child = HUB
                elif role == "worker":
                    self.task_row("other", status="running")
                    self.edit_group(lambda row: row["tasks"]["other"].update(workerThreadId=child))
                elif role in ("orphan", "legacy"):
                    worker = {"worker": child} if role == "orphan" else {}
                    self.flow_record("former-coordinator" if role == "orphan" else child, task="other", **worker)
                elif role == "damaged":
                    folder = self.repo / ".git/t3-coordinator-cleanup-v1"
                    folder.mkdir(mode=0o700)
                    ledger = folder / f"{digest(LEAD)}.json"
                    ledger.write_text("{}")
                    ledger.chmod(0o600)
                else:
                    retirement = RetirementFixture()
                    retirement.tmp, retirement.repo, retirement.repos = self.tmp, self.repo, self.repos
                    retirement.host, retirement.outputs = self.host, 0
                    retirement.approve()
                before = self.snapshot()
                code = "retirement_active" if role in ("retiring", "damaged") else "role_conflict"
                self.refused_rotation(self.command(*self.accept_args(pending, child)), code)
                self.assertEqual(self.snapshot(), before)

    def test_second_thread_and_subagent_are_refused(self):
        self.start()
        pending = self.prepare_rotation()
        child = self.launch_rotation(pending)
        self.host.thread(child).update(parentThreadId=LEAD, relationshipToParent="subagent")
        before = self.snapshot()
        self.refused_rotation(self.command(*self.accept_args(pending, child)), "thread_not_top_level")
        self.assertEqual(self.snapshot(), before)
        self.host.thread(child).update(parentThreadId=None, relationshipToParent=None)
        duplicate = "mcp:launch:duplicate"
        self.host.add(duplicate, runCount=0)
        self.host.message(duplicate, pending["hostCall"]["args"]["message"], senderThreadId=LEAD)
        self.accept_rotation(pending, child)
        before = self.snapshot()
        self.refused_rotation(self.command(*self.accept_args(pending, duplicate)))
        self.assertEqual(self.snapshot(), before)


class Preserved(LeadFixture):
    def test_plain_takeover_and_close_are_unchanged(self):
        self.start()
        self.takeover("third")
        self.assertEqual(self.record()["leadThreadId"], "third")
        self.close(self.gid, lead="third")
        self.assertIsNotNone(self.record().get("closedAt"))
