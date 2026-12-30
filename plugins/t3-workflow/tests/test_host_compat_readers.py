"""State readers at inquiry release, lead follow-up and WIP entry points."""
from copy import deepcopy
import json
from pathlib import Path

from cross_repo_support import LEAD_B
from host_compat_support import STAMP, compact_page, full_listing_row, reduced_header
from lead_rotate_support import LEAD, LeadFixture
from peer_inquiry_support import PeerFixture
from sidebar_support import WORKER, call
from wip_support import MarkedFixture


class ReleaseInputs(PeerFixture):
    def release_evidence(self, worktree, *, compact=False, worker_fields=None, worker_read=None, others=()):
        args = self.owner_evidence(worktree, others=others)
        project, path = args[1].split("=", 1)
        page = json.loads(Path(path).read_text())
        page["projectId"] = project
        for row in page["threads"]:
            row.setdefault("pinned", False)
            row.setdefault("blockedOnThreadWait", False)
        page["threads"] = [full_listing_row(row) for row in page["threads"]]
        if worker_fields:
            next(row for row in page["threads"] if row["threadId"] == WORKER).update(worker_fields)
        Path(path).write_text(json.dumps(compact_page(page) if compact else page))
        if worker_read:
            self.change_read(args, WORKER, worker_read)
        return args

    @staticmethod
    def change_read(args, thread, change):
        path = next(Path(item.split("=", 1)[1]) for item in args if item.startswith(f"{thread}="))
        read = json.loads(path.read_text())
        read["thread"] = change(read["thread"])
        path.write_text(json.dumps(read))


class InquiryRelease(ReleaseInputs):
    def test_idle_compact_rows_allow_the_release(self):
        worktree, _, resource = self.release_case()
        resource_path = Path(resource["id"])
        for compact in (True, False):
            with self.subTest(compact=compact):
                fixture = self
                if not resource_path.exists():
                    fixture = ReleaseInputs()
                    fixture.setUp()
                    self.addCleanup(fixture.doCleanups)
                    worktree, _, resource = fixture.release_case()
                envelope = fixture.envelope(resource=resource, event=f"release-{compact}")
                reply = fixture.answer("reply", envelope, status="released",
                                       extra=fixture.release_evidence(worktree, compact=compact))
                self.assertTrue(all(gate["passed"] for gate in reply["reply"]["evidence"]["gates"]))
                self.assertFalse(Path(resource["id"]).exists())

    def test_compact_work_blocks_the_release(self):
        worktree, _, resource = self.release_case()
        for index, fields in enumerate(({"status": "running"}, {"waitingForInput": True},
                                        {"pendingBackgroundTasks": [{"title": "Build"}]},
                                        {"blockedOnThreadWait": True})):
            for compact in (False, True):
                with self.subTest(fields=fields, compact=compact):
                    envelope = self.envelope(resource=resource, event=f"busy-{index}-{compact}")
                    extra = self.release_evidence(worktree, compact=compact, worker_fields=fields)
                    result = self.answer("reply", envelope, status="in_use", extra=extra)
                    gates = result["reply"]["evidence"]["gates"]
                    self.assertIn("background_work", [gate.get("code") for gate in gates], gates)
                    self.assertTrue(Path(resource["id"]).is_file())

    def test_two_rows_for_one_thread_are_refused(self):
        worktree, _, resource = self.release_case()
        listing = self.release_evidence(worktree)
        foreign = "other-project"
        other = self.linked_worktree(self.other, "other-project")
        second = dict(projectId=foreign, nextCursor=None, total=1, threads=[
            full_listing_row(dict(self.thread(WORKER, foreign)["thread"],
                                  pinned=False, waitingForInput=True, pendingBackgroundTasks=[])),
        ])
        first, second = listing[:2], ["--listing", f"{foreign}={self.saved(second)}"]
        for index, (ordered, rows) in enumerate(((first + second, self.rows(self.project(foreign, other))),
                                                  (second + first, [self.project(foreign, other), *self.rows()]))):
            with self.subTest(reverse=index == 1):
                self.projects = self.saved(self.listing(rows))
                envelope = self.envelope(resource=resource, event=f"duplicate-{index}")
                args = self.answer_args(envelope, extra=[*ordered, *listing[2:]])
                result = self.invoke(*args, at=self.other)
                self.result(result, "error")
                self.assertIn("two different rows for one thread", result.stderr)
                self.assertTrue(Path(resource["id"]).is_file())


