"""Saved sidebar observations and the decisions they do or do not authorize."""
from copy import deepcopy
import json
import subprocess

from host_compat_support import STAMP, compact_page, full_listing_row, reduced_header
from sidebar_support import BACKGROUND, DISPATCHER, LEAD, LOCAL, MANUAL, PROJECT, REMOTE, ROOT, WORKER
from sidebar_support import SidebarFixture, TidyEvidence, call
from retirement_support import RetirementFixture
import test_retirement_shared


class SidebarInputs(SidebarFixture):
    def pages(self, rows, *, compact, project=PROJECT, split=False):
        parts = (rows[:1], rows[1:]) if split else (rows,)
        pages = [dict(projectId=project, currentThreadId=LEAD, threads=part, total=len(rows),
                      nextCursor=index + len(part) if index + 1 < len(parts) else None)
                 for index, part in enumerate(parts)]
        if compact:
            pages = [compact_page(page) for page in pages]
        return pages if split else pages[0]

    def envelope(self, body, project=PROJECT, environment=LOCAL):
        return self.sidebar("envelope", "--environment", environment, "--project", project, body=body)

    def matrix(self, thread):
        for name, fields in (
            ("settled", {"settled": True}), ("unsettled", {}), ("pinned", {"pinned": True}),
            ("waiting", {"waitingForInput": True}), ("busy", {"pendingBackgroundTasks": [{"id": "sample-job"}]}),
            ("grouped", {"group": BACKGROUND}), ("archived", {"archivedAt": STAMP, "group": MANUAL}),
        ):
            self.host.add(thread, **fields)
            row = full_listing_row(self.host.list()[0])
            if name == "archived":
                # The simulated listing has no archive time, which a host listing can show.
                row["archivedAt"] = STAMP
            yield name, row


class Envelopes(SidebarInputs):
    def test_compact_pages_make_a_complete_envelope(self):
        rows = [dict(row, threadId=name) for name, row in self.matrix(WORKER)]
        for split in (False, True):
            with self.subTest(pages=2 if split else 1):
                full = self.envelope(self.pages(rows, compact=False, split=split))
                compact = self.envelope(self.pages(rows, compact=True, split=split))
                self.assertTrue(full.get("complete"), full)
                self.assertTrue(compact.get("complete"), compact)
                projected = [dict(row, latestRunId=None) for row in full["threads"]]
                self.assertEqual(compact["threads"], projected)
                self.assertEqual([row["threadId"] for row in compact["threads"] if row["archived"]], ["archived"])
                self.assertEqual(compact["version"], 1)
                self.assertNotIn("refusedThreads", compact)

    def test_a_second_pass_changes_nothing(self):
        gid = self.bootstrap()
        self.host.add(LEAD, pinned=True)
        self.host.add(DISPATCHER)
        rows = self.host.list()
        for form in ("full", "compact", "older envelope"):
            with self.subTest(form=form):
                raw = self.pages(rows, compact=form == "compact")
                saved = self.envelope(raw)
                self.assertTrue(saved.get("complete"), saved)
                if form == "older envelope":
                    for row in saved["threads"]:
                        row.pop("archived", None)
                persisted = json.loads(json.dumps(saved))
                evidence = TidyEvidence(self)
                self.assertEqual(evidence.plan(envelopes=[persisted])["counts"], {"pin": 0, "move": 1, "archive": 0})
                for op, thread in (("pin", LEAD), ("place", DISPATCHER)):
                    shown = self.sidebar(op, "--thread", thread, "--group", gid, "--listing", self.file(persisted))
                    initial = self.sidebar(op, "--thread", thread, "--group", gid, "--listing", self.file(raw))
                    self.assertEqual(shown, initial)

    def test_contradictory_rows_void_the_file(self):
        self.host.add(WORKER, settled=True)
        row = self.host.list()[0]
        for change, accepted in (({"settled": False, "settledAt": STAMP}, False),
                                 ({"archived": False, "archivedAt": STAMP}, False),
                                 ({"settled": True, "settledAt": None}, True)):
            with self.subTest(change=change):
                result = self.envelope(self.pages([dict(row, **change)], compact=False))
                self.assertIs(result.get("complete"), accepted, result)
                if accepted:
                    self.assertIs(result["threads"][0]["settled"], True)
                else:
                    self.assertEqual(result["threads"], [])

    def test_an_unusable_file_names_its_threads(self):
        self.host.add(WORKER)
        self.host.add(LEAD)
        good, other = self.host.list()
        bad = dict(good, pinned="invalid")
        for rows in ([bad, other, bad], [good, other, bad]):
            for split in (False, True):
                with self.subTest(split=split, first=rows[0]["pinned"]):
                    page = self.pages(rows, compact=False, split=split)
                    if not split:
                        page = rows
                    args = ["python3", "-B", ROOT / "scripts/t3-sidebar.py", "envelope",
                            "--environment", LOCAL, "--project", PROJECT]
                    proc = subprocess.run(list(map(str, args)), cwd=self.repo, input=json.dumps(page), text=True,
                                          capture_output=True, timeout=30)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    result = json.loads(proc.stdout)
                    self.assertIs(result.get("complete"), False, result)
                    self.assertEqual(result.get("threads"), [])
                    self.assertEqual(result.get("refusedThreads"), sorted([WORKER, LEAD]))
                    self.assertIn("the listing is not usable", proc.stderr)
        # Two valid rows that differ do not spoil the file. It keeps both, and they block their own thread.
        gid = self.bootstrap()
        conflict = dict(good, pinned=True)
        for rows in ([good, other, conflict], [conflict, other, good]):
            with self.subTest(first=rows[0]["pinned"], conflict=True):
                kept = self.envelope(rows)
                self.assertEqual([row["threadId"] for row in kept["threads"]], [WORKER, LEAD, WORKER])
                self.assertNotIn("refusedThreads", kept)
                for listing in (rows, kept):
                    result = self.sidebar("place", "--thread", WORKER, "--group", gid, "--listing", self.file(listing))
                    self.assert_calls(result, reason="listing_conflict")

    def test_a_row_of_another_project_completes_nothing(self):
        row = dict(threadId=WORKER, status="completed", settled=False, pinned=False)
        for foreign in ("foreign-project", None):
            with self.subTest(foreign=foreign):
                result = self.envelope(self.pages([dict(row, projectId=foreign)], compact=False))
                self.assertIs(result.get("complete"), False, result)


