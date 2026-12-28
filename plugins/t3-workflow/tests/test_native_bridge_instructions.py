"""Composer instructions interpreted by the real owner commands."""
from test_native_bridge_authority import SettlementCase
from sidebar_support import LOCAL, TASK, WORKER

import json
from uuid import uuid4

from cross_repo_support import PROJECT_B
from kerrigan_support import HUB, NEXT, OPTIONS, envelope, numbered
from native_bridge_support import BridgeCase, OwnerBridge
from test_kerrigan_replies import ReplyFixture
from test_kerrigan_requests import RequestFixture


class HubInstructions(OwnerBridge, BridgeCase):
    def instruction(self, action, target, params=None, **fields):
        code, _, response = self.action("hub", action, target, params, **fields)
        self.assertEqual(code, 200, response)
        return response["data"]

    def item_action(self, action, label, params=None, **fields):
        version = numbered(label) + ":" + (label.partition(" r")[2] or "1")
        fields.setdefault("expected", version)
        return self.action("hub", action, {"item": label}, params, **fields)

    def confirmed_reply(self, label, params):
        code, _, prepared = self.item_action("reply.prepare", label, params)
        self.assertEqual(code, 200, prepared)
        self.assertEqual(prepared["data"]["confirmation"]["expiresInSeconds"], 60)
        return self.item_action("reply.instruction", label, params,
                                confirmation=prepared["data"]["confirmation"]["id"])

    def reply_text(self, label, params, sentence, strict=False):
        response = (self.confirmed_reply(label, params) if strict
                    else self.item_action("reply.instruction", label, params))
        self.assertEqual(response[0], 200, response[2])
        instruction = response[2]["data"]["instruction"]
        self.assertEqual(instruction["threadId"], HUB)
        self.assertEqual(instruction["kind"], "compose")
        version = numbered(label) + ":" + (label.partition(" r")[2] or "1")
        self.assertEqual(instruction["text"], f"Kerrigan #{numbered(label)} r{version.partition(':')[2]} [{version}, epoch {self.epoch}] — {sentence}")
        return instruction["text"]


class Replies(ReplyFixture, HubInstructions):
    def setUp(self):
        super().setUp()
        self.configure_bridge(self.tmp / "native-bridge")
        self.bridge_env["T3_KERRIGAN_STATE_DIR"] = str(self.state)
        self.bridge_env["T3_AUTONOMOUS_STATE_DIR"] = str(self.tmp / "autonomous")

    def verify_reply(self, params, sentence, strict=False, queued=False, outcome="ready"):
        label, shown = self.question_item(*(("--strict",) if strict else ()),
                                          source=f"question-{uuid4()}")
        with self.unchanged():
            if strict:
                self.assert_http_error(self.item_action("reply.instruction", label, params),
                                       409, "confirmation_required")
            text = self.reply_text(label, params, sentence, strict=strict)
        proof = self.answer_proof(shown, text=text, queued=queued)
        reply = self.hub(outcome, *self.reply_args(label, proof, option=params.get("option")))
        if outcome == "ready":
            accepted = self.claim_reply(reply)
            self.assertEqual(accepted["outcome"], "accepted")

    def test_choice_and_free_answer_are_accepted(self):
        self.start()
        self.connect_owner()
        for params, sentence in (({"option": 2}, "I choose option 2."),
                                 ({"text": "Keep the existing schedule."}, "My answer: Keep the existing schedule.")):
            with self.subTest(params=params):
                self.verify_reply(params, sentence)

    def test_strict_answers_need_the_second_confirmation(self):
        self.start()
        self.connect_owner()
        for params, sentence in (({"option": 1}, "I explicitly confirm option 1."),
                                 ({"text": "Merge after the backup."},
                                  "I explicitly confirm this answer: Merge after the backup.")):
            with self.subTest(params=params):
                self.verify_reply(params, sentence, strict=True)

    def test_queued_first_revision_and_queued_strict_answer(self):
        self.start()
        self.connect_owner()
        self.verify_reply({"option": 2}, "I choose option 2.", queued=True)
        self.verify_reply({"option": 1}, "I explicitly confirm option 1.",
                          strict=True, queued=True, outcome="confirm_here")

    def test_recovered_generation(self):
        self.start()
        self.state_file.write_text("{")
        self.start("registered", "--recover")
        label, shown = self.question_item()
        self.assertRegex(label, r"^#\d+-\d+$")
        self.connect_owner()
        text = self.reply_text(label, {"option": 1}, "I choose option 1.")
        self.claim_reply(self.hub("ready", *self.reply_args(label, self.answer_proof(shown, text=text))))

    def test_unshown_item_is_displayed_first(self):
        self.start()
        label = self.publish()["label"]
        self.connect_owner()
        answer = self.reply_text(label, {"option": 1}, "I choose option 1.")
        with self.unchanged():
            self.hub("not_shown", *self.reply_args(label, self.answer_proof("", text=answer)))
        response = self.item_action("show.instruction", label)
        self.assertEqual(response[0], 200)
        version = numbered(label) + ":1"
        text = response[2]["data"]["instruction"]["text"]
        self.assertEqual(text, f"Kerrigan — Show #{numbered(label)} r1 [{version}, epoch {self.epoch}] in full for my review. "
                         "This is not an answer.")
        shown = self.displayed(label)
        self.claim_reply(self.hub("ready", *self.reply_args(label, self.answer_proof(shown, text=answer))))

    def test_stale_chat_only_and_unsafe_text(self):
        self.start()
        original = self.publish()["label"]
        self.publish("ready", "--update", numbered(original) + ":1",
                     body=envelope(summary="Revised sample", options=OPTIONS))
        marked = self.publish(source="chat-only:sample")["label"]
        self.connect_owner()
        self.assert_http_error(self.item_action("reply.instruction", original, {"option": 1}),
                               409, "state_changed")
        self.assert_http_error(self.item_action("reply.instruction", marked, {"option": 1}),
                               409, "chat_only")
        current = self.get("hub")["data"]["active"]["label"]
        for text in ("", "a" * 2001, "T3_KERRIGAN_REPLY_V1 sample"):
            with self.subTest(length=len(text)):
                self.assert_http_error(self.item_action("reply.instruction", current, {"text": text}),
                                       400, "invalid_request")


