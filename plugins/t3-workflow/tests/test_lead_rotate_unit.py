"""Unit tests of the lead's turn count, the handoff record, its evidence and the follow-up plan."""
from argparse import Namespace
from copy import deepcopy
import json
import time
import unittest
from unittest.mock import patch

from observation_support import ObservationFixture
from sidebar_support import DISPATCHER, LEAD, LOCAL, PROJECT, ROOT, SidebarFixture

from autonomous import patrol, session
from communication import group_store, groups, lead_evidence, lead_followup, lead_rotate, lead_turns
from sidebar import archive, observations

NEW, URL = "mcp:launch:new", "https://github.com/example/repo/pull/"
ACCEPT_RUN, OWN_RUN = f"run:thread:{NEW}:ordinal:1", f"run:thread:{NEW}:ordinal:2"


def record(**fields):
    made = {
        "version": 1, "state": "accepted", "fromLeadThreadId": LEAD, "fromLeadLink": "[old](link)", "period": 0,
        "groupId": "g-1", "targetRef": "refs/heads/main", "stream": "", "projectId": PROJECT, "environmentId": None,
        "launchClientRequestId": "request-1", "workspaceStrategy": {"type": "root"}, "summary": "Goal\n\nNext step",
        "watchedPullRequests": [{"url": URL + "1"}], "autonomous": None, "confirmedBy": "message-1",
        "preparePosition": 4, "nonce": "0" * 32, "issuedAt": "2026-12-29T09:00:00Z",
        "expiresAt": "2026-12-29T09:30:00Z", "handoffId": "lh-" + "a" * 32, "toLeadThreadId": NEW}
    return {**made, **fields}


def group(rotation=None, **fields):
    made = {"groupId": "g-1", "groupScopeId": "group-g-1", "status": "active", "targetRef": "refs/heads/main",
            "leadThreadId": NEW, "previousLeads": [{"threadId": LEAD}], "epoch": 1, "outbox": []}
    return {**made, **({"leadRotation": rotation} if rotation else {}), **fields}


def attempt(**fields):
    return {"issuedBy": NEW, "issuedRunId": OWN_RUN, "threadId": LEAD, "runCount": 3, "latestRunId": "r3",
            "activeRunId": None, "pendingRequestCount": 0, **fields}


def thread(name, **fields):
    return {"threadId": name, "status": "idle", "activeRunId": None, "pendingRequestCount": 0, "runCount": 3,
            "latestRunId": "r3", "archived": False, "settled": False, "worktreePath": None, **fields}


def row(name, **fields):
    return {"threadId": name, "projectId": PROJECT, "pinned": name == NEW, "status": "idle", "settled": False,
            "waitingForInput": False, "pendingBackgroundTasks": [], "group": None, **fields}


def link(number, **fields):
    return {"url": f"{URL}{number}", "state": "open", "watching": True, **fields}


class Refusals(ObservationFixture):
    def refused(self, code, call, *args, **kwargs):
        with self.assertRaises(ValueError) as caught:
            call(*args, **kwargs)
        self.assertIs(type(caught.exception), ValueError, "t3-flow shows only plain refusals")
        self.assertTrue(str(caught.exception).startswith(f"lead-rotate refused: {code}: "), caught.exception)


# ---- the turn count ----
class TurnCount(ObservationFixture):
    def advance(self, known, seen, *, limit=5, reset=False, **fields):
        return lead_turns._advance(group(leadRefreshThreshold=limit, **fields), known, seen, reset)

    def test_baseline_of_each_period(self):
        accepted = {"leadContinuity": {"acceptance": {"leadThreadId": NEW, "period": 1, "runId": ACCEPT_RUN}}}
        for name, fields, seen, baseline in (
                ("a first report counts its own run", {}, 9, 8),
                ("the accepting run is excluded", accepted, 1, 1),
                ("skipped reports are counted later", accepted, 9, 1),
                ("an acceptance of another period", {**accepted, "previousLeads": [{}, {}]}, 9, 8)):
            with self.subTest(name):
                data, _remind = self.advance(None, seen, **fields)
                self.assertEqual((data["baseline"], data["lastSeen"]), (baseline, seen))

    def test_reminder_once_for_each_threshold(self):
        known, answers = None, {}
        for seen in (10, 13, 14, 14, 13, 15, 19, 31, 32):
            known, answers[seen, len(answers)] = self.advance(known, seen)
        # The first report is turn 1, so runs 14, 19 and 31 reach 5, 10 and, past 15, 20 turns.
        self.assertEqual([seen for (seen, _index), remind in answers.items() if remind], [14, 19, 31])
        self.assertEqual(known["lastSeen"], 32)

    def test_reset_and_stale_sidecars(self):
        known, _remind = self.advance(None, 30)
        data, remind = self.advance({**known, "lastSeen": 60}, 60, reset=True)
        self.assertEqual((data["baseline"], data["lastSeen"], data["remindedAt"], remind), (60, 60, 0, False))
        for stale in ({**known, "period": 0}, {**known, "leadThreadId": LEAD}):
            self.assertEqual(self.advance(stale, 40)[0]["baseline"], 39)

    def test_threshold_values(self):
        for value, number in ((None, None), ("1", 1), ("20", 20), (7, 7)):
            self.assertEqual(lead_turns.parse_threshold(value), number)
        for value in ("0", "-1", "1.5", "", " 5", "٣", "true", True, False, 0, -3, 2.0, [1]):
            with self.subTest(value), self.assertRaises(ValueError):
                lead_turns.parse_threshold(value)
        for stored in (None, 0, True, "8", -1):
            self.assertEqual(lead_turns.threshold({"leadRefreshThreshold": stored}), 20)

    def test_own_run_needs_the_running_run_of_this_thread(self):
        good = {"thread": {"threadId": NEW, "activeRunId": OWN_RUN}}
        self.assertEqual(lead_turns.own_run(json.dumps(good), NEW), 2)
        for bad in ("", "[]", "{", "null", json.dumps(good).replace(OWN_RUN, "run-2"), '{"thread": null}',
                    json.dumps({"thread": {"threadId": NEW, "activeRunId": None}}),
                    json.dumps({"thread": {**good["thread"], "threadId": LEAD}})):
            with self.subTest(bad):
                self.assertIsNone(lead_turns.own_run(bad, NEW))


