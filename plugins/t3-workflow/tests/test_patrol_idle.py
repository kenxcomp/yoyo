"""Idle is established only by complete local and host evidence."""
from datetime import datetime, timedelta, timezone
import json

from patrol_support import BRANCH, DISPATCHER, LEAD, ORIGIN, OTHER, ZERO, PatrolFixture, call, error


class RoundTrip(PatrolFixture):
    def test_five_zeros_pause_and_settle(self):
        self.boot()
        self.record_patrol()
        history = self.state()["patrols"]
        group = self.group_path.read_bytes()
        pending = self.action(self.scan(), "pause")
        self.assertEqual(pending["counts"], ZERO)
        self.assertEqual(pending["items"], {})
        self.assertEqual(pending["hostCall"],
                         call("schedule_task", scheduledTaskId=self.schedule, enabled=False))
        self.assertTrue(self.host.schedules[self.schedule]["enabled"])
        fact = self.host.answer(pending["hostCall"], self.lead)
        self.action(self.settle(pending, fact), "idle_paused")
        state = self.state()
        self.assertEqual(state["patrols"], history)
        self.assertEqual(len(state["idleHeartbeats"]), 1)
        heartbeat, = state["idleHeartbeats"]
        self.assertEqual(heartbeat["counts"], ZERO)
        self.assertEqual(heartbeat["operationId"], pending["operationId"])
        self.assertEqual(heartbeat["scheduledTaskId"], self.schedule)
        self.assertEqual(state["sessionId"], self.sid)
        self.assertEqual(self.group_path.read_bytes(), group)
        status = self.auto("status", *self.slot)
        self.assertEqual((status["ACTIVE"], status["PATROL_STATE"], status["SCHEDULED_TASK_ID"]),
                         ("1", "idle_paused", self.schedule))
        self.assertFalse(self.host.schedules[self.schedule]["enabled"])

    def test_work_keeps_the_schedule_running(self):
        self.boot()
        self.submit_cli("refresh", op="dispatcher.refresh")
        self.block(self.scan(), "openCommands", "refresh", count=1)
        self.assert_single_running()


class Dimensions(PatrolFixture):
    def test_each_local_dimension_blocks(self):
        self.boot()
        group = self.group_path.read_bytes()
        session = self.session_path.read_bytes()

        def later_page():
            for index in range(21):
                name = f"task-{index:02}"
                self.task_row(name, mode="remote-legacy",
                              status="running" if index == 20 else "settled")

        def convergence():
            self.finished_flow(pendingGroupConvergence={"kind": "completion"})

        def queued():
            self.task_row("wip-queued", status="queued")

        def delivery():
            self.edit_group(lambda row: row["outbox"][0].update(acked=False, state="pending"))
            return json.loads(self.group_path.read_text())["outbox"][0]["outboxId"]

        def task_on_second_page():
            later_page()
            pages = [self.flow("group", "board", "--group", self.gid, "--page", page)["group"]["tasks"]
                     for page in (1, 2)]
            self.assertNotIn("task-20", pages[0])
            self.assertIn("task-20", pages[1])

        for dimension, subject, setup in (
            ("openTasks", "task-20", task_on_second_page),
            ("openTasks", "wip-queued", queued),
            ("openTasks", "finished", convergence),
            ("openDecisions", "pick", lambda: self.decision(self.gid)),
            ("openDecisions", "PD-001", self.queue),
            ("openCommands", "refresh", lambda: self.submit_cli("refresh", op="dispatcher.refresh")),
            ("pendingDeliveries", None, delivery),
            ("pendingDeliveries", None, self.actionable_result),
        ):
            with self.subTest(dimension=dimension, subject=subject, setup=setup.__name__):
                self.group_path.write_bytes(group)
                self.session_path.write_bytes(session)
                added = setup()
                self.block(self.scan(), dimension, subject or added)
                self.assert_single_running()

    def test_damaged_records_are_never_idle(self):
        self.boot()
        group = self.group_path.read_bytes()
        path = self.finished_flow()
        flow = path.read_bytes()
        group_with_task = self.group_path.read_bytes()
        receipt = self.receipt_path("result")
        receipt.unlink()
        for dimension, subject, damage in (
            ("openTasks", "finished", lambda: path.write_text("{")),
            ("openTasks", "finished", path.unlink),
            ("openTasks", "finished", lambda: self.mutate(path, lambda row: row.update(command="broken"))),
            ("pendingDeliveries", receipt.stem, lambda: self.receipt_path("result").write_text("{")),
            ("openCommands", "invalid-command", lambda: self.edit_group(
                lambda row: row["commands"].update({"invalid-command": "broken"}))),
            ("openDecisions", "invalid-decision", lambda: self.edit_group(
                lambda row: row["decisions"].update({"invalid-decision": "broken"}))),
            ("openDecisions", "PD-001", lambda: self.mutate(
                self.session_path, lambda row: row.update(pendingDecisions=[{"id": "PD-001", "status": []}]))),
        ):
            with self.subTest(dimension=dimension, subject=subject):
                self.group_path.write_bytes(group_with_task)
                path.write_bytes(flow)
                path.chmod(0o600)
                before = self.session_path.read_bytes()
                damage()
                out = self.scan()
                self.assertNotIn("hostCall", out)
                if subject == receipt.stem:
                    self.assertTrue(any(row.get("dimension") == dimension and
                                        row.get("id") in (receipt.name, receipt.stem)
                                        for row in out.get("reasons", [])), out)
                else:
                    self.reason(out, dimension=dimension, subject=subject)
                self.assertIsNone(out["counts"][dimension])
                self.assert_single_running()
                self.session_path.write_bytes(before)
                if receipt.exists():
                    receipt.unlink()
        self.group_path.write_bytes(group)

    def test_resolved_session_entry_no_longer_blocks(self):
        self.boot()
        pid = self.queue()["PENDING_ID"]
        self.assertEqual(pid, "PD-001")
        self.block(self.scan(), "openDecisions", pid)
        args = [*self.slot, "--lead", self.lead, "--id", pid, "--evidence", "Access was granted"]
        out = self.json_output(self.auto_raw("resolve-pending", *args))
        self.assertTrue(out["resolved"])
        self.assertTrue(out["changed"])
        self.assertEqual(out["pending"]["status"], "resolved")
        self.assertEqual(out["pending"]["resolutionEvidence"], "Access was granted")
        self.assertTrue(out["pending"]["resolvedAt"])
        before = self.session_path.read_bytes()
        self.assertFalse(self.json_output(self.auto_raw("resolve-pending", *args))["changed"])
        for refusal in ([*args[:-1], "Other evidence"],
                        [*args[:-3], "PD-999", *args[-2:]]):
            self.refuse(self.auto_raw("resolve-pending", *refusal))
        self.assertEqual(self.session_path.read_bytes(), before)
        self.pause()


