"""Admission routes, FIFO authority and scoped ceilings."""
from concurrent.futures import ThreadPoolExecutor

from wip_support import CodingFixture, MarkedFixture, QUEUED


class Admission(CodingFixture):
    def test_three_slots_over_repositories_and_groups(self):
        self.fill()
        self.request("fourth")
        before = self.origin_bytes("fourth")
        ticket = self.queued(self.start("fourth"), 1)
        self.assertEqual(self.origin_bytes("fourth"), before, "queueing must preserve origin and permit bytes")
        with self.request_context("fourth"):
            claim = self.flow("group", "claim", *self.group_flags(self.launch_id))
        self.assertEqual([item["ticketId"] for item in claim["wipTickets"]], [ticket["ticketId"]])
        self.used(3)

    def test_race_for_the_last_slot(self):
        self.fill(2)
        for name in ("left", "right"):
            self.request(name)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.raw, "t3-flow.py", *self.requests[name]["initial_args"],
                                   repo=self.requests[name]["repo"]) for name in ("left", "right")]
            results = [self.answer(future.result(), "each contender must return a control answer")
                       for future in futures]
        self.assertEqual(sum(reply.get("outcome") == QUEUED for reply in results), 1,
                         "one contender must queue in the last-slot race")
        self.assertEqual(sum("clientRequestId" in reply for reply in results), 1)
        self.used(3)

    def test_fifo_wakes_and_claims(self):
        self.fill(bind_first=True)
        for name in ("first", "second", "newcomer"):
            self.request(name)
        first = self.queued(self.start("first"), 1)
        second = self.queued(self.start("second"), 2)
        self.wake(self.finish_run("holder-0"), first, "dispatcher-first")
        self.queued(self.start("newcomer"), 3)
        self.assertIn("clientRequestId", self.start("first", bind=True))
        self.wake(self.finish_run("first"), second, "dispatcher-second")
        self.assertIn("clientRequestId", self.start("second"))
        self.used(3)

    def test_v1_task_behind_grouped_leases(self):
        self.fill(bind_first=True)
        self.request("legacy", grouped=False)
        waiting = self.queued(self.start("legacy"), 1)
        self.wake(self.finish_run("holder-0"), waiting, "coordinator-legacy")
        self.assertIn("clientRequestId", self.start("legacy"))
        self.used(3)

    def test_project_ceiling_and_execution_project(self):
        self.request("same-project-holder", repo=self.source_repo)
        self.request("same-project-waiter", repo=self.source_repo)
        self.request("elsewhere")
        self.cap(1, repo=self.source_repo)
        self.assertIn("clientRequestId", self.start("same-project-holder"))
        reply = self.queued(self.start("same-project-waiter"), 1)
        self.assertEqual(reply["reason"], "project_full")
        self.assertIn("clientRequestId", self.start("elsewhere"))
        self.used(2)
        with self.marked_fixture() as marked:
            gid = marked.source()
            marked.cap(1, repo=marked.other)
            first = marked.declared(gid)
            marked.intent(gid, first)
            lease = marked.lease(first)
            self.assertEqual(lease["executionProject"]["name"], marked.other.name)
            self.assertNotEqual(lease["sourceProject"], lease["executionProject"])
            second = marked.declared(gid, task="second", request="second")
            response = marked.queued(marked.intent(gid, second), 1, stage=None)
            self.assertEqual(response["reason"], "project_full")


class Routes(CodingFixture):
    def test_exempt_planning_at_full_capacity(self):
        self.fill()
        for tier in ("tdd", "single-track"):
            with self.subTest(tier=tier):
                self.request(tier, tier=tier, authorized=False)
                self.assertIn("clientRequestId", self.start(tier, bind=True))
                self.used(3)
        for approval in (False, True):
            with self.subTest(planning_approval=approval):
                name = self.request(f"planning-{int(approval)}", tier="tdd", authorized=False)
                self.start(name, bind=True)
                with self.request_context(name):
                    args = self.continuation(self.pause(approval=approval), approval=approval)
                    self.assertIn("clientRequestId", self.flow(*args),
                                  "TDD planning continuation must be exempt at full occupancy")
                    self.used(3)

    def test_counted_routes_at_full_capacity(self):
        transitions = []
        for stage in (2, 3):
            for commanded in (False, True):
                name = self.request(f"tdd-{stage}-{int(commanded)}", tier="tdd")
                self.start(name, bind=True)
                with self.request_context(name):
                    self.consume(self.worker_result())
                    if stage == 3:
                        second = self.flow(*self.next_stage(2))
                        self.bind_stage(second, 2)
                        self.calibrate()
                        self.consume_stage(self.worker_result(), 2)
                    transitions.append((name, stage, commanded, self.next_stage(stage, commanded=commanded)))
        self.fill()
        for name, stage, commanded, args in transitions:
            with self.subTest(stage=stage, commanded=commanded):
                with self.request_context(name):
                    self.queued(self.flow(*args), stage=stage)
        for name, tier, cr, grouped in (
            ("small", "small-direct", "ui-light", True),
            ("standard", "single-track", "standard", True),
            ("single", "single-track", "ui-light", True),
            ("v1", "small-direct", "ui-light", False),
        ):
            with self.subTest(route=name):
                self.request(name, tier=tier, cr=cr, grouped=grouped)
                self.queued(self.start(name))

        with self.marked_fixture() as marked:
            gid = marked.source()
            marked.cap(1)
            marked.launched(gid)
            direct = marked.direct(gid, task="direct")
            marked.queued(marked.prepare_direct(gid, direct), 1, stage=None)
            local = marked.declared(gid, task="local", request="local")
            marked.queued(marked.intent(gid, local), 2, stage=None)
            linked = marked.declared(gid, task="linked", request="linked", selection=marked.linked_selection())
            marked.intent(gid, linked)
            marked.outcome(marked.worker("worker-launch", gid, linked), "ready")
            marked.used(1)

    def test_single_track_approval_is_counted(self):
        self.fill()
        self.request("approval", tier="single-track", authorized=False)
        self.start("approval", bind=True)
        with self.request_context("approval"):
            args = self.approval()
            self.queued(self.flow(*args), 1)