class Requests(RequestFixture, HubInstructions):
    def setUp(self):
        super().setUp()
        self.configure_bridge(self.tmp / "native-bridge")
        self.bridge_env["T3_KERRIGAN_STATE_DIR"] = str(self.state)
        self.bridge_env["T3_AUTONOMOUS_STATE_DIR"] = str(self.tmp / "autonomous")

    def test_new_request_with_and_without_a_project(self):
        self.start()
        self.connect_owner()
        project_page = self.listing(self.rows())
        code = self.control("context.register", projectPages=project_page)
        self.assertTrue(code["ok"])
        repositories = self.get("contexts")["data"]["repositories"]
        checkout, = [check for repo in repositories for check in repo["checkouts"]
                     if PROJECT_B in {p["projectId"] for p in check["projects"]}]
        prompt = "Review the onboarding flow."
        cases = (
            ({}, f"Kerrigan — New request: {prompt}", None),
            ({"checkoutId": checkout["checkoutId"], "projectId": PROJECT_B},
             f"Kerrigan — New request for project {PROJECT_B}: {prompt}", ("--project", PROJECT_B)),
        )
        for target, expected, choice in cases:
            with self.subTest(project=choice):
                instruction = self.instruction("request.instruction", target, {"text": prompt})["instruction"]
                self.assertEqual(instruction["threadId"], HUB)
                self.assertEqual(instruction["text"], expected)
                if choice:
                    offer = self.request("none", text=instruction["text"], choice=choice)
                else:
                    proof = self.proof([(41, "human", instruction["text"])], active=41)
                    args = ("request", *self.hub_args(), *proof, "--projects", self.saved(project_page))
                    # A project-free message opens the conversation, then the Hub asks for the project.
                    self.error(self.invoke(*args), "one of --project, --path and --name is needed")
                    offer = self.hub("none", *args, "--project", PROJECT_B)
                self.assertTrue(offer["label"])

    def continuation_text(self, offer, params, sentence):
        label = offer["label"]
        version = numbered(label) + ":" + (label.partition(" r")[2] or "1")
        reply = self.instruction("continue.instruction", {"request": label}, params, expected=version)
        text = reply["instruction"]["text"]
        self.assertEqual(text, f"Kerrigan #{numbered(label)} r{version.partition(':')[2]} [{version}, epoch {self.epoch}] — {sentence}")
        return text

    def test_numbered_branch_and_interrupted_continuation(self):
        self.start()
        # Without a known default branch the hub asks for a branch and offers nothing.
        self.git(self.other, "remote", "set-head", "origin", "--delete")
        branch = self.request("local_head_missing")
        self.git(self.other, "remote", "set-head", "origin", "main")
        self.connect_owner()
        asked, = self.get("hub")["data"]["requests"]
        self.assertEqual((asked["continuation"], asked["offers"]), ("branch", []))
        text = self.continuation_text(branch, {"branch": "main"}, "For my request use branch main.")
        self.launch_message(self.continuation(branch, "--branch", "main", text=text))
        self.coordinator()
        self.coordinator(lead=NEXT, stream="sample-other")
        reads = (*self.read(), *self.read(NEXT))
        choice = self.request("many", *reads)
        text = self.continuation_text(choice, {"choose": 2}, "For my request I choose offer 2.")
        result = self.continuation(choice, "--choose", "2", *reads, text=text)
        self.assertEqual(result["hostCall"]["tool"], "t3_thread_send")

        group_record = next((self.other / ".git/t3-project-groups-v1/groups").glob("*.json"))
        original = group_record.read_bytes()
        group_record.write_text("{broken")
        try:
            args = self.request_args(*reads, text="Resume this interrupted sample request.")
            self.error(self.invoke(*args))
            persisted = json.loads(self.state_file.read_text())["requests"][-1]
            self.assertEqual(persisted["state"], "choosing")
            self.assertFalse(persisted.get("prompt"))
        finally:
            group_record.write_bytes(original)
        interrupted, = [row for row in self.get("hub")["data"]["requests"] if row["continuation"] == "resume"]
        text = self.continuation_text(interrupted, {}, "Continue my request.")
        result = self.continuation(interrupted, *reads, shown="", text=text, outcome="many")
        self.assertEqual(result["label"], interrupted["label"])

    def test_prompt_shown_only_in_the_embedded_view(self):
        self.start()
        offer = self.request("none")
        self.connect_owner()
        rows = self.get("hub")["data"]["requests"]
        self.assertIn(offer["label"], [row["label"] for row in rows])
        text = self.continuation_text(offer, {"branch": "main"}, "For my request use branch main.")
        with self.unchanged():
            refused = self.continuation(offer, "--branch", "main", shown="", text=text, outcome="not_shown")
            self.assertIn("main", refused["text"])
        result = self.continuation(offer, "--branch", "main", shown=refused["text"], text=text)
        self.launch_message(result)

    def test_missing_and_retired_hub(self):
        self.connect_owner()
        for status in ("never", "retired"):
            with self.subTest(status=status):
                if status == "retired":
                    self.start()
                    self.hub("retired", "retire", *self.hub_args())
                snapshot_status = "missing" if status == "never" else "empty"
                hub = self.get("hub", snapshot_status)["data"]
                self.assertEqual(hub["registration"]["status"], status)
                action = self.instruction("enable.instruction", {})["instruction"]
                self.assertEqual((action["kind"], action["text"]), ("newThread", "/t3-kerrigan"))
                self.assert_http_error(self.action("hub", "request.instruction", {}, {"text": "Sample"}),
                                       404, "unknown_target")