class PullRequests(PatrolFixture):
    def test_each_recorded_url_blocks(self):
        self.boot()
        self.host.add_pr(OTHER)
        group = self.group_path.read_bytes()
        for source in ("notification", "completedPublication", "reportedPublication",
                       "settledPublications", "pub", "cont", "result", "pr.merge", "crState"):
            with self.subTest(source=source):
                self.group_path.write_bytes(group)
                clean = self.seed_pr_source(source, OTHER)
                try:
                    check = self.observe()
                    self.assertIn(call("pull_request_read", repository="example/other", number=7),
                                  check["reads"])
                    self.block(self.check(self.reading(check)), "openPullRequests", OTHER, count=1)
                    self.host.prs[OTHER]["state"] = "closed"
                    attempt = self.action(self.scan(), "pause")
                    self.running_after(self.settle(attempt, self.host_state()))
                    self.host.prs[OTHER]["state"] = "open"
                finally:
                    clean()

    def test_link_of_a_previous_lead_blocks(self):
        self.boot()
        new = self.foreign_lead()
        self.takeover(new)
        check = self.action(self.scan(), "takeover")
        self.host.answer(check["hostCall"], self.lead)
        self.bind_recovery(self.after_deletion(check))
        self.host.add_pr(OTHER)
        self.host.links[LEAD] = [OTHER]
        request = self.observe()
        self.assertIn(call("list_thread_pull_requests", threadId=LEAD), request["reads"])
        second = self.action(self.check(self.reading(request)), "observe")
        self.assertIn(call("pull_request_read", repository="example/other", number=7), second["reads"])
        self.block(self.check(self.reading(second)), "openPullRequests", OTHER, count=1)

    def test_head_branch_and_draft_block(self):
        self.boot()
        self.finished_flow()
        self.host.add_pr(ORIGIN + "/pull/1")
        self.host.add_pr(ORIGIN + "/pull/2")
        url = ORIGIN + "/pull/3"
        for draft in (False, True):
            with self.subTest(draft=draft):
                self.host.add_pr(url, branch=BRANCH, draft=draft)
                self.block(self.scan(), "openPullRequests", url, count=1)
                self.assert_single_running()

    def test_damaged_observations_prove_nothing(self):
        self.boot()
        for number in range(5):
            self.host.add_pr(f"{ORIGIN}/pull/{number + 1}")
        for case in ("missing", "broken cursor", "truncated", "host error", "shape",
                     "thread missing", "thread error", "thread gap", "cross PR error",
                     "old", "future", "changed snapshot", "no schedule", "project listing"):
            with self.subTest(case=case):
                if case == "thread gap":
                    # Closed ones, because an open linked one proves work also in an incomplete answer.
                    self.host.links[LEAD] = [f"{ORIGIN}/pull/{number}" for number in range(11, 14)]
                    for url in self.host.links[LEAD]:
                        self.host.add_pr(url, state="closed")
                if case == "cross PR error":
                    self.host.add_pr(OTHER)
                    self.host.links[LEAD] = [OTHER]
                check = self.observe()
                body = self.reading(check)
                if case == "cross PR error":
                    check = self.action(self.check(body), "observe")
                    body = self.reading(check)
                rows = body["answers"]
                pr = [item for item in rows if item["tool"] == "pull_request_list"]
                self.assertEqual(len(pr), 3)
                code = None
                if case == "missing":
                    rows[:] = [item for item in rows if item not in pr]
                elif case == "broken cursor":
                    rows.remove(pr[1])
                elif case == "truncated":
                    pr[-1]["result"]["truncated"] = True
                elif case == "host error":
                    pr[0]["result"] = error("temporarily_unavailable")
                elif case == "shape":
                    pr[0]["result"]["pullRequests"] = "broken"
                elif case in ("thread missing", "thread error", "thread gap"):
                    thread_rows = [row for row in rows if row["tool"] == "list_thread_pull_requests"
                                   and row["args"]["threadId"] == LEAD]
                    if case == "thread missing":
                        rows.remove(thread_rows[0])
                    elif case == "thread gap":
                        rows.remove(thread_rows[1])
                    else:
                        thread_rows[0]["result"] = error("temporarily_unavailable")
                elif case == "cross PR error":
                    row = next(row for row in rows if row["tool"] == "pull_request_read")
                    row["result"] = error("temporarily_unavailable")
                elif case in ("old", "future"):
                    minutes = -11 if case == "old" else 1
                    body["request"]["issuedAt"] = (datetime.now(timezone.utc) + timedelta(minutes=minutes)
                                                    ).strftime("%Y-%m-%dT%H:%M:%SZ")
                    code = "observation_expired" if case == "old" else "observation_future"
                elif case == "changed snapshot":
                    body["request"]["snapshot"] = "a" * len(body["request"]["snapshot"])
                    code = "snapshot_changed"
                else:
                    rows.pop(0)
                    if case == "project listing":
                        rows.insert(0, self.host.answer(call("list_scheduled_tasks")))
                    code = "schedule_missing"
                out = self.action(self.check(body), "observe")
                if code:
                    self.reason(out, code=code)
                else:
                    self.reason(out, dimension="openPullRequests")
                    self.assertIsNone(out["counts"]["openPullRequests"])
                self.assertNotIn("hostCall", out)
                self.assert_single_running()
                self.host.links.pop(LEAD, None)
                self.host.prs.pop(OTHER, None)


