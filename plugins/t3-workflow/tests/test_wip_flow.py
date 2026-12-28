"""Flow pauses, terminal releases and historical compatibility."""
import json

from sidebar_support import digest
from wip_support import CodingFixture


class Pausing(CodingFixture):
    def test_pause_wakes_next_and_resume_waits(self):
        self.fill(bind_first=True)
        self.request("older")
        older = self.queued(self.start("older"), 1)
        with self.request_context("holder-0"):
            paused = self.pause()
            self.wake(paused, older, "dispatcher-older")
            args = self.continuation(paused)
            self.queued(self.flow(*args), 2)
        self.assertIn("clientRequestId", self.start("older", bind=True))
        self.finish_run("older")
        with self.request_context("holder-0"):
            self.assertIn("clientRequestId", self.flow(*args))

    def test_changed_host_and_rotation_keep_the_place(self):
        self.fill(bind_first=True)
        name = self.request("rotating")
        with self.request_context("holder-0"):
            paused = self.pause()
            args = self.continuation(paused)
        self.start(name, bind=True)
        with self.request_context("holder-0"):
            original = self.queued(self.flow(*args), 1)
            replacement = "dispatcher-new"
            self.flow("group", "bind-dispatcher", "--group", self.group_id,
                      "--dispatcher", replacement, "--rotate", "--dead-evidence", "fixture", "--no-send")
            self.flow("group", "claim", "--group", self.group_id, "--dispatcher", replacement,
                      "--epoch", 2, "--command", "continue")
            settings = self.prefs.with_name("model-settings.json")
            settings.write_text(
                '{"version":1,"global":{"HOST":{"provider":"antigravity","model":"gemini-4-neon",'
                '"effort":"low","effortKey":"thought_level"}},"projects":{},"threads":{},'
                '"tasks":{},"presets":{}}', encoding="utf-8")
            settings.chmod(0o600)
            selection = self.batch("fresh")["modelSelection"]
            self.assertNotEqual(selection, self.selection, "HOST preference must change the selection")
            for flag, value in (("--dispatcher-thread", replacement), ("--epoch", 2), ("--batch", "fresh"),
                                ("--selection", self.file("fresh-selection", selection))):
                args[args.index(flag) + 1] = value
            again = self.queued(self.flow(*args), 1)
            self.assertEqual(again["ticketId"], original["ticketId"])
        self.wake(self.finish_run(name), original, replacement)
        with self.request_context("holder-0"):
            admitted = self.flow(*args)
            self.assertIn("clientRequestId", admitted)
            # A send to an existing thread carries no selection. The record names the one that `bind` will require.
            record = json.loads((self.repo / ".git/t3-flow-v1" / self.flow_origin()).read_bytes())
            self.assertEqual((record["batch"], record["selection"]), ("fresh", digest(selection)),
                             "resumed request must use the freshly selected HOST")

    def test_decision_completes_only_after_dispatch(self):
        self.fill(bind_first=True)
        with self.request_context("holder-0"):
            paused = self.pause()
            args = self.continuation(paused)
            complete = ["group", "complete", *self.group_flags("continue"), "--no-send"]
            result = self.raw("t3-flow.py", *complete)
            self.failure(result, "wip_dispatch_missing")
            self.assertIn("clientRequestId", self.flow(*args))
            self.flow(*complete)

    def test_v1_waiter_resumes_after_wake_and_repair(self):
        self.fill(bind_first=True)
        legacy = self.request("legacy", grouped=False)
        ticket = self.queued(self.start(legacy), 1)
        (self.registry / "registry.json").write_bytes(b"damaged")
        self.outcome(self.flow("wip", "repair"), "restored")
        self.wake(self.finish_run("holder-0"), ticket, "coordinator-legacy")
        self.assertIn("clientRequestId", self.start(legacy, bind=True))