# ---- the handoff ----
class Handoff(Refusals):
    def summary(self, data):
        path = self.root / "summary"
        path.write_bytes(data)
        return lead_rotate._summary(path)

    def setUp(self):
        super().setUp()
        self.root = self.home

    def test_summary_bounds(self):
        self.assertEqual(self.summary("目标　第一\r\n\r\n下一步\n".encode()), "目标　第一\n\n下一步")
        self.assertEqual(len(self.summary(b"x" * 2048)), 2048)
        for name, data in (("empty", b""), ("blank", b" \n"), ("long", b"x" * 2049), ("encoding", b"\xff"),
                           ("escape", b"a\x1b[1m"), ("null", b"a\0"), ("return", b"a\rb"), ("tab", b"a\tb"),
                           ("separator", "a\u2028b".encode()), ("marker", b"fine\nT3_LEAD_HANDOFF_V1 lh-1"),
                           ("indented marker", b"  T3_WIP_WAKE_V1 x"), ("bind header", b"[t3-bind:lead:g:x:y]")):
            with self.subTest(name):
                self.refused("summary_invalid", self.summary, data)
        self.refused("summary_invalid", lead_rotate._summary, self.root / "missing")

    def test_confirmation_reference(self):
        self.assertEqual(lead_rotate._reference("x" * 512), "x" * 512)
        for bad in ("", "  ", "a\nb", "x" * 513, "a\x00"):
            self.refused("confirmation_invalid", lead_rotate._reference, bad)

    def test_canonical_pull_request_urls(self):
        for given, wanted in ((URL + "7", URL + "7"), (URL + "7/files?w=1#x", URL + "7"),
                              ("https://user:secret@GitHub.com/example/repo/pull/7", URL + "7"),
                              ("https://gitlab.example/a/b/c/-/merge_requests/3/diffs",
                               "https://gitlab.example/a/b/c/-/merge_requests/3"),
                              ("http://github.com/example/repo/pull/7", None), ("https://github.com/example", None),
                              (None, None), ("https://x y/a/b/pull/1", None)):
            with self.subTest(given):
                self.assertEqual(lead_evidence.canonical_url(given), wanted)

    def test_only_watched_open_pull_requests_up_to_the_limit(self):
        def read(rows):
            answers = lead_evidence.Answers([("list_thread_pull_requests", {"threadId": LEAD},
                                              {"pullRequests": rows, "nextCursor": None})])
            return lead_evidence.watched(answers, LEAD, 100)
        rows = [link(1), link(2, watching=False), link(3, state="merged"), link(4, state="draft")]
        self.assertEqual(read(rows), [URL + "1", URL + "4"])
        self.assertEqual(len(read([link(number) for number in range(1, 101)])), 100)
        self.refused("too_many_pull_requests", read, [link(number) for number in range(1, 102)])
        self.refused("evidence_invalid", read, [{"url": "x"}])

    def test_message(self):
        made = record(stream="v2")
        text = lead_rotate.message_of(made, made["handoffId"])
        lines = text.splitlines()
        self.assertEqual(lines[0], f"T3_LEAD_HANDOFF_V1 {made['handoffId']}")
        self.assertEqual(lines[-3:], ["> Goal", "> ", "> Next step"])
        for part in ("group lead-rotate accept", "g-1", LEAD, made["expiresAt"], "refs/heads/main (stream v2)"):
            self.assertIn(part, text)
        self.assertNotIn(str(ROOT), text)
        self.assertEqual(set(lead_rotate._launch_call(made)["args"]),
                         {"title", "message", "clientRequestId", "workspaceStrategy"})

    def test_token_covers_each_immutable_field(self):
        key, made = b"k" * 32, record()
        self.assertEqual(set(lead_rotate.IMMUTABLE), set(made) - {"state", "handoffId", "toLeadThreadId"})
        token = lead_rotate._token(key, made)
        self.assertRegex(token, r"^lh-[0-9a-f]{32}$")
        self.assertEqual(token, lead_rotate._token(key, {**made, "state": "pending", "reviewedThrough": 9}))
        self.assertNotEqual(token, lead_rotate._token(b"x" * 32, made))
        for name in lead_rotate.IMMUTABLE:
            with self.subTest(name):
                self.assertNotEqual(token, lead_rotate._token(key, {**made, name: "changed"}))
                self.assertNotEqual(token, lead_rotate._token(key, {k: v for k, v in made.items() if k != name}))