class Preferences(CodingFixture):
    def test_scopes_revisions_and_limits(self):
        read = self.answer(self.preferences_cap(), "read default ceiling")
        self.assertEqual(read.get("effective"), {"global": 3, "project": None},
                         "unset global ceiling must default to three")
        revision = read["revision"]
        for value in (-1, 1025, "true", "1.5"):
            with self.subTest(value=value):
                result = self.preferences_cap("global", "--set", value, "--revision", revision)
                self.assertNotEqual(result.returncode, 0, "invalid ceiling must be rejected")
        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = [pool.submit(self.preferences_cap, "global", "--set", value, "--revision", revision)
                      for value in (1, 2)]
        winners = [result for write in writes if (result := write.result()).returncode == 0]
        self.assertEqual(len(winners), 1, "only one writer with the same revision can commit")
        winner = self.answer(winners[0], "winning preference write")
        current = self.answer(self.preferences_cap(), "read after concurrent writes")
        self.assertEqual(current["configured"], winner["configured"])
        self.assertEqual(self.cap(0)["effective"]["global"], 0)
        stale = self.preferences_cap("global", "--set", 2, "--revision", revision)
        self.assertNotEqual(stale.returncode, 0, "stale revision must reject a write")
        self.assertEqual(self.cap(1024, repo=self.repo)["effective"]["project"], 1024)
        self.assertIsNone(self.cap(None, repo=self.repo)["effective"]["project"])
        self.assertEqual(self.cap(None)["effective"]["global"], 3)

    def test_raised_or_removed_ceiling_wakes_waiters(self):
        self.fill()
        self.request("waiter")
        self.request("second")
        first = self.queued(self.start("waiter"), 1)
        second = self.queued(self.start("second"), 2)
        self.wake(self.cap(4), first, "dispatcher-waiter")
        self.wake(self.cap(0), second, "dispatcher-second")

    def test_invalid_cap_refuses_and_invalid_metrics_does_not(self):
        self.request("invalid")
        self.preferences(global_layer={"wipCap": True})
        request = self.requests["invalid"]
        with self.subTest(preference="wipCap"):
            self.failure(self.raw("t3-flow.py", *request["initial_args"], repo=request["repo"]), "invalid wip cap")
        with self.subTest(preference="project wipCap"):
            self.preferences(project={self.project_key(request["repo"]): {"wipCap": "invalid"}})
            self.failure(self.raw("t3-flow.py", *request["initial_args"], repo=request["repo"]), "invalid wip cap")
        with self.subTest(preference="metrics"):
            self.preferences(metrics="invalid")
            self.request("metrics")
            self.assertIn("clientRequestId", self.start("metrics"), "invalid metrics must not prevent coding")


class Preserved(MarkedFixture):
    def test_undeclared_and_linked_launches_are_not_counted(self):
        gid = self.source()
        self.submit_command(gid, "task.launch", "ordinary", task="ordinary", transportMode="remote-legacy")
        self.claimed(gid, "ordinary")
        self.bind_worker(gid, task="ordinary", environment="env-linked")
        self.finish(gid, "ordinary")
        command = self.declared(gid, selection=self.linked_selection())
        self.intent(gid, command)
        self.outcome(self.worker("worker-launch", gid, command), "ready")
        answer = self.flow("wip", "inspect", "--json")
        if answer.get("outcome") != "not_implemented":
            self.assertEqual(answer["leases"], [], "linked and undeclared runs must hold no local lease")
