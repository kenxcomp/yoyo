from lead_rotate_support import LeadFixture, call


class PatrolScenario(LeadFixture):
    def start_patrol(self, *, paused):
        self.start(bound=True, enable=True)
        if paused:
            self.pause()
        return self.state()

    def move_patrol(self, *, enabled, interrupt=None, inject=None, legacy=False):
        """Drive the existing patrol protocol using the answer that names the next step."""
        observed = None
        interrupted = False
        for _ in range(16):
            output = self.check(observed)
            action = output["action"]
            if action in ("active", "idle_paused") and not output.get("hostCall"):
                self.assertEqual(action, "active" if enabled else "idle_paused")
                break
            if action == "rebind":
                if not legacy:
                    self.assertIs(output.get("enabled"), enabled if inject is None else False)
                request = call("schedule_task", title=output["title"], prompt=output.get("prompt", "Grouped patrol"),
                               bindToCurrentThread=True, enabled=output.get("enabled", True))
            else:
                request = output.get("hostCall")
            observed = self.reading(output)
            if request:
                tag = request["tool"]
                if interrupt == (tag, "before") and not interrupted:
                    interrupted = True
                    observed = None
                    continue
                result = self.host.answer(request, self.lead)
                if action == "rebind" and inject:
                    inject()
                    inject = None
                if interrupt == (tag, "after") and not interrupted:
                    interrupted = True
                    observed = None
                    continue
                if result is not None:
                    observed["answers"].append(result)
        else:
            self.fail("patrol did not settle")
        if interrupt:
            self.assertTrue(interrupted, interrupt)
        self.assertEqual(len(self.host.schedules), 1)
        schedule = self.host.schedules[0]
        self.assertEqual(schedule["boundThreadId"], self.lead)
        self.assertIs(schedule["enabled"], enabled)
        self.schedule = schedule["scheduledTaskId"]
        self.assertEqual(self.auto("status", *self.slot)["SCHEDULED_TASK_ID"], self.schedule)

    def transfer_session(self, *, paused):
        before = self.start_patrol(paused=paused)
        self.rotate()
        self.move_patrol(enabled=not paused)
        after = self.state()
        for key in ("sessionId", "decisions", "allowMergeTargets", "idleHeartbeats", "coordinatorKey"):
            self.assertEqual(after.get(key), before.get(key), key)
        self.assertEqual(after["coordinatorThreadId"], self.lead)
        self.assertEqual(after["coordinatorLink"], self.host.thread(self.lead)["link"])


class Rotation(PatrolScenario):
    def test_idle_session_ends_with_a_disabled_schedule(self):
        self.transfer_session(paused=True)

    def test_active_session_ends_with_an_enabled_schedule(self):
        self.transfer_session(paused=False)

    def test_interruption_around_each_host_call(self):
        for tool in ("delete_scheduled_task", "schedule_task"):
            for side in ("before", "after"):
                with self.subTest(tool=tool, side=side):
                    self.start_patrol(paused=True)
                    self.rotate()
                    self.move_patrol(enabled=False, interrupt=(tool, side))

    def test_work_during_the_move_resumes(self):
        self.start_patrol(paused=True)
        self.rotate()
        self.move_patrol(enabled=True, inject=lambda: self.submit_cli("new-work", lead=self.lead))

    def waive_after_delete(self):
        self.start_patrol(paused=True)
        self.rotate()
        check = self.check()
        while check["action"] == "observe":
            check = self.check(self.reading(check))
        self.assertEqual(check["action"], "takeover")
        self.host.answer(check["hostCall"], self.lead)
        self.outcome(self.rotation("finish", "--waive", "Confirmed"), "finished")

    def test_missing_schedule_after_waive_prepare_and_cancel(self):
        self.waive_after_delete()
        self.prepare_rotation(confirmation="message:second")
        self.outcome(self.rotation("cancel"), "cancelled")
        self.move_patrol(enabled=False)

    def test_second_rotation_in_between(self):
        self.waive_after_delete()
        self.host.wake(self.lead, "Yes, rotate again")
        self.rotate(confirmation="message:second")
        self.move_patrol(enabled=False)

    def test_finished_migration_repairs_as_enabled(self):
        self.start_patrol(paused=True)
        self.rotate()
        self.move_patrol(enabled=False)
        self.outcome(self.rotation("finish", "--waive", "Confirmed"), "finished")
        self.submit_cli("work", lead=self.lead)
        resume = self.check()
        if resume["action"] == "observe":
            resume = self.check(self.reading(resume))
        self.assertEqual(resume["action"], "resume")
        self.action(self.settle(resume, self.host.answer(resume["hostCall"], self.lead)), "active")
        self.delete()
        self.move_patrol(enabled=True)


class Preserved(PatrolScenario):
    def test_plain_takeover_still_ends_enabled(self):
        self.start_patrol(paused=True)
        self.host.add("third", runCount=0, status="completed")
        self.host.finish(self.lead)
        self.takeover("third")
        self.move_patrol(enabled=True, legacy=True)
