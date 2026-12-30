"""Tidy across repositories and environments with fresh evidence at execution."""
from copy import deepcopy

from sidebar_support import (
    BACKGROUND, DISPATCHER, LEAD, LOCAL, MANUAL, PROJECT, REMOTE, WORKER,
    MemoryHost, SidebarFixture, TidyEvidence, call, group_store,
)


class Tidy(SidebarFixture):
    def assert_counts(self, plan, *, pin=0, move=0, archive=0):
        self.assertEqual(plan.get("counts"), {"pin": pin, "move": move, "archive": archive})
        self.assertNotIn("calls", plan)

    def assert_empty(self, plan):
        self.assert_counts(plan)
        self.assertEqual(plan["items"], [])
        self.assertEqual(plan["confirm"], [])
        self.assertEqual(plan["remaining"], 0)

    def test_envelope_cli_array_and_complete_pages(self):
        self.host.add(LEAD)
        self.host.add(WORKER)
        rows = self.host.list()
        page = {"projectId": PROJECT, "currentThreadId": LEAD, "total": 2}
        first = dict(page, threads=rows[:1], nextCursor="second")
        last = dict(page, threads=rows[1:], nextCursor=None)
        for case, payload, expected, size in (
            ("array", rows, True, 2), ("pages", [first, last], True, 2), ("truncated", first, False, 1),
            ("inconsistent total", [first, dict(last, total=3)], False, 2),
            ("duplicate", [first, dict(last, threads=rows[:1])], False, None),
            ("wrong project", [rows[0], dict(rows[1], projectId="wrong")], False, None),
        ):
            with self.subTest(case=case):
                result = self.sidebar("envelope", "--environment", LOCAL, "--project", PROJECT,
                                      body=payload)
                self.assertEqual((result.get("version"), result.get("environmentId"),
                                  result.get("projectId"), result.get("complete")),
                                 (1, LOCAL, PROJECT, expected))
                if size is not None:
                    self.assertEqual({row["threadId"] for row in result["threads"]},
                                     {row["threadId"] for row in rows[:size]})

    def test_tidy_matrix_covers_roles_groups_conflicts_and_other_repositories(self):
        gid = self.bootstrap()
        self.host.add(LEAD, group=MANUAL)
        self.host.add(DISPATCHER, group=MANUAL)
        self.bind(gid, "current", extra=("--rotate", "--dead-evidence", "test rotation"))
        self.host.add("current", status="running")
        for worker, status in (("running", "running"), ("delivered", "completed"), ("fork", "running"),
                               ("child", "running"), ("conflict", "running")):
            self.host.add(worker, status=status, relationshipToParent={
                "fork": "fork", "child": "subagent",
            }.get(worker))
        other = self.new_repo("other")
        other_gid = self.bootstrap(repo=other, project="other", lead="pinned", dispatcher="other-dispatcher")
        self.host.add("pinned", project="other", pinned=True)
        self.host.add("other-dispatcher", project="other", group=BACKGROUND)
        for thread in ("running", "delivered", "fork", "child", "conflict"):
            self.launch_record(other_gid, task=thread, worker=thread, repo=other,
                               dispatcher="other-dispatcher", status=self.host.thread(thread)["status"])
        self.host.add("unrelated", group=MANUAL, title="Dispatcher or Worker by title")
        self.launch_record(other_gid, task="already-archived", worker="already-archived", repo=other,
                           dispatcher="other-dispatcher", status="settled")
        self.host.add("already-archived", project="other", archived=True, settled=True)
        self.launch_record(other_gid, task="remote", worker="current", repo=other,
                           dispatcher="other-dispatcher", environment=REMOTE)
        corrupt = self.new_repo("corrupt")
        self.bootstrap(repo=corrupt, project="corrupt", lead="corrupt-lead", dispatcher="corrupt-dispatcher")
        self.host.add("corrupt-lead", project="corrupt")
        group_store.group_path(corrupt, "main").write_text("{")
        closed = self.new_repo("closed")
        closed_gid = self.bootstrap(repo=closed, project="closed", lead="closed-lead", dispatcher="closed-dispatcher")
        self.launch_record(closed_gid, worker="conflict", repo=closed, dispatcher="closed-dispatcher")
        self.close(closed_gid, lead="closed-lead", repo=closed)
        self.host.add("closed-lead", project="closed", group=BACKGROUND, pinned=True)
        self.host.add("closed-dispatcher", project="closed")
        collision = self.new_repo("collision")
        self.bootstrap(repo=collision, project="collision", lead="conflict", dispatcher="collision-dispatcher")
        self.host.add("current", environment=REMOTE, project="remote")
        evidence = TidyEvidence(self, {LOCAL: {PROJECT: self.repo, "other": other, "corrupt": corrupt,
                                              "closed": closed, "collision": collision},
                                      REMOTE: {"remote": self.tmp}}, linked=[REMOTE])
        envelopes = evidence.envelopes()
        envelopes[0]["threads"].append(dict(next(row for row in envelopes[0]["threads"]
                                                 if row["threadId"] == "current"), pinned=True))
        plan = evidence.plan(envelopes=envelopes)
        self.assertEqual({(item["kind"], item["threadId"], item["environmentId"])
                          for item in plan.get("items", [])},
                         {("pin", LEAD, LOCAL), ("pin", "closed-lead", LOCAL), ("move", DISPATCHER, LOCAL),
                          ("move", "running", LOCAL), ("move", "delivered", LOCAL), ("move", "fork", LOCAL),
                          ("move", "closed-dispatcher", LOCAL), ("move", "current", REMOTE)})
        self.assert_counts(plan, pin=2, move=6)
        self.assertIn("role_conflict", evidence.skip_reasons(plan, "conflict"))
        self.assertIn("subagent", evidence.skip_reasons(plan, "child"))
        self.assertIn("listing_conflict", evidence.skip_reasons(plan, "current"))
        self.assertTrue(any(entry["cwd"] == str(corrupt) for entry in plan["unreadable"]))
        self.assertFalse(plan["confirm"])

    def test_D11_missing_projects_pages_and_linked_environments_block_confirmation(self):
        self.bootstrap()
        self.host.add(LEAD, group=MANUAL, pinned=True)
        self.host.add(DISPATCHER, group=MANUAL)
        evidence = TidyEvidence(self, {LOCAL: {PROJECT: self.repo, "second": self.tmp},
                                      REMOTE: {"remote": self.tmp}}, linked=[REMOTE])
        envelopes = evidence.envelopes()
        complete = evidence.plan()
        with self.subTest(case="complete"):
            self.assertEqual([item["groupId"] for item in complete.get("confirm", [])], [MANUAL["id"]])
        for case, helper, rows, missing in (
            ("project", evidence, [envelopes[0], envelopes[2]], {"environmentId": LOCAL, "projectId": "second"}),
            ("page", evidence, [dict(envelopes[0], complete=False), *envelopes[1:]],
             {"environmentId": LOCAL, "projectId": PROJECT}),
            ("environment", TidyEvidence(self, linked=[REMOTE]), envelopes[:1],
             {"environmentId": REMOTE, "projectId": None}),
        ):
            with self.subTest(case=case):
                plan = helper.plan(envelopes=rows)
                self.assertEqual(plan.get("confirm"), [])
                self.assertIs(plan["coverage"]["complete"], False)
                self.assertIn(missing, plan["coverage"]["missing"])
                self.assertNotIn(LEAD, {item["threadId"] for item in plan["items"]})

    def test_D7_confirmation_rejects_changed_members_coverage_and_environment(self):
        gid = self.bootstrap()
        self.host.add(LEAD, group=MANUAL, pinned=True)
        self.host.add(DISPATCHER, group=MANUAL)
        self.launch_record(gid, environment=REMOTE, worker="remote-worker")
        self.host.add("remote-worker", environment=REMOTE, project="remote", group=MANUAL)
        self.launch_record(gid, task="extra", worker="recorded-extra")
        evidence = TidyEvidence(self, {LOCAL: {PROJECT: self.repo, "second": self.tmp},
                                      REMOTE: {"remote": self.tmp}}, linked=[REMOTE])
        plan = evidence.plan()
        with self.subTest(case="initial confirmation"):
            self.assertTrue(any(entry["groupId"] == MANUAL["id"] and entry["environmentId"] == LOCAL
                                for entry in plan.get("confirm", [])))
        original = deepcopy(self.host)
        for change in ("unrelated", "recorded-extra", "missing", "environment"):
            self.host = deepcopy(original)
            if change in ("unrelated", "recorded-extra"):
                self.host.add(change, project="second", group=MANUAL)
            envelopes = evidence.envelopes()
            if change == "missing":
                envelopes = [row for row in envelopes if row["projectId"] != "second"]
            for op, thread in (("pin", LEAD), ("place", DISPATCHER)):
                with self.subTest(change=change, command=op):
                    args = []
                    if change == "environment":
                        if op == "place":
                            thread = "remote-worker"
                            args = ["--environment", REMOTE]
                        expected_environment = REMOTE if op == "pin" else LOCAL
                        local_only = dict(plan, confirm=[item for item in plan.get("confirm", [])
                                                         if item["environmentId"] == expected_environment])
                    else:
                        local_only = plan
                    result = self.sidebar(op, "--thread", thread, "--group", gid, *args,
                                          *evidence.evidence_args(envelopes),
                                          *evidence.confirm_args(local_only))
                    self.assert_calls(result, reason="confirmation_invalid")

    def test_manual_group_departure_requires_a_member_that_stays(self):
        gid = self.bootstrap()
        evidence = TidyEvidence(self)
        self.host.add(LEAD, pinned=True)
        self.host.add(DISPATCHER, group=MANUAL)
        with self.subTest(case="dispatcher alone"):
            self.assert_calls(self.sidebar("place", "--group", gid, "--thread", DISPATCHER,
                                           "--listing", self.listed()), reason="cannot_leave_group")
        self.host.launch(DISPATCHER, WORKER)
        self.launch_record(gid)
        with self.subTest(case="durably bound worker with launcher"):
            result = self.sidebar("place", "--group", gid, "--thread", WORKER,
                                  "--launched-by", DISPATCHER, "--listing", self.listed())
            self.assert_calls(result, call("ungroup", WORKER), call("group", WORKER))
            self.assertIsNone(self.host.execute(result["calls"]))
            self.assertEqual(self.host.thread(DISPATCHER)["group"], MANUAL)
        self.host.thread(WORKER)["group"] = MANUAL
        self.host.add("staying-user", group=MANUAL)
        plan = evidence.plan()
        with self.subTest(case="staying member disappears"):
            item = next((item for item in plan.get("items", []) if item["threadId"] == WORKER), None)
            self.assertIsNotNone(item)
            self.host.thread("staying-user")["group"] = None
            result, _ = evidence.execute_item(item)
            self.assert_calls(result, reason="cannot_leave_group")

    def test_single_coordinator_manual_group_requires_confirmation_to_leave(self):
        gid = self.bootstrap()
        self.host.add(LEAD, pinned=True, group=MANUAL)
        evidence = TidyEvidence(self)
        plan = evidence.plan()
        self.assert_counts(plan, pin=1)
        self.assertEqual(plan["items"], [])
        item, = plan["confirm"][0]["items"]
        plain = self.sidebar("pin", "--group", gid, "--thread", LEAD, "--listing", self.listed())
        self.assert_calls(plain, reason="cannot_leave_group")
        result, failure = evidence.execute_item(item, confirm=plan)
        self.assert_calls(result, call("ungroup", LEAD))
        self.assertIsNone(failure)
        self.assert_empty(evidence.plan())

    def recover_dispatcher(self, gid, boundary, *, manual=False):
        self.host.add(LEAD, group=MANUAL if manual else None)

        def stage():
            stage = self.sidebar("stage", "--thread", LEAD)
            self.assert_calls(stage, call("group", LEAD))
            failure = self.host.execute(stage["calls"])
            self.assertEqual(failure, "ungroup required" if manual else None)

        stage()
        if boundary != "stage":
            self.host.launch(LEAD, DISPATCHER)
        if boundary == "bind":
            self.bind(gid)

        # A fresh turn recovers the launch from the host and the binding from disk.
        if not self.recorded_dispatcher():
            if (LOCAL, DISPATCHER) not in self.host.threads:
                stage()
                self.host.launch(LEAD, DISPATCHER)
            self.bind(gid)
        self.assertEqual(self.recorded_dispatcher(), DISPATCHER)
        pin = self.sidebar("pin", "--thread", LEAD, "--group", gid, "--listing", self.listed())
        self.assert_calls(pin, *([call("pin", LEAD)] if manual else [call("ungroup", LEAD), call("pin", LEAD)]),
                          reason="cannot_leave_group" if manual else None)
        self.assertIsNone(self.host.execute(pin["calls"]))
        place = self.sidebar("place", "--thread", DISPATCHER, "--group", gid, "--listing", self.listed())
        if manual:
            self.assert_calls(place, call("ungroup", DISPATCHER), call("group", DISPATCHER))
        else:
            self.assert_calls(place, reason="already_placed")
        self.assertIsNone(self.host.execute(place["calls"]))
        self.assertTrue(self.host.thread(LEAD)["pinned"])
        self.assertEqual(self.host.thread(LEAD)["group"], MANUAL if manual else None)
        self.assertEqual(self.host.thread(DISPATCHER)["group"]["id"], BACKGROUND["id"])
        self.assertEqual(self.host.launches, [(LEAD, DISPATCHER)])

    def recorded_dispatcher(self):
        return group_store.find_group(self.repo, target_ref="main").get("activeDispatcherThreadId")

    def test_staged_dispatcher_launch_recovers_after_each_durable_boundary(self):
        for boundary in ("stage", "launch", "bind", "manual"):
            with self.subTest(boundary=boundary):
                self.repo = self.new_repo(boundary)
                self.host = MemoryHost()
                gid = self.bootstrap(dispatcher=None)
                self.recover_dispatcher(gid, boundary, manual=boundary == "manual")

    def test_takeover_or_closed_slot_does_not_pin_staged_former_lead(self):
        for takeover in (True, False):
            with self.subTest(takeover=takeover):
                self.repo = self.new_repo(f"takeover-{takeover}")
                self.host = MemoryHost()
                gid = self.bootstrap(dispatcher=None)
                self.host.add(LEAD, group=BACKGROUND)
                self.host.add("next-lead")
                if not takeover:
                    self.close(gid)
                self.bootstrap(lead="next-lead", dispatcher=None, extra=("--takeover",) if takeover else ())
                evidence = TidyEvidence(self)
                plan = evidence.plan()
                self.assert_counts(plan, pin=2 if takeover else 1)
                for item in plan["items"]:
                    result, failure = evidence.execute_item(item)
                    self.assertIsNone(failure)
                    if item["threadId"] == LEAD:
                        self.assert_calls(result, call("ungroup", LEAD), reason="not_active_lead")
                    else:
                        self.assert_calls(result, call("pin", "next-lead"))
                self.assertTrue(self.host.thread("next-lead")["pinned"])
                self.assertFalse(self.host.thread(LEAD)["pinned"])
                if takeover:
                    self.assertIsNone(self.host.thread(LEAD)["group"])
                else:
                    self.assertEqual(self.host.thread(LEAD)["group"]["id"], BACKGROUND["id"])
                    self.assertIn("unrecorded_in_background", evidence.skip_reasons(plan, LEAD))

    def legacy_fixture(self, bound, boundary):
        self.host.add(LEAD)

        def stage_lead():
            stage = self.sidebar("stage", "--thread", LEAD)
            self.assert_calls(stage, call("group", LEAD))
            self.assertIsNone(self.host.execute(stage["calls"]))

        def record():
            if bound:
                return self.flow_record(LEAD)
            ledger = self.repo / "ledger.md"
            ledger.write_text("| Title | Branch | Link | Stage | Status |\n"
                              "| Worker | feat/worker | https://t3/worker | 2 | running |\n")
            return ledger

        stage_lead()
        if boundary != "stage":
            self.host.launch(LEAD, WORKER)
        durable = record() if boundary == "record" else None
        if (LOCAL, WORKER) not in self.host.threads:
            stage_lead()
            self.host.launch(LEAD, WORKER)
        if durable is None:
            durable = record()
        self.assertTrue(durable.is_file())
        self.assertEqual(self.host.launches, [(LEAD, WORKER)])

    def test_D10_legacy_launch_resumes_with_bound_or_ledger_only_worker(self):
        for bound in (True, False):
            for boundary in ("stage", "launch", "record"):
                with self.subTest(bound=bound, boundary=boundary):
                    self.repo = self.new_repo(f"legacy-{bound}-{boundary}")
                    self.host = MemoryHost()
                    self.legacy_fixture(bound, boundary)
                    place = self.sidebar("place", "--thread", WORKER, "--launched-by", LEAD,
                                         "--listing", self.listed())
                    self.assert_calls(place, reason="already_placed")
                    pinned = self.sidebar("pin", "--thread", LEAD, "--listing", self.listed())
                    self.assert_calls(pinned, call("ungroup", LEAD), call("pin", LEAD))
                    self.assertIsNone(self.host.execute(pinned["calls"]))
                    self.assertIsNone(self.host.thread(LEAD)["group"])
                    self.assertTrue(self.host.thread(LEAD)["pinned"])
                    self.assertEqual(self.host.thread(WORKER)["group"]["id"], BACKGROUND["id"])
                    self.assertEqual(len(self.host.launches), 1)

    def test_tidy_repairs_abandoned_legacy_bind_and_reports_ledger_only(self):
        for bound in (True, False):
            with self.subTest(bound=bound):
                self.repo = self.new_repo(f"abandoned-{bound}")
                self.host = MemoryHost()
                self.legacy_fixture(bound, "record")
                evidence = TidyEvidence(self)
                plan = evidence.plan()
                self.assert_counts(plan, pin=int(bound))
                if bound:
                    item, = plan["items"]
                    result, failure = evidence.execute_item(item)
                    self.assert_calls(result, call("ungroup", LEAD), call("pin", LEAD))
                    self.assertIsNone(failure)
                else:
                    self.assertFalse(plan["items"])
                    self.assertIn("unrecorded_in_background", evidence.skip_reasons(plan, LEAD))
                    self.assertIn("unrecorded_in_background", evidence.skip_reasons(plan, WORKER))

    def test_D13_confirmed_cleaned_manual_group_moves_then_archives(self):
        gid = self.bootstrap()
        self.cleaned(gid, group=MANUAL)
        self.complete(gid, "cleanup")
        evidence = TidyEvidence(self)
        plan = evidence.plan()
        self.assert_counts(plan, move=1, archive=1)
        self.assertEqual(plan["items"], [])
        item, = plan["confirm"][0]["items"]
        self.assertEqual(item["kind"], "move")
        result, failure = evidence.execute_item(item, confirm=plan)
        self.assert_calls(result, call("ungroup", WORKER), call("group", WORKER))
        self.assertIsNone(failure)
        next_plan = evidence.plan(done=[plan])
        self.assert_counts(next_plan, archive=1)
        archive, = next_plan["items"]
        self.assertEqual(archive["kind"], "archive")
        self.host.thread(WORKER)["group"] = MANUAL
        result, failure = evidence.execute_item(archive)
        self.assert_calls(result, reason="in_other_group")
        self.assertIsNone(failure)
        self.host.thread(WORKER)["group"] = BACKGROUND
        result, failure = evidence.execute_item(archive)
        self.assert_calls(result, call("archive", WORKER))
        self.assertIsNone(failure)
        self.assert_empty(evidence.plan())

    def test_restart_tidy_from_each_host_call_boundary(self):
        gid = self.bootstrap()
        self.host.add(LEAD, group=BACKGROUND)
        self.host.add(DISPATCHER, group=MANUAL, status="running")
        self.host.add("user", group=MANUAL)
        self.cleaned(gid)
        self.complete(gid, "cleanup")
        original = deepcopy(self.host)
        expected = [call("ungroup", LEAD), call("pin", LEAD), call("ungroup", DISPATCHER),
                    call("group", DISPATCHER), call("archive", WORKER)]
        for boundary in range(len(expected) + 1):
            with self.subTest(boundary=boundary):
                self.host = deepcopy(original)
                evidence = TidyEvidence(self)
                offset = len(self.host.attempts)
                history = []
                stopped = False
                for _ in range(6):
                    plan = evidence.plan(done=history)
                    if offset + boundary == len(self.host.attempts):
                        history = []
                        stopped = True
                        break
                    history.append(plan)
                    self.assertIn("items", plan)
                    for item in plan["items"]:
                        left = offset + boundary - len(self.host.attempts)
                        if not left:
                            break
                        _, failure = evidence.execute_item(item, stop=left)
                        self.assertIsNone(failure)
                self.assertTrue(stopped)
                self.assertEqual(self.host.attempts[offset:], expected[:boundary])
                new_history = []
                for _ in range(6):
                    plan = evidence.plan(done=new_history)
                    self.assertIn("items", plan)
                    if not plan["items"]:
                        break
                    new_history.append(plan)
                    for item in plan["items"]:
                        _, failure = evidence.execute_item(item)
                        self.assertIsNone(failure)
                else:
                    self.fail("tidy did not converge")
                self.assertEqual(self.host.attempts[offset:], expected)
                self.assert_empty(evidence.plan())

    def test_D9_refused_first_batch_does_not_hide_later_work_or_retry_forever(self):
        gid = self.bootstrap()
        self.host.add(LEAD, group=BACKGROUND)
        self.host.add(DISPATCHER)
        self.host.add("loose-worker")
        self.launch_record(gid, worker="loose-worker")
        evidence = TidyEvidence(self)
        first = evidence.plan(limit=2)
        self.assert_counts(first, pin=1, move=2)
        self.assertEqual(first["remaining"], 1)
        lead_item, background_item = first["items"]
        self.assertEqual(lead_item["threadId"], LEAD)
        refused = [call("ungroup", LEAD), call("group", background_item["threadId"])]
        for item, expected in zip(first["items"], refused):
            result, failure = evidence.execute_item(item, refuse={0})
            chain = [expected, call("pin", LEAD)] if item["threadId"] == LEAD else [expected]
            self.assert_calls(result, *chain)
            self.assertEqual(failure, "injected host refusal")
        self.assertEqual(self.host.attempts, refused)
        second = evidence.plan(done=[first])
        self.assert_counts(second, move=1)
        later, = second["items"]
        self.assertEqual({later["threadId"], background_item["threadId"]}, {DISPATCHER, "loose-worker"})
        result, failure = evidence.execute_item(later)
        self.assert_calls(result, call("group", later["threadId"]))
        self.assertIsNone(failure)
        self.assert_empty(evidence.plan(done=[first, second]))
        self.assert_counts(evidence.plan(), pin=1, move=1)

    def test_a_refused_listing_blocks_tidy_and_every_item_command(self):
        gid = self.bootstrap()
        self.cleaned(gid, group=MANUAL)
        self.complete(gid, "cleanup")
        self.host.add(LEAD, pinned=True)
        self.host.add(DISPATCHER, group=BACKGROUND)
        evidence = TidyEvidence(self)
        usable, = evidence.envelopes()
        agreed = evidence.plan()
        item, = agreed["confirm"][0]["items"]
        self.assertEqual(item["threadId"], WORKER)
        invalid = [dict(row, pinned="no") if row["threadId"] == DISPATCHER else row for row in usable["threads"]]
        only = [row for row in invalid if row["threadId"] == DISPATCHER]

        def saved(rows):
            return self.sidebar("envelope", "--environment", LOCAL, "--project", PROJECT, body=rows)

        def place(files, thread=WORKER, confirm=()):
            return self.sidebar("place", "--thread", thread, "--group", gid, *evidence.evidence_args(files), *confirm)

        self.assertEqual(saved(only)["refusedThreads"], [DISPATCHER])
        everyone = {WORKER, DISPATCHER, LEAD}
        for case, bad, named in (
            ("saved", saved(invalid), everyone), ("malformed stored row", dict(usable, threads=invalid), everyone),
            ("invalid field", dict(usable, complete="yes"), everyone), ("one thread", saved(only), {DISPATCHER}),
        ):
            for order, files in (("alone", [bad]), ("first", [bad, usable]), ("last", [usable, bad])):
                with self.subTest(case=case, order=order):
                    plan = evidence.plan(envelopes=files)
                    self.assert_empty(plan)
                    self.assertFalse(plan["coverage"]["complete"])
                    for thread in named:
                        self.assertEqual(evidence.skip_reasons(plan, thread), {"listing_conflict"})
                        if thread != LEAD:
                            self.assert_calls(place(files, thread), reason="listing_conflict")
                    if LEAD in named:
                        self.assert_calls(self.sidebar("pin", "--thread", LEAD, "--group", gid,
                                                       *evidence.evidence_args(files)), reason="listing_conflict")
                        result = self.archive(gid, listing=self.file(files[0]), extra=evidence.evidence_args(files))
                        self.assert_calls(result, reason="listing_conflict")
                    # The Dispatcher can be in the confirmed group, whatever the complete listing shows.
                    self.assertEqual(place(files, confirm=evidence.confirm_args(agreed))["calls"], [])
        self.assertEqual(place([usable], confirm=evidence.confirm_args(agreed))["calls"],
                         [call("ungroup", WORKER), call("group", WORKER)])
