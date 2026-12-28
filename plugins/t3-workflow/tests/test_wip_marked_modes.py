"""Direct and cross-repository Worker intents and evidence."""
from concurrent.futures import ThreadPoolExecutor

from retirement_support import RetirementFixture
from sidebar_support import DISPATCHER, LEAD, WORKER
from wip_support import MarkedFixture


NEXT = "mcp:launch:replacement"
OLD = "2000-01-01T00:00:00Z"


class Direct(MarkedFixture):
    def test_direct_launch_pause_resume_and_release(self):
        gid = self.source()
        command = self.direct(gid)
        launch = self.outcome(self.prepare_direct(gid, command), "ready")
        self.assertEqual(launch["marker"], f"[t3-xrepo:{gid}:{command}]")
        self.worktree = self.linked_worktree(self.repo, "direct-worker")
        self.bind_worker(gid, task="task-b")
        self.finish(gid, command)
        lease = self.lease(command)
        pages = self.pages([self.message(launch["marker"])], self.worktree, project="project-a")
        self.outcome(self.observe(lease, pages=pages, idle=True), "released")
        command = self.choice(gid, command)
        resumed = self.outcome(self.prepare_direct(gid, command), "ready")
        self.used(1)
        run = self.message(resumed["marker"], ordinal=2, position=1)
        evidence = self.pages([run], self.worktree, project="project-a")
        self.finish(gid, command, "--worker-read", self.file(evidence))
        self.used(0)

    def test_repeat_window_and_rotation(self):
        gid = self.source()
        command = self.direct(gid)
        ready = self.outcome(self.prepare_direct(gid, command), "ready")
        self.assertEqual(self.prepare_direct(gid, command), ready)
        self.edit(gid, lambda record: record["commands"][command].update(sendIntentAt=OLD))
        self.outcome(self.prepare_direct(gid, command), "reconcile_required")
        self.rotate(gid, NEXT)
        self.claimed(gid, command, NEXT, 2)
        self.outcome(self.prepare_direct(gid, command, dispatcher=NEXT, epoch=2), "reconcile_required")
        self.used(1)

    def test_rejected_steer_keeps_live_launch_lease(self):
        gid = self.source()
        command = self.direct(gid)
        self.outcome(self.prepare_direct(gid, command), "ready")
        self.bind_worker(gid, task="task-b")
        self.finish(gid, command)
        steer = self.choice(gid, command, "task.steer")
        self.outcome(self.prepare_direct(gid, steer), "wip_observation_required")
        marker = f"[t3-xrepo:{gid}:{command}]"
        launch = self.message(marker)
        live = self.pages([launch], self.worktree, project="project-a", runs={1: "running"},
                          status="running", activeRunId=launch["runId"])
        self.outcome(self.prepare_direct(gid, steer, "--worker-read", self.file(live)), "ready")
        admission = self.lease(steer)["admissionId"]
        self.finish(gid, steer, "--status", "rejected", "--error", "user_confirmed_absent: fixture")
        self.assertEqual(self.lease(command)["admissionId"], admission)
        self.used(1)