class Evidence(Refusals):
    def setUp(self):
        super().setUp()
        self.record = record(environmentId="env")
        self.message = lead_rotate.message_of(self.record, self.record["handoffId"])
        self.own = thread(NEW, activeRunId=ACCEPT_RUN, projectId=PROJECT, relationshipToParent=None,
                          link=f"[new](t3-thread://v2/env/{NEW})")
        self.first = {"position": 0, "type": "user_message", "visibility": "local", "sourceThreadId": NEW,
                      "createdBy": "agent", "creationSource": "mcp", "senderThreadId": LEAD,
                      "text": self.message, "textTruncated": False}

    def judge(self, *, own=(), first=(), current=NEW, args=None, listing=None, items=None):
        read = {"thread": {**self.own, **dict(own)}, "items": items if items is not None
                else [{**self.first, **dict(first)}]}
        answers = lead_evidence.Answers([
            ("t3_thread_list", listing or {}, {"currentThreadId": current, "threads": []}),
            ("t3_thread_read", {"threadId": NEW, "afterPosition": -1} if args is None else args, read)])
        with patch.object(lead_evidence.state, "git", return_value=f"worktree {self.home}\nHEAD x\n"):
            return lead_evidence.launched_thread(self.home, answers, self.record, NEW, self.message)

    def test_a_listing_with_an_invalid_page_is_incomplete(self):
        def listed(**page):
            return lead_evidence.Answers([("t3_thread_list", {"projectId": "p"}, {
                "projectId": "p", "threads": [], "nextCursor": None, **page})]).listed("p")
        self.assertEqual(listed(), ({}, True))
        for value in (1, ""):
            with self.subTest(value):
                self.assertEqual(listed(projectId=value), ({}, False))
                self.assertEqual(listed(projectId=value, threads=[{"threadId": LEAD}]), ({LEAD: None}, False))
        self.assertEqual(listed(threads=None), ({}, False))

    def test_a_listing_of_another_project_proves_no_thread(self):
        own = {"threadId": LEAD, "projectId": PROJECT}
        for name, page, rows, wanted in (
                ("same project", {"projectId": PROJECT}, [own], (True, True)),
                ("no project on the page", {}, [own], (True, True)),
                ("page of another project", {"projectId": "other"}, [{**own, "projectId": "other"}], (False, False)),
                ("row of another project", {}, [{**own, "projectId": "other"}], (False, False)),
                ("row without a project", {}, [{"threadId": LEAD}], (False, False)),
                ("empty page of another project", {"projectId": "other"}, [], (None, False))):
            with self.subTest(name):
                found, complete = lead_evidence.Answers([("t3_thread_list", {"projectId": PROJECT}, {
                    "threads": rows, "nextCursor": None, **page})]).listed(PROJECT)
                self.assertEqual((found[LEAD] is not None if rows else None, complete), wanted)

    def test_the_launched_thread_is_accepted(self):
        self.assertEqual(self.judge()["threadId"], NEW)
        self.assertEqual(self.judge(own={"worktreePath": str(self.home), "parentThreadId": LEAD})["threadId"], NEW)

    def test_each_foreign_fact_is_refused(self):
        for name, change in (
                ("caller", {"current": LEAD}), ("project", {"own": {"projectId": "other"}}),
                ("environment", {"own": {"link": f"[new](t3-thread://v2/other/{NEW})"}}),
                ("workspace", {"own": {"worktreePath": "/elsewhere"}}), ("sender", {"first": {"senderThreadId": "x"}}),
                ("a person", {"first": {"createdBy": "user"}}), ("source", {"first": {"creationSource": "web"}}),
                ("text", {"first": {"text": self.message + "\n> more"}})):
            with self.subTest(name):
                self.refused("thread_foreign", self.judge, **change)
        self.refused("thread_not_top_level", self.judge, own={"relationshipToParent": "subagent"})

    def test_the_launch_item_shows_its_source_in_both_forms(self):
        compact = {name: value for name, value in self.first.items()
                   if name not in ("visibility", "sourceThreadId", "textTruncated")}
        self.assertEqual(len(compact), len(self.first) - 3)
        for form, item in (("full", self.first), ("compact", compact)):
            with self.subTest(form):
                self.assertEqual(self.judge(items=[item])["threadId"], NEW)
            for name, change, code in (("foreign", {"sourceThreadId": LEAD}, "thread_foreign"),
                                       ("inherited", {"visibility": "inherited"}, "evidence_missing")):
                with self.subTest(form, change=name):
                    self.refused(code, self.judge, items=[{**item, **change}])
            for name, change in (("wrong visibility", {"visibility": None}), ("wrong source", {"sourceThreadId": 1}),
                                 ("wrong sender", {"senderThreadId": 1}), ("wrong author", {"createdBy": []})):
                with self.subTest(form, change=name):
                    self.refused("evidence_invalid", self.judge, items=[{**item, **change}])
            for change in ({"nextTextOffset": 9}, {"nextTextOffset": None}, {"textTruncated": None}):
                with self.subTest(form, change=change):
                    self.refused("evidence_missing", self.judge, items=[{**item, **change}])
        # The host sends the source with every full item, so a full one without it is damaged.
        for name in ("sourceThreadId", "visibility"):
            with self.subTest("deleted", field=name):
                self.refused("thread_foreign", self.judge, items=[
                    {field: value for field, value in self.first.items() if field != name}])

    def test_missing_and_malformed_answers(self):
        for name, change in (("cut", {"first": {"textTruncated": True}}), ("no message", {"items": []}),
                             ("wrong start", {"args": {"threadId": NEW}}), ("listing of a linked machine", {
                                 "listing": {"environmentId": "x"}})):
            with self.subTest(name):
                self.refused("evidence_missing", self.judge, **change)
        for name, change in (("no run", {"own": {"activeRunId": None}}), ("no link", {"own": {"link": None}})):
            with self.subTest(name):
                self.refused("evidence_invalid", self.judge, **change)
        for bad in (None, [], {"answers": {}}, {"answers": [{"tool": "x"}]}, {"answers": [{"tool": "x", "args": 1,
                                                                                           "result": 1}]}):
            self.refused("evidence_invalid", lead_evidence.answers_of, bad)

    def position(self, *pages, thread_id=LEAD):
        rows, before = [], None
        for page in pages:
            args = {"threadId": thread_id, **({"beforePosition": before} if before else {})}
            rows.append(("t3_thread_read", args, page))
            before = page.get("earlierPosition")
        return lead_evidence.first_position(lead_evidence.Answers(rows), thread_id, "run:ordinal:6")

    def test_start_of_the_preparing_run(self):
        def page(*items, newest=True, earlier=None):
            return {"thread": {"threadId": LEAD}, "hasMore": not newest, "earlierPosition": earlier, "items": [
                {"position": number, "type": kind, "runId": f"run:ordinal:{run}"} for number, kind, run in items]}
        late = page((7, "assistant_message", 5), (8, "assistant_message", 6), earlier=7)
        early = page((5, "user_message", 6), (6, "assistant_message", 5), newest=False, earlier=5)
        # The message was queued in run 5, whose later text follows it. The first text of run 6 is not its start.
        self.assertEqual(self.position(late, early), 5)
        self.refused("evidence_missing", self.position, late)
        self.refused("evidence_missing", self.position)
        self.refused("evidence_invalid", self.position, {**late, "hasMore": True}, early)
        self.refused("evidence_invalid", self.position, late, {**early, "items": late["items"]})


