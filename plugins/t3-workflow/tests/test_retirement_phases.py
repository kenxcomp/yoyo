"""Business integration tests for confirmed execution and recovery."""

from collections import Counter
import json
import subprocess

from retirement_support import CLI, DISPATCHER, LEAD, LEDGER, PROJECT, TASK, WORKER, RetirementFixture
from communication import group_store, groups, store as flow_store
from policy.stop_guard import ensure_group_bind_key
from sidebar_support import BACKGROUND, MANUAL, ROOT, TidyEvidence, git_snapshot


class RetirementExecutionFixture(RetirementFixture):
    def evidence(self, **kwargs):
        if kwargs.get("scope") is None:
            scope = self.retire("scope", "--thread", LEAD)
            self.assertEqual(scope.get("status"), "ok", scope)
            kwargs["scope"] = scope
        return super().evidence(**kwargs)

    def issued(self, step, result=None):
        answer = self.next(result)
        self.assertEqual(answer.get("state"), "action", answer)
        self.assertEqual(answer["action"]["step"], step)
        return answer["action"]

    def stopped(self, output, reason=None, *, final=True):
        self.assertEqual(output.get("state"), "halt", output)
        if reason:
            self.assertEqual(output["reason"], reason)
        self.assertIsNone(output["action"])
        self.assertIs(output["final"], final)


