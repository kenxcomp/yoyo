"""Kerrigan human proof, reply acceptance and durable command admission."""

import json
import time

from cross_repo_support import LEAD, LEAD_B, PROJECT_A, PROJECT_B, link
from kerrigan_support import FLOW, HUB, NEXT, OPTIONS, SCRATCH, SUMMARY, KerriganFixture, envelope, iso, numbered
from sidebar_support import CLEANUP, DISPATCHER, TASK


class ReplyFixture(KerriganFixture):
    def question_item(self, *args, **kwargs):
        result = self.publish("ready", *args, **kwargs)
        return result["label"], self.displayed(result["label"])

    def reply_args(self, label, proof, *, lead=LEAD, option=1):
        return ("reply", *self.hub_args(), "--item", label, *proof,
                *(("--option", option) if option else ()), *self.read(lead, PROJECT_A))

    def answer_proof(self, shown, text=None, *, queued=False, run=2, author="human", split=False, base=None):
        base = time.time() + 1 if base is None else base
        texts = shown.splitlines() if split else [shown]
        fields = {"updatedAt": iso(base + run * 3 - 1)} if queued else {}
        entries = [(1, "assistant", line) for line in texts if line]
        entries.append((2, author, text or OPTIONS[0], fields))
        return self.proof(entries, active=run, base=base)

    def order(self, label, shown, *, outcome="ready", lead=LEAD, **kwargs):
        return self.hub(outcome, *self.reply_args(label, self.answer_proof(shown, **kwargs), lead=lead))

    def wire(self, order, lead=LEAD):
        message = self.send(order, lead, f"T3_KERRIGAN_REPLY_V1 {order['replyId']}\n")
        return message, json.loads(message.rstrip().splitlines()[-1])

    def claim_reply(self, order, outcome="accepted", *, lead=LEAD, message=None, sender=HUB):
        message = self.wire(order, lead)[0] if message is None else message
        return self.accept(outcome, "--reply", order["replyId"], *self.received(message, sender=sender, lead=lead),
                           lead=lead)

    def claim_item(self):
        label, shown = self.question_item()
        order = self.order(label, shown)
        return label, self.claim_reply(order)



class Replying(ReplyFixture):
    def test_reply_reaches_exactly_its_coordinator(self):
        self.start()
        self.coordinator()
        label, shown = self.question_item()
        order = self.order(label, shown)
        message, terminal = self.wire(order)
        for key, value in (("replyId", order["replyId"]), ("label", label), ("epoch", self.epoch),
                           ("sourceId", "question"), ("quotes", [OPTIONS[0]]), ("option", 1)):
            self.assertEqual(terminal[key], value)
        self.assertIn(OPTIONS[0], message)

    def test_only_the_users_own_words_count(self):
        self.start()
        label, shown = self.question_item()
        for author in (NEXT, "assistant"):
            with self.subTest(author=author), self.unchanged():
                self.order(label, shown, outcome="not_human", author=author)
        for fields, quote in (({"textTruncated": True}, OPTIONS[0]), ({}, "Invent a new answer")):
            with self.subTest(fields=fields, quote=quote), self.unchanged():
                page = self.transcript(HUB, [(1, "assistant", shown), (2, "human", OPTIONS[0], fields)], active=2)
                proof = ("--quotes", self.file([dict(messageId=page["items"][1]["messageId"], text=quote)]),
                         "--own-read", self.file(page))
                self.hub("not_human", *self.reply_args(label, proof))
        with self.unchanged():
            self.order(label, shown, outcome="not_human", run=3)

    def test_question_must_be_shown_before_the_answer(self):
        self.start()
        label, shown = self.question_item()
        batch = self.turn()["batch"]
        self.turn("--shown", batch)
        altered = shown.replace(SUMMARY, SUMMARY.replace("format", "f\u043ermat", 1))
        self.assertNotEqual(altered, shown)
        for missing in ("", label, f"{label} {SUMMARY} {OPTIONS[0]}", altered):
            with self.subTest(missing=missing), self.unchanged():
                self.order(label, missing, outcome="not_shown")
        proof = self.proof([(1, "human", OPTIONS[0]), (2, "assistant", shown), (3, "human", OPTIONS[0])],
                           active=3, positions=[0, 2])
        with self.unchanged():
            self.hub("not_shown", *self.reply_args(label, proof))
        self.order(label, shown, split=True)
        self.check_display_after_recovery()

    def check_display_after_recovery(self):
        _, old_showing = self.question_item()
        old_time = time.time() - 30
        self.state_file.write_text("{")
        self.start("registered", "--recover")
        label, showing = self.question_item()
        self.assertNotEqual(old_showing, showing)
        with self.unchanged():
            self.order(label, old_showing, outcome="not_shown", base=old_time)

    def test_queued_answers(self):
        self.start()
        label, shown = self.question_item()
        self.order(label, shown, text=f"{label} {OPTIONS[0]}", queued=True)
        self.publish("ready", "--update", f"{numbered(label)}:1",
                     body=envelope(summary="A revised question", options=OPTIONS))
        current = self.displayed(label)
        with self.unchanged():
            self.order(label, current, outcome="item_changed", text=f"{label} {OPTIONS[0]}", queued=True)

    def test_strict_items_need_a_fresh_named_answer(self):
        self.start()
        label, shown = self.question_item("--strict")
        for text, queued in ((OPTIONS[0], False), (f"{label} {OPTIONS[0]}", True)):
            with self.subTest(queued=queued), self.unchanged():
                result = self.order(label, shown, outcome="confirm_here", text=text, queued=queued)
                self.assertIn(link(LEAD), result["text"])
        self.order(label, shown, text=f"{label} {OPTIONS[0]}")

    def test_repeat_and_later_run(self):
        self.start()
        label, shown = self.question_item()
        args = self.reply_args(label, self.answer_proof(shown))
        first = self.hub("ready", *args)
        self.assertEqual(self.hub("ready", *args)["hostCall"], first["hostCall"])
        page = self.transcript(HUB, [(1, "assistant", shown), (2, "human", OPTIONS[0])], active=3)
        proof = ("--quotes", self.file([dict(messageId=page["items"][1]["messageId"], text=OPTIONS[0])]),
                 "--own-read", self.file(page))
        with self.unchanged():
            result = self.hub("unconfirmed", *self.reply_args(label, proof))
            self.assertNotIn("hostCall", result)

    def test_lead_takeover_and_closed_group(self):
        self.start()
        first, shown = self.question_item()
        self.takeover()
        self.wire(self.order(first, shown, lead=LEAD_B), LEAD_B)
        self.close(self.gid, lead=LEAD_B)
        with self.unchanged():
            self.order(first, shown, outcome="group_closed", lead=LEAD_B)