# ---- the patrol ----
class KeepsPause(ObservationFixture):
    def test_table(self):
        accepted = {"leadThreadId": NEW, "period": 1, "runId": ACCEPT_RUN, "pausedSessionId": "auto-1"}
        data = {"sessionId": "auto-1", "schedule": {"transfers": 0}}
        for name, wanted, change, transfers, rows in (
                ("open rotation of a paused session", True, {}, 0, 1), ("the schedule was seen", False, {}, 1, 1),
                ("an active session", False, {"pausedSessionId": None}, 0, 1),
                ("another session", False, {"pausedSessionId": "auto-2"}, 0, 1),
                ("another lead", False, {"leadThreadId": LEAD}, 0, 1),
                ("a plain takeover since", False, {}, 0, 2)):
            with self.subTest(name):
                current = group(previousLeads=[{"threadId": LEAD}] * rows,
                                leadContinuity={"acceptance": {**accepted, **change}})
                self.assertIs(session.keeps_pause(current, {**data, "schedule": {"transfers": transfers}}), wanted)
        for damaged in ({}, {"leadContinuity": None}, {"leadContinuity": {}}, {"leadContinuity": {"acceptance": 1}}):
            self.assertFalse(session.keeps_pause(group(**damaged), data))


# ---- the follow-up plan ----
class FollowUp(Refusals):
    def setUp(self):
        super().setUp()
        for target, value in ((session, {"enabled": None}), (lead_followup, {"role_of": None})):
            for name, answer in value.items():
                patcher = patch.object(target, name, return_value=answer)
                patcher.start()
                self.addCleanup(patcher.stop)
        self.group = group(record())
        self.threads = {LEAD: thread(LEAD), NEW: thread(NEW, activeRunId=OWN_RUN, status="running")}
        self.rows = {LEAD: row(LEAD), NEW: row(NEW)}
        self.links, self.items, self.tasks, self.extra = {LEAD: [], NEW: []}, [], [], []

    def answer(self, call):
        tool, args = call["tool"], call["args"]
        if tool == "t3_thread_read":
            found = self.threads.get(args["threadId"])
            return {"_tag": "OrchestratorMcpFailure", "code": "thread_not_found"} if found is None else {
                "thread": found, "items": self.items if args["threadId"] == LEAD else [], "recentRuns": [],
                "hasMore": False, "earlierPosition": None}
        return {"t3_thread_list": {"threads": list(self.rows.values()), "nextCursor": None},
                "list_thread_pull_requests": {"pullRequests": self.links.get(args.get("threadId")), "nextCursor": None},
                "list_scheduled_tasks": {"tasks": self.tasks}}[tool]

    def plan(self, lead=NEW):
        plan = lead_followup.Plan(self.home, Namespace(group="g-1", lead=lead), self.group)
        answers = [{**call, "result": self.answer(call)} for call in plan.reads()] + self.extra
        plan.use({"request": plan.answer()["request"], "answers": deepcopy(answers)})
        self.assertIsNotNone(plan.seen, plan.reasons)
        plan.judge()
        return plan

    def codes(self, **kwargs):
        return [(entry["step"], entry["code"]) for entry in self.plan(**kwargs).entries]

    def entry(self, step, **kwargs):
        return next(entry for entry in self.plan(**kwargs).entries if entry["step"] == step)

    def schedule(self, **fields):
        return {"scheduledTaskId": "s1", "title": f"Follow-up {record()['handoffId']}", "boundThreadId": NEW,
                "enabled": True, "nextRunAt": lead_evidence.iso(time.time() + 60), **fields}

    def test_steps_wait_for_the_ones_before(self):
        self.assertEqual(self.codes(), [("archive", "ready")])
        self.links[LEAD] = [link(1)]
        self.items = [{"position": 5, "type": "user_message", "runId": "r2", "text": "T3_WIP_WAKE_V1 " + "x" * 300}]
        self.threads[LEAD]["activeRunId"], self.rows[NEW]["pinned"] = "r3", False
        self.assertEqual(self.codes(), [("pin", "not_pinned"), ("wait", "lead_active"), ("archive", "blocked")])
        self.threads[LEAD]["activeRunId"] = None
        self.assertEqual(self.codes(), [("pin", "not_pinned"), ("messages", "messages_open"), ("archive", "blocked")])
        found = self.entry("messages")
        self.assertEqual((found["messages"][0]["marker"], len(found["messages"][0]["text"])), ("T3_WIP_WAKE_V1", 200))
        self.assertTrue(found["command"].endswith("--reviewed-through 5"), found["command"])
        self.group["leadRotation"]["reviewedThrough"] = 5
        self.assertEqual(self.codes()[1], ("watches", "continuation_missing"))

    def test_pull_request_rows(self):
        for name, old, new, wanted in (
                ("nothing watched", [link(1, watching=False)], [], None),
                ("merged", [link(1, state="merged")], [], None),
                ("moved", [link(1)], [link(1)], "watch_moved"),
                ("owed", [link(1)], [link(1, watching=False)], "watch_missing"),
                ("not linked", [link(1)], [], "watch_missing"),
                ("same after a tab", [link("1/files")], [link(1)], "watch_moved"),
                ("no old flag", [link(1, watching=None)], [], "watch_unreadable"),
                ("no new flag", [link(1)], [link(1, watching=None)], "watch_unreadable"),
                ("unknown state", [link(1, state=None)], [], "watch_unreadable"),
                ("bad row", [{"url": "x"}], [], "watch_unreadable"), ("no list", None, [], "watch_unreadable"),
                ("one gap stops all", [link(1), link(2, watching=None)], [link(1)], "watch_unreadable")):
            with self.subTest(name):
                self.links, self.tasks = {LEAD: old, NEW: new}, [self.schedule()]
                found = [entry for entry in self.plan().entries if entry["step"] == "watches"]
                self.assertEqual([entry["code"] for entry in found], [wanted] if wanted else [])
                tools = [call["tool"] for entry in found for call in entry["hostCalls"]]
                self.assertEqual(tools, {"watch_moved": ["unwatch_pull_request"], "watch_missing": [
                    *(["link_pull_request"] if not new else []), "watch_pull_request"]}.get(wanted, []))
                self.assertEqual([entry["endTurn"] for entry in found if entry["code"] == "watch_missing"],
                                 [True] if wanted == "watch_missing" else [])

    def test_continuation_needs_a_proven_task(self):
        self.links[LEAD] = [link(1)]
        past = lead_evidence.iso(time.time() - 5)
        for name, tasks, used, wanted in (
                ("none", [], 0, "continuation_missing"), ("proven", [self.schedule()], 3, "watch_missing"),
                ("host milliseconds", [self.schedule(nextRunAt="2999-01-01T00:00:00.000Z")], 0, "watch_missing"),
                ("it has run", [self.schedule(nextRunAt=past), self.schedule(nextRunAt=None)], 1,
                 "continuation_missing"),
                ("another handoff", [self.schedule(title="Other")], 0, "continuation_missing"),
                ("limit", [], 3, "continuation_limit"),
                ("policy", [self.schedule(blockedByPolicy=True)], 0, "continuation_blocked"),
                ("disabled", [self.schedule(enabled=False)], 0, "continuation_blocked"),
                ("another thread", [self.schedule(boundThreadId=LEAD)], 0, "continuation_blocked"),
                ("unreadable time", [self.schedule(nextRunAt="soon")], 0, "continuation_blocked"),
                ("unreadable list", None, 0, "continuation_blocked")):
            with self.subTest(name):
                self.tasks, self.group["leadRotation"]["continuations"] = tasks, used
                self.assertEqual(self.entry("watches")["code"], wanted)

    def test_a_missing_watch_tool_changes_nothing(self):
        self.links[LEAD], self.tasks = [link(1)], [self.schedule()]
        self.extra = [{"tool": "watch_pull_request", "args": {},
                       "result": {"_tag": "OrchestratorMcpFailure", "code": "x"}}]
        found = self.entry("watches")
        self.assertEqual((found["code"], found["hostCalls"]), ("watch_unavailable", []))

    def test_archive_states(self):
        for name, state, listed, wanted in (
                ("ready", {}, {}, "ready"), ("pinned", {}, {"pinned": True}, "still_pinned"),
                ("background task", {}, {"pendingBackgroundTasks": [{}]}, "busy"),
                ("waiting", {}, {"waitingForInput": True}, "busy"),
                ("no count", {"runCount": None}, {}, "evidence_missing"),
                ("no flag", {}, {"waitingForInput": None}, "evidence_missing"),
                ("another project", {}, {"projectId": "other"}, "evidence_missing")):
            with self.subTest(name):
                self.threads[LEAD], self.rows[LEAD] = thread(LEAD, **state), row(LEAD, **listed)
                self.assertEqual(self.codes(), [("archive", wanted)])
        del self.rows[LEAD]
        self.assertEqual(self.codes(), [("archive", "evidence_missing")])
        self.rows[LEAD] = row(LEAD)
        self.threads[LEAD] = thread(LEAD)
        with patch.object(lead_followup, "role_of", return_value="lead"):
            self.assertEqual(self.codes(), [("archive", "role_conflict")])

    def test_a_listing_without_one_row_for_the_lead_gives_no_pin_command(self):
        good, other = row(NEW, pinned=False), row(NEW, pinned=True)
        for name, rows in (("two rows", [good, other]), ("two rows, turned", [other, good]),
                           ("invalid", [{**good, "pinned": "no"}]), ("invalid first", [{**good, "pinned": "no"}, good]),
                           ("invalid last", [good, {**good, "pinned": "no"}])):
            with self.subTest(name):
                self.rows = dict(enumerate([row(LEAD), *rows]))
                found = self.entry("pin")
                self.assertEqual((found["code"], found["command"], found["hostCalls"]), ("evidence_missing", None, []))

    def test_archive_attempts(self):
        success = {"tool": "t3_thread_organize", "args": {"action": "archive", "threadId": LEAD},
                   "result": {"ok": True}}
        refused = {**success, "result": {"_tag": "OrchestratorMcpFailure", "code": "x"}}
        later = {"archived": True, "runCount": 4}
        for name, state, stored, extra, wanted in (
                ("archived by the user", {"archived": True}, None, [], None),
                ("no difference", {"archived": True}, attempt(), [], None),
                ("own answer", later, attempt(), [success], "unarchive"), ("no answer", later, attempt(), [], "ask"),
                ("refused call", later, attempt(), [refused], "ask"),
                ("answer of an earlier run", later, attempt(issuedRunId=ACCEPT_RUN), [success], "ask"),
                ("own run, call never made", {}, attempt(), [], "ready"),
                ("ended run", {}, attempt(issuedRunId=ACCEPT_RUN), [], "ready"),
                ("restored thread", {"runCount": 4}, attempt(issuedRunId=ACCEPT_RUN), [], "ready"),
                ("running issuer", {}, attempt(issuedBy="other", issuedRunId="r9"), [], "attempt_outstanding")):
            with self.subTest(name):
                self.threads[LEAD], self.extra = thread(LEAD, **state), extra
                self.threads["other"] = thread("other", activeRunId="r9")
                self.group["leadContinuity"] = {"archiveAttempt": stored} if stored else {}
                found = self.plan()
                shown = [("unarchive" if entry["hostCalls"] else "ask") if entry["code"] == "message_during_archive"
                         else entry["code"] for entry in found.entries]
                self.assertEqual(shown, [wanted] if wanted else [])
                self.assertEqual([note["code"] for note in found.notes],
                                 ["archived_without_check"] if name == "archived by the user" else [])

    def test_attempts_outlive_the_handoff(self):
        self.threads["old"] = thread("old", archived=True, runCount=4)
        self.group["leadContinuity"] = {"archiveAttempt": attempt(threadId="old")}
        self.assertIn(("earlier_archive", "message_during_archive"), self.codes())
        for state in ("pending", "cancelled", "finished"):
            self.group["leadRotation"]["state"] = state
            self.assertEqual(self.codes(), [("earlier_archive", "message_during_archive")])
        del self.group["leadRotation"]
        self.assertEqual(self.codes(), [("earlier_archive", "message_during_archive")])

    def test_a_takeover_during_the_archive(self):
        self.group.update(leadThreadId=LEAD, previousLeads=[{"threadId": LEAD}, {"threadId": NEW}],
                          leadContinuity={"archiveAttempt": attempt()})
        self.threads[LEAD]["archived"] = True
        found = self.entry("lead_archived")
        self.assertTrue(found["ask"])
        self.extra = [{"tool": "t3_thread_organize", "args": {"action": "archive", "threadId": LEAD}, "result": {}}]
        self.assertEqual(self.entry("lead_archived")["hostCalls"], [
            {"tool": "t3_thread_organize", "args": {"action": "unarchive", "threadId": LEAD}}])
        # The returned lead follows up the thread that it displaced, and never archives itself.
        self.threads[LEAD]["archived"], self.rows[LEAD]["pinned"] = False, True
        self.threads[NEW], self.threads[LEAD]["activeRunId"] = thread(NEW), "r3"
        plan = self.plan(lead=LEAD)
        self.assertEqual((plan.entries, [note["id"] for note in plan.notes]), ([], [NEW]))

    def test_request_of_the_file(self):
        plan = lead_followup.Plan(self.home, Namespace(group="g-1", lead=NEW), self.group)
        request = plan.answer()["request"]
        for change, code in (({"operationId": "lh-other"}, "handoff_replaced"),
                             ({"issuedAt": lead_evidence.iso(time.time() - 601)}, "observation_expired"),
                             ({"issuedAt": lead_evidence.iso(time.time() + 60)}, "observation_expired")):
            self.assertEqual(lead_evidence.observation({"request": {**request, **change}, "answers": []},
                                                       request["operationId"])[1], code)
        plan.use({"request": request, "answers": []})
        self.assertEqual({found["code"] for found in plan.reasons}, {"evidence_missing"})
        self.assertEqual(plan.answer()["action"], "observe")
        self.refused("evidence_invalid", lead_evidence.observation, {"answers": []}, None)


