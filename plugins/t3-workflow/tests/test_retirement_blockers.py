"""Public retirement behavior with imperfect host evidence and historical leftovers."""

import json

from retirement_support import DISPATCHER, LEAD, LEDGER, LOCAL, PROJECT, TASK, WORKER, RetirementFixture
from communication.contracts import digest
from settlement_support import SettlementSupport
from sidebar_support import TidyEvidence
from test_retirement_phases import RetirementExecutionFixture


class RetirementBlockerTests(SettlementSupport, RetirementExecutionFixture):
    def offset_unit(self):
        gid = self.unit()
        self.member(gid)
        for thread in (LEAD, DISPATCHER, WORKER):
            row = self.host.thread(thread)
            # Expand the host's prior run history without changing its present binding.
            row.update(runCount=353)
            self.host.skip_ordinals(thread, 3)
            if thread == LEAD:
                self.host.say("Retire this Coordinator")
            else:
                self.host.send(thread)
                self.host.finish(thread)
            self.assertEqual((row["runCount"], row["latestRunId"]), (354, self.host.run_id(thread, 357)))
        return gid

    def test_ac1_offset_evidence_and_full_retirement(self):
        gid = self.offset_unit()
        plan = self.approve()
        worker = next(row for row in plan["dryRun"]["threads"] if row["threadId"] == WORKER)
        self.assertIn("lost_message_not_checked", worker["notes"])
        self.drive()
        self.assertEqual(self.next()["state"], "done")
        self.assertEqual(self.record(gid)["status"], "closed")

    def test_ac1_control_unusable_thread_fields(self):
        self.unit()
        for key, value, code in (
            ("runCount", -1, "evidence_invalid"),
            ("runCount", True, "evidence_invalid"),
            ("runCount", "354", "evidence_invalid"),
            ("runCount", None, "evidence_missing"),
            ("latestRunId", "unreadable", "evidence_missing"),
        ):
            with self.subTest(key=key, value=value):
                def mutate(request, envelope):
                    if (request["kind"], request["subject"]) == ("thread", DISPATCHER):
                        thread = envelope["result"]["thread"]
                        if value is None:
                            del thread[key]
                        else:
                            thread[key] = value
                self.assert_evidence_block(self.preflight(evidence=self.evidence(mutate=mutate)), code)

    def test_ac2_archive_race_with_offset(self):
        self.offset_unit()
        self.approve()
        _, answer = self.drive(until="archive-worker")
        self.assertEqual(answer["state"], "action", answer)
        self.host.before_call = lambda: self.host.message(WORKER, "Arrived during archive")
        self.assertEqual(self.perform(answer["action"]), "ok")
        self.assertEqual(self.perform(self.issued("unarchive-worker", "ok")), "ok")
        self.stopped(self.next("ok"), "new_run")
        self.assertFalse(self.host.thread(WORKER)["archived"])

    def test_ac2_unexpected_run_voids_offset_confirmation(self):
        self.offset_unit()
        self.approve()
        self.host.message(WORKER, "Unexpected new work")
        self.host.finish(WORKER)
        self.stopped(self.next(), "confirmation_void")
        self.assertEqual(self.host.calls, [])

    def requests(self, kind):
        return [row for row in self.retire("scope", "--thread", LEAD)["requests"] if row["kind"] == kind]

    def assert_listings(self, *expected):
        self.assertCountEqual(
            [(row["environmentId"], row["subject"], row["args"], row["argv"]) for row in self.requests("listing")],
            [(env, subject, {"includeSubagents": True, "limit": 100,
                             **({"allProjects": True} if subject == "*" else {"projectId": subject}),
                             **({"environmentId": env} if env != LOCAL else {})}, None)
             for env, subject in expected],
        )

    def test_ac3_one_project_and_global_active_children_query(self):
        gid = self.unit()
        self.member(gid)
        with self.subTest(kind="listing"):
            self.assert_listings((LOCAL, PROJECT))
        with self.subTest(kind="active_children"):
            self.assertEqual([(row["environmentId"], row["subject"], row["args"], row["argv"])
                              for row in self.requests("active_children")], [
                (LOCAL, "*", {"allProjects": True, "includeSubagents": True, "limit": 1000,
                              "statuses": ["preparing", "queued", "starting", "running", "waiting"]}, None),
            ])

    def test_ac3_version_one_bound_and_unbound_projects(self):
        self.version1(host=[LOCAL, "bound-project"])
        self.flow_record(LEAD, task="unbound", host=[LOCAL, "unbound-project"], worker=None)
        self.assert_listings((LOCAL, "bound-project"), (LOCAL, "unbound-project"))

    def test_ac3_linked_worker_with_unknown_project(self):
        gid = self.unit()
        self.member(gid, environment="linked")
        self.assert_listings((LOCAL, PROJECT), ("linked", "*"))

    def test_ac3_child_outside_listed_project_is_busy(self):
        self.unit()
        self.host.add("child", project="other-project", parentThreadId=LEAD)
        self.host.message("child", "Working in a different project")
        plan = self.preflight()
        self.assertIn("coordinator_busy", {row["code"] for row in plan["blockers"]})
        self.assert_listings((LOCAL, PROJECT))

    def test_ac3_disclosure_is_shown_and_required(self):
        self.unit()
        plan = self.preflight()
        self.assertEqual(plan["verdict"], "clean", plan)
        self.assertIn("idle_children", plan["dryRun"]["notChecked"])
        self.assertIn("idle_children", plan["mustInclude"])
        self.host.reply(LEAD, "Dry-Run\n" + "\n".join(
            item for item in plan["mustInclude"] if item != "idle_children"))
        self.host.say(plan["code"])
        before = self.snapshot()
        self.assertFalse(self.confirm(plan)["confirmed"])
        self.assertEqual(self.snapshot(), before)

    def listing_evidence(self, transform):
        def mutate(request, envelope):
            if request["kind"] == "listing":
                envelope["result"] = transform(envelope["result"])
        return self.evidence(mutate=mutate)

    @staticmethod
    def page(rows, total, cursor):
        return {"threads": rows, "total": total, "nextCursor": cursor}

    def assert_evidence_block(self, plan, code):
        self.assertEqual(plan["verdict"], "blocked", plan)
        self.assertIn(code, {row["code"] for row in plan["blockers"]}, plan)
        self.assertEqual(self.host.calls, [])

    def test_ac4_complete_offset_chain_tolerates_total_drift_and_duplicates(self):
        self.unit()
        for repeated in (False, True):
            with self.subTest(repeated=repeated):
                def pages(rows):
                    tail = rows if repeated else rows[1:]
                    return [self.page(rows[:1], len(rows) + 2, "1"), self.page(tail, 1 + len(tail), None)]
                plan = self.preflight(evidence=self.listing_evidence(pages))
                self.assertEqual(plan["verdict"], "clean", plan)

    def test_ac4_control_incomplete_and_conflicting_evidence(self):
        self.unit()
        cases = (
            ("pending cursor", "evidence_missing", lambda r: self.page(r, len(r) + 1, "more")),
            ("wrong terminal total", "evidence_missing", lambda r: self.page(r, len(r) + 1, None)),
            ("missing terminal cursor", "evidence_missing", lambda r: {"threads": r, "total": len(r)}),
            ("missing total", "evidence_missing", lambda r: {"threads": r, "nextCursor": None}),
            ("boolean total", "evidence_missing", lambda r: self.page(r, True, None)),
            ("negative total", "evidence_missing", lambda r: self.page(r, -1, None)),
            ("invalid threads", "evidence_invalid", lambda r: self.page({}, len(r), None)),
            ("mixed rows and pages", "evidence_invalid", lambda r: [self.page(r, len(r), None), r[0]]),
            ("conflict", "evidence_invalid", lambda r: [*r, {**r[0], "title": "Conflicting row"}]),
            ("missing owned thread", "evidence_missing",
             lambda r: [row for row in r if row["threadId"] != DISPATCHER]),
        )
        for case, code, transform in cases:
            with self.subTest(case=case):
                self.assert_evidence_block(self.preflight(evidence=self.listing_evidence(transform)), code)

    def test_ac4_invalid_cursor_and_incomplete_nonterminal_pages(self):
        self.unit()
        for cursor, code in ((True, "evidence_invalid"), ("", "evidence_invalid"),
                             (-1, "evidence_invalid"), (None, "evidence_missing"),
                             (3, "evidence_missing")):
            with self.subTest(cursor=cursor):
                evidence = self.listing_evidence(
                    lambda rows: [self.page(rows[:1], len(rows), cursor),
                                  self.page(rows[1:], len(rows), None)])
                self.assert_evidence_block(self.preflight(evidence=evidence), code)

    def test_d8_dropped_pages_refused_by_collect_and_preflight(self):
        self.unit()
        for index in range(3):
            self.host.add(f"unowned-{index}")
        for case in ("first", "middle", "penultimate", "before empty"):
            with self.subTest(case=case):
                def pages(rows):
                    # Totals can drift to the distinct row count. Only the offsets reveal the omission.
                    rows = sorted(rows, key=lambda row: ("unowned" not in row["threadId"], row["threadId"]))
                    total = len(rows)
                    chunks = [self.page([row], total, index + 1)
                              for index, row in enumerate(rows)]
                    index = {"first": 0, "middle": 1, "penultimate": -2, "before empty": -1}[case]
                    if case in ("penultimate", "before empty"):
                        chunks = [self.page([row], total, number + 1)
                                  for number, row in enumerate(reversed(rows))]
                    del chunks[index]
                    if case == "before empty":
                        chunks.append(self.page([], total - 1, None))
                    else:
                        chunks[-1]["nextCursor"] = None
                    for page in chunks:
                        page["total"] = total - 1
                    if case == "penultimate":
                        # The last page has no start cursor. Its own total is the remaining proof.
                        chunks[-1]["total"] = total
                    return chunks
                evidence = self.listing_evidence(pages)
                listing, = self.requests("listing")
                result = self.retire("collect", "--thread", LEAD, "--dir", evidence)
                with self.subTest(entrypoint="collect"):
                    self.assertIn(listing["id"], {row["id"] for row in result["missing"]}, result)
                with self.subTest(entrypoint="preflight"):
                    self.assert_evidence_block(
                        self.preflight(evidence=self.listing_evidence(pages)), "evidence_missing")

    def test_ac4_active_children_rejects_wrong_total_and_multiple_pages(self):
        self.unit()
        for multiple in (False, True):
            with self.subTest(multiple=multiple):
                def mutate(request, envelope):
                    if request["kind"] == "active_children":
                        rows = envelope["result"]["threads"]
                        envelope["result"] = ([self.page(rows, len(rows), len(rows)),
                                               self.page([], len(rows), None)] if multiple else
                                              self.page(rows, len(rows) + 1, None))
                self.assert_evidence_block(self.preflight(evidence=self.evidence(mutate=mutate)), "evidence_missing")

    def settled_member(self, *, v2=True):
        gid = self.unit()
        path = self.member(gid, v2=v2)
        self.finish_task(gid, path=path)
        return gid, path

    def receipt_offer(self, gid, receipt):
        plan = self.preflight()
        offers = [(row["subject"], row["decisions"]) for row in plan["blockers"]
                  if row["code"] == "receipt_unconsumed"]
        self.assertEqual(offers, [(f"{gid}/{receipt}", ["acknowledge"])], plan)
        self.assertNotIn("group_drift", {row["code"] for row in plan["blockers"]})
        return f"receipt_unconsumed:{gid}/{receipt}"

    def test_d13_moved_head_publication_in_active_and_closed_groups(self):
        gid, path = self.settled_member()
        receipt = self.publication(gid, path)
        original = receipt.read_bytes()
        self.commit(path, "later", text="A later commit\n")
        self.merge(TASK)
        for status in ("active", "closed"):
            with self.subTest(status=status):
                self.assertEqual(self.record(gid)["status"], status)
                self.receipt_offer(gid, "publication")
                self.assertEqual(receipt.read_bytes(), original)
            if status == "active":
                self.close(gid)

    def test_b12_late_publication_before_preflight(self):
        gid, path = self.settled_member()
        self.publication(gid, path)
        self.receipt_offer(gid, "publication")

    def test_b12_late_publication_after_confirmation(self):
        gid, path = self.settled_member()
        self.approve()
        receipt = self.publication(gid, path)
        before = receipt.read_bytes()
        answer = self.next()
        self.assertEqual(answer["state"], "halt", answer)
        self.assertEqual(receipt.read_bytes(), before)
        self.assertFalse(self.host.thread(WORKER)["archived"])
        self.receipt_offer(gid, "publication")

    def test_d15_real_close_is_followed_by_late_receipt(self):
        for mode in ("replace", "new beside accepted", "new only"):
            with self.subTest(mode=mode):
                gid, path = self.settled_member()
                sidecar = self.publication(gid, path, payloadDigest="a" * 64)
                name = f"receipt_unconsumed:{gid}/publication"
                if mode == "new only":
                    sidecar.unlink()
                    self.approve()
                else:
                    self.approve(name)
                _, answer = self.drive(until="close-group")
                self.assertEqual(answer["state"], "action", answer)
                action = answer["action"]
                older = self.git("rev-parse", "HEAD^", at=path)
                late = (self.publication(gid, path, head=older, payloadDigest="a" * 64) if mode == "replace"
                        else self.publication(gid, path, receipt="older", head=older))
                self.assertEqual(self.perform(action), "ok")
                self.stopped(self.next("ok"), "late_receipt")
                shown = self.preflight()
                self.assertIn(("receipt_unconsumed", f"{gid}/{'publication' if mode == 'replace' else 'older'}"),
                              {(row["code"], row["subject"]) for row in shown["blockers"]})
                self.assertTrue(late.exists())
                self.assertEqual(sidecar.exists(), mode != "new only")
            if mode != "new only":
                self.doCleanups()
                self.setUp()

    def test_ac7_control_unsettled_receipt_command_and_unsafe_worktree(self):
        gid = self.unit()
        path = self.member(gid, v2=True, merged=False)
        self.hold(gid)
        self.publication(gid, path)
        (path / "untracked.txt").write_bytes(b"Keep this")
        plan = self.preflight()
        blockers = {(row["code"], row["subject"]): row["decisions"] for row in plan["blockers"]}
        self.assertEqual(blockers["receipt_unconsumed", f"{gid}/publication"], [])
        self.assertIn(("worktree_dirty", WORKER), blockers)
        self.assertIn(("merge_unproven", WORKER), blockers)
        self.assertIn(("worker_reached", WORKER), blockers)
        self.assertEqual((path / "untracked.txt").read_bytes(), b"Keep this")

    def test_ac7_partial_and_foreign_acceptances_leave_workers_reached(self):
        gid, _ = self.settled_member()
        second = self.member(gid, task="second", worker="worker-two")
        self.finish_task(gid, task="second", worker="worker-two", path=second)
        self.hold(gid)
        self.question(gid, "one-question")
        command = f"open_command:{gid}/held-steer"
        decision = f"open_decision:{gid}/one-question"
        plan = self.preflight(command)
        self.assertIn(("worker_reached", WORKER),
                      {(row["code"], row["subject"]) for row in plan["blockers"]})
        self.assertEqual(self.preflight(command, decision)["verdict"], "clean")
        # An old frozen envelope can reach a Worker other than its own task's binding.
        self.hold(gid, "foreign-reach", worker="worker-two")
        plan = self.preflight(command, decision, f"open_command:{gid}/foreign-reach")
        self.assertEqual({row["subject"] for row in plan["blockers"] if row["code"] == "worker_reached"},
                         {"worker-two"}, plan)

    def test_ac7_control_sidebar_archival_does_not_waive_leftovers(self):
        gid, _ = self.settled_member()
        self.hold(gid)
        result = self.archive(gid)
        self.assertFalse(result["calls"], result)
        self.assertIn("open_command", result["reasons"])
        self.assertIn("open_command", TidyEvidence.skip_reasons(TidyEvidence(self).plan(), WORKER))

    def test_closed_group_acknowledged_items_do_not_retain_settled_worker(self):
        gid, path = self.settled_member()
        self.hold(gid)
        self.question(gid, "question")
        self.publication(gid, path, head=self.git("rev-parse", "HEAD^", at=path))
        self.close(gid)
        receipt = self.receipt_offer(gid, "publication")
        self.approve(receipt, f"closed_group_item:{gid}/held-steer", f"closed_group_item:{gid}/question")
        self.drive()
        self.assertEqual(self.next()["state"], "done")
        self.assertTrue(self.host.thread(WORKER)["archived"])

    def test_receipt_content_replacement_requires_new_confirmation(self):
        gid, path = self.settled_member()
        self.close(gid)
        self.publication(gid, path, payloadDigest="a" * 64)
        name = f"receipt_unconsumed:{gid}/publication"
        plan = self.clean(name)
        self.host.say(plan["code"])
        self.publication(gid, path, head=self.git("rev-parse", "HEAD^", at=path), payloadDigest="a" * 64)
        before = self.snapshot()
        result = self.confirm(plan, name)
        self.assertIn("plan_changed", result["reasons"], result)
        self.assertEqual(self.snapshot(), before)

    def test_receipt_content_ledger_keeps_content_and_stops_on_replacement(self):
        gid, path = self.settled_member()
        self.close(gid)
        self.publication(gid, path)
        name = f"receipt_unconsumed:{gid}/publication"
        self.approve(name)
        ledger, = (self.repo / ".git" / LEDGER).glob("*.json")
        self.assertNotIn(name, json.loads(ledger.read_bytes())["plan"]["accepted"])
        self.publication(gid, path, head=self.git("rev-parse", "HEAD^", at=path))
        self.stopped(self.next(), "confirmation_void")

    def test_r7_question_closed_by_the_confirmed_cleanup_preserves_run(self):
        gid = self.unit()
        self.member(gid)
        self.approve()
        self.assertEqual(self.perform(self.issued("settle-task")), "ok")
        job = self.start_settle(gid, self.queued_settles(gid)[0])
        self.question(gid, "cleanup-question")
        self.clean_worker(job)
        self.end_settle(job)
        self.host.finish(DISPATCHER)
        self.host.message(LEAD, "Cleanup finished")
        answer = self.next()
        self.assertEqual((answer["state"], (answer["action"] or {}).get("step")), ("action", "archive-worker"), answer)
        self.assertEqual(self.record(gid)["decisions"]["cleanup-question"]["resolvedByCommandId"], job["command"])

    def test_r7_control_unclosed_question_during_cleanup_voids_run(self):
        gid = self.unit()
        self.member(gid)
        self.approve()
        self.assertEqual(self.perform(self.issued("settle-task")), "ok")
        self.work()
        self.question(gid, "unrelated-question")
        self.stopped(self.next(), "confirmation_void")

    @staticmethod
    def rewrite_ledger(path, data):
        """Store the ledger with the seal that its writer adds. Without it the ledger counts as damaged."""
        data["seal"] = digest({key: value for key, value in data.items() if key != "seal"})
        path.write_text(json.dumps(data))

    def legacy_confirmation(self, *accept):
        self.approve(*accept)
        ledger, = (self.repo / ".git" / LEDGER).glob("*.json")
        data = json.loads(ledger.read_bytes())
        # A confirmation written by the older CLI had no disclosure field.
        data["plan"].pop("disclosed", None)
        self.rewrite_ledger(ledger, data)
        return ledger

    def test_d7_control_legacy_run_keeps_global_evidence_and_resumes(self):
        gid = self.unit()
        self.member(gid)
        ledger = self.legacy_confirmation()
        self.assert_listings((LOCAL, "*"))
        before = ledger.read_bytes()
        evidence = self.listing_evidence(lambda rows: [
            self.page(rows[:1], len(rows) + 2, 1), self.page(rows[1:], len(rows) + 1, None),
        ])
        self.stopped(self.next(evidence=evidence), "evidence_missing", final=False)
        self.assertEqual(ledger.read_bytes(), before)
        action = self.issued("settle-task")
        paths = {f"{{{name}}}": str(self.file(value)) for name, value in action["files"].items()}
        self.run_process([paths.get(arg, arg) for arg in action["argv"]], self.repo)
        self.assertEqual(self.next("ok")["reason"], "wake_unsent")
        self.host.say("Resume with its original wake")
        self.assertEqual(self.perform(self.issued("settle-task")), "ok")
        self.assertEqual(self.next("ok")["state"], "wait")
        self.work()
        action = self.issued("archive-worker")
        # Another organizer performs the same archive before the action is delivered.
        self.host.apply(action, LEAD)
        self.assertEqual(self.perform(action), "refused")
        self.assertEqual(self.perform(self.issued("close-group", "refused")), "ok")
        self.drive()
        self.assertEqual(self.next()["state"], "done")
        self.assertEqual(self.record(gid)["status"], "closed")

    def test_d7_legacy_global_evidence_sees_idle_child_with_background_work(self):
        self.unit()
        self.legacy_confirmation()
        self.host.add("idle-child", project="unlisted", parentThreadId=LEAD,
                      pendingBackgroundTasks=[{"id": "synthetic-background"}])
        answer = self.next()
        self.stopped(answer, "confirmation_void")
        self.assertIn({"subject": LEAD, "field": "coordinator_busy"}, answer["changes"])
        self.assertFalse(self.host.thread(LEAD)["archived"])
        self.host.thread("idle-child")["pendingBackgroundTasks"] = []
        self.host.say("Confirm the revised plan")
        self.approve()
        self.assert_listings((LOCAL, PROJECT))

    def test_d7_legacy_receipt_name_alone_does_not_count(self):
        gid, path = self.settled_member()
        self.close(gid)
        self.publication(gid, path)
        name = f"receipt_unconsumed:{gid}/publication"
        ledger = self.legacy_confirmation(name)
        data = json.loads(ledger.read_bytes())
        if name not in data["plan"]["accepted"]:
            data["plan"]["accepted"].append(name)
        for facts in data["plan"]["facts"]["groups"].values():
            facts.pop("receipts", None)
        self.rewrite_ledger(ledger, data)
        self.stopped(self.next(), "confirmation_void")

    def test_ac3_collect_uses_real_project_after_thread_reads(self):
        gid = self.unit(project="disused")
        self.member(gid)
        for project, recorded_exists in (("moved", False), ("moved", True), (None, True)):
            with self.subTest(project=project, recorded_exists=recorded_exists):
                if recorded_exists:
                    self.host.projects.add("disused")
                for thread in (LEAD, DISPATCHER, WORKER):
                    self.host.thread(thread)["projectId"] = project
                if project:
                    self.host.projects.add(project)
                scope = self.retire("scope", "--thread", LEAD)
                evidence = self.evidence(scope=scope, drop=("listing",))
                result = self.retire("collect", "--thread", LEAD, "--dir", evidence)
                listing, = [row for row in result["missing"] if row["kind"] == "listing"]
                self.assertEqual(listing["subject"], project or "*", result)
                raw = evidence / "raw"
                raw.mkdir()
                (raw / f"{listing['id']}.json").write_text(json.dumps(self.answer(listing)))
                result = self.retire("collect", "--thread", LEAD, "--dir", evidence)
                self.assertIn(listing["id"], result["written"], result)
                self.assertEqual(self.preflight(evidence=evidence)["verdict"], "clean")

    def test_ac4_balanced_pagination_shift_still_discloses_idle_children(self):
        self.unit()
        self.host.add("idle-child", parentThreadId=LEAD, project=PROJECT,
                      pendingBackgroundTasks=[{"id": "synthetic-background"}])
        self.host.add("unrelated")
        def shifted(rows):
            owned = [row for row in rows if row["threadId"] in (LEAD, DISPATCHER)]
            unrelated = next(row for row in rows if row["threadId"] == "unrelated")
            return [self.page(owned, 3, 2), self.page([unrelated], 3, None)]
        plan = self.preflight(evidence=self.listing_evidence(shifted))
        self.assertEqual(plan["verdict"], "clean", plan)
        self.assertIn("idle_children", plan["mustInclude"])

    def test_ac6_31_settled_workers_retire_in_one_confirmation(self):
        gid = self.unit(extra=("--refresh-threshold", "1000"))
        historical_commands = {}
        historical_decisions = {}
        receipt_ids = []
        workers = []
        for index in range(31):
            task, worker = f"task-{index:02}", f"worker-{index:02}"
            workers.append(worker)
            path = self.member(gid, task=task, worker=worker, v2=True)
            if index < 6:
                decision_id = f"question-{index}"
                fields = ({"originKind": "dispatcher-gate", "originReceiptId": "older-confirm",
                           "originRunId": self.host.run_id(worker, 1)} if index < 3
                          else {"originKind": "worker-pause",
                                **({"pauseKind": "product-decision"} if index >= 4 else {})})
                self.question(gid, decision_id, task=task, **fields)
                historical_decisions[decision_id] = self.record(gid)["decisions"][decision_id]
            if index == 0:
                historical_commands["held-confirm"] = self.hold(
                    gid, "held-confirm", task=task, worker=worker, op="reconcile.confirm",
                    confirmDecisionId="question-0", receiptId="older-confirm", payloadDigest="a" * 64,
                    observedRunId=self.host.run_id(worker, 1), expectedHeadSha=self.git("rev-parse", "HEAD", at=path))
            if index == 1:
                historical_commands["held-settlement"] = self.hold(
                    gid, "held-settlement", task=task, worker=worker, op="task.settle",
                    payload={"worktreePath": str(path)})
            self.finish_task(gid, task=task, worker=worker, path=path)
            if index == 2:
                self.hold(gid, task=task, worker=worker)
            if index < 5:
                request = f"publish-{task}"
                scope = self.record(gid)["groupScopeId"]
                self.worktree = path
                self.flow_record(scope, gid=gid, task=task, worker=worker, host=[LOCAL, PROJECT],
                                 command={"request": request, "stage": 3, "channel": "message"})
                record = json.loads(self.flow_file(gid, task).read_bytes())
                self.workflow(path, task=task, worker=worker, stage="cleaned-up")
                self.workflow_state("patch", "--file", self.file({
                    "taskMeta": {"publishAuthorized": True, "modelConfig": {
                        "HOST": {"provider": "test", "model": "fixture"},
                        "_routing": {"version": 1, "task": task, "project": record["project"],
                                     "thread": scope, "groupId": gid},
                    }},
                    "crState": {"publishStatus": "published",
                                "prUrl": f"https://github.com/sample/repo/pull/{index + 31}"},
                }), at=path)
                published = self.flow("result", "--request", request, "--thread", worker,
                                      "--pr-published", "--no-send", repo=path)
                receipt_ids.append(published["receiptId"])
                self.host.pr(index + 31, f"feat/{task}", published["head"])
                if index == 0:
                    self.commit(path, "later-head.txt")
                    self.merge(task)
        # Older settlement left the audit records in their pre-settlement state.
        group_path = self.group_file(gid)
        group = self.record(gid)
        group["commands"].update(historical_commands)
        group["decisions"].update(historical_decisions)
        group_path.write_text(json.dumps(group))
        self.assertEqual(len(group["tasks"]), 31)
        self.assertTrue(all(task["status"] == "settled" and task["cleanupIntent"]["settled"]
                            for task in group["tasks"].values()))
        pending = self.flow("group", "pending-deliveries", "--group", gid, "--no-send")["pending"]
        for item in pending:
            self.flow("group", "pending-deliveries", "--group", gid, "--ack", item["outboxId"], "--no-send")
        expected = {
            **{("open_command", f"{gid}/{name}"): ["abandon-at-close"]
               for name in (*historical_commands, "held-steer")},
            **{("open_decision", f"{gid}/{name}"): ["abandon-at-close"] for name in historical_decisions},
            **{("receipt_unconsumed", f"{gid}/{name}"): ["acknowledge"] for name in receipt_ids},
        }
        plan = self.preflight()
        self.assertFalse([row for row in plan["blockers"] if row["code"].startswith("evidence_")], plan)
        offers = {(row["code"], row["subject"]): row["decisions"] for row in plan["blockers"]
                  if row["code"] in {"open_command", "open_decision", "receipt_unconsumed"}}
        self.assertEqual(offers, expected, plan)
        self.approve(*(f"{code}:{subject}" for code, subject in sorted(expected)))
        self.drive(limit=100)
        self.assertEqual(self.next()["state"], "done")
        self.assertEqual(self.record(gid)["status"], "closed")
        self.assertTrue(all(self.host.thread(worker)["archived"] for worker in workers))

    def test_ac3_declared_local_and_linked_projects_are_each_listed(self):
        gid = self.unit()
        local, _ = self.declared_member(gid, environment=LOCAL, task="target-local", worker="local-worker")
        linked, _ = self.declared_member(gid, environment="linked", task="target-linked", worker="linked-worker")
        self.assert_listings((LOCAL, PROJECT), (LOCAL, local), ("linked", linked))
        self.assertCountEqual([row["environmentId"] for row in self.requests("active_children")], [LOCAL, "linked"])

    def test_ac4_conflicting_project_rows_block_preflight_and_next(self):
        gid = self.unit()
        project, _ = self.declared_member(gid, environment=LOCAL, task="target-local", worker="remote-worker")
        self.host.thread("remote-worker")["archived"] = False
        accepts = tuple(f"{row['code']}:{row['subject']}" for row in self.preflight()["blockers"] if row["decisions"])
        self.approve(*accepts)
        def duplicate(request, envelope):
            if (request["kind"], request["subject"]) == ("listing", project):
                leader = next(row for row in self.host.list(LOCAL, PROJECT) if row["threadId"] == LEAD)
                envelope["result"].append({**leader, "title": "Conflicting leader", "projectId": project})
        evidence = self.evidence(mutate=duplicate)
        self.assert_evidence_block(self.preflight(*accepts, evidence=evidence), "evidence_invalid")
        self.stopped(self.next(evidence=self.evidence(mutate=duplicate)), "evidence_invalid", final=False)

    def test_ac7_control_settlement_proof_is_required_to_offer_publications(self):
        for case in ("later run", "missing cleanup run", "other binding", "unfinished convergence"):
            with self.subTest(case=case):
                gid, path = self.settled_member()
                if case == "later run":
                    self.host.message(WORKER, "New work after the cleanup")
                    self.host.finish(WORKER)
                elif case == "unfinished convergence":
                    record = self.flow_file(gid)
                    value = json.loads(record.read_bytes())
                    # An older interrupted reconciliation left this committed marker.
                    value["pendingGroupConvergence"] = {"convergenceId": "interrupted", "groupActions": {}}
                    record.write_text(json.dumps(value))
                else:
                    record = self.group_file(gid)
                    value = self.record(gid)
                    intent = value["tasks"][TASK]["cleanupIntent"]
                    # Model an old incomplete cleanup proof without changing the Worker read.
                    if case == "missing cleanup run":
                        intent["cleanupRunId"] = None
                    else:
                        intent["workerThreadId"] = "previous-worker"
                    record.write_text(json.dumps(value))
                sidecar = self.publication(gid, path)
                before = self.snapshot()
                name = f"{gid}/publication"
                evidence = RetirementFixture.evidence(self) if case == "other binding" else self.evidence()
                plan = self.preflight(f"receipt_unconsumed:{name}", evidence=evidence)
                self.assertEqual(plan["verdict"], "blocked", plan)
                offers = {(row["code"], row["subject"]): row["decisions"] for row in plan["blockers"]}
                if case == "other binding":
                    self.assertIn("record_contradiction", plan["reasons"])
                    self.assertFalse(offers.get(("receipt_unconsumed", name)))
                else:
                    self.assertEqual(offers["receipt_unconsumed", name], [])
                    self.assertIn("acceptance_invalid", plan["reasons"])
                self.assertEqual(self.snapshot(), before)
                self.assertTrue(sidecar.exists())
            if case != "unfinished convergence":
                self.doCleanups()
                self.setUp()

    def test_ac7_post_settlement_hold_retires_with_another_pending_cleanup(self):
        gid, _ = self.settled_member()
        self.hold(gid)
        self.member(gid, task="pending", worker="pending-worker")
        plan = self.preflight()
        offer, = [row for row in plan["blockers"] if row["code"] == "open_command"]
        self.assertEqual((offer["subject"], offer["decisions"]), (f"{gid}/held-steer", ["abandon-at-close"]))
        self.approve(f"open_command:{gid}/held-steer")
        self.drive()
        self.assertEqual(self.next()["state"], "done")
        self.assertTrue(self.host.thread(WORKER)["archived"])
        self.assertTrue(self.host.thread("pending-worker")["archived"])

    def test_ac7_post_settlement_hold_retires_without_another_pending_cleanup(self):
        gid, _ = self.settled_member()
        self.hold(gid)
        self.approve(f"open_command:{gid}/held-steer")
        self.drive()
        self.assertEqual(self.next()["state"], "done")
        self.assertTrue(self.host.thread(WORKER)["archived"])

    def test_r7_control_foreign_command_change_during_cleanup_voids_run(self):
        gid = self.unit()
        self.member(gid)
        self.approve()
        self.assertEqual(self.perform(self.issued("settle-task")), "ok")
        job = self.start_settle(gid, self.queued_settles(gid)[0])
        hold = self.hold(gid)
        self.clean_worker(job)
        self.end_settle(job)
        if self.record(gid)["commands"]["held-steer"]["status"] == hold["status"]:
            # The old CLI did not close this hold. Use its real rejection endpoint.
            self.group_flow(gid, "complete", "held-steer", "--status", "rejected", "--no-send")
        self.host.finish(DISPATCHER)
        self.host.message(LEAD, "Cleanup finished")
        answer = self.next()
        self.stopped(answer, "confirmation_void")
        self.assertIn({"subject": gid, "field": "commands"}, answer["changes"])

    def test_ac7_control_result_and_continuation_receipts_remain_fix_only(self):
        gid, path = self.settled_member(v2=False)
        sidecar = self.publication(gid, path)
        sidecar.unlink()
        head = self.git("rev-parse", "HEAD", at=path)
        for prefix, kind in (("cont", "continuation"), ("result", "result")):
            # Old Worker formats wrote these immutable event sidecars without a local flow record.
            file = sidecar.with_name(sidecar.name.replace("pub-", f"{prefix}-", 1).replace("publication", prefix))
            file.write_text(json.dumps({"version": 2, "groupId": gid, "taskId": TASK,
                                        "receiptId": prefix, "kind": kind, "event": {
                                            "v": 1, "event": "task.completed", "task": TASK,
                                            "request": "older-request", "stage": 3,
                                            "head": head, "evidenceRef": "delivery",
                                        }}))
            file.chmod(0o600)
        before = self.snapshot()
        plan = self.preflight(*(f"receipt_unconsumed:{gid}/{prefix}" for prefix in ("cont", "result")))
        self.assertEqual(plan["verdict"], "blocked", plan)
        self.assertCountEqual([row["subject"] for row in plan["blockers"]
                               if row["code"] == "receipt_unconsumed" and not row["decisions"]],
                              [f"{gid}/cont", f"{gid}/result"])
        self.assertIn("acceptance_invalid", plan["reasons"])
        self.assertEqual(self.snapshot(), before)

    def test_closed_group_control_unsettled_older_publication_stays_hidden(self):
        gid = self.unit()
        path = self.member(gid)
        self.publication(gid, path, head=self.git("rev-parse", "HEAD^", at=path))
        self.close(gid)
        self.assertNotIn("receipt_unconsumed", {row["code"] for row in self.preflight()["blockers"]})

    def test_ac3_linked_local_direct_legacy_requires_global_listing_only_on_its_host(self):
        gid = self.unit()
        self.worktree = "/linked/worktree"
        self.submit_command(gid, "older-launch", "task.launch", transportMode="local-direct-legacy")
        self.claim(gid, "older-launch")
        self.bind_worker(gid, environment="linked", status="completed")
        self.complete(gid, "older-launch")
        self.host.add(WORKER, environment="linked", project="remote-project", worktreePath=self.worktree)
        self.assert_listings((LOCAL, PROJECT), ("linked", "*"))

    def test_receipt_content_same_id_changed_after_slot_reuse_is_late(self):
        gid, path = self.settled_member()
        self.close(gid)
        self.publication(gid, path)
        self.approve(f"receipt_unconsumed:{gid}/publication")
        replacement = self.unit(lead="replacement-lead", dispatcher="replacement-dispatcher")
        self.assertNotEqual(replacement, gid)
        self.publication(gid, path, head=self.git("rev-parse", "HEAD^", at=path))
        scope = self.retire("scope", "--thread", LEAD)
        evidence = RetirementFixture.evidence(self, scope=scope)
        replacement_bytes = self.group_file(replacement).read_bytes()
        self.stopped(self.next(evidence=evidence), "late_receipt")
        self.assertEqual(self.group_file(replacement).read_bytes(), replacement_bytes)

    def test_ac7_control_claimed_command_is_fix_only_beside_another_cleanup(self):
        gid, _ = self.settled_member()
        self.member(gid, task="pending", worker="pending-worker")
        self.submit_command(gid, "still-claimed", "task.steer", summary="Do not abandon active work")
        self.claim(gid, "still-claimed")
        before = self.snapshot()
        name = f"{gid}/still-claimed"
        report = self.preflight(f"open_command:{name}")
        item, = [row for row in report["blockers"] if (row["code"], row["subject"]) == ("open_command", name)]
        self.assertEqual(item["decisions"], [])
        self.assertIn("acceptance_invalid", report["reasons"])
        self.assertEqual(self.snapshot(), before)

    def test_ac7_control_remote_settlement_without_verified_receipt_is_not_proof(self):
        gid = self.unit()
        path = self.tree(TASK)
        run = self.cleaned(gid, environment="linked")
        self.complete(gid, "cleanup")
        sidecar, = (self.repo / ".git/t3-project-groups-v1/receipts").glob(f"cleanup-{gid}-*.json")
        # A historical settled record can outlive its external cleanup receipt.
        sidecar.unlink()
        self.publication(gid, path)
        before = self.snapshot()
        plan = self.preflight(f"receipt_unconsumed:{gid}/publication")
        self.assertIn("remote_cleanup_required", plan["reasons"])
        self.assertIn("acceptance_invalid", plan["reasons"])
        self.assertEqual(self.record(gid)["tasks"][TASK]["cleanupIntent"]["cleanupRunId"], run)
        self.assertEqual(self.snapshot(), before)

    def test_closed_group_retained_worker_preserves_accepted_hold_after_close(self):
        gid, path = self.settled_member()
        self.hold(gid)
        (path / "retained.txt").write_bytes(b"Keep this work")
        self.approve(f"open_command:{gid}/held-steer", f"worktree_dirty:{WORKER}")
        self.drive()
        self.assertEqual(self.next()["state"], "done")
        self.assertEqual(self.record(gid)["status"], "closed")
        self.assertFalse(self.host.thread(WORKER)["archived"])
        self.assertEqual((path / "retained.txt").read_bytes(), b"Keep this work")

    def test_r7_control_superseded_decision_must_name_its_own_confirmed_settlement(self):
        gid = self.unit()
        self.member(gid)
        self.approve()
        self.assertEqual(self.perform(self.issued("settle-task")), "ok")
        job = self.start_settle(gid, self.queued_settles(gid)[0])
        self.question(gid, "cleanup-question")
        self.clean_worker(job)
        self.end_settle(job)
        self.host.finish(DISPATCHER)
        self.host.message(LEAD, "Cleanup finished")
        ledger, = (self.repo / ".git" / LEDGER).glob("*.json")
        ledger_before = ledger.read_bytes()
        group_file = self.group_file(gid)
        original = group_file.read_bytes()
        for fields in ({"taskId": TASK, "resolvedByCommandId": "foreign-cleanup"},
                       {"taskId": "other-task", "resolvedByCommandId": job["command"]}):
            with self.subTest(fields=fields):
                try:
                    # Old cross-repo settlements wrote this transition. The owner fields here
                    # model historical closure by an unrelated command or for a different task.
                    group = json.loads(original)
                    group["decisions"]["cleanup-question"].update(
                        status="superseded", resolutionReason="task-settled", **fields)
                    group_file.write_text(json.dumps(group))
                    answer = self.next()
                    self.stopped(answer, "confirmation_void")
                    self.assertIn({"subject": gid, "field": "decisions"}, answer["changes"])
                finally:
                    group_file.write_bytes(original)
                    ledger.write_bytes(ledger_before)