class Accepting(ReplyFixture):
    def test_valid_reply_is_accepted_once(self):
        self.start()
        label, shown = self.question_item()
        order = self.order(label, shown)
        message, _ = self.wire(order)
        self.hub("retired", "retire", *self.hub_args())
        first = self.claim_reply(order, message=f"\n{message} \n")
        again = self.claim_reply(order, "already_accepted")
        self.assertEqual(first["label"], label)
        self.assertEqual(first["answer"], dict(quotes=[OPTIONS[0]], option=1, optionText=OPTIONS[0]))
        self.assertEqual(first["commandPrefix"], again["commandPrefix"])
        self.assertEqual(self.route("direct")["items"][0]["answer"], first["answer"])

    def test_every_refusal_changes_nothing(self):
        self.start()
        label, shown = self.question_item()
        order = self.order(label, shown)
        message, _ = self.wire(order)
        for outcome, text, sender in (("foreign_sender", message, NEXT),
                                       ("message_changed", message + " changed", HUB),
                                       ("message_not_found", "An unrelated message", HUB)):
            with self.subTest(outcome=outcome), self.unchanged():
                self.claim_reply(order, outcome, message=text, sender=sender)
        with self.unchanged():
            self.accept("unknown_item", "--local", "99999:1")
            self.accept("not_claimed", "--done", label)
        with self.unchanged():
            self.order("#99999", shown, outcome="unknown_item")
        self.takeover()
        with self.unchanged():
            self.claim_reply(order, "not_lead", message=message)
        revised = self.publish("ready", "--update", f"{numbered(label)}:1", lead=LEAD_B,
                               body=envelope(summary="A different question", options=OPTIONS))
        with self.unchanged():
            self.order(f"{label} r1", shown, lead=LEAD_B, outcome="stale_version")
        order = self.order(revised["label"], self.displayed(label), lead=LEAD_B)
        message, _ = self.wire(order, LEAD_B)
        self.start("taken_over", *self.read(HUB, SCRATCH), "--takeover", f"{HUB}:{self.epoch}", thread=NEXT)
        with self.unchanged():
            self.claim_reply(order, "stale_epoch", message=message, lead=LEAD_B)

    def test_local_answer_and_relayed_answer_race(self):
        self.start()
        label, shown = self.question_item()
        order = self.order(label, shown)
        message, _ = self.wire(order)
        commands = (("--local", f"{numbered(label)}:1"),
                    ("--reply", order["replyId"], *self.received(message)))
        children = [self.invoke("accept", *self.coord_args(), *args, at=self.repo, background=True)
                    for args in commands]
        results = [self.collect_process(child) for child in children]
        self.assertEqual([proc.returncode for proc in results], [0, 0], results)
        self.assertCountEqual([json.loads(proc.stdout)["outcome"] for proc in results],
                              ["accepted", "already_answered"])
        self.assertEqual(len(self.route()["items"]), 1)

    def test_two_replies_in_one_run(self):
        self.start()
        one, shown_one = self.question_item()
        two, shown_two = self.question_item(source="second")
        first = self.order(one, shown_one)
        second = self.order(two, shown_two)
        evidence = self.received(self.wire(first)[0], entries=[(1, HUB, self.wire(second)[0])])
        for order in (first, second):
            self.accept("accepted", "--reply", order["replyId"], *evidence)
        self.assertEqual(len(self.route()["items"]), 2)

    def test_decision_closing_races_an_acceptance(self):
        for closing in ("complete", "settle-cleanup"):
            for form in ("local", "reply"):
                with self.subTest(closing=closing, form=form):
                    fixture = Accepting()
                    fixture.setUp()
                    try:
                        fixture.decision_race(closing, form)
                    finally:
                        fixture.doCleanups()

    def decision_race(self, closing, form):
        self.start()
        if closing == "settle-cleanup":
            run = self.begin_cleanup(self.gid)
            close_args = ("--command", CLEANUP, "--task", TASK, "--run", run,
                          "--status", "completed", "--idle", "--confirm-organized")
        else:
            self.launch_record(self.gid)
            close_args = ("--command", "close-decision", "--no-send")
        self.decision(self.gid)
        label, shown = self.question_item(source="decision",
                                          body=envelope("decision", summary="Choose an option",
                                                        options=["First", "Second"], decision="pick"))
        order = self.order(label, shown, text="First")
        wire, _ = self.wire(order)
        if closing == "complete":
            self.submit_command(self.gid, "task.resolve", "close-decision", task=TASK,
                                decisionId="pick", choice="First")
            self.claim(self.gid, "close-decision")
        args = ("group", closing, "--group", self.gid, "--dispatcher", DISPATCHER, "--epoch", "1", *close_args)
        acceptance = (("--local", f"{numbered(label)}:1") if form == "local" else
                      ("--reply", order["replyId"], *self.received(wire)))
        with self.paused(*args, destination=".json", at=self.repo, cli=FLOW) as (closer, release):
            # The closing operation holds the slot lock while acceptance begins.
            with self.paused("accept", *self.coord_args(), *acceptance, at=self.repo,
                             destination=".lock", lock=True) as (accept, proceed):
                before = self.snapshot()
                release.touch()
                completion = self.collect_process(closer)
                self.assertEqual(completion.returncode, 0, (completion.stdout, completion.stderr))
                proceed.touch()
                self.result(self.collect_process(accept), "decision_closed")
                self.assertEqual(self.snapshot(), before)