class Settling(SettlementCase):
    def test_settle_message_and_preview_reach_the_receipt(self):
        gid = self.unit()
        path = self.member(gid, state=True, v2=True)
        self.connect_owner()
        target = self.settle_target(gid)
        prepared = self.settle_prepare(target)
        local = self.bridge_command("settle-preview", "--repo", self.repo, "--group", gid,
                                    "--task", TASK, outcome="preview")
        result = self.settle_instruction(target, prepared)
        self.assertEqual(result[0], 200, result[2])
        fields = result[2]["data"]
        self.assertEqual(fields["instruction"]["text"],
                         f"I confirm post-merge task.settle for group {gid}, task {TASK}, worker {WORKER}, "
                         f"at head {local['headSha']}, preview {local['digest']}. "
                         "Recheck the same ownership and merge evidence. Stop if anything changed.")
        self.assertEqual(local["digest"], prepared["expected"])
        self.submit_command(gid, "settle-sample", "task.settle", workerThreadId=WORKER,
                            payload={"worktreePath": str(path), "inputDigest": local["digest"]})
        self.assertEqual(self.queued_settles(gid), ["settle-sample"])
        dispatcher = self.record(gid)["activeDispatcherThreadId"]
        job = self.start_settle(gid, "settle-sample")
        self.assertTrue(dispatcher)
        self.assertEqual(job["inputDigest"], local["digest"])
        self.assertEqual(job["worker"], WORKER)
        dispatch, = [item for item in self.host.items[LOCAL, WORKER] if item["runId"] == job["run"]]
        self.assertEqual(dispatch["senderThreadId"], dispatcher)
        # The message names the frozen command. The command holds the digest.
        self.assertIn("settle-sample", dispatch["text"])
        self.assertTrue(self.clean_worker(job)["gitStatusClean"])
        self.end_settle(job)
        self.assertEqual(self.record(gid)["commands"]["settle-sample"]["status"], "completed")
        group, = self.get("groups", groupId=gid, taskId=TASK)["data"]["groups"]
        task, = group["tasks"]
        self.assertEqual(task["reason"]["code"], "settled")

    def test_unproven_or_unreadable_work_has_no_confirmation(self):
        gid = self.unit()
        self.member(gid, merged=False, state=True, v2=True)
        self.connect_owner()
        target = self.settle_target(gid)
        refusal = self.assert_http_error(self.action("groups", "settle.prepare", target),
                                         409, "integration_unproven")
        self.assertNotIn("confirmation", refusal["data"] or {})

        unreadable = self.member(gid, task="sample-unreadable", worker="sample-unreadable-worker",
                                 state=True, v2=True)
        self.workflow_file(unreadable).write_text("{damaged workflow")
        target = self.settle_target(gid, "sample-unreadable")
        refusal = self.assert_http_error(self.action("groups", "settle.prepare", target),
                                         409, "owner_refused")
        self.assertNotIn("confirmation", refusal["data"] or {})
        preview = self.bridge_command("settle-preview", "--repo", self.repo, "--group", gid,
                                      "--task", "sample-unreadable", outcome="unavailable", code=1)
        self.assertEqual(preview["reason"], "inputs_unreadable")