class Busy(ObservationFixture):
    def test_a_watch_is_no_turn(self):
        """The shape of the real host: a finished thread with a watched pull request stays `waiting`."""
        watch = {"taskId": "pull-request-watch:github.com/example/patrol#1", "kind": "monitor", "awaited": True}
        idle = {"activeRunId": None, "pendingRequestCount": 0, "status": "waiting"}
        for fields, busy in (({"pendingBackgroundTasks": [watch]}, False),
                             ({"pendingBackgroundTasks": [watch], "activeRunId": "r1"}, True),
                             ({"pendingBackgroundTasks": [watch], "pendingRequestCount": 1}, True),
                             ({"pendingBackgroundTasks": [watch], "status": "queued"}, True),
                             ({"pendingBackgroundTasks": [watch, {"taskId": "shell:1"}]}, True),
                             ({"pendingBackgroundTasks": ["pull-request-watch:"]}, True),
                             ({"pendingBackgroundTasks": []}, True), ({}, True), ({"status": "completed"}, False)):
            with self.subTest(fields=fields):
                self.assertIs(lead_evidence.is_busy({**idle, **fields}), busy)


class RotatedGroup(SidebarFixture):
    def setUp(self):
        super().setUp()
        self.gid = self.bootstrap(dispatcher=None)
        self.path = group_store.group_path(self.repo, "refs/heads/main")

    def edit(self, **fields):
        self.path.write_text(json.dumps({**json.loads(self.path.read_text()), **fields}))