class Applying(ReplyFixture):
    def steer(self, prefix, suffix):
        return self.command(self.gid, "task.steer", f"{prefix}{suffix}", task=TASK, summary="Read export examples")

    def interrupted(self, command):
        args = ("group", "submit", "--file", self.file(command), "--no-send")
        with self.paused(*args, destination=".json", at=self.repo, cli=FLOW) as (child, _):
            child.kill()

    def commands(self, lead):
        return self.route(lead=lead)["items"][0]["commands"]

    def admit(self, command, payload=None):
        return self.flow("group", "submit", "--file", self.file(command),
                         *(("--payload", self.file(payload)) if payload is not None else ()), "--no-send")

    def test_interrupted_submit_is_finished_by_the_new_lead(self):
        self.start()
        self.launch_record(self.gid)
        label, claim = self.claim_item()
        command = self.steer(claim["commandPrefix"], "first")
        self.interrupted(command)
        self.takeover()
        frozen, = self.commands(LEAD_B)
        self.assertEqual((frozen["commandId"], frozen["state"]), (command["commandId"], "frozen"))
        self.assertEqual(frozen["command"], command)
        self.admit(frozen["command"], frozen["payload"])
        self.assertEqual(self.commands(LEAD_B)[0]["state"], "admitted")
        self.accept("done", "--done", label, lead=LEAD_B)

    def test_answer_with_two_commands(self):
        for freeze_second in (False, True):
            with self.subTest(freeze_second=freeze_second):
                self.state_file.unlink(missing_ok=True)
                self.start()
                lead = LEAD if freeze_second is False else LEAD_B
                successor = LEAD_B if lead == LEAD else LEAD
                if lead == LEAD:
                    self.launch_record(self.gid)
                item = self.publish(lead=lead)
                label = item["label"]
                ordered = self.order(label, self.displayed(label), lead=lead)
                claim = self.claim_reply(ordered, lead=lead)
                first, second = [self.steer(claim["commandPrefix"], suffix) for suffix in ("first", "second")]
                self.admit(first)
                if freeze_second:
                    self.interrupted(second)
                self.takeover(successor)
                facts = {row["commandId"]: row for row in self.commands(successor)}
                self.assertEqual(facts[first["commandId"]]["state"], "admitted")
                if freeze_second:
                    frozen = facts[second["commandId"]]
                    self.assertEqual(frozen["state"], "frozen")
                    self.admit(frozen["command"], frozen["payload"])
                else:
                    self.assertNotIn(second["commandId"], facts)
                    self.admit(second)
                self.assertCountEqual([row["state"] for row in self.commands(successor)], ["admitted", "admitted"])
                self.accept("done", "--done", label, lead=successor)

    def test_completed_and_rejected_commands_are_admitted(self):
        self.start()
        self.launch_record(self.gid)
        label, claim = self.claim_item()
        command = self.steer(claim["commandPrefix"], "completed")
        self.admit(command)
        self.claim(self.gid, command["commandId"])
        self.complete(self.gid, command["commandId"])
        rejected = self.steer(claim["commandPrefix"], "rejected")
        self.admit(rejected)
        self.flow("group", "complete", "--group", self.gid, "--command", rejected["commandId"],
                  "--dispatcher", DISPATCHER, "--epoch", "1", "--status", "rejected", "--error", "Canceled",
                  "--no-send")
        self.takeover()
        admitted = {row["commandId"]: (row["state"], row["status"]) for row in self.commands(LEAD_B)}
        self.assertEqual(admitted, {command["commandId"]: ("admitted", "completed"),
                                    rejected["commandId"]: ("admitted", "rejected")})
        self.accept("done", "--done", label, lead=LEAD_B)

    def test_claim_of_a_closed_group_ends_unconfirmed(self):
        self.start()
        label, _ = self.claim_item()
        self.close(self.gid)
        self.bootstrap(lead=LEAD_B, project=PROJECT_A, dispatcher=None)
        result = self.turn()
        text = json.dumps(result["closed"])
        for required in (label, "unconfirmed", OPTIONS[0]):
            self.assertIn(required, text)
        self.assertEqual(self.turn("--shown", result["batch"])["closed"], [])