class RetirementPhasesTests(RetirementExecutionFixture):
    def scenario(self, name):
        gid = None
        if name == "direct":
            path = self.version1(state=True)
            initial = ["send-cleanup", "settle-worker"]
        else:
            gid = self.unit()
            path = self.member(gid, state=True)
            initial = ["settle-task"]
        child = self.child(path)
        self.host.thread(WORKER)["group"] = MANUAL
        self.host.thread(LEAD)["pinned"] = True
        accept = ()
        if name == "session":
            accept = (f"session_enabled:{self.session(gid, schedule='patrol')}",)
        steps = [*initial, "ungroup-worker", "archive-worker"]
        if name == "session":
            steps += ["delete-schedule", "disable-session"]
        if gid:
            steps += ["close-group", "archive-dispatcher"]
        steps += ["deliver-summary", "unpin-self", "archive-self"]
        return gid, path, child, accept, steps

    def test_dry_run_orders_workers_session_group_dispatcher_and_self(self):
        gid, path, _, accept, expected = self.scenario("session")
        self.host.thread(LEAD)["pinned"] = True
        plan = self.clean(*accept)
        self.assertEqual([row["step"] for row in plan["dryRun"]["actions"]], expected)
        self.assertEqual(self.record(gid)["status"], "active")
        self.assertTrue(path.is_dir())
        self.assertEqual(self.host.calls, [])

    def test_group_cannot_close_or_archive_while_grouped_cleanup_is_in_flight(self):
        gid = self.unit()
        path = self.member(gid)
        self.approve()
        self.assertEqual(self.perform(self.issued("settle-task")), "ok")
        calls = list(self.host.calls)
        outcome = self.next("ok")
        self.assertEqual(outcome.get("state"), "wait", outcome)
        self.assertEqual(outcome["reason"], "dispatcher_working")
        self.assertIsNone(outcome["action"])
        self.assertEqual(self.host.calls, calls)
        self.assertEqual(self.record(gid)["status"], "active")
        self.assertTrue(path.is_dir())
        self.assertFalse(self.host.thread(DISPATCHER)["archived"])

    def test_schedule_refusal_disables_session_and_blocks_close(self):
        gid = self.unit()
        sid = self.session(gid, schedule="patrol")
        self.approve(f"session_enabled:{sid}")
        action = self.issued("delete-schedule")
        self.host.refuse_next = "not allowed"
        self.assertEqual(self.perform(action), "refused")
        disable = self.issued("disable-session", "refused")
        self.assertEqual(self.perform(disable), "ok")
        self.stopped(self.next("ok"), "schedule_not_deleted")
        self.assertEqual([row["scheduledTaskId"] for row in self.host.schedules], ["patrol"])
        self.assertEqual(self.record(gid)["status"], "active")
        self.assertFalse(self.host.thread(DISPATCHER)["archived"])

    def test_uncorroborated_summary_blocks_unpin(self):
        self.unit()
        self.host.thread(LEAD)["pinned"] = True
        self.approve()
        _, answer = self.drive(until="deliver-summary")
        self.assertEqual(answer["state"], "action", answer)
        action = answer["action"]
        self.host.reply(LEAD, "\n".join(action["mustInclude"]))
        self.host.say("Please stop here")
        self.stopped(self.next(), "summary_unconfirmed", final=False)
        self.assertTrue(self.host.thread(LEAD)["pinned"])
        self.assertFalse(any(args.get("action") == "unpin" for _, args in self.host.calls))

    def test_corrupt_ledger_blocks_all_later_phases(self):
        gid = self.unit()
        path = self.member(gid)
        self.approve()
        ledgers = list((self.repo / ".git" / LEDGER).glob("*.json"))
        self.assertEqual(len(ledgers), 1)
        ledgers[0].write_bytes(b"{invalid")
        self.assertEqual(self.retire("status", "--thread", LEAD)["state"], "damaged")
        output = self.next()
        self.assertEqual((output["state"], output["reason"], output["action"]),
                         ("halt", "ledger_damaged", None))
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.record(gid)["status"], "active")
        self.assertTrue(path.is_dir())

    def changed(self, mutation):
        gid = self.unit()
        path = self.member(gid)
        self.approve()
        mutation(gid, path)
        self.stopped(self.next(), "confirmation_void")
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.record(gid)["status"], "active")
        self.assertTrue((path / "task.txt").is_file())

    def test_new_worker_run_voids_confirmation(self):
        self.changed(lambda gid, path: (self.host.send(WORKER), self.host.finish(WORKER)))

    def test_new_group_command_voids_confirmation(self):
        self.changed(lambda gid, path: self.submit(gid, "new-launch", "task.launch", task="new-task", transportMode="local-direct-legacy"))

    def test_new_owned_worker_voids_confirmation(self):
        self.changed(lambda gid, path: self.member(gid, task="new-task", worker="new-worker"))

    def test_dispatcher_rotation_voids_confirmation(self):
        def rotate(gid, path):
            self.bind(gid, "new-dispatcher", extra=("--rotate", "--dead-evidence", "fixture"))
            self.host.add("new-dispatcher", worktreePath=str(self.repo), branch="main")
        self.changed(rotate)

    def test_new_worker_commit_voids_confirmation(self):
        self.changed(lambda gid, path: self.commit(path, "new.txt"))

    def test_new_dirty_file_voids_confirmation(self):
        self.changed(lambda gid, path: (path / "keep.txt").write_text("keep"))
        self.assertEqual((self.worktree / "keep.txt").read_text(), "keep")

    def _next_pair(self):
        # Each process signals readiness before the parent releases either one.
        wrapper = "import os,sys; print('ready', flush=True); sys.stdin.readline(); os.execv(sys.executable, [sys.executable, '-B', *sys.argv[1:]])"
        directories = [self.evidence(), self.evidence()]
        processes = [subprocess.Popen(
            ["python3", "-B", "-c", wrapper, str(CLI), "next", "--thread", LEAD, "--evidence", str(directory)],
            cwd=self.repo, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) for directory in directories]
        try:
            for process in processes:
                self.assertEqual(process.stdout.readline().strip(), "ready")
            for process in processes:
                process.stdin.write("\n")
                process.stdin.flush()
            outputs = []
            for process in processes:
                stdout, stderr = process.communicate(timeout=30)
                self.assertEqual(process.returncode, 0, stderr)
                outputs.append(json.loads(stdout))
            return outputs
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                process.communicate()

    def test_concurrent_next_issues_one_action(self):
        gid = self.unit()
        self.approve()
        answers = self._next_pair()
        issued = [entry for entry in answers if entry["state"] == "action"]
        self.assertEqual([entry["action"]["step"] for entry in issued], ["close-group"], answers)
        other, = [entry for entry in answers if entry["state"] != "action"]
        self.assertIn(other["state"], {"wait", "halt"})
        self.assertIsNone(other["action"])
        self.assertEqual(self.record(gid)["status"], "active")
        self.assertEqual(self.host.calls, [])

    def test_same_run_unchanged_archive_is_final(self):
        self.version1(state=True)
        self.approve()
        _, issued = self.drive(until="archive-worker")
        self.assertEqual(issued["state"], "action", issued)
        calls = list(self.host.calls)
        self.stopped(self.next(), "action_refused")
        self.host.say("Resume")
        self.stopped(self.next())
        self.assertEqual(self.host.calls, calls)
        self.assertFalse(self.host.thread(WORKER)["archived"])

    def test_reported_archive_refusal_is_final_in_later_run(self):
        path = self.version1(state=True)
        self.approve()
        _, issued = self.drive(until="archive-worker")
        self.assertEqual(issued["state"], "action", issued)
        self.host.refuse_next = "fixture refusal"
        self.assertEqual(self.perform(issued["action"]), "refused")
        self.stopped(self.next("refused"), "action_refused")
        calls = list(self.host.calls)
        self.host.say("Resume after refusal")
        self.stopped(self.next())
        self.assertEqual(self.host.calls, calls)
        self.assertFalse(self.host.thread(WORKER)["archived"])
        self.assertTrue(path.is_dir())

    def test_unanswered_archive_reissues_after_terminal_run(self):
        self.version1(state=True)
        self.approve()
        _, issued = self.drive(until="archive-worker")
        self.assertEqual(issued["state"], "action", issued)
        calls = list(self.host.calls)
        self.host.say("Resume after crash")
        archive = self.issued("archive-worker")
        self.assertEqual(archive["args"], issued["action"]["args"])
        self.assertEqual(self.host.calls, calls)
        self.assertEqual(self.perform(archive), "ok")
        self.assertTrue(self.host.thread(WORKER)["archived"])

    def _archive_race(self, who, pending):
        gid = self.unit()
        self.member(gid)
        self.approve()
        self.assertEqual(self.perform(self.issued("settle-task")), "ok")
        self.work()
        if who == DISPATCHER:
            self.assertEqual(self.perform(self.issued("archive-worker")), "ok")
            self.assertEqual(self.perform(self.issued("close-group", "ok")), "ok")
            result = "ok"
        else:
            result = None
        suffix = "worker" if who == WORKER else "dispatcher"
        action = self.issued("archive-" + suffix, result)
        self.host.before_call = lambda: self.host.message(who, "Arrived during archive", pending=pending)
        self.assertEqual(self.perform(action), "ok")
        self.assertTrue(self.host.thread(who)["archived"])
        restore = self.issued("unarchive-" + suffix, "ok")
        self.assertEqual(self.perform(restore), "ok")
        self.stopped(self.next("ok"), "new_run")
        self.assertFalse(self.host.thread(who)["archived"])
        self.assertFalse(self.host.thread(LEAD)["archived"])

    def test_worker_archive_races_restore_thread_and_stop(self):
        self._archive_race(WORKER, False)

    def test_dispatcher_archive_races_restore_thread_and_stop(self):
        self._archive_race(DISPATCHER, True)

    def test_pending_worker_message_during_archive_restores_thread(self):
        self._archive_race(WORKER, True)

    def test_running_dispatcher_message_during_archive_restores_thread(self):
        self._archive_race(DISPATCHER, False)

    def _run_interruption_case(self, scenario, timing=None):
        gid, path, child, accept, expected = self.scenario(scenario)
        self.approve(*accept)
        result, steps = None, []
        for _ in range(65):
            answer = self.next(result)
            result = None
            if answer["state"] == "wait":
                self.work()
                continue
            if answer["state"] == "done":
                break
            self.assertEqual(answer["state"], "action", answer)
            action = answer["action"]
            step = action["step"]
            if timing == "before" or (timing == "verified" and steps):
                self.host.message(LEAD, "Resume the interrupted run")
                action = self.issued(step)
            steps.append(step)
            result = self.perform(action)
            self.assertNotEqual(result, "refused", action)
            if timing == "after":
                if step not in {"deliver-summary", "archive-self"}:
                    self.host.message(LEAD, "Resume the interrupted run")
                result = None
            if step == "archive-self" and timing is None and result == "ok":
                break
        else:
            self.fail(steps)
        self.assertEqual(steps, expected)
        self.assertTrue(path.is_dir())
        self.assertFalse(child.exists())
        self.assertTrue(self.host.thread(WORKER)["archived"])
        self.assertTrue(self.host.thread(LEAD)["archived"])
        self.assertFalse(self.host.thread(LEAD)["pinned"])
        if gid:
            self.assertEqual(self.record(gid)["status"], "closed")
            self.assertTrue(self.host.thread(DISPATCHER)["archived"])
        if scenario == "session":
            self.assertEqual(self.host.schedules, [])
            session, _ = group_store.autonomous_group_paths(self.repo, gid, "refs/heads/main")
            self.assertIs(json.loads(session.read_text())["enabled"], False)
        return Counter((tool, args.get("action", ""), args.get("threadId", LEAD))
                       for tool, args in self.host.calls)

    _undisturbed_calls = {}

    def _compare_interruption(self, scenario, timing):
        interrupted = self._run_interruption_case(scenario, timing)
        if scenario not in self._undisturbed_calls:
            fixture = type(self)()
            fixture.setUp()
            try:
                self._undisturbed_calls[scenario] = fixture._run_interruption_case(scenario)
            finally:
                fixture.doCleanups()
        self.assertEqual(interrupted, self._undisturbed_calls[scenario])

    def test_grouped_interrupt_before_every_step(self):
        self._compare_interruption("grouped", "before")

    def test_grouped_interrupt_after_every_step(self):
        self._compare_interruption("grouped", "after")

    def test_grouped_interrupt_verified_every_step(self):
        self._compare_interruption("grouped", "verified")

    def test_direct_interrupt_before_every_step(self):
        self._compare_interruption("direct", "before")

    def test_direct_interrupt_after_every_step(self):
        self._compare_interruption("direct", "after")

    def test_direct_interrupt_verified_every_step(self):
        self._compare_interruption("direct", "verified")

    def test_session_interrupt_before_every_step(self):
        self._compare_interruption("session", "before")

    def test_session_interrupt_after_every_step(self):
        self._compare_interruption("session", "after")

    def test_session_interrupt_verified_every_step(self):
        self._compare_interruption("session", "verified")

    def _input_change(self, lane, change, *, before_submit=False):
        gid = self.unit() if lane == "grouped" else None
        path = self.member(gid, state=True) if gid else self.version1(state=True)
        child = self.child(path)
        self.approve()
        action = self.issued("settle-task" if gid else "send-cleanup")
        def modify():
            if change == "head":
                self.commit(path, "change.txt")
            elif change == "child":
                self.commit(child, "change.txt")
            elif change == "replay":
                self.child(path, "late-child")
            else:
                (path / "untracked.txt").write_text("keep")
        if before_submit:
            modify()
        else:
            self.before_cleanup = modify
        self.assertEqual(self.perform(action), "ok")
        if gid:
            job = self.start_settle(gid, self.queued_settles(gid)[0])
            receipt = self.clean_worker(job)
        else:
            receipt = self.direct_cleanup(WORKER)
        self.assertFalse(receipt["gitStatusClean"])
        self.assertEqual(receipt["removedWorktrees"], [])
        self.assertTrue(child.is_dir())
        self.assertTrue(path.is_dir())
        if change == "replay":
            self.assertTrue((child.parent / "late-child").is_dir())
        self.stopped(self.next())
        self.assertFalse(any(args.get("action") in {"archive", "settle"} for _, args in self.host.calls))

    def _input_matrix(self, change, before_submit=False):
        for lane in ("grouped", "direct"):
            with self.subTest(lane=lane):
                fixture = type(self)()
                fixture.setUp()
                try:
                    fixture._input_change(lane, change, before_submit=before_submit)
                finally:
                    fixture.doCleanups()

    def test_worker_input_gate_rejects_file_created_before_submit(self):
        self._input_matrix("file", before_submit=True)

    def test_worker_input_gate_rejects_changed_head(self):
        self._input_matrix("head")

    def test_worker_input_gate_rejects_changed_child(self):
        self._input_matrix("child")

    def test_worker_input_gate_rejects_new_replay_slot(self):
        self._input_matrix("replay")

    def test_cleanup_without_receipt_stops_before_settlement(self):
        gid = self.unit()
        path = self.member(gid)
        self.approve()
        self.assertEqual(self.perform(self.issued("settle-task")), "ok")
        job = self.start_settle(gid, self.queued_settles(gid)[0])
        self.clean_worker(job, receipt=False)
        self.stopped(self.next(), "cleanup_receipt_missing")
        self.assertFalse(any(args.get("action") in {"archive", "settle"} for _, args in self.host.calls))
        self.assertTrue(path.is_dir())

    def test_new_confirmation_uses_new_settle_command_id(self):
        gid = self.unit()
        self.member(gid)
        self.approve()
        original = self.issued("settle-task")
        self.host.say("Resume before submit")
        replay = self.issued("settle-task")
        def envelope(action):
            return next(data for data in action["files"].values() if "commandId" in data)
        self.assertEqual(envelope(original), envelope(replay))
        self.assertEqual(self.perform(replay), "ok")
        old_id, = self.queued_settles(gid)
        self.group_flow(gid, "claim", old_id)
        self.group_flow(gid, "complete", old_id, "--status", "rejected", "--no-send")
        if self.host.thread(DISPATCHER)["activeRunId"]:
            self.host.finish(DISPATCHER)
        self.stopped(self.next("ok"))
        self.approve()
        new = self.issued("settle-task")
        self.assertNotEqual(envelope(new)["commandId"], old_id)
        self.assertEqual(self.perform(new), "ok")
        self.assertEqual(self.queued_settles(gid), [envelope(new)["commandId"]])
        self.assertTrue(self.host.thread(DISPATCHER)["activeRunId"])

    def _pending_local_v2(self, gid, *, bind=True):
        path = self.tree(TASK, merged=False)
        scope = self.record(gid)["groupScopeId"]
        from test_groups import CAPS
        batch = json.loads(self.run_process([
            "python3", "-B", ROOT / "model-settings/panel.py", "batch", "--repo", self.repo,
            "--id", "close-race", "--roles", "HOST", "--capabilities", self.file(CAPS),
            "--thread", scope, "--task", TASK, "--group", gid,
        ], self.repo))
        launch = self.launch_payload()
        launch["workspace"] = {"type": "existing_worktree", "worktreePath": str(path)}
        launch["meta"]["coordinatorThreadId"] = DISPATCHER
        self.submit(gid, "prepare", "task.launch", transportMode="local-v2", payload=launch)
        self.claim(gid, "prepare")
        route = ["--coordinator", scope, "--task", TASK, "--project", PROJECT,
                 "--group", gid, "--dispatcher-thread", DISPATCHER, "--epoch", "1"]
        prepared = self.flow("prepare", *route, "--stage", 1, "--tier", "standard",
                             "--launch", self.file(launch), "--batch", "close-race", "--command-id", "prepare")
        self.complete(gid, "prepare")
        self.host.add(WORKER, worktreePath=str(path), branch="feat/task")
        run = self.host.run_id(WORKER, 1)
        request = prepared["clientRequestId"]
        binding = [*route, "--worker", path, "--request", request, "--thread", WORKER,
                   "--selection", self.file(batch["modelSelection"])]
        if bind:
            self.flow("bind", *binding, "--run", run)
        else:
            # Retain the known task ownership before the pending run has been recorded.
            with flow_store.transaction(self.repo, scope, TASK) as record:
                record.update(thread=WORKER, worker=str(path))
        return path, route, request, binding

    def _close_race(self, change, force):
        gid = self.unit()
        ensure_group_bind_key(self.repo, gid)
        if change in {"flow", "bind"}:
            path, route, request, binding = self._pending_local_v2(gid, bind=change == "flow")
        elif change == "reopen" or force:
            path = self.member(gid)
            (path / "retained.txt").write_text("keep")
        else:
            path = None
        if force and change not in {"flow", "bind"}:
            pending = self.submit(gid, "abandon", "task.settle", workerThreadId=WORKER,
                                  payload={"worktreePath": str(path)})
            self.flow("group", "pending-deliveries", "--group", gid, "--ack",
                      pending["outbox"]["outboxId"], "--no-send")
        codes = {"open_command", "open_task", "worker_reached", "worktree_dirty", "merge_unproven",
                 "state_missing", "stage_unfinished"}
        plan = self.preflight()
        accepts = tuple(f"{item['code']}:{item['subject']}" for item in plan["blockers"] if item["code"] in codes)
        self.approve(*accepts)
        action = self.issued("close-group")
        self.assertEqual("--force" in action["argv"], force)
        if change == "decision":
            self.decision(gid)
        elif change == "milestone":
            self.flow("group", "notify", "--dispatcher", DISPATCHER, "--no-send", "--file", self.file({
                "version": 1, "groupId": gid, "epoch": 1, "notificationId": "late-milestone",
                "kind": "milestone", "terminal": True, "summary": "A new milestone",
            }))
        elif change == "reopen":
            self.worktree = path
            self.bind_worker(gid, status="running")
            self.assertTrue(groups.is_open_task(self.repo, self.record(gid), TASK, self.record(gid)["tasks"][TASK]))
        elif change == "bind":
            self.assertTrue(groups.is_open_task(self.repo, self.record(gid), TASK, self.record(gid)["tasks"][TASK]))
            self.flow("bind", *binding, "--run", self.host.run_id(WORKER, 1))
            self.assertTrue(groups.is_open_task(self.repo, self.record(gid), TASK, self.record(gid)["tasks"][TASK]))
        else:
            event = {"v": 1, "task": TASK, "request": request, "stage": 1, "event": "failed",
                     "evidenceRef": "incident", "summary": "Late failure", "retryable": True,
                     "head": self.git("rev-parse", "HEAD", at=path)}
            self.flow("consume", *route, "--thread", WORKER, "--run", self.host.run_id(WORKER, 1),
                      "--channel", "message", "--status", "completed", "--idle", "--result", self.file(event))
            self.assertTrue(groups.is_open_task(self.repo, self.record(gid), TASK, self.record(gid)["tasks"][TASK]))
        before = git_snapshot(self.repo / ".git")
        args = {f"{{{key}}}": str(self.file(value)) for key, value in action["files"].items()}
        process = subprocess.run([args.get(arg, arg) for arg in action["argv"]], cwd=self.repo,
                                 text=True, capture_output=True, timeout=20)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("record changed", process.stderr)
        self.assertEqual(git_snapshot(self.repo / ".git"), before)
        self.assertEqual(self.record(gid)["status"], "active")
        self.assertFalse(self.host.thread(DISPATCHER)["archived"])

    def _close_modes(self, change):
        for force in (False, True):
            with self.subTest(force=force):
                fixture = type(self)()
                fixture.setUp()
                try:
                    fixture._close_race(change, force)
                finally:
                    fixture.doCleanups()

    def test_close_rejects_late_decision_with_or_without_force(self):
        self._close_modes("decision")

    def test_close_rejects_late_milestone_with_or_without_force(self):
        self._close_modes("milestone")

    def test_close_rejects_reopened_legacy_with_or_without_force(self):
        self._close_modes("reopen")

    def test_forced_close_rejects_late_local_v2_result(self):
        self._close_race("flow", True)

    def test_forced_close_rejects_late_local_v2_run_binding(self):
        self._close_race("bind", True)

    def test_two_grouped_tasks_of_one_worker_settle_before_one_archive(self):
        gid = self.unit()
        path = self.member(gid)
        self.worktree = path
        self.launch_record(gid, task="task-two", status="completed")
        self.approve()
        steps, end = self.drive()
        self.assertEqual(end["action"]["step"], "archive-self", end)
        worker_steps = [entry for entry in steps if entry[0] in {"settle-task", "archive-worker"}]
        self.assertEqual(worker_steps, [("settle-task", f"{gid}/{TASK}"),
                                        ("settle-task", f"{gid}/task-two"), ("archive-worker", WORKER)])
        archives = [args for _, args in self.host.calls
                    if args.get("action") == "archive" and args.get("threadId") == WORKER]
        self.assertEqual(len(archives), 1)
        self.assertIs(self.record(gid)["tasks"]["task-two"]["cleanupIntent"]["settled"], True)
        self.assertTrue(path.is_dir())

    def test_two_finished_legacy_workers_retire_with_one_confirmation(self):
        gid = self.unit()
        paths = [self.member(gid, task=task, worker=worker)
                 for task, worker in ((TASK, WORKER), ("task-two", "worker-two"))]
        self.approve()
        steps, end = self.drive()
        self.assertEqual(end["action"]["step"], "archive-self", end)
        self.assertEqual([subject for step, subject in steps if step == "archive-worker"], [WORKER, "worker-two"])
        self.assertTrue(all(path.is_dir() for path in paths))

    def test_direct_child_removal_under_original_confirmation(self):
        path = self.version1(state=True)
        child = self.child(path)
        self.approve()
        steps, end = self.drive()
        self.assertEqual(end["action"]["step"], "archive-self", end)
        self.assertEqual(steps[:3], [("send-cleanup", WORKER), ("settle-worker", WORKER),
                                    ("archive-worker", WORKER)])
        self.assertFalse(child.exists())
        self.assertTrue(path.is_dir())

    def test_direct_second_worker_run_voids_cleanup_proof(self):
        path = self.version1(state=True)
        child = self.child(path)
        self.approve()
        self.assertEqual(self.perform(self.issued("send-cleanup")), "ok")
        self.direct_cleanup(WORKER)
        self.host.send(WORKER)
        self.host.finish(WORKER)
        self.stopped(self.next("ok"))
        self.assertTrue(path.is_dir())
        self.assertFalse(child.exists())
        self.assertFalse(self.host.thread(WORKER)["archived"])
        self.assertFalse(any(args.get("action") == "settle" for _, args in self.host.calls))

    def _archive_through_tidy(self, *, move_head):
        gid = self.unit()
        path = self.member(gid)
        self.approve()
        self.assertEqual(self.perform(self.issued("settle-task")), "ok")
        self.work()
        self.host.thread(WORKER)["group"] = BACKGROUND
        self.host.thread(DISPATCHER)["group"] = BACKGROUND
        self.host.thread(LEAD)["pinned"] = True
        tidy = TidyEvidence(self)
        item = next(row for row in tidy.plan()["items"]
                    if row["kind"] == "archive" and row["threadId"] == WORKER)
        observed, refusal = tidy.execute_item(item)
        self.assertIsNone(refusal, observed)
        self.assertTrue(self.host.thread(WORKER)["archived"])
        if move_head:
            self.commit(path, "new-head.txt")
            self.stopped(self.next(), "confirmation_void")
            self.assertEqual(self.record(gid)["status"], "active")
            self.assertFalse(self.host.thread(DISPATCHER)["archived"])
        else:
            self.issued("close-group")
        self.assertFalse(any(args.get("action") == "archive" and args.get("threadId") == WORKER
                             for _, args in self.host.calls))
        self.assertTrue(path.is_dir())

    def test_tidy_archive_with_unchanged_inputs_is_accepted(self):
        self._archive_through_tidy(move_head=False)

    def test_tidy_archive_with_changed_worker_head_halts(self):
        self._archive_through_tidy(move_head=True)

    def test_used_evidence_halts_without_consuming_outstanding_step(self):
        gid = self.unit()
        self.approve()
        evidence = self.evidence()
        first = self.next(evidence=evidence)
        self.assertEqual(first["state"], "action", first)
        self.assertEqual(first["action"]["step"], "close-group")
        before = self.retire("status", "--thread", LEAD)
        self.stopped(self.next(evidence=evidence), "evidence_stale", final=False)
        self.assertEqual(self.retire("status", "--thread", LEAD), before)
        self.assertEqual(self.record(gid)["status"], "active")
        self.assertEqual(self.host.calls, [])

    def test_closed_group_enabled_session_is_disabled_before_dispatcher(self):
        gid = self.unit()
        sid = self.session(gid, schedule="patrol")
        self.close(gid)
        self.approve(f"session_enabled:{sid}")
        self.assertEqual(self.perform(self.issued("delete-schedule")), "ok")
        self.assertEqual(self.perform(self.issued("disable-session", "ok")), "ok")
        self.issued("archive-dispatcher", "ok")
        session, _ = group_store.autonomous_group_paths(self.repo, gid, "refs/heads/main")
        self.assertIs(json.loads(session.read_text())["enabled"], False)
        self.assertFalse(self.host.thread(DISPATCHER)["archived"])

    def test_self_archive_is_last_and_completed_run_returns_no_action(self):
        self.unit()
        self.host.thread(LEAD)["pinned"] = True
        self.approve()
        steps, end = self.drive()
        self.assertEqual(end["action"]["step"], "archive-self", end)
        self.assertEqual([step for step, _ in steps[-3:]], ["deliver-summary", "unpin-self", "archive-self"])
        self.assertNotIn("threadId", end["action"]["args"])
        calls = list(self.host.calls)
        self.assertEqual(calls[-1][1]["action"], "archive")
        outcome = self.next()
        self.assertEqual((outcome["state"], outcome["action"]), ("done", None))
        self.assertEqual(self.host.calls, calls)