class FormerLeadOfThePatrol(RotatedGroup):
    WATCH = {"taskId": "pull-request-watch:github.com/example/patrol#1"}

    def setUp(self):
        super().setUp()
        slot = ("--group", self.gid, "--target-ref", "refs/heads/main")
        shell = ["bash", ROOT / "scripts/t3-autonomous-state.sh"]
        self.run_process([*shell, "enable", *slot], self.repo)
        session_path, _lock = group_store.autonomous_group_paths(self.repo, self.gid, "refs/heads/main")
        sid = json.loads(session_path.read_text())["sessionId"]
        self.run_process([*shell, "bind-schedule", "--session", sid, "--scheduled-task-id", "s1"], self.repo)
        self.command = ["patrol-check", *slot, "--session", sid, "--lead"]

    def check(self, lead=NEW, **fields):
        """The answer to a former lead in this state, while the schedule is still bound to it."""
        command = [*self.command, lead]
        request = patrol.run(command, self.repo)["request"]
        state = thread(LEAD, **{"status": "waiting", "pendingBackgroundTasks": [self.WATCH], **fields})
        answers = [{"tool": "t3_thread_read", "args": {"threadId": LEAD}, "result": {"thread": state}},
                   {"tool": "t3_thread_read", "args": {"threadId": NEW}, "result": {"thread": thread(NEW)}},
                   {"tool": "list_scheduled_tasks", "args": {"scheduledTaskId": "s1"}, "result": {"tasks": [
                       {"scheduledTaskId": "s1", "enabled": True, "boundThreadId": LEAD, "title": "Patrol"}]}}]
        found = patrol.run([*command, "--file", str(self.file({"request": request, "answers": answers}))], self.repo)
        return found["action"], [(row["code"], row["id"]) for row in found["reasons"]]

    def test_only_a_confirmed_rotation_lets_a_watch_pass(self):
        blocked, passes = ("wait", [("lead_active", LEAD)]), ("takeover", [])
        self.bootstrap(lead=NEW, dispatcher=None, extra=["--takeover"])
        # A plain takeover waits for the watch, as before.
        self.assertEqual(self.check(), blocked)
        self.assertEqual(self.check(status="idle", pendingBackgroundTasks=[]), passes)
        self.edit(leadContinuity={"identityRequired": True, "acceptance": {
            "leadThreadId": NEW, "period": 1, "runId": ACCEPT_RUN, "pausedSessionId": None}})
        self.assertEqual(self.check(), passes)
        for name, fields in (("a run", {"activeRunId": "r4"}), ("a request", {"pendingRequestCount": 1}),
                             ("another task", {"pendingBackgroundTasks": [self.WATCH, {"taskId": "shell:1"}]}),
                             ("no task", {"pendingBackgroundTasks": []}), ("a queued turn", {"status": "queued"})):
            with self.subTest(name):
                self.assertEqual(self.check(**fields), blocked)
        # A plain takeover after the rotation begins another ownership period.
        self.bootstrap(lead="third", dispatcher=None, extra=["--takeover"])
        self.assertEqual(self.check(lead="third"), blocked)


