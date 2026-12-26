"""Business integration tests for retirement admission and scope."""

import json

from retirement_support import DISPATCHER, LEAD, TASK, WORKER, RetirementFixture
from sidebar_support import REMOTE


class RetirementFlowTests(RetirementFixture):
    def evidence(self, **kwargs):
        if kwargs.get("scope") is None:
            scope = self.scope()
            self.assertIn(scope.get("status"), {"ok", "blocked"}, scope)
            kwargs["scope"] = scope
        return super().evidence(**kwargs)

    def scope(self, thread=LEAD, **kwargs):
        return self.retire("scope", "--thread", thread, **kwargs)

    def blocked_plan(self, code, subject=None, *, evidence=None, accept=()):
        if evidence is None:
            scope = self.scope()
            self.assertIn(scope.get("status"), {"ok", "blocked"}, scope)
            evidence = self.evidence(scope=scope)
        plan = self.preflight(*accept, evidence=evidence)
        self.assertEqual(plan.get("verdict"), "blocked", plan)
        self.assertIsNone(plan["digest"])
        self.assertIsNone(plan["code"])
        self.assertEqual(plan["dryRun"]["actions"], [])
        candidates = [row for row in plan["blockers"]
                      if row["code"] == code and (subject is None or row["subject"] == subject)]
        self.assertTrue(candidates, plan["blockers"])
        self.assertTrue(all(row["nextSteps"] for row in plan["blockers"]))
        self.assertEqual(self.host.calls, [])
        return plan

    def test_scope_refuses_worker_dispatcher_former_lead_and_unknown(self):
        gid = self.unit()
        self.member(gid)
        self.bootstrap(lead="replacement", dispatcher=None, extra=("--takeover",))
        for thread, reason in ((WORKER, "not_a_coordinator"), (DISPATCHER, "not_a_coordinator"),
                               (LEAD, "not_a_coordinator"), ("unknown", "unknown_thread")):
            with self.subTest(thread=thread):
                reply = self.scope(thread)
                self.assertEqual(reply.get("status"), "refused", reply)
                self.assertIn(reason, reply["reasons"])
                self.assertIsNone(reply["collection"])
                self.assertFalse(any(reply["owned"].values()))
                self.assertEqual(reply["requests"], [])
        self.assertEqual(self.host.calls, [])

    def test_scope_refuses_outside_git(self):
        reply = self.scope(at=self.tmp)
        self.assertEqual(reply.get("status"), "refused", reply)
        self.assertIn("not_a_repository", reply["reasons"])
        self.assertFalse(any(reply["owned"].values()))
        self.assertEqual(reply["requests"], [])

    def test_other_coordinator_and_unrelated_host_rows_are_ignored(self):
        gid = self.unit()
        self.git("branch", "other")
        foreign = self.unit(lead="other-lead", dispatcher="other-dispatcher", target="other")
        self.host.add("unrelated", pendingRequestCount=4)
        self.host.thread("other-dispatcher")["pendingRequestCount"] = 4
        scope = self.scope()
        self.assertEqual(scope.get("status"), "ok", scope)
        self.assertEqual([row["groupId"] for row in scope["owned"]["groups"]], [gid])
        self.assertNotIn(foreign, json.dumps(scope["owned"]))
        self.assertFalse({"other-dispatcher", "other-lead", "unrelated"} &
                         {req["subject"] for req in scope["requests"] if req["kind"] == "thread"})
        plan = self.clean()
        self.assertEqual({row["threadId"] for row in plan["dryRun"]["threads"]}, {LEAD, DISPATCHER})

    def test_worker_shared_with_another_coordinator_blocks(self):
        path = self.member(self.unit())
        self.flow_record("other-lead", task="other-task")
        self.blocked_plan("shared_thread", WORKER)
        self.assertTrue(path.is_dir())

    def test_dispatcher_shared_with_another_coordinator_blocks(self):
        self.unit()
        self.git("branch", "other")
        self.unit(lead="other-lead", target="other")
        self.blocked_plan("shared_thread", DISPATCHER)

    def test_carried_over_dispatcher_is_outside_scope(self):
        old = self.unit(lead="former", dispatcher="former-dispatcher")
        self.close(old, lead="former")
        gid = self.unit()
        scope = self.scope()
        self.assertEqual(scope.get("status"), "ok", scope)
        self.assertEqual([row["groupId"] for row in scope["owned"]["groups"]], [gid])
        self.assertEqual([row["threadId"] for row in scope["owned"]["dispatchers"]], [DISPATCHER])
        self.assertIn({"threadId": "former-dispatcher", "record": gid,
                       "reason": "unproven_carried_over"}, scope["unproven"])
        self.assertNotIn("former-dispatcher", {row["subject"] for row in scope["requests"]})

    def test_identity_mismatch_blocks(self):
        self.unit()
        def mutate(request, row):
            if request["kind"] == "identity":
                row["result"]["currentThreadId"] = "another-thread"
        self.assertEqual(self.scope().get("status"), "ok")
        self.blocked_plan("identity_mismatch", evidence=self.evidence(mutate=mutate))

    def evidence_family(self, capability, code, mutation=None):
        self.member(self.unit())
        self.host.pr(1, "feat/task", self.git("rev-parse", "feat/task"))
        scope = self.scope()
        self.assertEqual(scope.get("status"), "ok", scope)
        for kind in ("identity", "listing", "thread", "schedules", "pr_search"):
            requests = [row for row in scope["requests"] if row["kind"] == kind and "preflight" in row["for"]]
            self.assertTrue(requests, kind)
            with self.subTest(evidence=kind, defect=capability):
                scope = self.scope()
                request = next(row for row in scope["requests"]
                               if row["kind"] == kind and "preflight" in row["for"])
                def mutate(selected, row):
                    if selected["id"] == request["id"]:
                        mutation(row)
                evidence = self.evidence(scope=scope, drop=() if mutation else (request["id"],),
                                         mutate=mutate if mutation else None)
                self.blocked_plan(code, request["id"], evidence=evidence)

    def test_missing_evidence_blocks(self):
        self.evidence_family("missing", "evidence_missing")

    def test_stale_evidence_blocks(self):
        self.evidence_family("observed before collection", "evidence_stale",
                             lambda row: row.update(observedAt="2000-01-01T00:00:00.000Z"))

    def test_invalid_evidence_blocks(self):
        self.evidence_family("hash mismatch", "evidence_invalid", lambda row: row.update(sha256="0" * 64))

    def test_ordinary_read_only_preflight_requires_confirmation(self):
        self.unit()
        plan = self.clean()
        self.assertRegex(plan["digest"], r"^[0-9a-f]{64}$")
        self.assertEqual(plan["code"], "retire-" + plan["digest"][:10])
        self.assertEqual(plan["dryRun"]["notChecked"], ["other_repositories", "idle_children"])
        status = self.retire("status", "--thread", LEAD)
        self.assertEqual(status["state"], "none")
        outcome = self.next()
        self.assertEqual((outcome["state"], outcome["reason"], outcome["action"]),
                         ("halt", "no_confirmation", None))
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.local_calls(), [])

    def test_individual_blocker_classes(self):
        cases = ("thread_busy", "coordinator_busy", "dispatcher_unavailable", "worktree_dirty",
                 "merge_unproven", "pr_open", "pr_closed_unmerged", "session_enabled",
                 "schedule_unknown", "coordinator_checkout_dirty", "open_decision", "open_command")
        for code in cases:
            with self.subTest(code=code):
                self._check_isolated_blocker(code)

    def _check_isolated_blocker(self, code):
        # Each subtest has a fresh repository, session sandbox and simulated host.
        fixture = type(self)()
        fixture.setUp()
        try:
            gid = fixture.unit()
            worker_cases = {"thread_busy", "dispatcher_unavailable", "worktree_dirty",
                            "merge_unproven", "pr_open", "pr_closed_unmerged", "open_decision"}
            # A closed PR blocks only work that the target does not contain (design section 7).
            unmerged = {"merge_unproven", "pr_closed_unmerged"}
            path = fixture.member(gid, merged=code not in unmerged) if code in worker_cases else None
            if code == "thread_busy":
                fixture.host.send(WORKER)
            elif code == "coordinator_busy":
                fixture.host.thread(LEAD)["pendingRequestCount"] = 1
            elif code == "dispatcher_unavailable":
                fixture.host.thread(DISPATCHER)["archived"] = True
            elif code == "worktree_dirty":
                (path / "local.txt").write_text("keep")
            elif code in {"pr_open", "pr_closed_unmerged"}:
                fixture.host.pr(1, "feat/task", fixture.git("rev-parse", "HEAD", at=path),
                                state="OPEN" if code == "pr_open" else "CLOSED")
            elif code == "session_enabled":
                fixture.session(gid)
            elif code == "schedule_unknown":
                fixture.host.schedule("unbound")
            elif code == "coordinator_checkout_dirty":
                (fixture.repo / "local.txt").write_text("keep")
            elif code == "open_decision":
                fixture.decision(gid)
            elif code == "open_command":
                fixture.submit(gid, "queued", "task.launch", transportMode="local-direct-legacy")
            fixture.blocked_plan(code)
            if path is not None:
                self.assertTrue((path / "task.txt").exists())
        finally:
            fixture.doCleanups()

    def test_multiple_blockers_reported_without_mutation(self):
        gid = self.unit()
        path = self.member(gid, merged=False)
        (path / "keep.txt").write_text("keep")
        self.host.send(WORKER)
        self.host.schedule("unbound")
        self.session(gid)
        plan = self.blocked_plan("worktree_dirty", WORKER)
        self.assertLessEqual({"thread_busy", "schedule_unknown", "session_enabled", "merge_unproven"},
                             {row["code"] for row in plan["blockers"]})
        self.assertEqual((path / "keep.txt").read_text(), "keep")
        self.assertEqual(self.record(gid)["status"], "active")

    def test_confirmation_requires_current_human_reply(self):
        self.unit()
        plan = self.clean()
        for text, fields, reason in [
            ("Do not proceed", {}, "confirmation_missing"),
            (plan["code"], {"creationSource": "cli"}, "confirmation_not_human"),
            (plan["code"], {"messageId": "scheduled-task-message:patrol"}, "confirmation_not_human"),
            (plan["code"], {"senderThreadId": DISPATCHER}, "confirmation_not_human"),
            (plan["code"], {"queued": True}, "confirmation_queued"),
        ]:
            with self.subTest(reason=reason, fields=fields):
                self.host.say(text, **fields)
                answer = self.confirm(plan)
                self.assertFalse(answer["confirmed"], answer)
                self.assertIn(reason, answer["reasons"])
                self.assertIsNone(answer["confirmationId"])
                self.assertEqual(self.retire("status", "--thread", LEAD)["state"], "none")
        self.assertEqual(self.host.calls, [])

    def test_later_human_run_confirms_same_plan(self):
        self.unit()
        plan = self.clean()
        self.host.say("Reviewing")
        self.host.say("  `" + plan["code"] + "`  ", creationSource="mobile")
        answer = self.confirm(plan)
        self.assertTrue(answer["confirmed"], answer)
        self.assertEqual(answer["digest"], plan["digest"])
        self.assertEqual(self.host.calls, [])

    def test_acceptance_of_dirty_worker_retains_all_its_files(self):
        path = self.member(self.unit())
        (path / "keep.txt").write_text("keep")
        plan = self.clean(f"worktree_dirty:{WORKER}")
        self.assertTrue(any(row["threadId"] == WORKER and row["lane"] == "retained"
                            for row in plan["dryRun"]["threads"]))
        self.assertFalse(any(row["subject"] in {WORKER, f"v1/{TASK}"} or row["step"] == "settle-task"
                             for row in plan["dryRun"]["actions"]))
        self.assertEqual((path / "keep.txt").read_text(), "keep")
        self.assertEqual(self.host.calls, [])

    def test_stale_or_fix_only_acceptance_is_rejected(self):
        self.member(self.unit())
        self.blocked_plan("acceptance_invalid", f"worktree_dirty:{WORKER}",
                          accept=(f"worktree_dirty:{WORKER}",))
        self.host.send(WORKER)
        self.blocked_plan("acceptance_invalid", f"thread_busy:{WORKER}",
                          accept=(f"thread_busy:{WORKER}",))

    def test_already_archived_threads_are_not_planned_again(self):
        gid = self.unit()
        self.worktree = self.tree(TASK)
        self.cleaned(gid)
        self.complete(gid, "cleanup")
        self.close(gid)
        for thread in (WORKER, DISPATCHER):
            self.host.thread(thread)["archived"] = True
        plan = self.clean()
        for thread in (WORKER, DISPATCHER):
            row = next(row for row in plan["dryRun"]["threads"] if row["threadId"] == thread)
            self.assertIn("already-archived", row["notes"])
            self.assertFalse(any(action["subject"] == thread for action in plan["dryRun"]["actions"]))
        self.assertEqual(self.host.calls, [])

    def test_archived_stateless_worker_requires_retention(self):
        path = self.version1()
        pull = self.host.pr(1, "feat/task", self.git("rev-parse", "HEAD", at=path))
        # Without a workflow state only a recorded PR can prove the target of a version 1 task.
        self.flow_record(LEAD, completedPublication={"prUrl": pull["url"]})
        self.host.thread(WORKER)["archived"] = True
        self.blocked_plan("archived_cleanup_unknown", WORKER)
        plan = self.clean(f"archived_cleanup_unknown:{WORKER}")
        self.assertFalse(any(action["subject"] == WORKER for action in plan["dryRun"]["actions"]))
        self.assertTrue(path.is_dir())

    def test_version1_and_closed_group_use_direct_lane(self):
        self.version1(state=True)
        gid = self.unit()
        self.member(gid, task="closed-task", worker="closed-worker")
        self.close(gid)
        plan = self.clean()
        for thread in (WORKER, "closed-worker"):
            self.assertEqual(next(row["lane"] for row in plan["dryRun"]["threads"] if row["threadId"] == thread),
                             "direct")
        self.assertFalse(any(row["step"] == "close-group" for row in plan["dryRun"]["actions"]))

    def test_remote_worker_can_only_be_retained_without_cleanup_proof(self):
        self.member(self.unit(), environment=REMOTE)
        self.blocked_plan("remote_cleanup_required", f"{REMOTE}/{WORKER}")
        plan = self.clean(f"remote_cleanup_required:{REMOTE}/{WORKER}")
        self.assertFalse(any(row["step"] in {"send-cleanup", "settle-task"}
                             for row in plan["dryRun"]["actions"]))

    def test_squash_merged_pr_proves_nonancestor_head(self):
        path = self.member(self.unit(), merged=False)
        self.commit(path, "second.txt")
        self.git("merge", "--squash", "feat/task")
        self.git("commit", "-qm", "Squash task")
        head = self.git("rev-parse", "HEAD", at=path)
        self.git("merge-base", "--is-ancestor", head, "main", expected=1)
        self.host.pr(1, "feat/task", head)
        row = next(row for row in self.clean()["dryRun"]["threads"] if row["threadId"] == WORKER)
        self.assertEqual(row["mergeProof"], "merged_pr")

    def test_malformed_evidence_envelope_blocks(self):
        self.unit()
        scope = self.scope()
        self.assertEqual(scope.get("status"), "ok", scope)
        request = next(row for row in scope["requests"] if row["kind"] == "identity")
        directory = self.evidence(scope=scope)
        (directory / f"{request['id']}.json").write_text("{invalid")
        self.blocked_plan("evidence_invalid", request["id"], evidence=directory)

    def test_incomplete_messages_cannot_confirm(self):
        self.unit()
        plan = self.clean()
        self.host.say(plan["code"], textTruncated=True)
        outcome = self.confirm(plan)
        self.assertFalse(outcome["confirmed"], outcome)
        self.assertIn("evidence_missing", outcome["reasons"])
        self.assertIsNone(outcome["confirmationId"])
        self.assertEqual(self.host.calls, [])

    def test_child_dirt_blocks_entire_unit(self):
        gid = self.unit()
        first = self.member(gid, task="first", worker="first-worker")
        worker = self.member(gid, state=True)
        child = self.child(worker)
        (child / "keep.txt").write_text("keep")
        self.blocked_plan("child_dirty")
        self.assertTrue(first.is_dir())
        self.assertEqual((child / "keep.txt").read_text(), "keep")

    def test_missing_workflow_lock_blocks_without_recreating_it(self):
        path = self.member(self.unit(), state=True, v2=True)
        lock = self.workflow_file(path).with_suffix(".lock")
        lock.unlink()
        self.blocked_plan("evidence_invalid")
        self.assertFalse(lock.exists())
        self.assertTrue(path.is_dir())

    def test_mixed_grouped_and_direct_tasks_block_for_one_worker(self):
        path = self.member(self.unit())
        self.worktree = path
        self.flow_record(LEAD, task="legacy", event="task.completed")
        self.blocked_plan("mixed_cleanup_lanes", WORKER)
        self.assertTrue(path.is_dir())

    def test_exact_local_squash_is_merge_proof(self):
        path = self.member(self.unit(), merged=False)
        self.commit(path, "second.txt", "second\n")
        self.git("merge", "--squash", "feat/task")
        self.git("commit", "-qm", "Squash task")
        self.git("merge-base", "--is-ancestor", "feat/task", "main", expected=1)
        row = next(row for row in self.clean()["dryRun"]["threads"] if row["threadId"] == WORKER)
        self.assertEqual(row["mergeProof"], "exact_content")

    def test_indentation_only_difference_does_not_prove_merge(self):
        path = self.member(self.unit(), merged=False)
        self.commit(path, "code.py", "if True:\n    run()\n")
        self.git("merge", "--squash", "feat/task")
        (self.repo / "code.py").write_text("if True:\n        run()\n")
        self.git("add", "code.py")
        self.git("commit", "-qm", "Different indentation")
        self.blocked_plan("merge_unproven", WORKER)
        self.assertTrue(path.is_dir())