class Dismissing(ReplyFixture):
    def test_every_unfinished_state_can_be_dismissed(self):
        self.start()
        for ordinal, state in enumerate(("open", "pending reply", "claimed"), 1):
            with self.subTest(state=state):
                label, shown = self.question_item(source=state)
                if state != "open":
                    order = self.order(label, shown)
                    if state == "claimed":
                        self.claim_reply(order)
                proof = self.proof([(ordinal, "human", f"Dismiss {label}")], active=ordinal)
                result = self.hub("dismissed", "dismiss", *self.hub_args(), "--item", label, *proof)
                self.assertEqual(result["link"], link(LEAD))
                if state == "claimed":
                    self.assertTrue(result["unconfirmed"])
        for ordinal, state in enumerate(("choosing", "sent", "claimed request"), 5):
            with self.subTest(state=state):
                if state == "sent":
                    group = self.coordinator()
                proof = self.proof([(ordinal, "human", f"Export changes, {state}")], active=ordinal)
                result = self.hub("none" if state == "choosing" else "ready", "request", *self.hub_args(),
                                  *proof, *self.selection(), *(self.read() if state != "choosing" else []))
                if state == "claimed request":
                    message = self.send(result, LEAD_B, "T3_KERRIGAN_REQUEST_V1 ")
                    request_id = json.loads(message.splitlines()[-1])["requestId"]
                    self.accept("accepted", "--request", request_id,
                                *self.received(message, lead=LEAD_B, project=PROJECT_B, root=self.other),
                                lead=LEAD_B, group=group, at=self.other)
                proof = self.proof([(ordinal + 1, "human", f"Dismiss {result['label']}")], active=ordinal + 1)
                self.hub("dismissed", "dismiss", *self.hub_args(), "--item", result["label"], *proof)
        self.assertEqual(self.route()["items"], [])
