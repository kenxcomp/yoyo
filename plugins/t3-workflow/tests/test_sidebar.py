"""Placement, idle and archive decisions through the installed command interface."""
from copy import deepcopy
import json
from uuid import UUID

from sidebar_support import (
    BACKGROUND, CLEANUP, DISPATCHER, LEAD, LOCAL, MANUAL, REMOTE, ROOT, TASK, WORKER,
    HostRefused, SidebarFixture, TidyEvidence, call, group_store, groups,
)


class Sidebar(SidebarFixture):
    def assert_idle(self, gid, kind=None, *, reason=None, **kwargs):
        result = self.idle(gid, **kwargs)
        self.assertIs(result.get("settle"), not (kind or reason))
        if kind or reason:
            self.assert_calls(result, reason=reason or "open_work")
        else:
            self.assert_calls(result, call("settle"))
        if kind:
            self.assertIn(kind, {row["kind"] for row in result["openWork"]})
        elif not reason:
            self.assertEqual(result["openWork"], [])

    def test_group_definition_has_one_source_and_matches_place(self):
        staged = self.sidebar("stage", "--thread", LEAD)
        self.assert_calls(staged, call("group", LEAD))
        placed = self.sidebar("place", "--thread", WORKER, "--environment", REMOTE)
        self.assert_calls(placed, call("group", WORKER, REMOTE), reason="listing_unavailable")
        group = staged["calls"][0]["args"]["group"]
        self.assertEqual(str(UUID(group["id"], version=4)), group["id"])
        self.assertEqual(group, BACKGROUND)
        occurrences = {
            str(path.relative_to(ROOT)): path.read_text().count(group["id"])
            for path in ROOT.rglob("*") if path.is_file() and "tests" not in path.relative_to(ROOT).parts
            and path.suffix in (".py", ".sh", ".md", ".json", ".toml")
            and group["id"] in path.read_text()
        }
        self.assertEqual(occurrences, {"sidebar/layout.py": 1})

    def test_placement_roles_and_fresh_listing(self):
        gid = self.bootstrap()
        self.host.add(LEAD, group=BACKGROUND)
        self.host.add(DISPATCHER, group=BACKGROUND)
        self.host.add(WORKER)
        for op, thread, reason in (
            ("place", LEAD, "recorded_coordinator"),
            ("pin", DISPATCHER, "recorded_background_role"),
            ("place", WORKER, "not_recorded"),
            ("place", DISPATCHER, "already_placed"),
        ):
            with self.subTest(op=op, thread=thread):
                self.assert_calls(self.sidebar(op, "--group", gid, "--thread", thread,
                                               "--listing", self.listed()), reason=reason)
        with self.subTest(case="staged lead"):
            self.assert_calls(self.sidebar("pin", "--group", gid, "--thread", LEAD,
                                           "--listing", self.listed()), call("ungroup", LEAD), call("pin", LEAD))
        with self.subTest(case="missing listing"):
            self.assert_calls(self.sidebar("pin", "--group", gid, "--thread", LEAD),
                              call("pin", LEAD), reason="listing_unavailable")

    def test_incomplete_confirmation_is_a_usage_error(self):
        self.sidebar("pin", "--thread", LEAD, "--confirm-group", MANUAL["id"], expected=2)

    def test_idle_drained_without_locks_and_with_stale_wakes_and_terminal_run(self):
        gid = self.bootstrap()
        with self.subTest(case="no lock files"):
            for lock in (self.repo / ".git").rglob("*.lock"):
                lock.unlink()
            self.assert_idle(gid)
        # Recreate the group lock using the normal bootstrap path before writing more state.
        self.bootstrap()
        self.launch_record(gid, status="completed")
        with self.subTest(case="completed run and stale wake"):
            self.assert_idle(gid)

    def test_idle_open_command_decision_running_worker_and_cleanup(self):
        for kind in ("command", "decision", "task", "cleanup"):
            with self.subTest(kind=kind):
                repo = self.repo = self.new_repo(kind)
                gid = self.bootstrap()
                if kind == "command":
                    self.submit(gid, "steer", "task.steer", summary="pending")
                elif kind == "decision":
                    self.decision(gid)
                elif kind == "task":
                    self.launch_record(gid)
                else:
                    self.begin_cleanup(gid)
                    self.assertEqual(self.record()["tasks"][TASK]["status"], "completed")
                self.assert_idle(gid, kind, repo=repo)

    def record(self):
        return json.loads(group_store.group_path(self.repo, "main").read_text())

    def test_idle_remote_recheck_and_continuation_beside_completed_status(self):
        gid = self.bootstrap()
        self.launch_record(gid, environment=REMOTE, status="completed", awaiting=True)
        with self.subTest(kind="remote_recheck"):
            self.assert_idle(gid, "remote_recheck")
        self.bind_worker(gid, environment=REMOTE, status="completed")
        # Persist the interrupted protocol checkpoint in the same transaction as reconcile.
        with group_store.group_transaction(self.repo, "main") as record:
            record["tasks"][TASK]["pendingContinuationCheck"] = {
                "state": "waiting", "runId": self.host.run_id(WORKER, 1),
            }
        with self.subTest(kind="continuation_check"):
            self.assert_idle(gid, "continuation_check")

    def test_idle_acknowledged_refresh_still_blocks_until_claimed(self):
        gid = self.bootstrap(extra=("--refresh-threshold", "1"))
        self.submit(gid, "steer", "task.steer", summary="done")
        self.claim(gid, "steer")
        refresh = self.complete(gid, "steer")["refreshOutbox"]
        self.flow("group", "pending-deliveries", "--group", gid, "--ack", refresh["outboxId"], "--no-send")
        with self.subTest(state="acknowledged"):
            self.assert_idle(gid, "refresh")
        self.flow("group", "claim", "--group", gid, "--dispatcher", DISPATCHER, "--epoch", 1,
                  "--claim-refresh-seq", refresh["refreshSeq"])
        with self.subTest(state="claimed"):
            self.assert_idle(gid)

    def test_idle_fences_dispatcher_epoch_and_group(self):
        gid = self.bootstrap()
        for reason, group, options in (
            ("not_active_dispatcher", gid, {"dispatcher": "other"}),
            ("stale_epoch", gid, {"epoch": 2}),
            ("unknown_group", "missing", {}),
        ):
            with self.subTest(reason=reason):
                self.assert_idle(group, reason=reason, **options)

    def test_D8_force_close_with_running_worker_and_convergence_never_settles(self):
        for convergence in (False, True):
            with self.subTest(convergence=convergence):
                self.repo = self.new_repo(f"closed-{convergence}")
                gid = self.bootstrap()
                if convergence:
                    self.launch_v2_record(gid, run="run-1",
                                          pendingGroupConvergence={"convergenceId": "unfinished"})
                    with self.subTest(state="active"):
                        self.assert_idle(gid, "drift")
                else:
                    self.launch_record(gid)
                self.close(gid)
                if convergence:
                    self.assertEqual(self.record()["unfinishedConvergences"][0]["taskId"], TASK)
                with self.subTest(state="closed"):
                    self.assert_idle(gid, reason="group_closed")

    def test_bad_records_block_idle_without_writes(self):
        gid = self.bootstrap()
        self.begin_cleanup(gid, local_v2=True)
        scope = f"group-{gid}"
        flow = self.flow_record(scope, gid=gid)
        paths = {
            "group": (group_store.group_path(self.repo, "main"), "targetRef", "refs/heads/other"),
            "flow": (flow, "coordinator", "wrong-scope"),
            "command": (group_store.command_file_path(self.repo, gid, CLEANUP), "groupId", "wrong-group"),
            "receipt": (next(group_store.receipts_dir(self.repo).rglob("*.json")), "groupId", "wrong-group"),
        }
        for kind, (path, field, wrong) in paths.items():
            original = path.read_bytes()
            for damage in ("symlink", "mode", "json", "scope"):
                with self.subTest(kind=kind, damage=damage):
                    try:
                        if damage == "symlink":
                            target = self.file(json.loads(original))
                            path.unlink()
                            path.symlink_to(target)
                        elif damage == "mode":
                            path.chmod(0o644)
                        elif damage == "json":
                            path.write_text("{")
                        else:
                            value = json.loads(original)
                            scoped = value["command"] if kind == "command" else value
                            scoped[field] = wrong
                            path.write_text(json.dumps(value))
                        result = self.idle(gid)
                        self.assertIs(result.get("settle"), False)
                        self.assertEqual(result["calls"], [])
                        if kind == "group":
                            self.assertTrue("unknown_group" in result["reasons"] or
                                            "unreadable" in {item["kind"] for item in result["openWork"]})
                            self.assertTrue(result["note"])
                        else:
                            self.assert_calls(result, reason="open_work")
                            self.assertIn("unreadable", {item["kind"] for item in result["openWork"]})
                    finally:
                        if path.is_symlink():
                            path.unlink()
                        path.write_bytes(original)
                        path.chmod(0o600)

    def test_archive_only_after_confirmed_cleanup(self):
        gid = self.bootstrap()
        run = self.begin_cleanup(gid)
        with self.subTest(confirmed=False):
            self.assert_calls(self.archive(gid), reason="cleanup_unconfirmed")
        self.assertEqual(self.settle_cleanup(gid, run, confirm=True)["action"], "settled")
        with self.subTest(confirmed=True):
            self.assert_calls(self.archive(gid), call("archive", WORKER))
        self.assertEqual(self.settle_cleanup(gid, run, confirm=True)["action"], "already_settled")
        with self.subTest(replay=True):
            self.assert_calls(self.archive(gid), call("archive", WORKER))

    def test_archive_refuses_unsafe_host_evidence(self):
        gid = self.bootstrap()
        self.cleaned(gid)
        original = deepcopy(self.host.thread(WORKER))
        for field, value, reason in (
            ("settled", False, "not_settled"), ("status", "running", "busy"),
            ("activeRunId", "active", "busy"), ("pendingRequestCount", 1, "busy"),
            ("waitingForInput", True, "busy"), ("pendingBackgroundTasks", ["running"], "busy"),
            ("worktreePath", "/wrong-worktree", "worktree_mismatch"),
            ("latestRunId", "newer-run", "newer_run"), ("group", MANUAL, "in_other_group"),
        ):
            with self.subTest(field=field):
                row = self.host.thread(WORKER)
                row.update(original, **{field: value})
                self.assert_calls(self.archive(gid), reason=reason)
        self.host.thread(WORKER).update(original)
        read = self.host.read(WORKER)
        del read["thread"]["pendingRequestCount"]
        with self.subTest(field="missing"):
            self.assert_calls(self.archive(gid, read=read), reason="incomplete_evidence")
        with self.subTest(field="thread"):
            read = self.host.read(WORKER)
            read["thread"]["threadId"] = LEAD
            self.assert_calls(self.archive(gid, read=read), reason="thread_mismatch")
        with self.subTest(field="conflicting row"):
            rows = self.host.list()
            self.assert_calls(self.archive(gid, listing=self.file(rows + [dict(rows[0], settled=False, settledAt=None)])),
                              reason="listing_conflict")
        with self.subTest(field="missing row"):
            self.assert_calls(self.archive(gid, listing=self.file([])), reason="thread_not_listed")

    def test_D2_open_notify_decision_blocks_dispatcher_and_tidy(self):
        gid = self.bootstrap()
        self.cleaned(gid)
        # The settlement closes the earlier questions of its task, so only a later one can be open here.
        self.decision(gid)
        self.assertEqual(self.record()["decisions"]["pick"]["status"], "open")
        with self.subTest(entry="dispatcher"):
            self.assert_calls(self.archive(gid), reason="open_decision")
        with self.subTest(entry="tidy"):
            plan = TidyEvidence(self).plan()
            self.assertEqual(plan.get("counts", {}).get("archive"), 0)
            self.assertIn("open_decision", TidyEvidence.skip_reasons(plan, WORKER))

    def test_D5_changed_worker_or_environment_blocks_old_confirmation(self):
        gid = self.bootstrap()
        self.cleaned(gid, environment=REMOTE)
        for changed in ("worker", "environment"):
            with self.subTest(changed=changed):
                self.bind_worker(gid, worker="replacement" if changed == "worker" else WORKER,
                                 environment="other-linked" if changed == "environment" else REMOTE,
                                 status="settled")
                self.assert_calls(self.archive(gid, environment=REMOTE), reason="binding_mismatch")

    def test_archive_refuses_other_open_command_tampering_and_orphan(self):
        gid = self.bootstrap()
        self.cleaned(gid)
        self.submit(gid, "steer", "task.steer", summary="another command")
        with self.subTest(case="open command"):
            self.assert_calls(self.archive(gid), reason="open_command")
        path = group_store.command_file_path(self.repo, gid, "steer")
        original = path.read_bytes()
        envelope = json.loads(original)
        envelope["command"]["evidenceRef"] = "tampered"
        path.write_text(json.dumps(envelope))
        try:
            with self.subTest(case="tampered envelope"):
                self.assert_calls(self.archive(gid), reason="records_unreadable")
        finally:
            path.write_bytes(original)
        self.claim(gid, "steer")
        self.complete(gid, "steer")
        path = self.flow_record("legacy-owner", task="orphan")
        with self.subTest(case="orphan"):
            self.assert_calls(self.archive(gid), reason="orphan_record")
        path.unlink()
        self.bootstrap(lead=WORKER, dispatcher="other-dispatcher", extra=("--stream", "second"))
        with self.subTest(case="conflicting role"):
            self.assert_calls(self.archive(gid), reason="role_conflict")

    def test_archive_refuses_pending_convergence_and_unconfirmed_settled_status(self):
        gid = self.bootstrap()
        run = self.begin_cleanup(gid, local_v2=True)
        with self.subTest(case="status alone"):
            # Simulate an incomplete historical confirmation, even though the task is marked settled.
            path = group_store.group_path(self.repo, "main")
            before = path.read_bytes()
            broken = json.loads(before)
            broken["tasks"][TASK]["status"] = "settled"
            try:
                path.write_text(json.dumps(broken))
                self.assert_calls(self.archive(gid), reason="cleanup_unconfirmed")
            finally:
                path.write_bytes(before)
        self.settle_cleanup(gid, run, confirm=True)
        self.flow_record(f"group-{gid}", gid=gid, pendingGroupConvergence={"convergenceId": "unfinished"})
        with self.subTest(case="convergence"):
            self.assert_calls(self.archive(gid), reason="task_open")

    def test_D4_local_proof_and_foreign_repository_boundaries(self):
        gid = self.bootstrap()
        self.cleaned(gid, environment=REMOTE)
        foreign = self.new_repo("foreign")
        other = self.bootstrap(repo=foreign, lead="other-lead", dispatcher="other-dispatcher")
        non_git = self.tmp / "non-git"
        non_git.mkdir()
        for repo in (None, non_git, foreign):
            with self.subTest(repo=repo):
                if repo == foreign:
                    damaged = group_store.group_path(foreign, "main")
                    before = damaged.read_bytes()
                    damaged.write_text("{")
                try:
                    args = ("--repo", repo) if repo else ()
                    result = self.archive(gid, environment=REMOTE, extra=args)
                    self.assertEqual(result["calls"], [call("archive", WORKER, REMOTE)])
                finally:
                    if repo == foreign:
                        damaged.write_bytes(before)
        self.launch_record(other, repo=foreign, dispatcher="other-dispatcher")
        with self.subTest(case="same ID in a different environment"):
            self.assert_calls(self.archive(gid, environment=REMOTE, extra=("--repo", foreign)),
                              call("archive", WORKER, REMOTE))
        self.launch_record(other, task="remote-use", repo=foreign, dispatcher="other-dispatcher",
                           environment=REMOTE)
        with self.subTest(case="readable foreign binding"):
            self.assert_calls(self.archive(gid, environment=REMOTE, extra=("--repo", foreign)),
                              reason="foreign_reference")
        group_store.group_path(self.repo, "main").write_text("{")
        with self.subTest(case="unreadable own group"):
            self.assert_calls(self.archive(gid, environment=REMOTE), reason="records_unreadable")

    def test_D3_started_and_cancelled_queued_run_trigger_immediate_unarchive(self):
        gid = self.bootstrap()
        self.cleaned(gid)
        saved_host = deepcopy(self.host)
        for queued in (False, True):
            with self.subTest(queued=queued):
                self.host = deepcopy(saved_host)
                before = self.host.read(WORKER)
                archive = self.archive(gid, read=before)
                self.assert_calls(archive, call("archive", WORKER))
            with self.subTest(queued=queued, step="archive-check"):
                # Test post-archive independently of whether the preflight is implemented.
                self.host.send(WORKER, queued=queued)
                self.assertIsNone(self.host.execute([call("archive", WORKER)]))
                after = self.host.read(WORKER)
                self.assertEqual(before["thread"]["latestRunId"] == after["thread"]["latestRunId"], queued)
                check = self.archive_check(before, after=after)
                self.assert_calls(check, call("unarchive", WORKER), reason="new_run")
                self.assertIsNone(self.host.execute(check["calls"]))
                self.assertFalse(self.host.thread(WORKER)["archived"])

    def test_archive_check_refuses_incomplete_mismatched_or_unarchived_reads(self):
        self.host.add(WORKER)
        before = self.host.read(WORKER)
        bad_count = deepcopy(before)
        bad_count["thread"].pop("runCount")
        bad_count["thread"]["archived"] = True
        bad_thread = deepcopy(before)
        bad_thread["thread"].update(threadId=LEAD, archived=True)
        for after, reason in ((before, "not_archived"), (bad_count, "incomplete_evidence"),
                              (bad_thread, "thread_mismatch")):
            with self.subTest(reason=reason):
                self.assert_calls(self.archive_check(before, after=after), reason=reason)

    def test_D6_claim_recovery_completes_without_send_settle_or_unarchive(self):
        for interruption in ("before", "user-archived-new-run", "refused", "success"):
            with self.subTest(interruption=interruption):
                self.repo = self.new_repo(interruption)
                gid = self.bootstrap()
                self.cleaned(gid)
                archive_call = call("archive", WORKER)
                if interruption == "user-archived-new-run":
                    self.host.send(WORKER)
                    self.host.finish(WORKER)
                    self.host.execute([archive_call])
                elif interruption == "refused":
                    self.assertIsNotNone(self.host.execute([archive_call], refuse={0}))
                elif interruption == "success":
                    self.assertIsNone(self.host.execute([archive_call]))
                sends = list(self.host.sends)
                attempt_count = len(self.host.attempts)
                self.claim(gid)
                self.assertTrue(self.freeze(gid)["settled"])
                result = self.archive(gid)
                # Complete the core command even when the sidebar offers no action.
                self.host.execute(result["calls"])
                self.assertEqual(self.complete(gid, CLEANUP)["command"]["status"], "completed")
                self.assertEqual(self.host.sends, sends)
                if interruption in ("before", "refused"):
                    self.assert_calls(result, archive_call)
                    self.assertEqual(self.host.attempts[attempt_count:], [archive_call])
                else:
                    self.assert_calls(result, reason="already_archived")
                    if interruption == "user-archived-new-run":
                        self.assertIn("newer_run", result["reasons"])
                    self.assertEqual(self.host.attempts[attempt_count:], [])

    def test_unlisted_foreign_cleanup_send_refuses_until_unarchive(self):
        gid = self.bootstrap()
        self.cleaned(gid)
        other_repo = self.new_repo("other")
        other = self.bootstrap(repo=other_repo, lead="other-lead", dispatcher="other-dispatcher")
        self.submit(other, CLEANUP, "task.settle", repo=other_repo, workerThreadId=WORKER,
                    payload={"worktreePath": str(self.worktree)})
        self.claim(other, CLEANUP, repo=other_repo, dispatcher="other-dispatcher")
        with self.subTest(scope="foreign repository supplied"):
            self.assert_calls(self.archive(gid, extra=("--repo", other_repo)), reason="foreign_reference")
        with self.subTest(scope="foreign repository omitted"):
            result = self.archive(gid)
            self.assert_calls(result, call("archive", WORKER))
            self.host.execute(result["calls"])
            with self.assertRaisesRegex(HostRefused, "thread_not_sendable"):
                self.host.send(WORKER)
            self.host.execute([call("unarchive", WORKER)])
            self.assertTrue(self.host.send(WORKER))