class Terminal(CodingFixture):
    events = ("blocked", "failed", "decision.required", "success")

    def terminal_matrix(self, stage, cases):
        for tier, cr, grouped, kinds in cases:
            for kind in kinds:
                label = f"{tier}-{cr}-{stage}-{int(grouped)}-{kind.replace('.', '-')}"
                with self.subTest(tier=tier, stage=stage, grouped=grouped, event=kind):
                    before = self.flow("wip", "inspect", "--json").get("ceilings", {})
                    used = before.get("global", {}).get("used", 0)
                    self.request(label, tier=tier, cr=cr, grouped=grouped)
                    self.start(label, bind=True)
                    with self.request_context(label):
                        if stage >= 2:
                            self.consume(self.worker_result())
                            self.bind_stage(self.flow(*self.next_stage(2)), 2)
                        if stage == 3:
                            self.calibrate()
                            self.consume_stage(self.worker_result(), 2)
                            self.bind_stage(self.flow(*self.next_stage(3)), 3)
                            self.workflow("patch", stage="stage3-cr-pr")
                        incident = None
                        if kind == "success":
                            if stage == 2:
                                self.calibrate()
                            elif stage == 3 or tier == "small-direct":
                                head = self.git(self.worker, "rev-parse", "HEAD")
                                self.workflow("patch", stage="completed", crState={
                                    "verifiedSha": head, "lastReviewedHead": head,
                                    "reviewedBaseSha": self.head, "publishStatus": "local-only"})
                        elif kind == "decision.required":
                            incident = dict(event=kind, summary="Continue?",
                                            options=["Yes", "No"], recommendation="Yes")
                        else:
                            incident = dict(event=kind, summary="Fixture ended")
                            if kind == "failed":
                                incident["retryable"] = False
                        event = self.worker_result(incident)
                        if stage == 1:
                            self.consume(event)
                        else:
                            self.consume_stage(event, stage)
                        self.used(used)
                        self.assertFalse(any(lease["taskId"] == label for lease in self.inspect()["leases"]),
                                         "the terminal event must remove this task's lease")

    def test_no_lease_survives_a_terminal_event(self):
        self.terminal_matrix(1, (
            ("small-direct", "ui-light", True, self.events),
        ))

    def test_no_lease_survives_single_track_stage_one(self):
        self.terminal_matrix(1, (("single-track", "ui-light", True, self.events),))

    def test_no_lease_survives_tdd_stage_two(self):
        self.terminal_matrix(2, (("tdd", "ui-light", True, self.events),))

    def test_no_lease_survives_tdd_stage_three(self):
        self.terminal_matrix(3, (("tdd", "ui-light", True, self.events),))

    def test_no_lease_survives_single_track_stage_two(self):
        self.terminal_matrix(2, (("single-track", "ui-light", True, self.events),))

    def test_no_lease_survives_single_track_stage_three(self):
        self.terminal_matrix(3, (("single-track", "ui-light", True, self.events),))

    def test_no_lease_survives_v1_terminal_events(self):
        self.terminal_matrix(1, (
            ("small-direct", "ui-light", False, ("failed",)),
            ("single-track", "ui-light", False, ("blocked",)),
        ))
        self.terminal_matrix(2, (("tdd", "ui-light", False, ("decision.required",)),))

    def test_reconcile_and_duplicates_release_once(self):
        self.fill(bind_first=True)
        waiting = self.request("successor")
        ticket = self.queued(self.start(waiting), 1)
        with self.request_context("holder-0"):
            event = self.worker_result(dict(event="failed", summary="Fixture ended", retryable=False))
            self.wake(self.reconcile_event(), ticket, "dispatcher-successor")
        self.start(waiting)
        with self.request_context("holder-0"):
            # The receipt is bound to the run that reported it.
            duplicate = self.flow(*self.consume_arguments(event, run="run-user"))
            self.assertEqual(duplicate["action"], "duplicate")
            self.assertFalse(duplicate.get("wip", {}).get("wakes"))
        self.used(3)

    def test_retry_and_bind_reuse_the_lease(self):
        name = self.request("retry")
        first = self.start(name)
        self.assertEqual(self.retry(name), first, "retry must preserve the original host payload")
        self.used(1)
        with self.request_context(name):
            self.bind()
        lease, = self.inspect()["leases"]
        self.assertEqual((lease["threadId"], lease["runId"]), ("worker-A", "run-A"))
        self.used(1)


class History(CodingFixture):
    def test_historical_records_are_gated_at_their_next_transition(self):
        for grouped in (False, True):
            with self.subTest(grouped=grouped):
                # Each kind of record needs a machine of its own, because the holders of the other one fill the cap.
                case = History()
                try:
                    case.setUp()
                    case.gate_historical_record(grouped)
                finally:
                    case.doCleanups()

    def gate_historical_record(self, grouped):
        name = self.request(f"historical-{int(grouped)}", grouped=grouped, tier="single-track")
        with self.request_context(name):
            raw = self.raw("t3-flow.py", *self.initial_args)
            self.payload = self.answer(raw, "original launch payload")
            origin = self.repo / ".git" / "t3-flow-v1" / self.flow_origin()
            record = json.loads(origin.read_bytes())
            record.pop("wipAdmission", None)
            origin.write_text(json.dumps(record), encoding="utf-8")
            if self.registry.exists():
                self.registry.rename(self.registry.with_name(f"before-history-{int(grouped)}"))
            retry = self.raw("t3-flow.py", *self.retry_arguments())
            self.answer(retry, "historical retry must still return a launch")
            self.assertEqual(retry.stdout, raw.stdout, "historical retry must keep the original payload bytes")
            self.bind()
            self.consume(self.worker_result())
            args = self.next_stage(2)
        for index in range(3):
            holder = self.request(f"history-holder-{int(grouped)}-{index}")
            self.assertIn("clientRequestId", self.start(holder))
        with self.request_context(name):
            self.queued(self.flow(*args), 1, stage=2)

    def test_historical_marked_launches_can_continue(self):
        for direct in (False, True):
            with self.subTest(direct=direct), self.marked_fixture() as marked:
                group = marked.source()
                if direct:
                    command = marked.direct(group)
                    marked.outcome(marked.prepare_direct(group, command), "ready")
                    marked.bind_worker(group, task="task-b")
                else:
                    command = marked.declared(group)
                    marked.intent(group, command)
                    original = marked.raw("t3-cross-repo.py", "worker-launch", *marked.owner(group, command))
                    payload = marked.answer(original, "original marked launch")
                marked.edit(group, lambda record: record["commands"][command].pop("wipAdmission", None))
                if marked.registry.exists():
                    marked.registry.rename(marked.registry.with_name("before-history"))
                if not direct:
                    replay = marked.raw("t3-cross-repo.py", "worker-launch", *marked.owner(group, command))
                    marked.answer(replay, "historical marked launch must still render")
                    marked.assertEqual(replay.stdout, original.stdout, "historical render must retain the payload bytes")
                    path = marked.linked_worktree(marked.other, "historical-worker")
                    messages = [marked.message(payload["hostCall"]["args"]["message"])]
                    marked.flow("group", "remote-state", *marked.state_args(
                        group, path, "--worker-read", marked.file(marked.pages(messages, path))))
                marked.finish(group, command)
                marked.cap(1)
                holder = marked.declared(group, task="holder", request="holder")
                marked.intent(group, holder)
                resume = marked.choice(group, command)
                args = marked.prepare_direct(group, resume) if direct else marked.intent(group, resume)
                marked.queued(args, 1, stage=None)