class LeadFollowup(LeadFixture):
    def observations(self):
        initial = self.outcome(self.rotation("status"), "observe")
        return {"request": initial["request"], "answers": self.host.reads(initial["reads"], self.lead)}

    def change_listings(self, body, change):
        copy = deepcopy(body)
        for entry in copy["answers"]:
            if "threads" in entry["result"]:
                page = entry["result"]
                page["threads"] = [full_listing_row(row) for row in page["threads"]]
                page["projectId"] = self.project
                entry["result"] = change(page)
        return copy

    def step(self, plan, step):
        entry = next((item for item in plan["remaining"] if item["step"] == step), None)
        self.assertIsNotNone(entry, plan)
        return entry

    def former_pin(self, pinned, expected):
        self.start()
        self.rotate()
        self.advance(stop="ready")
        self.host.thread(LEAD)["pinned"] = pinned
        body = self.observations()
        for compact in (False, True):
            with self.subTest(compact=compact, pinned=pinned):
                given = self.change_listings(body, compact_page) if compact else body
                plan, _ = self.check_plan(observations=given)
                archive = self.step(plan, "archive")
                self.assertEqual(archive["code"], expected, plan)
                self.assertEqual(archive["hostCalls"], [call("unpin", LEAD)]
                                 if pinned else [])

    def test_an_unpinned_compact_lead_is_not_still_pinned(self):
        self.former_pin(False, "ready")

    def test_a_pinned_compact_lead_is_still_pinned(self):
        self.former_pin(True, "still_pinned")

    def test_a_conflicting_row_gives_no_pin_command(self):
        self.start()
        self.rotate()
        body = self.observations()
        for label, change in (("different", {"pinned": True}), ("invalid", {"pinned": "invalid"})):
            for reverse in (False, True):
                with self.subTest(label=label, reverse=reverse):
                    def duplicate(page):
                        rows = []
                        for row in page["threads"]:
                            if row["threadId"] != self.lead:
                                rows.append(row)
                            else:
                                bad = dict(row, **change)
                                rows.extend([bad, row] if reverse else [row, bad])
                        return dict(page, threads=rows)
                    plan, _ = self.check_plan(observations=self.change_listings(body, duplicate))
                    pin = self.step(plan, "pin")
                    self.assertEqual(pin.get("code"), "evidence_missing", plan)
                    self.assertIsNone(pin["command"])
                    self.assertEqual(pin["hostCalls"], [])