class CrossRepository(MarkedFixture):
    def test_launch_pause_resume_and_release(self):
        gid = self.source()
        launch, path, messages = self.bound(gid)
        lease = self.lease(launch)
        self.assertEqual(lease["sourceProject"]["name"], self.repo.name)
        self.assertEqual(lease["executionProject"]["name"], self.other.name)
        self.outcome(self.observe(lease, pages=self.pages(messages, path), idle=True), "released")
        resolve = self.choice(gid, launch)
        self.intent(gid, resolve)
        send = self.outcome(self.worker("worker-send", gid, resolve), "ready")
        messages.append(self.message(send["hostCall"]["args"]["message"], ordinal=2, position=1))
        self.finish(gid, resolve, "--worker-read", self.file(self.pages(messages, path)))
        self.used(0)

    def test_resolution_waits_for_release_and_fifo(self):
        gid = self.source()
        launch, path, messages = self.bound(gid)
        resolve = self.choice(gid, launch)
        before = self.records()
        required = self.outcome(self.intent(gid, resolve), "wip_observation_required")
        self.assertEqual(self.records(), before, "unproven resolution must leave the intent and decision unchanged")
        self.cap(1)
        older = self.declared(gid, task="older", request="older")
        ticket = self.queued(self.intent(gid, older), 1, stage=None)
        result = self.observe(self.lease(launch), pages=self.pages(messages, path), idle=True)
        self.assertEqual(result["admissionId"], required["admissionId"])
        self.wake(result, ticket, DISPATCHER)
        self.queued(self.intent(gid, resolve), 2, stage=None)

    def test_steer_joins_only_a_live_run(self):
        gid = self.source()
        launch, path, messages = self.bound(gid)
        steer = self.choice(gid, launch, "task.steer")
        before = self.records()
        self.outcome(self.intent(gid, steer), "wip_observation_required")
        self.assertEqual(self.records(), before)
        live = self.pages(messages, path, runs={1: "running"}, status="running", activeRunId=messages[0]["runId"])
        self.finish(gid, steer, "--status", "dispatched", "--worker-read", self.file(live))
        self.used(1)
        lease = self.lease(steer)
        self.assertIn(launch, lease["commands"])
        self.outcome(self.observe(lease, pages=self.pages(messages, path), idle=True), "held")
        self.used(1)

    def test_steer_and_observe_run_in_either_order(self):
        group = self.source()
        for order in ("observation first", "steer first", "concurrent"):
            with self.subTest(order=order):
                launch, path, messages = self.bound(
                    group,
                    task=order.replace(" ", "-"), request=order.replace(" ", "-"),
                    thread=f"worker-{order.replace(' ', '-')}", name=order.replace(" ", "-"))
                task = order.replace(" ", "-")
                thread = f"worker-{task}"
                # The read was saved before the steer could join this lease.
                active = self.pages(messages, path, thread=thread, runs={1: "running"},
                                    status="running", activeRunId=messages[0]["runId"])
                lease = self.lease(launch)
                observation = self.observation_arguments(lease, thread=thread, pages=active, idle=False)
                steer = f"steer-{task}"
                self.submit_command(group, "task.steer", steer, task=task, summary="Continue")
                self.claimed(group, steer)
                dispatch = ["group", "complete", *self.owner(group, steer), "--status", "dispatched",
                            "--no-send", "--worker-read", self.file(active)]
                if order == "concurrent":
                    completed = self.pages(messages, path, thread=thread)
                    observation = self.observation_arguments(lease, thread=thread, pages=completed, idle=True)
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        observing = pool.submit(self.raw, "t3-flow.py", *observation)
                        sending = pool.submit(self.raw, "t3-flow.py", *dispatch)
                        observed = self.answer(observing.result(), "concurrent observation")
                        self.answer(sending.result(), "concurrent steer")
                elif order == "observation first":
                    observed = self.flow(*observation)
                    self.flow(*dispatch)
                else:
                    self.flow(*dispatch)
                    observed = self.flow(*observation)
                joined = self.lease(steer)
                if observed.get("outcome") == "released" and order == "concurrent":
                    # The end may linearize before a steer can join; that steer gets a new admission.
                    self.assertNotEqual(joined["admissionId"], lease["admissionId"])
                else:
                    self.outcome(observed, "held")
                    self.assertEqual(joined["admissionId"], lease["admissionId"])
                self.used(1)
                self.outcome(self.deleted_observation(joined, thread=thread), "released")

    def test_send_crashed_before_intent_is_executable_after_rotation(self):
        for boundary in ("before", "after"):
            with self.subTest(boundary=boundary):
                # Use an independent group and registry for the two outcomes.
                case = CrossRepository()
                try:
                    case.setUp()
                    case.send_intent_crash(boundary)
                finally:
                    case.doCleanups()

    def send_intent_crash(self, boundary):
        gid = self.source()
        launch, path, messages = self.bound(gid)
        lease = self.lease(launch)
        steer = self.choice(gid, launch, "task.steer")
        live = self.pages(messages, path, runs={1: "running"}, status="running", activeRunId=messages[0]["runId"])
        proof = ["--worker-read", self.file(live)]
        args = ["group", "complete", *self.owner(gid, steer), "--status", "dispatched", "--no-send", *proof]
        origin, = self.records()
        self.expect_crash(origin, boundary, *args)
        if boundary == "after":
            self.edit(gid, lambda record: record["commands"][steer].update(sendIntentAt=OLD))
            self.outcome(self.worker("worker-send", gid, steer), "reconcile_required")
        self.rotate(gid, NEXT)
        self.claimed(gid, steer, NEXT, 2)
        self.clock(301, "wip", "recover")
        if boundary == "before":
            self.finish(gid, steer, "--status", "dispatched", *proof, dispatcher=NEXT, epoch=2)
        expected = "ready" if boundary == "before" else "reconcile_required"
        self.outcome(self.worker("worker-send", gid, steer, NEXT, 2), expected)
        self.assertEqual(self.lease(steer)["admissionId"], lease["admissionId"])
        self.used(1)