class Decisions(SidebarInputs):
    def test_place_and_pin_match_full_rows(self):
        gid = self.bootstrap()
        for command, thread in (("place", DISPATCHER), ("pin", LEAD)):
            for state, row in self.matrix(thread):
                with self.subTest(command=command, state=state):
                    args = (command, "--thread", thread, "--group", gid, "--listing")
                    full = self.sidebar(*args, self.file(self.pages([row], compact=False)))
                    compact = self.sidebar(*args, self.file(self.pages([row], compact=True)))
                    self.assertEqual(compact, full)
                    if state == "archived":
                        self.assert_calls(compact, reason="already_archived")
            self.host.threads.pop((LOCAL, thread))

    def test_archive_worker_accepts_a_compact_listing(self):
        gid = self.bootstrap()
        for env, thread in ((LOCAL, WORKER), (REMOTE, WORKER)):
            with self.subTest(environment=env):
                if env == REMOTE:
                    self.repo = self.new_repo("linked-case")
                    gid = self.bootstrap()
                subject_gid = gid
                self.cleaned(subject_gid, environment=env)
                rows = [full_listing_row(row) for row in self.host.list(env)]
                for compact in (False, True):
                    with self.subTest(compact=compact):
                        result = self.archive(subject_gid, environment=env, thread=thread,
                                              listing=self.file(self.pages(rows, compact=compact)))
                        self.assert_calls(result, call("archive", thread, env))

    def test_archive_worker_still_needs_its_fresh_read(self):
        gid = self.bootstrap()
        self.cleaned(gid)
        before = self.host.read(WORKER)
        head = before["thread"]
        reduced = {"thread": reduced_header(head)}
        for name, read, reason in (
            ("reduced", reduced, "incomplete_evidence"),
            ("newer", {"thread": dict(head, latestRunId=self.host.run_id(WORKER, 9))}, "newer_run"),
        ):
            with self.subTest(name=name):
                self.assert_calls(self.archive(gid, read=read), reason=reason)
        for queued in (False, True):
            with self.subTest(queued=queued):
                old_host = deepcopy(self.host)
                self.host.send(WORKER, queued=queued)
                self.assertIsNone(self.host.execute([call("archive", WORKER)]))
                result = self.archive_check(before)
                self.assert_calls(result, call("unarchive", WORKER), reason="new_run")
                self.host = old_host
        higher = {"thread": dict(head, runCount=head["runCount"] + 1)}
        self.assert_calls(self.archive(gid, read=higher), call("archive", WORKER))

    def test_a_listed_archive_gets_no_call(self):
        gid = self.bootstrap()
        self.cleaned(gid, group=MANUAL)
        self.complete(gid, "cleanup")
        self.host.add(LEAD, group=MANUAL, pinned=True)
        rows = [full_listing_row(dict(row, archivedAt=STAMP) if row["threadId"] == WORKER else row)
                for row in self.host.list()]
        evidence = TidyEvidence(self)
        for compact in (False, True):
            with self.subTest(compact=compact):
                page = self.pages(rows, compact=compact)
                listing = self.file(page)
                archived_lead = self.file(self.pages(
                    [dict(row, archivedAt=STAMP) if row["threadId"] == LEAD else row for row in rows],
                    compact=compact))
                for answer in (
                    self.sidebar("place", "--thread", WORKER, "--group", gid, "--listing", listing),
                    self.sidebar("pin", "--thread", LEAD, "--group", gid, "--listing", archived_lead),
                    self.archive(gid, listing=listing),
                ):
                    self.assert_calls(answer, reason="already_archived")
                    self.assertEqual(answer.get("note"), "The thread is already archived.")
                plan = evidence.plan(envelopes=[self.envelope(page)])
                self.assertFalse(any(item["threadId"] == WORKER for key in ("items", "skipped") for item in plan[key]))
                confirmation, = plan["confirm"]
                self.assertNotIn(WORKER, json.dumps(confirmation))


