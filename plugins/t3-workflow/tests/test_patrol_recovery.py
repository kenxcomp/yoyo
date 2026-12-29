"""A lead recovers from missing answers and ownership changes."""
from patrol_support import DISPATCHER, LEAD, PatrolFixture, call, error


class Answers(PatrolFixture):
    def test_only_a_reported_state_settles(self):
        self.boot()
        pending = self.pause(settled=False)
        self.assertEqual(pending["patrolState"], "active")
        self.assertEqual(self.auto("status", *self.slot).get("PATROL_OPERATION"), "pause")
        self.host.lost.add("schedule_task")
        self.assertIsNone(self.host.answer(pending["hostCall"], self.lead))
        self.assertFalse(self.host.schedules[self.schedule]["enabled"])
        before = self.session_path.read_bytes()
        for facts in (
            (),
            (self.host.answer(call("list_scheduled_tasks")),),
            (self.host.answer(call("list_scheduled_tasks", scheduledTaskId=self.schedule)) |
             {"result": error("temporarily_unavailable")},),
        ):
            with self.subTest(facts=facts):
                out = self.action(self.settle(pending, *facts), "observe")
                self.assertEqual(out["request"]["purpose"], "settle")
                self.assertEqual(self.session_path.read_bytes(), before)
        self.action(self.settle(pending, self.host_state()), "idle_paused")
        hint = self.hint(self.submit_cli("wake", lead=self.lead), "resume")
        self.host.failures["schedule_task"] = [error("temporarily_unavailable")]
        failed = self.host.answer(hint["hostCall"], self.lead)
        old = self.session_path.read_bytes()
        wait = self.json_output(self.invoke(hint["checkCommand"], fact=failed, request=hint["request"]))
        self.action(wait, "observe")
        self.assertEqual(self.session_path.read_bytes(), old)
        self.assertFalse(self.host.schedules[self.schedule]["enabled"])
        self.hint_resume(self.hint(self.submit_cli("wake", lead=self.lead), "resume"))

    def test_failed_pause_ends_with_running_patrols(self):
        self.boot()
        pending = self.pause(settled=False)
        self.host.failures["schedule_task"] = [error("temporarily_unavailable")]
        fact = self.host.answer(pending["hostCall"], self.lead)
        again = self.action(self.settle(pending, fact), "observe")
        self.assertNotIn("hostCall", again)
        self.assertEqual(again["request"]["purpose"], "settle")
        self.running_after(self.check(self.reading(again)))
        self.action(self.scan(), "pause")


class Rebind(PatrolFixture):
    def test_interrupted_enable_adopts_its_schedule(self):
        for interruption in ("stopped", "lost"):
            with self.subTest(interruption=interruption):
                self.boot(bound=False)
                pending = self.action(self.check(), "rebind")
                if interruption == "lost":
                    self.host.lost.add("schedule_task")
                result = self.host.answer(call("schedule_task", title=pending["title"],
                                               bindToCurrentThread=True), self.lead)
                if interruption == "lost":
                    self.assertIsNone(result)
                self.assertEqual(len(self.host.schedules), 1)
                schedule, = self.host.schedules
                self.bind_recovery(self.action(self.check(), "rebind"))
                self.assertEqual(self.schedule, schedule)
                self.assertEqual(len([entry for _, entry in self.host.calls
                                      if entry["tool"] == "schedule_task"
                                      and "scheduledTaskId" not in entry["args"]]), 1)
                self.disable()
                self.close(self.gid)
                self.host.calls.clear()

    def test_schedule_deleted_while_idle_paused(self):
        self.boot()
        self.pause()
        old_id = self.schedule
        self.delete()
        hint = self.hint(self.submit_cli(lead=self.lead), "resume")
        missing = self.host.answer(hint["hostCall"], self.lead)
        self.assertEqual(missing["result"], error("task_not_found"))
        rebound = self.action(self.json_output(self.invoke(hint["checkCommand"], fact=missing,
                                                      request=hint["request"])), "rebind")
        self.hint(self.submit_cli("second", lead=self.lead), "settle")
        self.assertEqual(self.auto("status", *self.slot)["PATROL_OPERATION"], "rebind")
        self.bind_recovery(rebound)
        self.assertNotEqual(old_id, self.schedule)
        before = self.session_path.read_bytes()
        self.assertNotIn("autonomousPatrol", self.submit_cli("second", lead=self.lead))
        self.assertEqual(self.session_path.read_bytes(), before)

    def test_unsuitable_schedules_are_refused(self):
        self.boot(bound=False)
        for case in ("paused", "foreign", "title"):
            with self.subTest(case=case):
                out = self.action(self.check(), "rebind")
                fact = self.create(caller="former" if case == "foreign" else self.lead,
                                   enabled=case != "paused")
                sid = fact["result"]["scheduledTaskId"]
                if case == "title":
                    fact = self.host.answer(call("schedule_task", scheduledTaskId=sid, title="Unrelated"),
                                            self.lead)
                before = self.session_path.read_bytes()
                self.refuse(self.raw_check(dict(request=out["request"], answers=[fact])))
                self.assertEqual(self.session_path.read_bytes(), before)
                self.delete(sid)
        self.bind_recovery(self.action(self.check(), "rebind"))
        other = self.create()
        before = self.session_path.read_bytes()
        observe = self.observe()
        self.refuse(self.raw_check(dict(request=observe["request"], answers=[other])))
        self.assertEqual(self.session_path.read_bytes(), before)
        self.delete(other["result"]["scheduledTaskId"])
        self.assert_single_running()


