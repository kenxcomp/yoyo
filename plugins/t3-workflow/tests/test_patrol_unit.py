"""Boundaries of the idle pause: the validator, the digest, the check table, message IDs, ownership and blockers."""
import json
import os
import re
import time
from unittest.mock import patch

import patrol_support
from sidebar_support import DISPATCHER, LEAD, ROOT, TASK, SidebarFixture

from autonomous import hints, idle, patrol, pr_evidence, session
from autonomous_audit import archive, view
from communication import group_store, reconcile
from communication.contracts import validate
from retirement import evidence as retirement_evidence, preflight

OWN = "https://github.com/acme/app/pull/{}"
OTHER = "https://github.com/acme/other/pull/{}"
SHA = "a" * 64


def answer(tool, args, result):
    return {"tool": tool, "args": args, "result": result}


def page(*rows, cursor=None, truncated=False):
    return {"pullRequests": list(rows), "nextCursor": cursor, "truncated": truncated}


def row(url, state="open", branch="feat/x"):
    return {"url": url, "state": state, "headBranch": branch}


def moment(offset=0):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + offset))


def observation(*answers, snapshot=SHA, offset=0):
    return pr_evidence.Observation({"answers": list(answers), "request": {
        "purpose": "check", "issuedAt": moment(offset), "snapshot": snapshot, "operationId": None}})


class PatrolFixture(SidebarFixture):
    """A grouped session with a bound schedule. The checks run in this process, everything else through the CLI."""

    def setUp(self):
        super().setUp()
        self.gid = self.bootstrap()
        self.identity = ["--group", self.gid, "--target-ref", "refs/heads/main"]
        out = self.shell("enable", *self.identity, "--coordinator", LEAD)
        self.sid = re.search(r"^SESSION_ID=(.+)$", out, re.M)[1]
        self.shell("bind-schedule", *self.identity, "--session", self.sid, "--scheduled-task-id", "patrol")
        self.path = group_store.autonomous_group_paths(self.repo, self.gid, "refs/heads/main")[0]
        self.schedule = {"scheduledTaskId": "patrol", "enabled": True, "boundThreadId": LEAD,
                         "title": f"Patrol ({self.sid})", "nextRunAt": None}

    def shell(self, *args, expected=0):
        return self.run_process(["bash", ROOT / "scripts/t3-autonomous-state.sh", *args], self.repo, expected=expected)

    def data(self):
        return json.loads(self.path.read_text())

    def edit(self, **changes):
        data = self.data()
        data.update(changes)
        self.path.write_text(json.dumps({key: value for key, value in data.items() if value is not None}))

    def group(self):
        return group_store.find_group(self.repo, group_id=self.gid)

    def take_over(self, lead):
        self.bootstrap(lead=lead, dispatcher=None, extra=["--takeover"])

    def command(self, name, *extra, lead=LEAD):
        return patrol.run([name, *self.identity, "--session", self.sid, "--lead", lead, *extra], self.repo)

    def check(self, last=None, *answers, lead=LEAD):
        extra = ["--file", str(self.file({"request": last["request"], "answers": list(answers)}))] if last else []
        return self.command("patrol-check", *extra, lead=lead)

    def state(self, **changes):
        return answer("list_scheduled_tasks", {"scheduledTaskId": "patrol"}, {"tasks": [{**self.schedule, **changes}]})

    def updated(self, **changes):
        return answer("schedule_task", {"scheduledTaskId": "patrol"}, {**self.schedule, **changes})

    def pull_requests(self, last, *rows):
        """Empty answers to every pull request read, except for the rows of the repository list."""
        return [answer(call["tool"], call["args"], page(*(rows if call["tool"] == "pull_request_list" else ())))
                for call in last["reads"] if call["tool"] in pr_evidence.READS]

    def pause(self):
        first = self.check()
        found = self.check(first, self.state(), *self.pull_requests(first))
        self.assertEqual(found["action"], "pause", found)
        return found

    def assert_unchanged(self, run):
        before = self.path.read_bytes()
        found = run()
        self.assertEqual(self.path.read_bytes(), before)
        return found


