from lead_rotate_support import LEAD, LeadFixture


class PatrolScenario(LeadFixture):
    def start_patrol(self, *, paused):
        self.start(bound=True, enable=True)
        if paused:
            self.pause()
        return self.state()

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

    def test_watched_pull_request_moves_after_the_patrol(self):
        """The host shows the former lead as `waiting` until the later step ends its watch."""
        for paused in (False, True):
            with self.subTest(paused=paused):
                self.start_patrol(paused=paused)
                url = self.host.add_pr(1)
                self.rotate()
                self.assertEqual(self.host.read(LEAD)["thread"]["status"], "waiting")
                # An open pull request that a lead is linked to is work, so it resumes a paused session.
                self.move_patrol(enabled=True, resumes=paused)
                self.advance()
                self.assertEqual(self.host.watches, {(self.lead, url)})
                self.assertTrue(self.host.thread(LEAD)["archived"])

    def waive_after_delete(self, *, rebinding=False):
        self.start_patrol(paused=True)
        self.rotate()
        check = self.check()
        while check["action"] == "observe":
            check = self.check(self.reading(check))
        self.assertEqual(check["action"], "takeover")
        self.host.answer(check["hostCall"], self.lead)
        if rebinding:
            # The rebind makes the session active again, so only the marker of the first rotation still says "paused".
            check = self.check()
            while check["action"] == "observe":
                check = self.check(self.reading(check))
            self.assertEqual(check["action"], "rebind")
        self.outcome(self.rotation("finish", "--waive", "Confirmed"), "finished")

    def test_missing_schedule_after_waive_prepare_and_cancel(self):
        self.waive_after_delete()
        self.prepare_rotation(confirmation="message:second")
        self.outcome(self.rotation("cancel"), "cancelled")
        self.move_patrol(enabled=False)

    def test_second_rotation_in_between(self):
        for rebinding in (False, True):
            with self.subTest(rebinding=rebinding):
                self.waive_after_delete(rebinding=rebinding)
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