class LeadOfABind(RotatedGroup):
    def bind_as(self, dispatcher=DISPATCHER, **options):
        return groups.bind_dispatcher(self.repo, group_id=self.gid, dispatcher_thread=dispatcher, **options)

    def refused(self, text, *args, **options):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, text):
            self.bind_as(*args, **options)
        self.assertEqual(self.path.read_bytes(), before)

    def test_each_form_needs_the_live_lead_after_a_rotation(self):
        rotation = {"rotate": True, "old_dispatcher_dead_evidence": "the thread is gone"}
        steps = ((DISPATCHER, {}), (DISPATCHER, {"dispatcher_link": "[d](link)"}), ("dispatcher-2", rotation))
        for name, options in steps:
            with self.subTest(name, options=options):
                self.edit(leadContinuity={})
                self.refused("bind-dispatcher --lead does not match", name, lead_thread="other", **options)
                self.edit(leadContinuity={"identityRequired": True})
                for lead in ("other", ""):
                    self.refused("bind-dispatcher --lead does not match", name, lead_thread=lead, **options)
                self.refused("so bind-dispatcher needs --lead", name, **options)
                self.assertTrue(self.bind_as(name, lead_thread=LEAD, **options)["bound"])

    def test_a_group_without_a_rotation_needs_no_lead(self):
        self.assertTrue(self.bind_as()["bound"])
        self.assertTrue(self.bind_as("dispatcher-2", rotate=True, old_dispatcher_dead_evidence="gone")["rotated"])

    def test_the_command_passes_the_option(self):
        self.edit(leadContinuity={"identityRequired": True})
        command = ["python3", "-B", ROOT / "scripts/t3-flow.py", "group", "bind-dispatcher", "--group", self.gid,
                   "--dispatcher", DISPATCHER]
        before = self.path.read_bytes()
        for lead in ((), ("--lead", "other")):
            self.run_process([*command, *lead], self.repo, expected=1)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(json.loads(self.run_process([*command, "--lead", LEAD], self.repo))["bound"])