class Validator(SidebarFixture):
    def judge(self, *answers, urls=(), branches=(), threads=(), merged=(), **request):
        sources = pr_evidence.Sources()
        sources.repository = ("github.com", "acme/app")
        for url in urls:
            sources.add_url(url)
        for thread in threads:
            sources.add_thread(thread)
        sources.branches |= set(branches)
        sources.merged |= {pr_evidence.identity(url) for url in merged}
        return pr_evidence.evaluate(sources, observation(*answers, **request), SHA)

    def listed(self, result, cursor=None):
        return answer("pull_request_list", {**pr_evidence.PAGE, **({"cursor": cursor} if cursor else {})}, result)

    def linked(self, result, thread="t"):
        return answer("list_thread_pull_requests", {"threadId": thread}, result)

    def test_only_a_complete_chain_of_pages_counts(self):
        full = [self.listed(page(row(OWN.format(1)), cursor="b")), self.listed(page(row(OWN.format(2))), "b")]
        self.assertEqual(self.judge(*full, urls=[OWN.format(2)]).urls, [OWN.format(2)])
        self.assertEqual(self.judge(*full).count, 0)
        for name, answers in {
            "no list": [], "missing page": full[:1], "missing first page": full[1:],
            "cut off": [self.listed(page(truncated=True))],
            "cycle": [self.listed(page(cursor="b")), self.listed(page(cursor="b"), "b")],
            "error": [self.listed({"_tag": "OrchestratorMcpFailure", "code": "unavailable"})],
            "no cursor field": [self.listed({"pullRequests": [], "truncated": False})],
            "no rows": [self.listed({"nextCursor": None, "truncated": False})],
            "row without a state": [self.listed(page({"url": OWN.format(1), "headBranch": "x"}))],
            "unknown state": [self.listed(page(row(OWN.format(1), state="queued")))],
        }.items():
            with self.subTest(name):
                self.assertIsNone(self.judge(*answers).count)

    def test_each_selector_finds_its_row(self):
        listing = self.listed(page(row(OWN.format(1), "draft", "feat/task")))
        self.assertEqual(self.judge(listing, branches=["feat/task"]).count, 1)
        self.assertEqual(self.judge(listing, urls=[OWN.format(1) + "/files"]).count, 1)
        self.assertEqual(self.judge(listing, self.linked(page(row(OWN.format(1)))), threads=["t"]).count, 1)
        self.assertEqual(self.judge(listing, branches=["feat/other"], urls=[OWN.format(2)]).count, 0)

    def test_a_pull_request_elsewhere_needs_its_own_read(self):
        listing, url = self.listed(page()), OTHER.format(7)
        call = {"tool": "pull_request_read", "args": {"repository": "acme/other", "number": 7}}
        missing = self.judge(listing, self.linked(page(row(url))), threads=["t"])
        self.assertEqual((missing.count, missing.further), (None, [call]))
        for state, count in (("open", 1), ("merged", 0), ("odd", None)):
            read = answer(call["tool"], call["args"], {"url": url, "state": state})
            self.assertEqual(self.judge(listing, read, urls=[url]).count, count, state)
        self.assertEqual(self.judge(listing, urls=[url], merged=[url]).count, 0)

    def test_a_deleted_thread_is_an_answer_and_another_error_is_none(self):
        for code, count in (("thread_not_found", 0), ("forbidden", None)):
            failed = self.linked({"_tag": "OrchestratorMcpFailure", "code": code})
            self.assertEqual(self.judge(self.listed(page()), failed, threads=["t"]).count, count, code)
        self.assertIsNone(self.judge(self.listed(page()), threads=["t"]).count)
        self.assertIsNone(self.judge(self.listed(page()), snapshot="b" * 64).count)

    def test_the_last_schedule_answer_decides(self):
        paused, gone = {"scheduledTaskId": "s", "enabled": False, "boundThreadId": "t", "title": "x"}, {"tasks": []}
        listed = lambda result, **args: answer("list_scheduled_tasks", args, result)
        failure = {"_tag": "OrchestratorMcpFailure", "code": "task_not_found"}
        for answers, kind in (
            ([], None), ([listed(gone)], None), ([answer("delete_scheduled_task", {"scheduledTaskId": "s"}, {})], None),
            ([listed(gone, scheduledTaskId="s")], "absent"), ([answer("schedule_task", {"scheduledTaskId": "s"}, failure)], "absent"),
            ([answer("schedule_task", {}, failure)], "error"), ([answer("schedule_task", {}, paused)], "found"),
            ([answer("schedule_task", {"scheduledTaskId": "other"}, paused)], "error"),
            ([answer("schedule_task", {}, {**paused, "enabled": "yes"})], "error"),
            ([answer("schedule_task", {}, paused), listed(gone, scheduledTaskId="s")], "absent"),
        ):
            self.assertEqual((observation(*answers).schedule() or [None])[0], kind, answers)

    def test_a_malformed_file_is_refused(self):
        good = {"request": {"purpose": "check", "issuedAt": moment(), "snapshot": None, "operationId": None}, "answers": []}
        pr_evidence.Observation(good)
        for change in ({"answers": {}}, {"answers": [{"tool": "x", "args": {}}]}, {"extra": 1}, {"request": {}},
                       {"request": {**good["request"], "purpose": "pause"}},
                       {"request": {**good["request"], "issuedAt": "yesterday"}},
                       {"request": {**good["request"], "snapshot": "x"}}):
            with self.assertRaises(ValueError, msg=change):
                pr_evidence.Observation({**good, **change})


