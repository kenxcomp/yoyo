from copy import deepcopy

from host_compat_support import compact_page, full_listing_row
from kerrigan_support import CLI, HUB, OPTIONS
from lead_rotate_support import LEAD, LOCAL, LeadFixture, call, failure


class Followup(LeadFixture):
    def begin(self, watches=0, *, end_old=True):
        self.start()
        self.urls = [self.host.add_pr(number + 1) for number in range(watches)]
        return self.rotate(end_old=end_old)



class Watches(Followup):
    def test_link_and_watch_then_unwatch_in_a_later_turn(self):
        self.begin(1)
        self.pin()
        _, receipts = self.continuation()
        task = self.host.schedules[0]
        for _ in range(2):
            plan, _ = self.check_plan(*receipts)
            watch = self.entry(plan, "watch_missing")
            self.assertIs(watch["endTurn"], True)
            self.assertEqual(watch["hostCalls"], [call("link_pull_request", url=self.urls[0], threadId=self.lead),
                                                 call("watch_pull_request", url=self.urls[0], threadId=self.lead)])
            self.assertFalse({"continuation_missing", "watch_moved"} & {entry["code"] for entry in plan["remaining"]})
        self.play(watch)
        self.assertIn(self.lead, self.host.ended)
        self.assertIn((LEAD, self.urls[0]), self.host.watches)
        self.host.wake(self.lead, "An earlier wake arrived before the continuation")
        plan, _ = self.check_plan()
        self.play(self.entry(plan, "watch_moved"))
        plan, _ = self.check_plan()
        self.assertFalse(any(entry["step"] == "watches" for entry in plan["remaining"]))
        finished = self.advance()
        self.assertIn(call("delete_scheduled_task", scheduledTaskId=task["scheduledTaskId"]),
                      finished["hostCalls"])
        self.assertFalse(self.host.schedules)

    def test_four_quiet_pull_requests_move(self):
        self.begin(4)
        self.advance()
        self.assertEqual(self.host.watches, {(self.lead, url) for url in self.urls})
        self.assertEqual(set(self.host.links[self.lead]), set(self.urls))
        self.assertTrue(self.host.thread(LEAD)["archived"])
        for url in self.urls:
            calls = [(entry["tool"], entry["args"].get("threadId")) for _, entry in self.host.calls
                     if entry["args"].get("url") == url]
            self.assertEqual(calls, [("link_pull_request", self.lead), ("watch_pull_request", self.lead),
                                     ("unwatch_pull_request", LEAD)])

    def test_no_watch_without_a_proven_continuation(self):
        for fault in ("refused", "blocked", "lost"):
            with self.subTest(fault=fault):
                self.begin(1)
                self.pin()
                if fault == "refused":
                    self.host.failures["schedule_task"] = [failure("schedule_refused")]
                if fault == "lost":
                    self.host.lost.add("schedule_task")
                self.continuation()
                if fault == "blocked":
                    self.host.schedules[0]["blockedByPolicy"] = True
                plan, _ = self.check_plan()
                watches = [call for entry in plan["remaining"] for call in entry["hostCalls"]
                           if call["tool"] == "watch_pull_request"]
                self.assertEqual(bool(watches), fault == "lost")
                if fault == "blocked":
                    self.entry(plan, "continuation_blocked")
                if fault == "lost":
                    self.assertEqual(len(self.host.schedules), 1)

    def test_continuation_numbers_go_on_up_to_the_limit(self):
        pending, _ = self.begin(1)
        self.pin()
        for number in range(1, 4):
            with self.subTest(number=number):
                answer, _ = self.continuation()
                self.assertEqual(answer["number"], number)
                self.assertEqual(answer["hostCall"]["args"]["clientRequestId"], f"{pending['handoffId']}-c{number}")
                self.host.fire(self.host.schedules[0])
        self.refused_rotation(self.rotation("record", "--continuation"), "continuation_limit")
        plan, _ = self.check_plan()
        self.entry(plan, "continuation_limit")
        self.assertEqual(self.host.watches, {(LEAD, self.urls[0])})

    def test_pages_and_rows_that_need_nothing(self):
        self.start()
        needed = self.host.add_pr(1)
        self.host.add_pr(2, watching=False)
        merged = self.host.add_pr(3)
        self.rotate()
        self.host.links[LEAD][merged]["state"] = "merged"
        self.host.answer(call("link_pull_request", threadId=self.lead, url=needed), self.lead)
        self.advance()
        self.assertIn((self.lead, needed), self.host.watches)
        self.assertEqual(set(self.host.links[self.lead]), {needed})
        self.assertEqual([entry["args"]["url"] for _, entry in self.host.calls
                          if entry["tool"] == "unwatch_pull_request"], [needed])

    def test_unreadable_or_missing_watches_change_nothing(self):
        for fault in ("watch_unreadable", "watch_unavailable"):
            with self.subTest(fault=fault):
                self.begin(1)
                self.pin()
                extra = []
                if fault == "watch_unreadable":
                    del self.host.links[LEAD][self.urls[0]]["watching"]
                else:
                    self.continuation()
                    extra.append({**call("watch_pull_request", threadId=self.lead, url=self.urls[0]),
                                  "result": failure("tool_not_found")})
                plan, _ = self.check_plan(*extra)
                self.entry(plan, fault)
                self.entry(plan, "blocked")
                self.assertIn((LEAD, self.urls[0]), self.host.watches)
                self.assertFalse(self.host.thread(LEAD)["archived"])

    def test_lost_answers_and_ended_turns(self):
        for tool, end in (("link_pull_request", True), ("watch_pull_request", True),
                          ("unwatch_pull_request", False)):
            with self.subTest(tool=tool, end=end):
                self.begin(1)
                self.host.lost.add(tool)
                if end:
                    self.host.end_tools.add(tool)
                self.advance()
                self.assertEqual(self.host.watches, {(self.lead, self.urls[0])})
                self.assertTrue(self.host.thread(LEAD)["archived"])


