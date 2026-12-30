"""Retirement with compact, freshly collected host evidence."""
from host_compat_support import STAMP, compact_page, full_listing_row, read_page
from retirement_support import DISPATCHER, LEAD, WORKER
from sidebar_support import MANUAL
from test_retirement_phases import RetirementExecutionFixture


class CompactRetirement(RetirementExecutionFixture):
    compact = True
    listing_change = None
    hide_group = False

    def evidence(self, *, mutate=None, **kwargs):
        def host_result(request, envelope):
            result = envelope["result"]
            kind = request["kind"]
            if kind == "listing":
                rows = [full_listing_row(row) for row in result]
                if self.hide_group:
                    for row in rows:
                        if row["threadId"] == WORKER:
                            row.pop("group", None)
                subject = request["subject"]
                page = {"projectId": None if subject == "*" else subject, "threads": rows,
                        "nextCursor": None, "total": len(rows)}
                if self.compact:
                    page = compact_page(page)
                if self.listing_change:
                    for row in page["threads"]:
                        if row["threadId"] == DISPATCHER:
                            row.update(self.listing_change)
                envelope["result"] = page
            elif kind == "messages":
                envelope["result"] = [
                    dict(entry, page=read_page(entry["page"], compact=self.compact,
                                               reduced=self.compact and index > 0))
                    if "page" in entry else read_page(entry, compact=self.compact,
                                                     reduced=self.compact and index > 0)
                    for index, entry in enumerate(result)
                ]
            elif kind == "thread" and self.hide_group and request["subject"] == WORKER:
                result["thread"].pop("group", None)
            if mutate:
                mutate(request, envelope)
        return super().evidence(mutate=host_result, **kwargs)

    def assert_verdict(self, verdict, *, code=None):
        plan = self.preflight()
        self.assertEqual(plan.get("verdict"), verdict, plan)
        if code:
            self.assertIn(code, {row["code"] for row in plan["blockers"]}, plan)
            self.assertIsNone(plan["digest"])
            self.assertEqual(plan["dryRun"]["actions"], [])
        return plan

    def assert_step(self, answer, step):
        self.assertEqual(answer.get("state"), "action", answer)
        self.assertEqual(answer["action"]["step"], step, answer)
        return answer["action"]

    def test_a_clean_unit_completes(self):
        gid = self.unit()
        self.host.thread(LEAD)["pinned"] = True
        self.compact = False
        full = self.assert_verdict("clean")
        self.compact = True
        compact = self.assert_verdict("clean")
        self.assertEqual(compact["dryRun"], full["dryRun"])
        self.show(compact)
        self.host.say(compact["code"])
        confirmed = self.confirm(compact)
        self.assertIs(confirmed.get("confirmed"), True, confirmed)
        steps, answer = self.drive()
        self.assert_step(answer, "archive-self")
        self.assertEqual([step for step, _ in steps], [action["step"] for action in compact["dryRun"]["actions"]])
        self.assertEqual(self.record(gid)["status"], "closed")
        self.assertIs(self.host.thread(DISPATCHER)["archived"], True)
        self.assertIs(self.host.thread(LEAD)["archived"], True)

    def test_a_row_that_contradicts_its_read_blocks(self):
        self.unit()
        self.compact = False
        self.assert_verdict("clean")
        for compact in (False, True):
            for change in ({"settledAt": STAMP, **({} if compact else {"settled": True})},
                           {"status": "running"}):
                with self.subTest(compact=compact, change=change):
                    self.compact = compact
                    self.listing_change = change
                    self.assert_verdict("blocked", code="evidence_invalid")
                    self.assertEqual(self.host.calls, [])

    def test_only_a_run_that_was_sent_is_compared(self):
        self.unit()
        actual = self.host.thread(DISPATCHER)["latestRunId"]
        for name, compact, change, accepted in (
            ("omitted", True, None, True), ("equal", False, {"latestRunId": actual}, True),
            ("different", False, {"latestRunId": self.host.run_id(DISPATCHER, 9)}, False),
            ("explicit null", False, {"latestRunId": None}, False),
        ):
            with self.subTest(name=name):
                self.compact, self.listing_change = compact, change
                self.assert_verdict("clean" if accepted else "blocked", code=None if accepted else "evidence_invalid")
                self.assertEqual(self.host.calls, [])

    def test_a_listed_archive_contradicts_an_open_read(self):
        self.unit()
        for compact in (False, True):
            with self.subTest(compact=compact):
                self.compact = compact
                self.assert_verdict("clean")
                self.listing_change = {"archivedAt": STAMP}
                self.assert_verdict("blocked", code="evidence_invalid")
                self.listing_change = None
                self.assertEqual(self.host.calls, [])

    def test_a_visible_group_is_left_before_the_archive(self):
        self.version1(state=True)
        self.host.thread(WORKER)["group"] = MANUAL
        self.compact = False
        full = self.assert_verdict("clean")
        self.compact = True
        plan = self.approve()
        self.assertEqual(full["dryRun"], plan["dryRun"])
        _, answer = self.drive(until="ungroup-worker")
        ungroup = self.assert_step(answer, "ungroup-worker")
        self.assertEqual(ungroup["args"]["action"], "ungroup")
        self.assertEqual(self.perform(ungroup), "ok")
        result = self.next("ok")
        self.assert_step(result, "archive-worker")
        self.assertIsNone(self.host.thread(WORKER)["group"])

    def test_a_hidden_group_never_leads_to_an_ungroup(self):
        self.version1(state=True)
        self.host.thread(WORKER)["group"] = MANUAL
        self.hide_group = True
        plan = self.assert_verdict("clean")
        self.assertNotIn("ungroup-worker", [row["step"] for row in plan["dryRun"]["actions"]])
        self.hide_group = False
        self.approve()
        _, answer = self.drive(until="ungroup-worker")
        self.assert_step(answer, "ungroup-worker")
        self.hide_group = True
        calls = list(self.host.calls)
        self.host.say("Continue")
        archive = self.assert_step(self.next(), "archive-worker")
        self.assertEqual(self.host.calls, calls)
        self.assertEqual(self.perform(archive), "ok")
        self.assertEqual(self.host.thread(WORKER)["group"], MANUAL)
        self.assertFalse(any(args.get("action") == "ungroup" for _, args in self.host.calls))

    def test_an_unanswered_archive_is_recovered(self):
        self.version1(state=True)
        self.approve()
        _, answer = self.drive(until="archive-worker")
        outstanding = self.assert_step(answer, "archive-worker")
        self.assertEqual(self.perform(outstanding), "ok")
        calls = list(self.host.calls)
        self.host.say("Continue after the archive")
        resumed = self.next()
        self.assertNotEqual((resumed.get("action") or {}).get("step"), "archive-worker", resumed)
        self.assertIn(resumed.get("state"), ("action", "wait", "done"), resumed)
        self.assertEqual(self.host.calls, calls)
        self.assertTrue(self.host.thread(WORKER)["archived"])