class Snapshot(PatrolFixture):
    def scan(self):
        return idle.scan(self.repo, self.group(), self.data())

    def test_the_digest_follows_the_work_and_not_the_operation(self):
        before = self.scan()
        self.assertFalse(before.is_work)
        self.edit(patrolOperation={"id": "op", "kind": "pause", "issuedAt": moment(), "transfers": 0}, updatedAt="x")
        self.assertEqual(self.scan().digest, before.digest)
        self.edit(pendingDecisions=[{"id": "PD-001", "status": "resolved"}])
        self.assertEqual(self.scan().digest, before.digest)
        self.edit(pendingDecisions=[{"id": "PD-001", "status": "pending"}])
        after = self.scan()
        self.assertEqual((after.items["openDecisions"], after.sources), (["PD-001"], None))
        self.assertNotEqual(after.digest, before.digest)

    def test_a_published_url_in_a_worktree_changes_the_digest(self):
        self.launch_record(self.gid, status="completed")
        for outbox in self.scan().items["pendingDeliveries"]:
            self.flow("group", "pending-deliveries", "--group", self.gid, "--ack", outbox, "--no-send")
        self.run_process(["git", "worktree", "add", "-q", "-b", "feat/task", self.worktree], self.repo)
        before = self.scan()
        self.assertFalse(before.is_work, (before.items, before.reasons))
        path = self.run_process(["git", "rev-parse", "--git-path", "t3-workflow-state.json"], self.worktree).strip()
        (self.worktree / path).write_text(json.dumps({"taskBranch": "feat/task", "crState": {"prUrl": OWN.format(3)}}))
        after = self.scan()
        self.assertEqual(list(after.sources.urls.values()), [OWN.format(3)])
        self.assertIn("feat/task", after.sources.branches)
        self.assertNotEqual(after.digest, before.digest)
        (self.worktree / path).write_text("{")
        damaged = self.scan()
        self.assertEqual([found["code"] for found in damaged.reasons], ["worktree_unreadable"])
        self.assertNotIn(damaged.digest, (before.digest, after.digest))

    def test_a_damaged_flow_is_unknown(self):
        path = self.launch_v2_record(self.gid)
        self.assertEqual(self.scan().items["openTasks"], [TASK])
        path.write_text("{")
        found = self.scan()
        self.assertIsNone(found.counts["openTasks"])
        self.assertEqual(found.reasons[0], session.reason("flow_unreadable", "openTasks", TASK))

    def test_only_a_rejected_launch_may_lack_its_flow_record(self):
        self.submit(self.gid, "launch", "task.launch", transportMode="local-v2", payload=self.launch_payload())
        self.claim(self.gid, "launch")
        self.flow("group", "complete", "--group", self.gid, "--command", "launch", "--dispatcher", DISPATCHER,
                  "--epoch", 1, "--status", "rejected", "--no-send")
        self.assertEqual((self.scan().counts["openTasks"], self.scan().reasons), (0, []))
        group = self.group()
        group["tasks"][TASK]["status"] = "completed"
        found = idle.scan(self.repo, group, self.data())
        self.assertIsNone(found.counts["openTasks"])
        self.assertEqual(found.reasons, [session.reason("flow_unreadable", "openTasks", TASK)])