class Hub(Followup):
    def test_without_a_hub_no_state_is_read(self):
        self.begin()
        path = self.tmp / "kerrigan"
        before = list(path.glob("*"))
        self.run_process(["python3", "-B", CLI, "route", "--group", self.gid, "--lead", self.lead],
                         self.repo)
        self.advance()
        self.assertEqual(list(path.glob("*")), before)

    def test_answer_in_flight_is_applied_once(self):
        hub, label, answer = self.hub_answer()
        self.host.answer(answer["hostCall"], HUB)
        self.rotate()
        self.pin()
        plan, _ = self.check_plan()
        review = self.entry(plan, "messages_open")
        self.assertEqual(len(review["messages"]), 1)
        former = self.json_output(hub.invoke("accept", *hub.coord_args(), *hub.local(label), at=self.repo))
        self.assertEqual(former, {"outcome": "not_lead"})
        args = ("accept", *hub.coord_args(lead=self.lead), *hub.local(label))
        first = self.json_output(hub.invoke(*args, at=self.repo))
        repeat = self.json_output(hub.invoke(*args, at=self.repo))
        self.assertEqual(first.get("outcome"), "accepted", first)
        self.assertTrue(first.get("commandPrefix"))
        self.assertEqual(first["commandPrefix"], repeat.get("commandPrefix"))
        self.play(review)

    def test_stored_but_unsent_answer_is_asked_again(self):
        hub, label, _ = self.hub_answer()
        self.rotate()
        turn = hub.turn()
        self.assertIn("lead_changed", str(turn))
        self.assertIn(OPTIONS[0], str(turn))
        self.pin()
        plan, _ = self.check_plan()
        self.assertFalse(any(entry["code"] == "messages_open" for entry in plan["remaining"]))
        first = self.json_output(hub.invoke("accept", *hub.coord_args(lead=self.lead),
                                            *hub.local(label), at=self.repo))
        self.assertEqual(first.get("outcome"), "accepted", first)
        self.assertTrue(first.get("commandPrefix"))