class ArchivePredicate(ObservationFixture):
    def test_a_former_lead_need_not_be_settled(self):
        listed = observations.parse_row(row(LEAD))
        for state, wanted in (({}, []), ({"settled": True}, []), ({"activeRunId": "r4"}, ["busy"]),
                              ({"pendingRequestCount": 1}, ["busy"]), ({"status": "waiting"}, ["busy"]),
                              ({"archived": True}, ["already_archived"]), ({"runCount": None}, ["incomplete_evidence"]),
                              ({"threadId": NEW}, ["thread_mismatch"])):
            with self.subTest(state):
                self.assertEqual(archive.lead_failures(thread(LEAD, **state), listed), wanted)
        # The rule for a Worker is unchanged.
        self.assertEqual(archive.state_failures(thread(LEAD), (LOCAL, LEAD), None, None), ["not_settled"])


# ---- the shell helper ----
class LiveLead(SidebarFixture):
    WRITERS = {"bind-schedule": ("--scheduled-task-id", "s1"), "queue-pending": ("--json", "{}"),
               "record-decision": ("--json", "{}"), "record-patrol": ("--json", "{}"), "disable": ()}

    def setUp(self):
        super().setUp()
        self.gid = self.bootstrap()
        self.path, _lock = group_store.autonomous_group_paths(self.repo, self.gid, "refs/heads/main")
        self.slot = ("--group", self.gid, "--target-ref", "refs/heads/main")

    def auto(self, name, *args, expected=0):
        return self.run_process(["bash", ROOT / "scripts/t3-autonomous-state.sh", name, *args], self.repo,
                                expected=expected)

    def rotate(self):
        path = group_store.group_path(self.repo, "refs/heads/main")
        path.write_text(json.dumps({**json.loads(path.read_text()), "leadContinuity": {"identityRequired": True}}))

    def test_every_writer_of_a_rotated_group(self):
        self.auto("enable", *self.slot, "--lead", "other", expected=2)
        self.assertFalse(self.path.exists())
        self.auto("enable", *self.slot)
        self.rotate()
        before, sid = self.path.read_bytes(), json.loads(self.path.read_text())["sessionId"]
        for select in (self.slot, ()):
            for lead in ((), ("--lead", "other"), ("--lead", "")):
                self.auto("enable", *self.slot, *lead, expected=2)
                for name, args in self.WRITERS.items():
                    with self.subTest(name, select=select, lead=lead):
                        self.assertEqual(self.auto(name, *select, "--session", sid, *args, *lead, expected=2), "")
        self.assertEqual(self.path.read_bytes(), before)
        self.auto("bind-schedule", "--session", sid, "--scheduled-task-id", "s1", "--lead", LEAD)
        self.auto("disable", *self.slot, "--session", sid, "--lead", LEAD, "--schedule-cleanup-status", "deleted")

    def test_a_standalone_session_takes_no_lead(self):
        self.auto("enable", "--lead", LEAD, expected=2)
        self.auto("enable")
        self.auto("disable", "--lead", LEAD, expected=2)
        self.auto("disable")


if __name__ == "__main__":
    unittest.main()