class PreservedTaskPredicate(SidebarFixture):
    def test_is_open_task_status_cleanup_and_local_flow_overlay(self):
        gid = self.bootstrap()
        group = {"groupScopeId": f"group-{gid}"}
        for mode in ("local-v2", "local-direct-legacy", "remote-legacy", "non-shared-legacy"):
            for status, expected in (
                ("queued", True), ("prepared", True), ("running", True), ("awaiting_remote_recheck", True),
                ("completed", False), ("rejected", False), ("settled", False), ("closed", False),
            ):
                with self.subTest(mode=mode, status=status):
                    entry = {"status": status, "transportMode": mode}
                    self.assertIs(groups.is_open_task(self.repo, group, TASK, entry), expected)
                    self.assertFalse(groups.is_open_task(self.repo, group, TASK,
                                                         dict(entry, cleanupIntent={"settled": True})))
                    self.assertTrue(groups.is_open_task(self.repo, group, TASK, dict(
                        entry, cleanupIntent={"settled": True}, pendingGroupConvergence={})))
        self.launch_v2_record(gid, event="task.completed")
        entry = {"transportMode": "local-v2", "status": "running"}
        self.assertFalse(groups.is_open_task(self.repo, group, TASK, entry))
        self.assertTrue(groups.is_open_task(self.repo, group, TASK, dict(entry, transportMode="remote-legacy")))
        self.flow_record(group["groupScopeId"], gid=gid, event="task.paused", run="retained")
        self.assertTrue(groups.is_open_task(self.repo, group, TASK, dict(entry, status="completed")))
        self.assertFalse(groups.is_open_task(self.repo, group, TASK, dict(entry, status="settled")))
        self.flow_record(group["groupScopeId"], gid=gid, pendingGroupConvergence={"convergenceId": "pending"})
        self.assertTrue(groups.is_open_task(self.repo, group, TASK, dict(entry, status="closed")))