class Archive(Followup):
    def test_only_an_idle_former_lead_is_archived(self):
        for kind in ("run", "queued", "waiting", "background"):
            with self.subTest(kind=kind):
                self.begin(end_old=kind not in ("run", "queued"))
                self.pin()
                old = self.host.thread(LEAD)
                if kind == "queued":
                    self.host.say("Queued", pending=True)
                elif kind == "waiting":
                    old["waitingForInput"] = True
                elif kind == "background":
                    old["pendingBackgroundTasks"] = [{"title": "Pending"}]
                plan, body = self.check_plan()
                self.assertFalse(any(entry["code"] == "ready" for entry in plan["remaining"]))
                self.refused_rotation(self.rotation("record", "--archive-before", self.file(body)), "steps_open")
                self.assertFalse(old["archived"])

    def of_project(self, body, project, *, compact, labeled=True):
        """The follow-up file with its thread listing as an answer for this project."""
        body = deepcopy(body)
        for entry in body["answers"]:
            if entry["tool"] == "t3_thread_list":
                rows = [{**full_listing_row(row), "projectId": project} for row in entry["result"]["threads"]]
                page = {**entry["result"], "threads": rows, **({"projectId": project} if labeled else {})}
                entry["result"] = compact_page(page) if compact else page
        return body

    def test_a_listing_of_another_project_never_leads_to_an_archive(self):
        self.begin()
        _, body = self.advance(stop="ready")
        for compact, labeled in ((True, True), (False, True), (False, False)):
            with self.subTest(compact=compact, labeled=labeled):
                plan, _ = self.check_plan(observations=self.of_project(body, self.project, compact=compact,
                                                                       labeled=labeled))
                self.entry(plan, "ready")
                foreign = self.of_project(body, "another-project", compact=compact, labeled=labeled)
                plan, _ = self.check_plan(observations=foreign)
                # The own pin is unproven too, and the archive waits for that step.
                self.assertEqual([(entry["step"], entry["code"], entry["command"], entry["hostCalls"])
                                  for entry in plan["remaining"]],
                                 [("pin", "evidence_missing", None, []), ("archive", "blocked", None, [])])
                self.refused_rotation(self.rotation("record", "--archive-before", self.file(foreign)), "steps_open")
                self.assertFalse(self.host.thread(LEAD)["archived"])

    def test_message_during_the_archive_is_found_later(self):
        for lose_answer in (False, True):
            with self.subTest(lose_answer=lose_answer):
                self.begin()
                permission, _ = self.archive_permission()
                run = self.host.say("New instruction", pending=True)
                if lose_answer:
                    self.host.lost.add("t3_thread_organize")
                receipt = self.host.answer(permission, self.lead)
                if lose_answer:
                    self.host.wake(self.lead, "Next turn")
                plan, _ = self.check_plan(*([receipt] if receipt else []))
                entry = self.entry(plan, "message_during_archive")
                if lose_answer:
                    self.assertTrue(entry["ask"])
                    self.assertEqual(entry["hostCalls"], [])
                else:
                    self.assertEqual(entry["hostCalls"], [call("t3_thread_organize", action="unarchive",
                                                               threadId=LEAD)])
                    self.play(entry)
                    plan, _ = self.check_plan()
                    self.assertIn(run, [message["runId"] for message in self.entry(plan, "messages_open")["messages"]])

    def test_takeover_during_the_archive(self):
        for prepare_again in (False, True):
            with self.subTest(prepare_again=prepare_again):
                self.begin()
                permission, _ = self.archive_permission()
                issuer = self.lead
                self.takeover(LEAD)
                if prepare_again:
                    self.host.say("Yes, rotate again", LEAD)
                    self.prepare_rotation(confirmation="message:again")
                receipt = self.host.answer(permission, issuer)
                plan, _ = self.check_plan(receipt, lead=issuer)
                entry = self.entry(plan, "message_during_archive")
                self.assertEqual(entry["step"], "lead_archived")
                self.assertEqual(entry["hostCalls"], [call("t3_thread_organize", action="unarchive", threadId=LEAD)])
                self.assertEqual(self.record()["leadThreadId"], LEAD)

    def test_attempt_and_question_survive_a_new_handoff(self):
        self.begin()
        permission, _ = self.archive_permission()
        self.host.say("Cancelled by archive", pending=True)
        self.host.answer(permission, self.lead)
        self.host.wake(self.lead, "Follow up")
        self.assertTrue(self.entry(self.check_plan()[0], "message_during_archive")["ask"])
        self.host.add("third", runCount=0)
        self.host.say("Yes", "third")
        self.takeover("third")
        self.prepare_rotation(confirmation="message:third")
        entry = self.entry(self.check_plan()[0], "message_during_archive")
        self.assertEqual(entry["step"], "earlier_archive")
        self.assertTrue(entry["ask"])
        self.assertEqual(entry["hostCalls"], [])
        self.assertTrue(self.host.thread(LEAD)["archived"])

    def test_second_attempt_waits_for_the_first(self):
        self.begin()
        permission, body = self.archive_permission()
        self.host.say("Cancelled by archive", pending=True)
        self.host.answer(permission, self.lead)
        self.host.wake(self.lead, "Follow up")
        plan, body = self.check_plan()
        self.assertTrue(self.entry(plan, "message_during_archive")["ask"])
        self.refused_rotation(self.rotation("record", "--archive-before", self.file(body)), "attempt_outstanding")

    def test_archive_of_the_user_is_left_alone(self):
        for attempt in (False, True):
            with self.subTest(attempt=attempt):
                self.begin()
                if attempt:
                    self.archive_permission()
                self.host.answer(call("t3_thread_organize", action="archive", threadId=LEAD))
                if not attempt:
                    plan, _ = self.check_plan()
                    self.assertIn({"code": "archived_without_check", "id": LEAD}, plan["notes"])
                self.advance()
                self.assertTrue(self.host.thread(LEAD)["archived"])
                self.assertFalse(any(entry["args"].get("action") == "unarchive" for _, entry in self.host.calls))

    def test_interrupted_review_submits_no_command_twice(self):
        self.begin()
        self.host.say("Please launch the work", LEAD)
        self.host.finish(LEAD)
        self.pin()
        for _ in range(2):
            plan, _ = self.check_plan()
            review = self.entry(plan, "messages_open")
            message = review["messages"][0]
            self.submit_cli(message["commandId"], lead=self.lead)
            ids = [item["commandId"] for item in self.record()["commands"].values()]
            self.assertEqual(ids.count(message["commandId"]), 1)
        self.play(review)
        plan, _ = self.check_plan()
        self.assertFalse(any(entry["code"] == "messages_open" for entry in plan["remaining"]))

    def test_instruction_queued_in_the_preparing_run_is_listed(self):
        for handled in (False, True):
            with self.subTest(handled=handled):
                self.start()
                run = self.host.say("Queued instruction", pending=True)
                item = self.host.items[LOCAL, LEAD][-1]
                self.host.reply(LEAD, "More text in the preparing run")
                pending = self.prepare_rotation()
                child = self.launch_rotation(pending)
                command_id = f"{pending['handoffId']}-m{item['position']}"
                if handled:
                    self.host.start_next(LEAD)
                    self.submit_cli(command_id, lead=LEAD)
                    self.host.reply(LEAD, "Submitted the work")
                self.accept_rotation(pending, child)
                if not handled:
                    self.host.start_next(LEAD)
                self.host.finish(LEAD)
                self.pin()
                plan, _ = self.check_plan()
                review = self.entry(plan, "messages_open")
                self.assertEqual([message["text"] for message in review["messages"]], ["Queued instruction"])
                message = review["messages"][0]
                self.assertEqual((message["runId"], message["commandId"]), (run, command_id))
                if message["commandId"] not in self.record()["commands"]:
                    self.submit_cli(message["commandId"], lead=self.lead)
                self.play(review)
                self.assertEqual(list(self.record()["commands"]).count(command_id), 1)

    def test_accept_during_the_former_turn_finishes_alone(self):
        self.begin(end_old=False)
        self.advance()
        self.assertTrue(self.host.thread(LEAD)["archived"])
        self.assertTrue(any(entry["tool"] == "t3_thread_wait" for _, entry in self.host.calls))