class Observing(MarkedFixture):
    def test_deleted_thread_releases_only_its_own_lease(self):
        gid = self.source()
        first, _, _ = self.bound(gid)
        second, _, _ = self.bound(gid, task="second", request="second",
                                  thread="mcp:launch:worker-other", name="worker-other")
        lease = self.lease(first)
        self.outcome(self.deleted_observation(lease, code="timeout"), "held")
        self.used(2)
        self.assertTrue(self.lease(first)["suspect"])
        self.outcome(self.deleted_observation(lease), "released")
        self.lease(second)
        self.used(1)

    def test_unproven_observations_release_nothing(self):
        gid = self.source()
        launch, path, messages = self.bound(gid)
        lease = self.lease(launch)
        for pages, idle in ((self.pages(messages, path, runs={1: "running"}), False),
                            (self.pages([], path), True),
                            (self.pages([self.message("No marker")], path), True)):
            with self.subTest(pages=pages, idle=idle):
                self.outcome(self.observe(lease, pages=pages, idle=idle), "held")
                self.assertTrue(self.lease(launch)["suspect"])
                self.used(1)

    def test_closure_and_settlement(self):
        gid = self.source()
        launch, path, _ = self.bound(gid)
        self.lease(launch)
        self.settled(gid, path)
        self.used(0)
        self.flow("group", "close", "--group", gid, "--lead", LEAD, "--reason", "verified settlement")
        self.used(0)

    def test_forced_close_drops_tickets_and_offers(self):
        gid = self.source()
        holder, _, _ = self.bound(gid)
        self.cap(1)
        first = self.declared(gid, task="first", request="first")
        second = self.declared(gid, task="second", request="second")
        self.queued(self.intent(gid, first), 1, stage=None)
        self.queued(self.intent(gid, second), 2, stage=None)
        self.cap(2)
        self.assertTrue(self.inspect()["tickets"][0]["offerId"])
        self.close(gid)
        self.clock(24 * 3600, "wip", "recover")
        self.assertEqual(self.inspect()["tickets"], [], "forced close must drop waiting tickets and offers")
        self.assertTrue(self.lease(holder)["orphan"], "forced close must keep an unproven lease")
        self.used(1)

    def test_unbound_recovery_schedule_allows_retirement_preflight(self):
        case = RetirementFixture()
        try:
            case.setUp()
            scheduler = MarkedFixture()
            try:
                scheduler.setUp()
                scheduler.cap(1)
                gid = scheduler.source()
                scheduler.launched(gid)
                waiter = scheduler.declared(gid, task="waiting", request="waiting")
                recovery = scheduler.queued(scheduler.intent(gid, waiter), 1, stage=None)["recovery"]
                scheduler.flow("wip", "arm", "--arm", recovery["armId"])
                call = recovery["hostCall"]["args"]
                case.host.schedule(call["clientRequestId"], thread=None, title=call["title"], freshSession=True)
                result = case.preflight()
                codes = {problem["code"] for problem in result["blockers"]} | set(result["reasons"])
                self.assertNotIn("schedule_unknown", codes,
                                 "an unbound recovery schedule cannot block retirement")
            finally:
                scheduler.doCleanups()
        finally:
            case.doCleanups()

    def test_retirement_releases_a_proven_marked_worker(self):
        case = RetirementFixture()
        try:
            case.setUp()
            gid = case.unit()
            task = "retire-worker"
            path = case.tree(task)
            case.submit(gid, "launch", "task.launch", task=task, transportMode="local-direct-legacy")
            case.claim(gid, "launch")
            launch = self.outcome(case.flow("group", "prepare-direct", "--group", gid, "--command", "launch",
                                            "--dispatcher", DISPATCHER, "--epoch", 1), "ready")
            case.host.add(WORKER, worktreePath=str(path), branch=f"feat/{task}")
            case.host.message(WORKER, launch["marker"])
            case.host.finish(WORKER)
            case.bind_worker(gid, task=task, status="completed")
            case.complete(gid, "launch")
            self.used(1)
            case.approve()
            case.drive()
            self.used(0)
        finally:
            case.doCleanups()