class Takeover(PatrolFixture):
    def test_busy_takeover_stopped_after_the_deletion(self):
        for busy in (True, False):
            with self.subTest(busy=busy):
                self.boot()
                if busy:
                    self.submit_cli("first")
                old = self.schedule
                new = self.foreign_lead()
                boot = self.takeover(new)
                if busy:
                    self.hint(boot, "settle")
                out = self.action(self.scan(), "takeover")
                self.assertEqual(out["hostCall"], call("delete_scheduled_task", scheduledTaskId=old))
                self.host.lost.add("delete_scheduled_task")
                self.assertIsNone(self.host.answer(out["hostCall"], self.lead))
                orphan = self.create(caller=LEAD)["result"]["scheduledTaskId"]
                self.assertNotEqual(orphan, old)
                hint = self.hint(self.submit_cli("second", lead=new), "settle")
                check = self.action(self.json_output(self.invoke(hint["checkCommand"])), "observe")
                self.bind_recovery(self.check(self.reading(check)))
                self.assertNotIn("autonomousPatrol", self.submit_cli("second", lead=new))
                self.assertEqual(self.state()["schedule"]["transfers"], 1)
                self.disable()
                self.assertEqual(self.host.schedules, {})

    def test_return_to_the_first_window(self):
        self.boot(bound=False)
        self.bind_recovery(self.action(self.check(), "rebind"))
        new = self.foreign_lead()
        self.takeover(new)
        out = self.action(self.scan(), "takeover")
        self.host.answer(out["hostCall"], new)
        pending = self.action(self.after_deletion(out), "rebind")
        self.host.thread(new).update(activeRunId="in-flight", status="running")
        self.takeover(LEAD)
        waiting = self.action(self.scan(), "wait")
        self.assertNotIn("hostCall", waiting)
        self.host.lost.add("schedule_task")
        self.assertIsNone(self.host.answer(call("schedule_task", title=pending["title"],
                                                 bindToCurrentThread=True), new))
        self.host.thread(new).update(activeRunId=None, status="idle", pendingRequestCount=0)
        self.bind_recovery(self.scan())
        self.assertEqual(self.state()["schedule"]["transfers"], 2)
        self.assert_single_running()
        self.disable()
        self.assertEqual(self.host.schedules, {})

    def test_late_creation_of_a_former_lead(self):
        self.boot(bound=False)
        pending = self.action(self.check(), "rebind")
        new = self.foreign_lead()
        self.takeover(new)
        for fields in (dict(activeRunId="run", pendingRequestCount=0, status="idle"),
                       dict(activeRunId=None, pendingRequestCount=1, status="idle"),
                       dict(activeRunId=None, pendingRequestCount=0, status="running")):
            with self.subTest(fields=fields):
                self.host.thread(LEAD).update(fields)
                self.action(self.scan(), "wait")
                self.assertEqual(self.host.schedules, {})
        self.host.answer(call("schedule_task", title=pending["title"], bindToCurrentThread=True), LEAD)
        self.host.threads.pop(("local", LEAD), None)
        self.bind_recovery(self.scan())
        before = self.session_path.read_bytes()
        self.refuse(self.raw_check(lead=LEAD))
        self.assertEqual(self.session_path.read_bytes(), before)


class Messages(PatrolFixture):
    def test_second_message_after_acknowledgement_and_rotation(self):
        self.boot()
        self.pause()
        self.submit_cli("work")
        ids = set()
        for dispatcher, epoch in ((DISPATCHER, 1), (DISPATCHER, 1), ("dispatcher-next", 2)):
            if epoch == 2:
                self.rotate_dispatcher(dispatcher)
            out = self.flow("group", "claim", "--group", self.gid, "--dispatcher", dispatcher,
                            "--epoch", epoch)
            note = self.hint(out, "notify")["notification"]
            self.assertNotIn(note["notificationId"], ids)
            ids.add(note["notificationId"])
            self.assertEqual(note["epoch"], epoch)
            pending = self.send_notice(note, dispatcher=dispatcher)
            self.assertNotIn("autonomousPatrol", pending)
            again = self.flow("group", "claim", "--group", self.gid, "--dispatcher", dispatcher,
                              "--epoch", epoch)
            self.assertEqual(self.dispatcher_note(again)["notificationId"], note["notificationId"])
            repeat = self.send_notice(note, dispatcher=dispatcher)
            self.assertEqual(repeat["outbox"]["outboxId"], pending["outbox"]["outboxId"])
            self.deliver_notice(note, dispatcher=dispatcher)
            self.assertGreater(self.host.thread(self.lead)["pendingRequestCount"], 0)
            self.host.thread(self.lead)["pendingRequestCount"] = 0
            self.assertFalse(self.host.schedules[self.schedule]["enabled"])
        self.hint_resume(self.hint(self.submit_cli("work", lead=self.lead), "resume"))


class Rollback(PatrolFixture):
    def test_rollback_leaves_an_enabled_previous_schedule(self):
        self.boot()
        original_id = self.schedule
        previous = self.host.schedules[original_id]["prompt"]
        paused = self.pause()
        self.update(prompt="Current grouped template")
        fact = self.update(enabled=True, prompt=previous)
        self.running_after(self.settle(paused, fact))
        self.assertEqual(self.schedule, original_id)
        self.assertEqual(self.host.schedules[original_id]["prompt"], previous)
        self.assertEqual(self.auto("status", *self.slot)["PATROL_STATE"], "active")