class TidyPlans(SidebarInputs):
    def test_a_compact_plan_never_exceeds_the_full_plan(self):
        gid = self.bootstrap()
        run = self.cleaned(gid)
        self.complete(gid, "cleanup")
        evidence = TidyEvidence(self)
        for name, group, settled, staying in (
            ("background", BACKGROUND, True, False), ("manual with staying", MANUAL, True, True),
            ("manual alone", MANUAL, True, False), ("unsettled", MANUAL, False, True),
            ("deferred", BACKGROUND, True, False),
        ):
            with self.subTest(state=name):
                if name == "deferred":
                    fixture = RetirementFixture()
                    fixture.setUp()
                    self.addCleanup(fixture.doCleanups)
                    test_retirement_shared.RetirementSharedTests._settled_command(fixture, lead_owned=True)
                    self.host, self.repo = fixture.host, fixture.repo
                    evidence = TidyEvidence(self)
                    run = self.host.thread(WORKER)["latestRunId"]
                self.host.thread(WORKER).update(group=group, settled=settled, latestRunId=run)
                if staying:
                    self.host.add("staying-user", group=MANUAL)
                else:
                    self.host.threads.pop((LOCAL, "staying-user"), None)
                plans = {}
                for kind, compact, latest in (("full cleanup", False, run),
                                               ("full newer", False, self.host.run_id(WORKER, 9)),
                                               ("compact", True, run)):
                    self.host.thread(WORKER)["latestRunId"] = latest
                    rows = [full_listing_row(row) for row in self.host.list()]
                    env = self.envelope(self.pages(rows, compact=compact))
                    plans[kind] = evidence.plan(envelopes=[env])
                compact = plans["compact"]
                self.assertEqual(compact["counts"]["archive"], 0, compact)
                skipped = next((item for item in compact["skipped"] if item["threadId"] == WORKER), {})
                self.assertEqual(skipped.get("reasons", [])[-1:], ["latest_run_unproven"], compact)
                for key in ("items", "confirm"):
                    self.assertTrue(all(item in plans["full newer"][key] for item in compact[key]), compact)
                if name in ("background", "manual with staying", "manual alone"):
                    self.assertEqual(plans["full cleanup"]["counts"]["archive"], 1)
                if name == "deferred":
                    self.assertIn("archive_deferred", skipped["reasons"])

    def test_a_settled_worker_in_a_manual_group_stays(self):
        gid = self.bootstrap()
        self.cleaned(gid, group=MANUAL)
        self.complete(gid, "cleanup")
        evidence = TidyEvidence(self)
        rows = self.host.list()
        full = self.envelope(self.pages(rows, compact=False))
        compact = self.envelope(self.pages(rows, compact=True))
        plan = evidence.plan(envelopes=[full])
        self.assertEqual(plan["counts"]["archive"], 1, plan)
        item, = plan["confirm"][0]["items"]
        plain = self.sidebar("place", "--group", gid, "--thread", WORKER, *evidence.evidence_args([compact]))
        self.assert_calls(plain, reason="cannot_leave_group")
        archived = self.archive(gid, listing=self.file(compact))
        self.assert_calls(archived, reason="in_other_group")
        compact_plan = evidence.plan(envelopes=[compact])
        self.assertEqual(compact_plan["confirm"], [], compact_plan)
        self.assertEqual(compact_plan["counts"]["archive"], 0, compact_plan)
        result, failure = evidence.execute_item(item, confirm=plan)
        self.assertIsNone(failure)
        self.assert_calls(result, call("ungroup", WORKER), call("group", WORKER))
        self.assert_calls(self.archive(gid), call("archive", WORKER))


