"""Recovery, retained resources and the limits of confirmation."""

import json

from retirement_support import DISPATCHER, LEAD, LEDGER, LOCAL, TASK, WORKER, RetirementFixture
from sidebar_support import git_snapshot
from test_retirement_phases import RetirementExecutionFixture
from communication import group_receipts, group_store
from communication.contracts import digest


class RetirementRecoveryTests(RetirementExecutionFixture):
    def evidence(self, **kwargs):
        if kwargs.get("scope") is None:
            scope = self.retire("scope", "--thread", LEAD)
            self.assertIn(scope.get("status"), {"ok", "blocked"}, scope)
            kwargs["scope"] = scope
        return super().evidence(**kwargs)

    def blocker(self, code, decision=None, *, evidence=None, accepts=()):
        plan = self.preflight(*accepts, evidence=evidence)
        self.assertEqual(plan.get("verdict"), "blocked", plan)
        self.assertIsNone(plan["digest"])
        self.assertEqual(plan["dryRun"]["actions"], [])
        matches = [entry for entry in plan["blockers"] if entry["code"] == code]
        self.assertTrue(matches, plan["blockers"])
        for item in matches:
            self.assertEqual(item["decisions"], [decision] if decision else [])
        return matches[0]

    def _accepts_cleanly(self, code, decision, *, alongside=()):
        item = self.blocker(code, decision)
        self.clean(*alongside, f"{code}:{item['subject']}")
        self.assertEqual(self.host.calls, [])

    def _publication(self, gid, path):
        receipt_id = "retirement-late"
        directory = group_store.ensure_private_dir(group_store.receipts_dir(self.repo), create=True)
        receipt = directory / f"pub-{gid}-{digest(TASK)[:16]}-{receipt_id}.json"
        group_store.atomic_write_json(receipt, {
            "version": 2, "kind": "pr.published", "groupId": gid, "taskId": TASK,
            "receiptId": receipt_id, "head": self.git("rev-parse", "HEAD", at=path),
            "prUrl": "https://github.com/sample/repo/pull/31",
        })
        return receipt

    def _submit_cleanup(self):
        gid = self.unit()
        path = self.member(gid)
        self.approve()
        self.assertEqual(self.perform(self.issued("settle-task")), "ok")
        command, = self.queued_settles(gid)
        return gid, path, command

    def _no_worker_cleanup_mutations(self, path):
        self.assertTrue((path / "task.txt").exists())
        self.assertFalse(any(args.get("action") in {"archive", "settle"} for _, args in self.host.calls))
        self.assertFalse(self.host.thread(WORKER)["archived"])

    def test_later_run_waits_while_issuing_run_is_nonterminal(self):
        gid = self.unit()
        self.approve()
        run = self.host.thread(LEAD)["activeRunId"]
        self.issued("close-group")
        self.host.say("Resume")
        # T3 runs one turn at a time, so the newer run stays queued while the issuing one is active.
        old = next(value for value in self.host.runs[LOCAL, LEAD] if value["runId"] == run)
        old.update(status="running", completedAt=None)
        self.host.thread(LEAD).update(activeRunId=run, status="running")
        answer = self.next()
        self.assertEqual((answer["state"], answer["reason"], answer["action"]),
                         ("wait", "issuing_run_active", None))
        self.assertEqual(self.record(gid)["status"], "active")
        self.assertEqual(self.host.calls, [])

    def _after_close_receipt(self, answer_seen):
        gid = self.unit()
        path = self.member(gid, v2=True, state=True)
        (path / "keep.txt").write_text("keep")
        accept = f"worktree_dirty:{WORKER}"
        self.approve(accept)
        self.assertEqual(self.perform(self.issued("close-group")), "ok")
        receipt = self._publication(gid, path)
        if not answer_seen:
            self.host.say("Resume after close")
        self.stopped(self.next("ok" if answer_seen else None), "late_receipt")
        self.assertEqual(self.record(gid)["status"], "closed")
        self.assertTrue(receipt.is_file())
        self.assertEqual((path / "keep.txt").read_text(), "keep")
        self.assertEqual(self.host.calls, [])
        item = self.blocker("receipt_unconsumed", "acknowledge", accepts=(accept,))
        self.clean(accept, f"receipt_unconsumed:{item['subject']}")

    def test_late_receipt_after_answered_close_stops_before_dispatcher(self):
        self._after_close_receipt(True)

    def test_late_receipt_after_unanswered_close_stops_before_dispatcher(self):
        self._after_close_receipt(False)

    def test_slot_reuse_after_close_leaves_new_group_untouched(self):
        gid = self.unit()
        self.approve()
        self.assertEqual(self.perform(self.issued("close-group")), "ok")
        replacement = self.unit(lead="new-lead", dispatcher="new-dispatcher")
        self.assertNotEqual(replacement, gid)
        before = git_snapshot(self.repo / ".git")
        # Once the slot is reused, scope may be refused because the old ownership is gone.
        scope = self.retire("scope", "--thread", LEAD)
        evidence = RetirementFixture.evidence(self, scope=scope)
        self.stopped(self.next("ok", evidence=evidence), "slot_reused")
        after = git_snapshot(self.repo / ".git")
        self.assertEqual({p: v for p, v in before.items() if p.parts[0] != LEDGER},
                         {p: v for p, v in after.items() if p.parts[0] != LEDGER})
        self.assertEqual(self.record(replacement)["status"], "active")
        self.assertEqual(self.host.calls, [])

    def _failed_cleanup(self, failure):
        gid, path, command = self._submit_cleanup()
        if failure == "dirty-receipt":
            job = self.start_settle(gid, command)
            group_receipts.write_cleanup_receipt(
                self.repo, group_id=gid, command_id=command, worker_thread=WORKER,
                from_dispatcher=True, dispatcher_thread=DISPATCHER, epoch=1,
                receipt_data={"worktreePath": str(path), "cleanupRunId": job["run"],
                              "gitStatusClean": False, "removedWorktrees": [],
                              "deletedBranches": [], "diskFreeSummary": "80 GiB free"})
            self.host.finish(WORKER)
        else:
            self.group_flow(gid, "claim", command)
            self.group_flow(gid, "complete", command, "--status", failure, "--no-send")
        self.stopped(self.next("ok"))
        self._no_worker_cleanup_mutations(path)
        self.group_flow(gid, "complete", command, "--status", "rejected", "--no-send")
        if self.host.thread(DISPATCHER)["activeRunId"]:
            self.host.finish(DISPATCHER)
        self.approve()
        self.issued("settle-task")
        self._no_worker_cleanup_mutations(path)

    def test_held_cleanup_halts_and_can_be_replanned_after_rejection(self):
        self._failed_cleanup("held")

    def test_reconcile_required_cleanup_halts_and_can_be_replanned_after_rejection(self):
        self._failed_cleanup("reconcile_required")

    def test_false_clean_receipt_halts_and_can_be_replanned_after_rejection(self):
        self._failed_cleanup("dirty-receipt")

    def test_new_decision_after_submit_prevents_archive_after_cleanup(self):
        gid, path, _ = self._submit_cleanup()
        self.work()
        self.decision(gid)
        self.stopped(self.next())
        self.assertTrue(path.is_dir())
        self.assertFalse(any(args.get("action") == "archive" for _, args in self.host.calls))
        self.assertEqual(self.record(gid)["status"], "active")

    def test_decision_during_cleanup_is_closed_by_its_settlement_and_the_run_finishes(self):
        gid, _path, command = self._submit_cleanup()
        self.decision(gid)
        self.work()
        self.drive()
        self.assertEqual(self.next()["state"], "done")
        decision = self.record(gid)["decisions"]["pick"]
        self.assertEqual((decision["status"], decision["resolutionReason"], decision["resolvedByCommandId"]),
                         ("superseded", "task-settled", command))
        self.assertTrue(self.host.thread(WORKER)["archived"])

    def test_ignored_tmp_is_reported_and_survives_cleanup(self):
        self.commit(self.repo, ".gitignore", ".tmp/\n")
        path = self.version1(state=True)
        ignored = path / ".tmp" / "kept.txt"
        ignored.parent.mkdir()
        ignored.write_text("preserve")
        plan = self.approve()
        self.assertTrue(any(item["kind"] == "ignored_files" and
                            str(ignored.parent) in json.dumps(item)
                            for item in plan["dryRun"]["stays"]), plan["dryRun"]["stays"])
        _, end = self.drive()
        self.assertEqual(end["action"]["step"], "archive-self", end)
        self.assertEqual(ignored.read_text(), "preserve")

    def _archived_with_state(self):
        path = self.version1(state=True)
        self.host.thread(WORKER)["archived"] = True
        return path

    def _add_simulator(self, path, *, origin, disposition):
        self.workflow_state("upsert-simulator", "--file", self.file({
            "udid": "sim-fixture", "hostId": "fixture", "origin": origin,
            "openedInDevicePanel": True, "disposition": disposition,
        }), at=path)

    def test_archived_worker_with_active_build_output_blocks(self):
        path = self._archived_with_state()
        output = self.tmp / "derived"
        output.mkdir()
        self.workflow_state("upsert-build-output", "--file", self.file({
            "path": str(output), "kind": "derived-data", "disposition": "active",
        }), at=path)
        self.blocker("archived_with_leftovers", "retain")
        self.assertTrue(output.is_dir())
        self.assertEqual(self.host.calls, [])

    def test_archived_worker_with_active_simulator_blocks(self):
        path = self._archived_with_state()
        self._add_simulator(path, origin="session-created", disposition="active")
        self.blocker("archived_with_leftovers", "retain")
        self.assertTrue(path.is_dir())
        self.assertEqual(self.host.calls, [])

    def test_archived_worker_with_closed_simulator_and_retained_child_is_clean(self):
        path = self._archived_with_state()
        self._add_simulator(path, origin="pre-existing", disposition="closed")
        child = self.child(path, disposition="retain")
        plan = self.clean()
        self.assertFalse(any(item["subject"] == WORKER for item in plan["dryRun"]["actions"]))
        self.assertTrue(child.is_dir())
        self.assertEqual(self.host.calls, [])

    def _proof(self):
        plan = self.clean()
        return next(row["mergeProof"] for row in plan["dryRun"]["threads"] if row["threadId"] == WORKER)

    def test_rebase_merged_pr_proves_original_tip(self):
        path = self.member(self.unit(), merged=False)
        original = self.git("rev-parse", "HEAD", at=path)
        self.commit(self.repo, "target.txt")
        self.git("branch", "integration-copy", original)
        copied = self.tmp / "rebased"
        self.git("worktree", "add", "-q", copied, "integration-copy")
        self.git("rebase", "main", at=copied)
        self.git("merge", "--ff-only", "integration-copy")
        self.git("merge-base", "--is-ancestor", original, "main", expected=1)
        self.host.pr(10, "feat/task", original)
        self.assertEqual(self._proof(), "merged_pr")

    def test_target_revert_preserves_ancestor_proof(self):
        path = self.member(self.unit())
        self.git("revert", "-m", 1, "--no-edit", "HEAD")
        self.assertFalse((self.repo / "task.txt").exists())
        self.assertTrue((path / "task.txt").exists())
        self.git("merge-base", "--is-ancestor", "feat/task", "main")
        self.assertEqual(self._proof(), "ancestor")

    def test_worker_ahead_of_merged_pr_blocks(self):
        path = self.member(self.unit())
        self.host.pr(10, "feat/task", self.git("rev-parse", "HEAD", at=path))
        self.commit(path, "still-local.txt")
        self.blocker("commits_after_merge", "retain")
        self.assertTrue((path / "still-local.txt").is_file())
        self.assertEqual(self.host.calls, [])

    def test_stateless_version1_without_pr_has_unproven_target(self):
        path = self.version1()
        self.blocker("target_unproven", "retain")
        self.assertTrue(path.is_dir())
        self.assertEqual(self.host.calls, [])

    def _evidence_problem(self, kind, code, transform):
        self.unit()
        def mutate(request, envelope):
            if request["kind"] == kind:
                transform(envelope)
        self.blocker(code, evidence=self.evidence(mutate=mutate))
        self.assertEqual(self.host.calls, [])

    def test_incomplete_listing_cursor_blocks(self):
        def pending(row):
            rows = row["result"]
            row["result"] = {"threads": rows, "nextCursor": "still-more", "total": len(rows) + 1}
        self._evidence_problem("listing", "evidence_missing", pending)

    def test_listing_total_mismatch_blocks(self):
        def total(row):
            rows = row["result"]
            row["result"] = {"threads": rows, "nextCursor": None, "total": len(rows) + 1}
        self._evidence_problem("listing", "evidence_missing", total)

    def test_future_observation_blocks(self):
        self._evidence_problem("identity", "evidence_invalid",
                               lambda row: row.update(observedAt="2099-01-01T00:00:00.000Z"))

    def test_expired_collection_blocks(self):
        self.unit()
        directory = self.evidence()
        path = directory / "collection.json"
        collection = json.loads(path.read_text())
        collection["startedAt"] = "2000-01-01T00:00:00.000Z"
        path.write_text(json.dumps(collection))
        self.blocker("evidence_stale", evidence=directory)
        self.assertEqual(self.host.calls, [])

    def test_contradictory_listing_and_thread_read_blocks(self):
        def contradiction(row):
            lead = next(item for item in row["result"] if item["threadId"] == LEAD)
            lead["settled"] = not lead["settled"]
        self._evidence_problem("listing", "evidence_invalid", contradiction)

    def test_wrong_evidence_subject_blocks(self):
        self._evidence_problem("identity", "evidence_invalid",
                               lambda row: row.update(subject="different-thread"))

    def _unbound(self, state):
        if state == "version1":
            path = self.flow_record(LEAD, event="task.completed")
            record = json.loads(path.read_text())
            record.pop("thread")
            record.pop("worker")
            group_store.atomic_write_json(path, record)
        else:
            gid = self.unit()
            self.submit(gid, "unbound", "task.launch", transportMode="local-direct-legacy")
            self.claim(gid, "unbound")
            self.complete(gid, "unbound")
            if state == "closed":
                self.close(gid)

    def test_active_unbound_launch_is_fix_only(self):
        self._unbound("active")
        item = self.blocker("launch_unbound")
        self.blocker("acceptance_invalid", accepts=(f"launch_unbound:{item['subject']}",))
        self.assertEqual(self.host.calls, [])

    def test_closed_unbound_launch_can_be_acknowledged(self):
        self._unbound("closed")
        plan = self.preflight()
        self.blocker("launch_unbound", "acknowledge")
        accepted = tuple(f"{row['code']}:{row['subject']}" for row in plan["blockers"]
                         if row["code"] in {"launch_unbound", "closed_group_item"})
        self.clean(*accepted)
        self.assertEqual(self.host.calls, [])

    def test_version1_unbound_launch_can_be_acknowledged(self):
        self._unbound("version1")
        self._accepts_cleanly("launch_unbound", "acknowledge")

    def test_closed_open_decision_can_be_acknowledged(self):
        gid = self.unit()
        self.decision(gid)
        self.close(gid)
        self._accepts_cleanly("closed_group_item", "acknowledge")

    def test_active_publication_receipt_is_fix_only(self):
        gid = self.unit()
        path = self.member(gid, v2=True, state=True)
        receipt = self._publication(gid, path)
        item = self.blocker("receipt_unconsumed")
        self.blocker("acceptance_invalid", accepts=(f"receipt_unconsumed:{item['subject']}",))
        self.assertTrue(receipt.is_file())
        self.assertEqual(self.host.calls, [])

    def test_closed_publication_receipt_can_be_acknowledged(self):
        gid = self.unit()
        path = self.member(gid, v2=True, state=True)
        (path / "keep.txt").write_text("keep")
        self.close(gid)
        receipt = self._publication(gid, path)
        self._accepts_cleanly("receipt_unconsumed", "acknowledge", alongside=(f"worktree_dirty:{WORKER}",))
        self.assertTrue(receipt.exists())

    def test_orphan_record_is_fix_only(self):
        gid = self.unit()
        orphan = self.flow_record(self.record(gid)["groupScopeId"], gid=gid, task="orphan")
        self.blocker("orphan_record")
        self.assertTrue(orphan.is_file())
        self.assertEqual(self.host.calls, [])

    def test_unreadable_record_is_fix_only(self):
        self.unit()
        bad = group_store.group_path(self.repo, "main")
        # Keep one independent proof of Coordinator identity.
        self.version1(state=True)
        bad.write_text("{invalid")
        self.blocker("records_unreadable")
        self.assertEqual(bad.read_text(), "{invalid")
        self.assertEqual(self.host.calls, [])

    def test_cancelled_message_requires_worker_retention(self):
        path = self.version1(state=True)
        self.host.message(WORKER, "Cancelled", pending=True)
        self.host.call("t3_thread_organize", {"action": "archive", "threadId": WORKER})
        self.host.call("t3_thread_organize", {"action": "unarchive", "threadId": WORKER})
        calls = list(self.host.calls)
        item = self.blocker("lost_message", "retain")
        self.clean(f"lost_message:{item['subject']}")
        self.assertEqual(self.host.calls, calls)
        self.assertTrue(path.is_dir())

    def test_archived_worker_with_newer_run_requires_retention(self):
        gid = self.unit()
        self.worktree = self.tree(TASK)
        path = self.worktree
        self.cleaned(gid)
        self.complete(gid, "cleanup")
        self.close(gid)
        self.host.send(WORKER)
        self.host.finish(WORKER)
        self.host.thread(WORKER)["archived"] = True
        self._accepts_cleanly("archived_with_newer_run", "retain")
        self.assertTrue(path.is_dir())

    def test_missing_worker_checkout_can_be_retained(self):
        path = self.member(self.unit())
        self.git("worktree", "remove", path)
        self._accepts_cleanly("worktree_missing", "retain")
        self.assertFalse(path.exists())
        self.git("show-ref", "--verify", "refs/heads/feat/task")

    def test_unpushed_coordinator_worktree_can_be_acknowledged(self):
        self.unit()
        path = self.tree("coordinator", merged=False)
        self.git("update-ref", "refs/remotes/origin/feat/coordinator", "main")
        self.git("config", "branch.feat/coordinator.remote", "origin")
        self.git("config", "branch.feat/coordinator.merge", "refs/heads/feat/coordinator")
        self.host.thread(LEAD).update(worktreePath=str(path), branch="feat/coordinator")
        self._accepts_cleanly("coordinator_commits_unpushed", "acknowledge")
        self.assertTrue((path / "coordinator.txt").is_file())

    def _pending_settle(self, gid, path):
        pending = self.submit(gid, "pending", "task.settle", workerThreadId=WORKER,
                              payload={"worktreePath": str(path)})
        self.flow("group", "pending-deliveries", "--group", gid, "--ack",
                  pending["outbox"]["outboxId"], "--no-send")

    def test_open_command_cannot_be_abandoned_while_grouped_worker_needs_cleanup(self):
        gid = self.unit()
        path = self.member(gid)
        self._pending_settle(gid, path)
        item = self.blocker("open_command")
        self.blocker("acceptance_invalid", accepts=(f"open_command:{item['subject']}",))
        self.assertEqual(self.host.calls, [])
        self.assertTrue(path.is_dir())

    def test_abandoned_bound_task_also_requires_retaining_the_worker(self):
        gid = self.unit()
        path = self.member(gid, v2=True, status="running")
        self.workflow(path, stage="stage2-implementing")
        task = self.blocker("open_task", "abandon-at-close")
        accept = f"open_task:{task['subject']}"
        stage = self.blocker("stage_unfinished", "retain", accepts=(accept,))
        accept = (accept, f"stage_unfinished:{stage['subject']}")
        worker = self.blocker("worker_reached", "retain", accepts=accept)
        plan = self.clean(*accept, f"worker_reached:{worker['subject']}")
        self.assertFalse(any(item["step"] in {"settle-task", "archive-worker"} for item in plan["dryRun"]["actions"]))
        self.assertEqual(self.host.calls, [])
        self.assertTrue(path.is_dir())

    def _session_file(self, coordinator):
        output = self.autonomous("enable", "--coordinator", coordinator, "--target-branch", "main")
        root, _ = group_store.autonomous_group_paths(self.repo, "unused", "refs/heads/main")
        sessions = root.parent.parent / "sessions"
        path, = sessions.glob("*.json")
        return output["SESSION_ID"], path

    def _default_session(self, owner):
        sid, path = self._session_file("default")
        data = json.loads(path.read_text())
        data["coordinatorThreadId"] = owner
        group_store.atomic_write_json(path, data)
        self.assertEqual(path.name, "default.json")
        return sid, path

    def test_owned_default_session_is_found_and_disabled(self):
        self.version1(state=True)
        sid, path = self._default_session(LEAD)
        self.approve(f"session_enabled:{sid}")
        _, response = self.drive(until="disable-session")
        self.assertEqual(response["action"]["step"], "disable-session", response)
        self.assertEqual(self.perform(response["action"]), "ok")
        self.assertIs(json.loads(path.read_text())["enabled"], False)

    def test_unrelated_default_session_is_ignored(self):
        self.version1(state=True)
        _, path = self._default_session("other-lead")
        before = path.read_bytes()
        self.clean()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.host.calls, [])

    def test_symlinked_owned_session_blocks(self):
        self.version1(state=True)
        _, path = self._session_file(LEAD)
        source = self.tmp / "session-real.json"
        path.rename(source)
        path.symlink_to(source)
        self.blocker("session_unreadable")
        self.assertTrue(path.is_symlink())
        self.assertEqual(self.host.calls, [])

    def test_damaged_unrelated_session_is_ignored(self):
        self.version1(state=True)
        _, path = self._session_file("other-lead")
        path.write_text("{invalid")
        self.clean()
        self.assertEqual(path.read_text(), "{invalid")
        self.assertEqual(self.host.calls, [])

    def test_new_confirmation_finishes_after_forced_close_and_dispatcher_refusal(self):
        gid = self.unit()
        path = self.member(gid)
        (path / "keep.txt").write_text("keep")
        self._pending_settle(gid, path)
        plan = self.preflight()
        accepted = tuple(f"{row['code']}:{row['subject']}" for row in plan["blockers"]
                         if row["code"] in {"open_command", "worktree_dirty", "worker_reached"})
        self.approve(*accepted)
        close = self.issued("close-group")
        self.assertIn("--force", close["argv"])
        self.assertEqual(self.perform(close), "ok")
        archive = self.issued("archive-dispatcher", "ok")
        self.host.refuse_next = "fixture"
        self.assertEqual(self.perform(archive), "refused")
        self.stopped(self.next("refused"), "action_refused")
        plan = self.preflight()
        accepted = tuple(f"{row['code']}:{row['subject']}" for row in plan["blockers"]
                         if row["code"] in {"closed_group_item", "worktree_dirty", "worker_reached"})
        self.approve(*accepted)
        _, end = self.drive()
        self.assertEqual(end["action"]["step"], "archive-self", end)
        self.assertEqual(self.record(gid)["status"], "closed")
        self.assertTrue(self.host.thread(DISPATCHER)["archived"])
        self.assertFalse(self.host.thread(WORKER)["archived"])
        self.assertEqual((path / "keep.txt").read_text(), "keep")

    def _rotated(self):
        gid = self.unit()
        self.bind(gid, "current-dispatcher", extra=("--rotate", "--dead-evidence", "fixture"))
        self.host.add("current-dispatcher", worktreePath=str(self.repo), branch="main")
        return gid

    def test_proven_rotated_dispatcher_is_owned_and_archived(self):
        self._rotated()
        self.approve()
        steps, end = self.drive()
        self.assertEqual(end["action"]["step"], "archive-self", end)
        self.assertEqual([subject for step, subject in steps if step == "archive-dispatcher"],
                         ["current-dispatcher", DISPATCHER])
        self.assertTrue(self.host.thread(DISPATCHER)["archived"])

    def _damaged_dispatcher_proof(self, remove):
        gid = self._rotated()
        path = group_store.group_path(self.repo, "main")
        record = self.record(gid)
        old = next(item for item in record["outbox"] if item["kind"] == "dispatcher.init" and item["epoch"] == 1)
        if remove:
            record["outbox"].remove(old)
        else:
            old["targetThreadId"] = "wrong-dispatcher"
        group_store.atomic_write_json(path, record)
        self.blocker("record_contradiction")
        self.assertEqual(self.host.calls, [])
        self.assertFalse(self.host.thread(DISPATCHER)["archived"])

    def test_missing_dispatcher_init_inside_provenance_suffix_blocks(self):
        self._damaged_dispatcher_proof(True)

    def test_wrong_dispatcher_init_inside_provenance_suffix_blocks(self):
        self._damaged_dispatcher_proof(False)

    def _thread_only_resource(self, grouped):
        gid = self.unit() if grouped else None
        path = self.member(gid, state=True) if grouped else self.version1(state=True)
        child = self.child(path)
        output = self.tmp / "thread-only-build"
        output.mkdir()
        sentinel = output / "keep"
        sentinel.write_text("thread-only output")
        self.host.message(WORKER, "Build output created at " + str(output))
        self.host.finish(WORKER)
        self.assertEqual(json.loads(self.workflow_file(path).read_text())["ownership"]["buildOutputs"], [])
        self.approve()
        steps, end = self.drive()
        self.assertEqual(end["action"]["step"], "archive-self", end)
        self.assertIn(("archive-worker", WORKER), steps)
        self.assertEqual(sentinel.read_text(), "thread-only output")
        self.assertFalse(child.exists())
        self.assertTrue(path.is_dir())

    def test_grouped_cleanup_leaves_thread_only_build_output(self):
        self._thread_only_resource(True)

    def test_direct_cleanup_leaves_thread_only_build_output(self):
        self._thread_only_resource(False)