class PullRequestRecords(PatrolFixture):
    """Links with an old state, and local records that no longer name their pull request."""

    def answers(self, last, *linked, listed=()):
        return [self.state(), *(answer(call["tool"], call["args"], page(*(
            listed if call["tool"] == "pull_request_list" else linked)))
            for call in last["reads"] if call["tool"] in pr_evidence.READS)]

    def damage(self, **fields):
        """A finished task with a delivered milestone that carries these fields."""
        group = self.group()
        group["tasks"]["old"] = {"taskId": "old", "transportMode": "remote-legacy", "status": "settled"}
        group.setdefault("notifications", {})["old"] = {"taskId": "old", **fields}
        group_store.group_path(self.repo, "refs/heads/main").write_text(json.dumps(group))

    def merge_command(self, url):
        self.submit(self.gid, "merge", "pr.merge", prUrl=url, expectedHeadSha="a" * 40)
        group = self.group()
        group["commands"]["merge"].update(status="completed", reconciledMergedAt=moment())
        for item in group["outbox"]:
            item["acked"] = True
        group_store.group_path(self.repo, "refs/heads/main").write_text(json.dumps(group))
        return group_store.command_file_path(self.repo, self.gid, "merge")

    def test_a_reopened_pull_request_is_found_behind_an_old_link(self):
        first = self.check()
        for state in ("closed", "merged", None):
            link, shown = row(OWN.format(1), state, "elsewhere"), row(OWN.format(1), "open", "elsewhere")
            found = self.check(first, *self.answers(first, link, listed=[shown]))
            self.assertEqual((found["action"], found["items"]), ("busy", {"openPullRequests": [OWN.format(1)]}))

    def test_a_link_to_another_repository_needs_a_read_whatever_its_state(self):
        first, url = self.check(), OTHER.format(7)
        read = {"tool": "pull_request_read", "args": {"repository": "acme/other", "number": 7}}
        reopened = answer(read["tool"], read["args"], row(url))
        for state in ("closed", "merged", None):
            with self.subTest(state):
                found = self.check(first, *self.answers(first, row(url, state)))
                self.assertEqual((found["action"], found["reads"][-1]), ("observe", read))
                found = self.check(found, *self.answers(first, row(url, state)), reopened)
                self.assertEqual((found["action"], found["items"]), ("busy", {"openPullRequests": [url]}))

    def test_a_damaged_source_keeps_an_enabled_schedule_running(self):
        path = self.merge_command(OWN.format(1))
        for name, damage, subject in (
            ("frozen merge", lambda: path.write_text("{}"), "merge"),
            ("malformed URL", lambda: self.damage(prUrl="broken"), "broken"),
        ):
            record, frozen = group_store.group_path(self.repo, "refs/heads/main").read_bytes(), path.read_bytes()
            with self.subTest(name):
                damage()
                first = self.check()
                self.assertEqual([call["tool"] for call in first["reads"]], ["list_scheduled_tasks"])
                found = self.check(first, self.state())
                self.assertEqual((found["action"], found["counts"]["openPullRequests"]), ("busy", None))
                self.assertEqual(found["reasons"], [session.reason("record_unreadable", "openPullRequests", subject)])
            path.write_bytes(frozen)
            group_store.group_path(self.repo, "refs/heads/main").write_bytes(record)

    def test_a_damaged_source_resumes_a_paused_schedule(self):
        settled = self.check(self.pause(), self.updated(enabled=False))
        self.damage(prUrl="broken")
        found = self.check(settled, self.state(enabled=False))
        self.assertEqual((found["action"], found["hostCall"]), ("resume", session.resume_call(self.data())))
        self.assertEqual(found["reasons"], [session.reason("record_unreadable", "openPullRequests", "broken")])

    def test_a_damaged_session_list_is_a_reason_and_no_crash(self):
        settled = self.check(self.pause(), self.updated(enabled=False))
        for damage in (5, False, 0, "", {}):
            with self.subTest(damage):
                self.edit(pendingDecisions=damage)
                found = self.check(settled, self.state(enabled=False))
                self.assertEqual((found["action"], found["counts"]["openDecisions"]), ("resume", None))
        self.check(settled, self.updated())
        found = self.check(self.check(), self.state())
        self.assertEqual((found["action"], found["counts"]["openDecisions"]), ("busy", None))
        self.assertEqual(found["reasons"], [session.reason("record_unreadable", "openDecisions")])

    def test_a_damaged_group_list_never_looks_empty(self):
        path = group_store.group_path(self.repo, "refs/heads/main")
        for name, dimension in (("tasks", "openTasks"), ("commands", "openCommands"), ("decisions", "openDecisions"),
                                ("outbox", "pendingDeliveries"), ("notifications", "openPullRequests")):
            with self.subTest(name):
                found = idle.scan(self.repo, {**self.group(), name: False}, self.data())
                self.assertEqual((found.is_work, found.counts[dimension]), (True, None))

    def test_a_merge_without_a_pull_request_url_is_a_reason_and_no_crash(self):
        url = "https://github.com/acme/app"
        self.merge_command(url)
        found = self.check(self.check(), self.state())
        self.assertEqual((found["action"], found["reasons"]),
                         ("busy", [session.reason("record_unreadable", "openPullRequests", url)]))