class RefusedEvidence(SidebarInputs):
    def test_a_refused_file_blocks_every_decision(self):
        gid = self.bootstrap()
        self.cleaned(gid)
        self.complete(gid, "cleanup")
        self.host.add(LEAD, group=BACKGROUND)
        evidence = TidyEvidence(self)
        good, = evidence.envelopes()
        malformed = [dict(row, pinned="invalid") for row in good["threads"]]
        raw_page = self.pages(malformed, compact=False)
        converted = self.envelope(raw_page)
        for shape, bad in (
            ("array", malformed), ("page", raw_page), ("saved refusal", converted),
            ("stored invalid row", dict(good, threads=malformed)),
            ("stored invalid header", dict(good, complete="invalid")),
        ):
            for order, files in (("alone", [bad]), ("first", [bad, good]), ("last", [good, bad])):
                with self.subTest(shape=shape, order=order):
                    args = evidence.evidence_args(files)
                    for op, thread in (("place", WORKER), ("pin", LEAD)):
                        result = self.sidebar(op, "--group", gid, "--thread", thread, *args)
                        self.assert_calls(result, reason="listing_conflict")
                    result = self.archive(gid, listing=self.file(files[0]), extra=evidence.evidence_args(files[1:]))
                    self.assert_calls(result, reason="listing_conflict")
                    plan = evidence.plan(envelopes=files if isinstance(bad, dict) and "version" in bad else
                                         [converted if item is bad else item for item in files])
                    self.assertIn("listing_conflict", evidence.skip_reasons(plan, WORKER), plan)
                    self.assertIs(plan["coverage"]["complete"], False)
                    self.assertIn({"environmentId": LOCAL, "projectId": None}, plan["coverage"]["missing"])
        missing = self.sidebar("pin", "--group", gid, "--thread", LEAD, "--listing", self.tmp / "missing")
        self.assert_calls(missing, call("pin", LEAD), reason="listing_unavailable")

    def test_a_refused_thread_voids_a_confirmation(self):
        gid = self.bootstrap()
        self.host.add(LEAD, pinned=True, group=MANUAL)
        self.host.add(DISPATCHER, group=MANUAL)
        evidence = TidyEvidence(self)
        good, = evidence.envelopes()
        plan = evidence.plan(envelopes=[good])
        self.assertEqual([item["groupId"] for item in plan["confirm"]], [MANUAL["id"]])
        bad = self.envelope([dict(row, pinned="invalid") for row in good["threads"]])
        completion = dict(good, threads=[])
        for files in ([bad, completion], [completion, bad]):
            with self.subTest(refusal_first=files[0] is bad):
                current = evidence.plan(envelopes=files)
                self.assertEqual(current.get("confirm"), [], current)
                for op, thread in (("pin", LEAD), ("place", DISPATCHER)):
                    self.assertIn("listing_conflict", evidence.skip_reasons(current, thread), current)
                    response = self.sidebar(op, "--group", gid, "--thread", thread, *evidence.evidence_args(files),
                                            *evidence.confirm_args(plan))
                    self.assert_calls(response, reason="listing_conflict")