class Reads(PatrolFixture):
    def test_reads_stay_bounded(self):
        self.boot()
        self.run_process(["git", "worktree", "add", "-qb", "feat/removed", self.worktree, "main"], self.repo)
        self.run_process(["git", "worktree", "remove", self.worktree], self.repo)
        self.assertFalse(self.worktree.exists())
        for index in range(40):
            self.finished_flow(f"finished-{index}")
        self.task_row("cross-unlinked", mode="remote-legacy")
        self.task_row("cross-url", mode="remote-legacy")
        self.host.add_pr(OTHER, state="closed")
        self.seed_cross_url("cross-url", OTHER)
        out = self.observe()
        baseline = [
            call("list_scheduled_tasks", scheduledTaskId=self.schedule),
            call("pull_request_list", state="open", limit=100),
            call("list_thread_pull_requests", threadId=LEAD),
            call("list_thread_pull_requests", threadId=DISPATCHER),
            call("list_thread_pull_requests", threadId="worker-cross-unlinked"),
            call("pull_request_read", repository="example/other", number=7),
        ]
        self.assertCountEqual(out["reads"], baseline)
        pending = self.action(self.check(self.reading(out)), "pause")
        self.running_after(self.settle(pending, self.host_state()))
        url = "https://github.com/example/third/pull/8"
        self.host.add("worker-cross-unlinked")
        self.host.add_pr(url)
        self.host.links["worker-cross-unlinked"] = [url]
        second = self.action(self.scan(), "observe")
        self.assertIn(call("pull_request_read", repository="example/third", number=8), second["reads"])
        self.block(self.check(self.reading(second)), "openPullRequests", url, count=1)
        self.submit_cli("work")
        local = self.observe()
        self.assertEqual(local["reads"], [call("list_scheduled_tasks", scheduledTaskId=self.schedule)])