class CheckTable(PatrolFixture):
    def test_pause_settles_and_the_schedule_comes_back(self):
        found = self.pause()
        self.assertEqual(found["hostCall"], {"tool": "schedule_task", "args": {"scheduledTaskId": "patrol", "enabled": False}})
        self.assertEqual((found["request"]["purpose"], found["patrolState"]), ("settle", "active"))
        settled = self.check(found, self.updated(enabled=False))
        self.assertEqual((settled["action"], settled["operationId"]), ("idle_paused", found["operationId"]))
        self.assertEqual(set(settled["counts"].values()), {0})
        again = self.assert_unchanged(lambda: self.check(settled, self.state(enabled=False)))
        self.assertEqual((again["action"], again["request"]["purpose"]), ("observe", "settle"))
        active = self.check(settled, self.updated())
        self.assertEqual((active["action"], active["operationId"]), ("active", None))
        self.assertNotIn("patrolOperation", self.data())
        self.assertEqual(len(self.data()["idleHeartbeats"]), 1)

    def test_a_paused_schedule_with_work_needs_the_enable_call(self):
        settled = self.check(self.pause(), self.updated(enabled=False))
        self.submit(self.gid, "new", "task.launch", transportMode="remote-legacy")
        found = self.check(settled, self.state(enabled=False))
        self.assertEqual((found["action"], found["hostCall"]), ("resume", session.resume_call(self.data())))
        self.assertEqual(found["items"]["openCommands"], ["new"])
        self.assertIn("patrolOperation", self.data())

    def test_answers_that_prove_nothing_write_nothing(self):
        first = self.check()
        failure = {"_tag": "OrchestratorMcpFailure", "code": "unavailable"}
        for name, change, answers, code in (
            ("no state", {}, [], "schedule_missing"),
            ("host error", {}, [answer("schedule_task", {"scheduledTaskId": "patrol"}, failure)], "host_error"),
            ("another operation", {"operationId": "op-old"}, [self.state()], "operation_changed"),
            ("too old", {"issuedAt": moment(-700)}, [self.state()], "observation_expired"),
            ("future", {"issuedAt": moment(300)}, [self.state()], "observation_future"),
        ):
            with self.subTest(name):
                last = {"request": {**first["request"], **change}}
                found = self.assert_unchanged(lambda: self.check(last, *answers))
                self.assertEqual((found["action"], found["reasons"][0]["code"]), ("observe", code))

    def test_the_rollback_ends_a_pause_without_the_old_request(self):
        self.check(self.pause(), self.updated(enabled=False))
        # The steps of the protocol: enable with the old prompt, one check without a file, then only that answer.
        found = self.check(self.check(), self.updated())
        self.assertNotIn("hostCall", found)
        self.assertEqual((found["patrolState"], found["operationId"]), ("active", None))
        self.assertNotIn("patrolOperation", self.data())

    def test_only_the_pause_request_carries_its_proof(self):
        found = self.pause()
        other = {"request": {**self.check()["request"], "operationId": found["operationId"]}}
        self.assertEqual(self.check(other, self.updated(enabled=False))["action"], "observe")
        self.assertEqual(self.check(found, self.updated(enabled=False))["action"], "idle_paused")

    def test_refusals_write_nothing(self):
        first = self.check()
        for name, run in {
            "another lead": lambda: self.check(lead="stranger"),
            "another schedule": lambda: self.check(first, answer("schedule_task", {}, {**self.schedule, "scheduledTaskId": "other"})),
            "another session": lambda: patrol.run(["patrol-check", *self.identity, "--session", "x", "--lead", LEAD], self.repo),
            "missing option": lambda: patrol.run(["patrol-check", *self.identity], self.repo),
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                self.assert_unchanged(run)
        self.assertEqual(self.assert_unchanged(lambda: self.check(first, self.state(enabled=False)))["action"], "paused_elsewhere")

    def test_an_absent_schedule_is_replaced_by_an_owned_one(self):
        gone = answer("list_scheduled_tasks", {"scheduledTaskId": "patrol"}, {"tasks": []})
        found = self.check(self.check(), gone)
        self.assertEqual((found["action"], self.data()["patrolOperation"]["kind"]), ("rebind", "rebind"))
        self.assertIn(self.sid, found["title"])
        again = self.assert_unchanged(lambda: self.check(found, gone))
        self.assertEqual(again["operationId"], found["operationId"])
        new = {**self.schedule, "scheduledTaskId": "new", "title": found["title"]}
        for change in ({"enabled": False}, {"boundThreadId": "other"}, {"title": "Patrol"}):
            with self.subTest(change), self.assertRaises(ValueError):
                self.assert_unchanged(lambda: self.check(found, answer("schedule_task", {}, {**new, **change})))
        self.assertEqual(self.check(found, answer("schedule_task", {}, new))["action"], "active")
        self.assertEqual(self.data()["schedule"]["scheduledTaskId"], "new")

    def test_resolve_pending_is_idempotent(self):
        self.edit(pendingDecisions=[{"id": "PD-001", "status": "pending"}])
        done = self.command("resolve-pending", "--id", "PD-001", "--evidence", " merged ")
        self.assertEqual((done["changed"], done["pending"]["resolutionEvidence"]), (True, "merged"))
        again = self.assert_unchanged(lambda: self.command("resolve-pending", "--id", "PD-001", "--evidence", "merged"))
        self.assertFalse(again["changed"])
        for name, evidence in (("PD-001", "other"), ("PD-002", "merged"), ("PD-001", " ")):
            with self.subTest(name=name, evidence=evidence), self.assertRaises(ValueError):
                self.assert_unchanged(lambda: self.command("resolve-pending", "--id", name, "--evidence", evidence))


class Ownership(PatrolFixture):
    def test_transfers_name_one_period_of_ownership(self):
        lead = lambda *previous, stored=0: session.has_open_takeover(
            {"previousLeads": [{"threadId": name} for name in previous]}, {"schedule": {"transfers": stored}})
        self.assertFalse(lead())
        self.assertTrue(lead("a"))
        self.assertFalse(lead("a", stored=1))
        # The first window leads again. The schedule may be its own, and still nobody has looked.
        self.assertTrue(lead("a", "b", stored=1))
        self.assertEqual(session.former_leads({"leadThreadId": "a", "previousLeads": [
            {"threadId": "a"}, {"threadId": "b"}, {"threadId": "b"}]}, {"schedule": {}}), ["b"])

    def enable_again(self):
        self.shell("disable", *self.identity, "--session", self.sid, "--schedule-cleanup-status", "deleted")
        self.sid = re.search(r"^SESSION_ID=(.+)$", self.shell("enable", *self.identity, "--coordinator", LEAD), re.M)[1]

    def test_a_session_enabled_after_a_takeover_gets_its_schedule_at_once(self):
        self.assertNotIn("transfers", self.data()["schedule"])
        self.take_over("lead-2")
        self.enable_again()
        self.assertEqual(self.data()["schedule"]["transfers"], 1)
        self.assertEqual(session.former_leads(self.group(), self.data()), [])
        self.assertEqual(self.check(lead="lead-2")["action"], "rebind")

    def test_a_later_takeover_counts_when_the_clock_went_back(self):
        self.take_over("lead-2")
        self.enable_again()
        self.take_over("lead-3")
        group = self.group()
        group["previousLeads"][1]["replacedAt"] = "2026-01-01T00:00:00Z"
        group_store.group_path(self.repo, "refs/heads/main").write_text(json.dumps(group))
        self.assertEqual(session.former_leads(self.group(), self.data()), ["lead-2"])
        found = self.check(lead="lead-3")
        self.assertNotEqual(found["action"], "rebind")
        self.assertIn({"tool": "t3_thread_read", "args": {"threadId": "lead-2"}}, found["reads"])

    def test_the_new_lead_waits_and_then_deletes(self):
        self.take_over("lead-2")
        first = self.check(lead="lead-2")
        self.assertIn({"tool": "t3_thread_read", "args": {"threadId": LEAD}}, first["reads"])

        def former(**thread):
            return answer("t3_thread_read", {"threadId": LEAD}, {"thread": {
                "threadId": LEAD, "activeRunId": None, "pendingRequestCount": 0, "status": "completed", **thread}})
        for thread in ({"activeRunId": "run"}, {"pendingRequestCount": 1}, {"status": "running"}, {"status": None}):
            found = self.assert_unchanged(lambda: self.check(first, self.state(), former(**thread), lead="lead-2"))
            self.assertEqual(found["action"], "wait", thread)
        self.assertEqual(self.check(first, self.state(), lead="lead-2")["action"], "wait")
        found = self.assert_unchanged(lambda: self.check(first, self.state(), former(), lead="lead-2"))
        self.assertEqual(found["hostCall"], {"tool": "delete_scheduled_task", "args": {"scheduledTaskId": "patrol"}})
        gone = answer("list_scheduled_tasks", {"scheduledTaskId": "patrol"}, {"tasks": []})
        rebind = self.check(found, gone, former(), lead="lead-2")
        self.assertEqual((rebind["action"], self.data()["patrolOperation"]["transfers"]), ("rebind", 1))
        new = {**self.schedule, "scheduledTaskId": "new", "boundThreadId": "lead-2", "title": rebind["title"]}
        self.assertEqual(self.check(rebind, answer("schedule_task", {}, new), lead="lead-2")["action"], "active")
        self.assertEqual(self.data()["schedule"]["transfers"], 1)

    def test_close_needs_a_settled_patrol(self):
        self.pause()
        message = self.close_error()
        self.assertIn("disable", message)
        self.shell("disable", *self.identity, "--session", self.sid, "--schedule-cleanup-status", "deleted")
        self.assertNotIn("patrolOperation", self.data())
        self.close(self.gid)

    def close_error(self):
        from communication import groups
        with self.assertRaises(ValueError) as caught:
            groups.close_group(self.repo, group_id=self.gid, lead_thread=LEAD, force=True, reason="test")
        return str(caught.exception)


class Messages(PatrolFixture):
    def test_the_id_changes_only_after_a_delivery_or_a_rotation(self):
        data = {"patrolOperation": {"id": "op-1"}, "sessionId": self.sid}
        group = {"groupId": self.gid, "epoch": 1, "leadThreadId": LEAD, "outbox": [], "notifications": {}}

        def message():
            found = hints._notification(group, data)
            validate("group-notification", found)
            return found["notificationId"]
        first = message()
        group["notifications"][first] = {}
        entry = {"kind": "milestone", "status": "pending", "acked": False, "frozenPayload": {"notificationId": first}}
        group["outbox"].append(entry)
        self.assertEqual(message(), first)
        entry.update(status="delivered", acked=True)
        second = message()
        self.assertNotEqual(second, first)
        group["epoch"] = 2
        self.assertNotIn(message(), (first, second))
        data.pop("patrolOperation")
        self.assertIn("takeover-", message())

    def test_each_role_gets_its_own_instruction(self):
        paused = self.pause()
        self.check(paused, self.updated(enabled=False))
        self.assertIsNone(hints.instruction(self.repo, self.group(), hints.LEAD))
        self.submit(self.gid, "new", "task.launch", transportMode="remote-legacy")
        shown = {role: hints.instruction(self.repo, self.group(), role)
                 for role in (hints.LEAD, hints.UNKNOWN, hints.DISPATCHER)}
        self.assertEqual({role: found["action"] for role, found in shown.items()},
                         {"lead": "resume", "unknown": "settle", "dispatcher": "notify"})
        self.assertNotIn("--lead", shown["unknown"]["checkCommand"])
        self.assertNotIn("hostCall", shown["unknown"])
        result = self.check({"request": shown["lead"]["request"]}, self.updated())
        self.assertEqual(result["action"], "active")
        self.assertIsNone(hints.instruction(self.repo, self.group(), hints.LEAD))

    def test_a_damaged_session_never_reaches_the_command(self):
        self.path.write_text("{")
        found = hints.attach(self.repo, {"ok": True}, group_id=self.gid, role=hints.LEAD)
        self.assertEqual((found["ok"], found["autonomousPatrol"]["action"]), (True, "unavailable"))
        self.assertTrue(hints.needs_dispatcher(self.repo, self.gid))


class DeliveredPullRequest(patrol_support.PatrolFixture):
    """The outbox entry of a milestone is acknowledged before the command looks for work."""

    def pending(self):
        return [item for item in json.loads(self.group_path.read_text())["outbox"] if not item["acked"]]

    def test_a_milestone_that_names_a_pull_request_asks_for_the_check(self):
        self.boot()
        os.environ.pop("T3_FLOW_AUTO_DELIVER")
        self.host.add_pr(patrol_support.OTHER, state="closed")
        self.assertNotIn("autonomousPatrol", self.notice("early", deliver=True, prUrl=patrol_support.OTHER))
        self.pause()
        for _repeat in range(2):
            out = self.notice("opened", deliver=True, prUrl=patrol_support.OTHER)
            self.assertEqual(self.pending(), [])
            note = self.dispatcher_note(out)
        self.assertNotIn("autonomousPatrol", self.notice("progress", deliver=True))
        self.assertNotIn("autonomousPatrol", self.send_notice({**note, "prUrl": patrol_support.OTHER}, deliver=True))

    def test_a_reconciled_publication_asks_for_the_check(self):
        self.boot()
        request = self.worker_fixture()
        self.pause()
        published = self.reconcile_publication(request, patrol_support.OTHER)
        self.acknowledge("notification.deliver")
        self.assertEqual(self.pending(), [])
        again = self.flow("group", "reconcile", "--group", self.gid, "--task", "finished", "--dispatcher", DISPATCHER,
                          "--epoch", 1, "--receipt-id", published["receiptId"], "--no-send",
                          "--run-observation", self.file({"runId": published["observedRunId"]}))
        self.assertEqual((again["action"], again["outbox"]), ("duplicate", None))
        self.dispatcher_note(again)

    def test_a_recovered_publication_asks_for_the_check(self):
        self.boot()
        os.environ.pop("T3_FLOW_AUTO_DELIVER")
        request = self.worker_fixture()
        self.pause()

        def interrupted(receipt, *, publication):
            with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                reconcile.reconcile_receipt(
                    self.repo, group_id=self.gid, task_id="finished", dispatcher_thread=DISPATCHER, epoch=1,
                    receipt_id=receipt["receiptId"], publication=publication, _simulate_crash_after_flow=True,
                    run_observation={"runId": "worker-run", "status": "completed", "idle": True})
            return {"action": "published"}

        with patch.object(self, "reconcile_result", interrupted):
            self.reconcile_publication(request, patrol_support.OTHER)
        for resumed in (True, False):
            out = self.flow("group", "reconcile", "--group", self.gid, "--task", "finished", "--dispatcher", DISPATCHER,
                            "--epoch", 1, "--resume-convergence", "--deliver")
            self.assertEqual((out["resumed"], self.pending()), (resumed, []))
            self.dispatcher_note(out)


class Views(PatrolFixture):
    def test_state_heartbeat_and_resolution(self):
        self.assertEqual(view.session_row({"sessionId": "s", "enabled": False}, False)["patrolState"], "active")
        self.check(self.pause(), self.updated(enabled=False))
        data = self.data()
        data["pendingDecisions"] = [{"id": "PD-001", "blockingPoint": "x", "status": "resolved",
                                     "resolutionEvidence": "<b>merged</b>", "resolvedAt": moment()}]
        text = archive.render(data).decode()
        for part in ("空闲暂停", "发现空闲", "未完成任务 0 · 待决策 0 · 未完成命令 0 · 待处理投递 0 · 未合并 PR 0", "已处理",
                     "处理依据", "&lt;b&gt;merged"):
            self.assertIn(part, text)

    def test_the_schema_names_every_new_field(self):
        schema = json.loads((ROOT / "references/autonomous-state.schema.json").read_text())
        self.pause()
        data = self.data()
        self.assertLessEqual(data.keys(), schema["properties"].keys())
        self.assertEqual(data["patrolOperation"].keys(), schema["properties"]["patrolOperation"]["properties"].keys())
        beat = schema["properties"]["idleHeartbeats"]["items"]
        self.assertEqual(data["idleHeartbeats"][0].keys(), beat["properties"].keys())
        self.assertEqual(tuple(beat["properties"]["counts"]["required"]), idle.DIMENSIONS)


class Blockers(SidebarFixture):
    def test_foreign_schedules(self):
        schedules = retirement_evidence._read_schedules({"tasks": [
            {"scheduledTaskId": "own", "boundThreadId": "me", "title": "Patrol S1"},
            {"scheduledTaskId": "late", "boundThreadId": "you", "title": "Patrol (S1)"},
            {"scheduledTaskId": "untitled", "boundThreadId": "you"},
            {"scheduledTaskId": "moved", "boundThreadId": None, "title": "x"}]}, None, None)
        self.assertEqual(schedules["own"], "me")

        def found(**changes):
            sessions = [{"id": "S1", "enabled": True, "schedule": "own", "takeover": False, **changes}]
            return [subject for subject, _record, _text in retirement_evidence.foreign_schedules(sessions, schedules, "me")]
        self.assertEqual(found(), ["late"])
        self.assertEqual(found(schedule="moved"), ["late", "moved"])
        self.assertEqual(found(takeover=True), ["late", "S1"])
        self.assertEqual(found(takeover=True, enabled=False), [])
        self.assertIn("patrol-check", preflight.CATALOG["schedule_foreign"][2])