class StateReaders(MarkedFixture):
    def fixture(self, base):
        fixture = base()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def test_a_reduced_header_proves_no_state(self):
        self.coordinator()
        header = self.thread(LEAD_B)["thread"]
        answer = {"thread": reduced_header(header)}
        with self.subTest(reader="discovery"):
            self.cross("discover", *self.selection(), "--read", f"{LEAD_B}={self.saved(answer)}", expected=2)
        with self.subTest(reader="archive-check"):
            self.host.add(WORKER)
            before = self.host.read(WORKER)
            after = {"thread": reduced_header(before["thread"])}
            self.assert_calls(self.archive_check(before, after=after), reason="incomplete_evidence")
        with self.subTest(reader="archive-worker"):
            gid = self.bootstrap()
            self.cleaned(gid)
            read = {"thread": reduced_header(self.host.read(WORKER)["thread"])}
            self.assert_calls(self.archive(gid, read=read), reason="incomplete_evidence")
        lead = self.fixture(LeadFixture)
        lead.start()
        with self.subTest(reader="lead turn"):
            before = lead.snapshot()
            value = {"thread": reduced_header(lead.host.read(LEAD)["thread"])}
            result = lead.turn(evidence=json.dumps(value))
            self.assertEqual((result["recorded"], result["reason"]), (False, "evidence_unusable"))
            self.assertEqual(lead.snapshot(), before)
        with self.subTest(reader="patrol check"):
            lead.boot()
            lead.takeover("new-lead")
            lead.host.add("new-lead")
            request = lead.check(lead="new-lead")
            body = lead.reading(request)
            matches = [item for item in body["answers"] if "thread" in item["result"]]
            self.assertTrue(matches, request)
            for item in matches:
                item["result"]["thread"] = reduced_header(item["result"]["thread"])
            checked = lead.check(body, lead="new-lead")
            self.assertEqual(checked.get("action"), "wait", checked)
            self.assertNotIn("hostCall", checked)
        peer = self.fixture(ReleaseInputs)
        worktree, _, resource = peer.release_case()
        with self.subTest(reader="inquiry worker"):
            envelope = peer.envelope(resource=resource, event="reduced-worker")
            extra = peer.release_evidence(worktree, worker_read=reduced_header)
            args = peer.answer_args(envelope, extra=extra)
            reply = peer.result(peer.invoke(*args, at=peer.other), "reply")
            self.assertEqual(reply["status"], "declined", reply)
            self.assertEqual(reply["reply"]["reason"], "lifecycle_unproven", reply)
            self.assertIn("worker_unproven", [gate["code"] for gate in reply["reply"]["evidence"]["gates"]])
            self.assertTrue(Path(resource["id"]).is_file())
        with self.subTest(reader="inquiry active thread"):
            envelope = peer.envelope(resource=resource, event="reduced-active")
            other = peer.thread("active-neighbour", status="running", activeRunId="run-neighbour")
            extra = peer.release_evidence(worktree, others=[other])
            peer.change_read(extra, "active-neighbour", reduced_header)
            result = peer.answer("reply", envelope, status="declined", reason="lifecycle_unproven", extra=extra)
            self.assertIn("thread_unproven", [gate["code"] for gate in result["reply"]["evidence"]["gates"]])
            self.assertTrue(Path(resource["id"]).is_file())

    def test_contradictory_headers_are_refused(self):
        lead = self.fixture(LeadFixture)
        lead.start()
        source = lead.host.read(LEAD)
        for fields in ({"settled": False, "settledAt": STAMP}, {"archived": False, "archivedAt": STAMP}):
            with self.subTest(fields=fields):
                before = lead.snapshot()
                data = dict(source, thread=dict(source["thread"], **fields))
                result = lead.turn(evidence=json.dumps(data))
                self.assertEqual((result["recorded"], result["reason"]), (False, "evidence_unusable"))
                self.assertEqual(lead.snapshot(), before)
        with self.subTest(fields="legal unknown time"):
            data = dict(source, thread=dict(source["thread"], settled=True, settledAt=None))
            self.assertIs(lead.turn(evidence=json.dumps(data)).get("recorded"), True)
        lead.doCleanups()
        self.coordinator()
        for fields in ({"settled": False, "settledAt": STAMP}, {"archived": False, "archivedAt": STAMP}):
            with self.subTest(reader="discover", fields=fields):
                self.cross("discover", *self.selection(), *self.read(**fields), expected=2)
        result = self.cross("discover", *self.selection(), *self.read(settled=True, settledAt=None))
        self.assertEqual(result.get("outcome"), "none", result)

    def test_saved_pages_prove_idle_only_with_a_complete_header(self):
        for key, value in (("activeRunId", "omit"), ("pendingRequestCount", "omit"),
                           ("activeRunId", False), ("pendingRequestCount", False), (None, None)):
            with self.subTest(entry="complete", key=key, value=value):
                fixture = self.fixture(MarkedFixture)
                try:
                    gid, command, lease, pages = self.active_lease(fixture)
                    head = pages[0]["page"]["thread"]
                    if value == "omit":
                        del head[key]
                    elif key is not None:
                        head[key] = value
                    result = fixture.raw("t3-flow.py", "group", "complete", *fixture.owner(gid, command),
                                         "--no-send", "--worker-read", fixture.file(pages))
                    self.assertNotIn("Traceback", result.stderr)
                    live = [row["admissionId"] for row in fixture.inspect()["leases"]]
                    self.assertEqual(lease["admissionId"] in live, key is not None,
                                     f"complete with {key}={value!r} returned {result.stdout or result.stderr}")
                finally:
                    fixture.doCleanups()
        for key, busy, malformed in (("activeRunId", "active-run", False),
                                     ("pendingRequestCount", 1, False)):
            with self.subTest(entry="observe", key=key):
                fixture = self.fixture(MarkedFixture)
                try:
                    _, _, lease, pages = self.active_lease(fixture)
                    head = pages[0]["page"]["thread"]
                    head[key] = busy
                    result = fixture.observe(lease, pages=pages, idle=True)
                    self.assertNotEqual(result.get("outcome"), "released", result)
                    head[key] = malformed
                    result = fixture.observe(lease, pages=pages, idle=True)
                    self.assertNotEqual(result.get("outcome"), "released", result)
                    del head[key]
                    fixture.outcome(fixture.observe(lease, pages=pages, idle=True), "released")
                finally:
                    fixture.doCleanups()

    def active_lease(self, fixture):
        gid = fixture.source()
        launch, worktree, messages = fixture.bound(gid)
        fixture.outcome(fixture.observe(fixture.lease(launch), pages=fixture.pages(messages, worktree),
                                        idle=True), "released")
        command = fixture.choice(gid, launch)
        fixture.intent(gid, command)
        sent = fixture.outcome(fixture.worker("worker-send", gid, command), "ready")["hostCall"]["args"]["message"]
        messages.append(fixture.message(sent, ordinal=2, position=1))
        return gid, command, fixture.lease(command), fixture.pages(messages, worktree, size=1)
