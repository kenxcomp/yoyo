"""Boundaries of the crossrepo modules: saved host files, lead eligibility, rendering, sessions and Worker proofs."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cross_repo_support import (
    BRIEF, CARD, CLI, DISPATCHER, LEAD, LEAD_B, LINKED, OWN_ENVIRONMENT, PROJECT_A, PROJECT_B, SHAPES, WORKER,
    CrossRepoFixture,
)
from kerrigan_support import WORDING, KerriganFixture
from communication import group_receipts, group_store
from crossrepo import discovery, guard, host, payload, routes
from retirement import facts
from sidebar import records

GROUP, COMMAND = "g-source", "launch-b"


class Files(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp, self.count = Path(temporary.name), 0

    def file(self, value):
        self.count += 1
        path = self.tmp / f"{self.count}.json"
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        return str(path)

    def fails(self, text, call, *args, **kwargs):
        with self.assertRaisesRegex(ValueError, text):
            call(*args, **kwargs)


class ListingTests(Files):
    def row(self, name="p", **fields):
        return {**deepcopy(SHAPES["project"]), "id": name, **fields}

    def page(self, requested, following, *rows):
        return {"requestedCursor": requested, "page": {"projects": list(rows), "nextCursor": following}}

    def read(self, value):
        return [row["id"] for row in host.projects(self.file(value), "--projects")]

    def test_a_complete_chain_keeps_live_projects_once(self):
        chain = [self.page(None, 2, self.row("a"), self.row("old", archivedAt="2026-01-01")),
                 self.page(2, None, self.row("a"), self.row("b"), self.row("gone", deletedAt="2026-01-01"))]
        self.assertEqual(self.read(chain), ["a", "b"])

    def test_a_broken_chain_is_an_error(self):
        row = self.row()
        without_cursor = self.page(None, None, row)
        del without_cursor["page"]["nextCursor"]
        for name, chain in {
            "empty": [], "not a list": {"projects": []}, "first page missing": [self.page(2, None, row)],
            "last page missing": [self.page(None, 2, row)], "page after the last": [self.page(None, None), self.page(None, None)],
            "gap": [self.page(None, 2), self.page(3, None)], "repeated": [self.page(None, 2), self.page(2, 2), self.page(2, None)],
            "no nextCursor": [without_cursor], "boolean cursor": [self.page(None, True), self.page(True, None)],
            "conflict": [self.page(None, 2, row), self.page(2, None, self.row(title="Other"))],
        }.items():
            with self.subTest(name):
                self.fails("^--projects: ", self.read, chain)

    def test_every_project_field_is_checked(self):
        for name, value in (("id", ""), ("title", None), ("workspaceRoot", 1), ("archivedAt", False), ("deletedAt", 0),
                            ("repositoryIdentity", "x")):
            with self.subTest(name):
                self.fails("invalid project row", self.read, [self.page(None, None, self.row(**{name: value}))])
        for name in ("archivedAt", "deletedAt"):
            compact = self.row()
            del compact[name]
            with self.subTest("omitted " + name):
                self.assertEqual(self.read([self.page(None, None, compact)]), ["p"])

    def test_environment_links(self):
        self.assertEqual(host.environment_links(None), (None, None))
        links = {"environmentId": "own", "links": [{"environmentId": LINKED}]}
        self.assertEqual(host.environment_links(self.file(links)), ("own", {LINKED}))
        for value in ([], {"environmentId": "own"}, {"environmentId": "own", "links": [{}]},
                      {"environmentId": 1, "links": []}, {"environmentId": "own", "links": ["x"]}, "{"):
            with self.subTest(value):
                self.fails("--environment-links", host.environment_links, self.file(value))


URL, ESCAPED = "git@git.example:team/sample.git", "%72epo"
IDENTITIES = {
    URL: {"canonicalKey": "git.example/team/sample", "name": "sample", "displayName": "team/sample",
          "locator": {"remoteUrl": URL}},
    ESCAPED: {"canonicalKey": "git.example/team/repo", "name": ESCAPED, "displayName": "team/" + ESCAPED,
              "locator": {"remoteUrl": f"https://git.example/team/{ESCAPED}.git"}}}


def reduced(identity):
    return {"canonicalKey": identity["canonicalKey"]}


class NameTests(Files):
    """A name that one project has as its title and another one can have in its hidden identity."""

    row, page = ListingTests.row, ListingTests.page

    def chain(self, name, *reads):
        """The titled project beside the one with a reduced identity, and the answers for the second one."""
        hidden = self.row("hidden", workspaceRoot="/srv/hidden")
        titled = self.row("titled", title=name, workspaceRoot="/srv/titled", repositoryIdentity=None)
        return [self.page(None, None, titled, {**hidden, "repositoryIdentity": reduced(IDENTITIES[name])}),
                *({"read": {**hidden, "repositoryIdentity": identity}} for identity in reads)]

    def resolve(self, name, chain, environment="local"):
        local = [self.page(None, None)] if environment != "local" else chain
        linked = [f"{environment}={self.file(chain)}"] if environment != "local" else []
        return host.Selection(SimpleNamespace(
            projects=self.file(local), environment_links=None, linked_projects=linked, environment=None, name=name,
            project=None, path=None), None).resolve()

    def test_a_matching_title_waits_for_an_open_identity(self):
        for name, identity in IDENTITIES.items():
            for environment in ("local", LINKED):
                scope = {} if environment == "local" else {"environmentId": environment}
                for reads in ((), (None,), (reduced(identity),), ({**identity, "locator": {"remoteUrl": " "}}, None)):
                    with self.subTest(name, environment=environment, reads=reads):
                        self.assertEqual(self.resolve(name, self.chain(name, *reads), environment), {
                            "outcome": "evidence_required",
                            "calls": [{"tool": "t3_project_read", "args": {"projectId": "hidden", **scope}}],
                            "missing": [{"projectId": "hidden", "reason": "full_identity"}]})
                for reads in ((identity,), (None, identity), (identity, None)):
                    with self.subTest(name, environment=environment, usable=reads):
                        found = self.resolve(name, self.chain(name, *reads), environment)
                        self.assertEqual((found["outcome"], [row["projectId"] for row in found["candidates"]]),
                                         ("ambiguous", ["hidden", "titled"]))

    def test_a_plain_name_and_a_full_identity_are_never_open(self):
        chain = self.chain(URL)
        self.assertEqual(self.resolve("unknown", chain)["outcome"], "not_registered")
        for name in ("sample", "Team/Sample", "git.example/team/sample"):
            with self.subTest(name):
                self.assertEqual([row["projectId"] for row in self.resolve(name, chain)["candidates"]], ["hidden"])
        opaque = self.chain(URL)
        opaque[0]["page"]["projects"][1]["repositoryIdentity"] = {"canonicalKey": "opaque"}
        self.assertEqual(self.resolve("unknown", opaque)["outcome"], "evidence_required")

    def test_a_read_must_fit_its_listing(self):
        identity = IDENTITIES[URL]
        differs, other = "two different rows for project", {**identity, "canonicalKey": "git.example/x/y"}
        for change, phrase in (
                ({"id": "other"}, "is not in the listing"), ({"title": "x"}, differs),
                ({"workspaceRoot": "/x"}, differs), ({"archivedAt": "2026-01-01"}, differs),
                ({"repositoryIdentity": other}, differs), ({"title": None}, "invalid project row")):
            chain = self.chain(URL, identity)
            chain[1]["read"].update(change)
            with self.subTest(change):
                self.fails("^--projects: .*" + phrase, self.resolve, URL, chain)


class ReadTests(Files):
    def reads(self, value, limit=60, age=0):
        path = self.file(value)
        at = os.stat(path).st_mtime - age
        os.utime(path, (at, at))
        return host.Reads([f"t={path}"], limit)

    def thread(self, **fields):
        return {"thread": {**SHAPES["thread"], "threadId": "t", **fields}}

    def test_age_and_missing_files(self):
        self.assertEqual(host.Reads([], 60).missing("t"), "read")
        for age, expected in ((0, None), (50, None), (90, "stale"), (-600, "stale")):
            with self.subTest(age):
                self.assertEqual(self.reads(self.thread(), age=age).missing("t"), expected)
        self.fails("unreadable", host.Reads(["t=/nonexistent/x"], 60).missing, "t")
        self.fails("two files", host.Reads, ["t=a", "t=b"], 60)
        self.fails("KEY=FILE", host.Reads, ["t"], 60)

    def test_only_a_definite_answer_is_a_deleted_thread(self):
        self.assertIsNone(self.reads(SHAPES["deletedThread"]).thread("t"))
        self.fails("--read", self.reads({**SHAPES["deletedThread"], "code": "timeout"}).thread, "t")

    def test_each_field_is_checked(self):
        for fields in ({"threadId": "other"}, {"settled": None}, {"archived": 0}, {"projectId": None},
                       {"relationshipToParent": 1}, {"link": []}):
            with self.subTest(fields):
                self.fails("--read", self.reads(self.thread(**fields)).thread, "t")
        value = self.thread()
        del value["thread"]["relationshipToParent"]
        self.fails("incomplete", self.reads(value).thread, "t")
        del value["thread"]["link"]
        value["thread"]["relationshipToParent"] = None
        self.assertEqual(self.reads(value).thread("t")["threadId"], "t")

    def test_inactive_reason(self):
        for fields, expected in (({}, None), ({"settled": True}, "settled"), ({"archived": True}, "archived")):
            self.assertEqual(host.inactive({"settled": False, "archived": False, **fields}), expected)
        self.assertEqual(host.inactive(None), "deleted")


class LeadTests(ReadTests):
    GROUP = {"groupId": "g", "leadThreadId": "t", "project": "project-1", "targetRef": "refs/heads/main"}

    def judge(self, *kinds, value=None, group=None):
        index = SimpleNamespace(kinds=lambda key: set(kinds) if key == ("local", "t") else set())
        reads = host.Reads([], 60) if value is None else self.reads(value)
        return discovery.judge({**self.GROUP, **(group or {})}, index, reads, [{"projectId": "listed"}])

    def test_a_background_role_wins_over_every_read(self):
        order = (records.DISPATCHER, records.RETIRED, records.WORKER, records.HISTORICAL, records.ORPHAN)
        for number, role in enumerate(order):
            with self.subTest(role):
                self.assertEqual(self.judge(records.LEAD, *order[number:])[:2], ("excluded", role))
        self.assertEqual(self.judge(records.LEAD, records.FORMER_LEAD), ("missing", "read", None))

    def test_the_read_decides(self):
        link = SHAPES["thread"]["link"]
        self.assertEqual(self.judge(value=self.thread()), ("candidate", None, link))
        self.assertEqual(self.judge(value=self.thread(projectId="listed"))[0], "candidate")
        self.fails("outside Repo B", self.judge, value=self.thread(projectId="foreign"))
        self.assertEqual(self.judge(value=self.thread(settled=True, link=None))[:2], ("inactive", "settled"))
        self.assertEqual(self.judge(value=SHAPES["deletedThread"])[:2], ("inactive", "deleted"))
        self.assertEqual(self.judge(value=self.thread(relationshipToParent="subagent"))[:2], ("excluded", "subagent"))
        self.assertEqual(self.judge(value=self.thread(relationshipToParent="fork"))[0], "candidate")

    def test_a_recorded_link_counts_only_for_its_own_thread(self):
        value = self.thread(link=None)
        for recorded, usable in (("[x](t3-thread://v2/env/t)", True), ("[x](t3-thread://v2/env/t2)", False),
                                 ("[x](t3-thread://v2/env/mcp:t)", False), ("", False), (None, False)):
            with self.subTest(recorded):
                expected = ("candidate", None, recorded) if usable else ("missing", "link", None)
                self.assertEqual(self.judge(value=value, group={"leadLink": recorded}), expected)

    def test_slot_filter(self):
        group = {"targetRef": "refs/heads/main", "stream": "V1"}
        for stream, expected in ((None, True), ("v1", True), ("", False), ("v2", False)):
            self.assertIs(discovery.in_slot(group, "refs/heads/main", stream), expected)
        self.assertFalse(discovery.in_slot(group, "refs/heads/dev"))
        self.assertTrue(discovery.in_slot({"targetRef": "refs/heads/main"}, "refs/heads/main", ""))


class PayloadTests(Files):
    SOURCE = {"project": PROJECT_A, "groupId": GROUP, "leadThreadId": LEAD}

    def render(self, **target):
        return payload.handoff("xh-1", self.SOURCE, target, BRIEF)

    def section(self, message, title):
        return message.split(f"## {title}\n", 1)[1].split("\n\n## ", 1)[0].splitlines()

    def test_the_inputs_are_closed(self):
        self.assertEqual(payload.read(self.file(BRIEF), "--brief", payload.BRIEF), BRIEF)
        self.assertEqual(payload.read(self.file(CARD), "--card", payload.CARD), CARD)
        for change in ({"goal": " "}, {"nonGoals": []}, {"nonGoals": [""]}, {"nonGoals": "None"}, {"context": ["x"]}, {"extra": "x"}):
            with self.subTest(change):
                self.fails("--brief", payload.read, self.file({**BRIEF, **change}), "--brief", payload.BRIEF)
        self.fails("--brief", payload.read, self.file({"goal": "x"}), "--brief", payload.BRIEF)

    def test_target_forms(self):
        slot = {"targetRef": "refs/heads/main", "stream": ""}
        existing = self.render(form="existing", groupId="g-b", leadThreadId=LEAD_B, **slot)
        self.assertEqual(existing.splitlines()[0], "T3_CROSS_REPO_HANDOFF_V1 xh-1")
        self.assertEqual(self.section(existing, "Target"), [
            "- Form: existing", "- Group: g-b", "- Target ref: refs/heads/main", "- Stream: (default)",
            f"- Lead thread: {LEAD_B}"])
        self.assertEqual(self.section(existing, "Source")[-1], f"- Link: {LEAD}")
        new = self.render(form="new", projectId=PROJECT_B, targetRef="refs/heads/main", stream="v1")
        self.assertEqual(self.section(new, "Target"), [
            "- Form: new", f"- Project: {PROJECT_B}", "- Target ref: refs/heads/main", "- Stream: v1"])
        self.assertNotIn("takeover", new)
        named = self.render(form="named", threadId="x", environmentId=LINKED)
        self.assertEqual(self.section(named, "Target"), ["- Form: named", "- Thread: x", f"- Environment: {LINKED}"])
        for message in (existing, new, named):
            self.assertEqual([line[3:] for line in message.splitlines() if line.startswith("## ")], [
                "Source", "Target", "Goal", "Locked decisions", "Non-Goals", "Context", "Cross-repo contracts",
                "Acceptance evidence", "Remaining assumptions", "Receiver rules"])

    def test_the_handoff_id_covers_the_complete_target(self):
        base = {"form": "existing", "groupId": "g", "targetRef": "refs/heads/main", "stream": "", "leadThreadId": "t"}
        args, other = SimpleNamespace(request_id="r"), SimpleNamespace(request_id="r2")
        ids = [routes._handoff_id(self.SOURCE, args, {**base, **change}) for change in (
            {}, {"groupId": "g2"}, {"targetRef": "refs/heads/dev"}, {"stream": "v1"}, {"leadThreadId": "t2"})]
        ids += [routes._handoff_id(self.SOURCE, other, base), routes._handoff_id({"groupId": "g3"}, args, base)]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertEqual(routes._handoff_id(self.SOURCE, args, dict(base)), ids[0])


class ProbeTests(unittest.TestCase):
    def test_result_table(self):
        for local, remote, expected in (
            ("main", ["main"], {"outcome": "resolved", "branch": "main"}),
            (None, ["develop"], {"outcome": "local_head_missing", "suggested": "develop"}),
            ("main", ["develop"], {"outcome": "head_stale", "local": "main", "remote": "develop"}),
            ("main", None, {"outcome": "origin_unreachable", "suggested": "main"}),
            (None, None, {"outcome": "origin_unreachable", "suggested": None}),
            ("main", [], {"outcome": "remote_head_missing", "suggested": "main"}),
            (None, [None], {"outcome": "remote_head_missing", "suggested": None}),
            ("main", ["main", "develop"], {"outcome": "remote_head_missing", "suggested": "main"}),
        ):
            with self.subTest(local=local, remote=remote):
                self.assertEqual(routes.judge_heads(local, remote), expected)

    def test_a_hanging_transport_ends_with_its_children(self):
        with tempfile.TemporaryDirectory() as folder:
            code, output = routes._git(folder, "-c", "alias.wait=!sleep 30 & sleep 30", "wait", timeout=0.5)
        self.assertEqual((code, output), (None, ""))

    def test_handoff_model(self):
        self.assertIsNone(routes.parse_model("\n"))
        self.assertEqual(routes.parse_model("codex\tm\t\n"), {"instanceId": "codex", "model": "m"})
        self.assertEqual(routes.parse_model("codex\tm\teffort=high\n"),
                         {"instanceId": "codex", "model": "m", "options": {"effort": "high"}})
        for output in ("codex\n", "\tm\t\n", "codex\tm\t=high\n"):
            with self.subTest(output), self.assertRaises(ValueError):
                routes.parse_model(output)


def declared(**target):
    fields = {"version": 1, "projectId": PROJECT_B, "repository": "/b/.git", "workspaceRoot": "/b", "environmentId": "local",
              "targetBranch": "main", **target}
    return {"crossRepo": fields, "launch": {"title": "T", "message": payload.worker(GROUP, COMMAND, fields, CARD)}}


class ShapeTests(unittest.TestCase):
    def check(self, body):
        guard.check_payload(body, GROUP, COMMAND)

    def test_accepted(self):
        self.check(declared())
        self.check(declared(environmentId=LINKED, repository=None))
        self.check(declared(trigger={"source": "user", "statement": "asked"}))
        body = declared()
        body["launch"]["modelSelection"] = {"instanceId": "i", "model": "m", "options": {"a": True, "b": "x"}}
        self.check(body)

    def test_target_shape(self):
        for change in ({"version": True}, {"version": 2}, {"projectId": ""}, {"repository": None}, {"workspaceRoot": None},
                       {"environmentId": LINKED}, {"targetBranch": "refs/heads/main"}, {"targetBranch": "a b"}, {"extra": 1},
                       {"trigger": {"source": "agent", "statement": "x"}}, {"trigger": {"source": "user", "statement": " "}},
                       {"trigger": None}):
            with self.subTest(change), self.assertRaises(ValueError):
                body = declared()
                body["crossRepo"].update(change)
                self.check(body)

    def test_launch_shape(self):
        message = declared()["launch"]["message"]
        for change in ({"title": ""}, {"projectId": "p"}, {"environmentId": "e"}, {"workspaceStrategy": {}},
                       {"modelSelection": {"instanceId": "i"}}, {"modelSelection": None},
                       {"modelSelection": {"instanceId": "i", "model": "m", "options": {"a": 1}}},
                       {"message": "x\n" + message}, {"message": message + "\n_routing"},
                       {"message": message + "\nWork on <TASK_BRANCH>."}):
            with self.subTest(change), self.assertRaises(ValueError):
                body = declared()
                body["launch"].update(change)
                self.check(body)
        generic = declared()
        generic["launch"]["message"] += "\nReturn Promise<URL>."
        self.check(generic)
        linked = declared(environmentId=LINKED, repository=None)
        linked["launch"]["modelSelection"] = {"instanceId": "i", "model": "m"}
        with self.assertRaises(ValueError):
            self.check(linked)

    def test_live(self):
        live = {"workerThreadId": "w", "status": "running"}
        self.assertTrue(guard.is_live(live))
        self.assertTrue(guard.is_live({**live, "status": "awaiting_remote_recheck", "cleanupIntent": None}))
        for change in ({"workerThreadId": None}, {"status": "queued"}, {"status": "settled"}, {"cleanupIntent": {}}):
            self.assertFalse(guard.is_live({**live, **change}), change)


class ProofTests(CrossRepoFixture):
    """Run in one process against real records. The CLI cases are in the business tests."""

    def setUp(self):
        super().setUp()
        self.gid = self.source()
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.repo)

    def frozen(self, body):
        """A record whose task has this launch envelope."""
        command = {"groupId": self.gid, "commandId": COMMAND, "taskId": "task-b", "op": "task.launch"}
        path = group_store.command_file_path(self.repo, self.gid, COMMAND)
        digest = group_store.publish_immutable_json(path, {"command": command, "payload": body})
        return path, {"groupId": self.gid, "commands": {COMMAND: {"op": "task.launch", "digest": digest}}, "tasks": {
            "task-b": {"transportMode": "remote-legacy", "launchCommandId": COMMAND, "status": "queued"}}}

    def test_frozen_target(self):
        body = declared()
        body["launch"]["message"] = body["launch"]["message"].replace(GROUP, self.gid)
        path, group = self.frozen(body)
        read = lambda record: guard.frozen_target(self.repo, record, "task-b")
        self.assertEqual(read(group), body["crossRepo"])
        for change in ({"transportMode": "local-v2"}, {"launchCommandId": None}):
            other = deepcopy(group)
            other["tasks"]["task-b"].update(change)
            self.assertIsNone(read(other))
        self.assertIsNone(guard.frozen_target(self.repo, group, "unknown"))
        moved = deepcopy(group)
        moved["tasks"]["other"] = moved["tasks"]["task-b"]
        with self.assertRaises(ValueError):
            guard.frozen_target(self.repo, moved, "other")
        path.write_text(path.read_text().replace(PROJECT_B, "project-c"))
        with self.assertRaisesRegex(ValueError, "digest"):
            read(group)
        path.unlink()
        prepared = guard.Declared(self.repo, group, "task-b")
        with self.assertRaisesRegex(ValueError, "cannot verify"):
            prepared.current(group)
        with self.assertRaisesRegex(ValueError, "just changed"):
            changed = deepcopy(group)
            changed["tasks"]["task-b"]["launchCommandId"] = "another"
            prepared.current(changed)

    def test_changes_between_the_snapshot_and_the_lock(self):
        stale = self.group(self.gid)
        planned = self.dispatch(self.gid)
        check = guard.before_submit(self.repo, stale, planned["command"], planned["payload"])
        self.assertIsNone(check(stale))
        with self.assertRaisesRegex(ValueError, "lead of this group"):
            check({**stale, "leadThreadId": "another"})
        for status in ("dispatched", "completed", "rejected"):
            check = guard.before_complete(self.repo, stale, "new", status=status, dispatcher=DISPATCHER, error=None,
                                          worker_read=None)
            for op in ("task.launch", *guard.DELIVERED):
                with self.subTest(status=status, op=op), self.assertRaisesRegex(ValueError, "submitted just now"):
                    check({"commands": {"new": {"op": op}}})
            self.assertIsNone(check({"commands": {"new": {"op": "group.close"}}}))

    def test_undeclared_target(self):
        for number, body in enumerate((None, {"launch": {}})):
            with self.subTest(body), patch(f"{__name__}.COMMAND", f"plain-{number}"):
                self.assertIsNone(guard.frozen_target(self.repo, self.frozen(body)[1], "task-b"))

    def bind_state(self, worktree, pages, **fields):
        args = {"environment_id": "local", "remote_thread_id": WORKER, "worktree_path": str(worktree), "worker_read": pages}
        return group_receipts.set_remote_task_state(self.repo, group_id=self.gid, task_id="task-b", epoch=1,
                                                    dispatcher_thread=DISPATCHER, **{**args, **fields})["task"]

    def test_first_binding(self):
        command, args = self.launched(self.gid)
        worktree, elsewhere = self.linked_worktree(self.other, "worker-b"), self.linked_worktree(self.repo, "worker-a")
        code, text = guard.marker(self.gid, command), args["message"]
        first = self.message(text)
        good = self.pages([first], worktree)
        whole = [first, *(self.message("more", ordinal=n, position=n) for n in (2, 3))]
        for name, tree, pages in (
            ("no read", worktree, None), ("no worktree", None, good), ("incomplete", worktree, self.pages(whole, worktree, size=1)[:1]),
            ("later marker", worktree, self.pages([self.message("hello"), self.message(text, ordinal=2, position=2)], worktree)),
            ("quoted", worktree, self.pages([self.message(f"See {code} here")], worktree)),
            ("other sender", worktree, self.pages([self.message(text, sender="someone")], worktree)),
            ("cut in the marker line", worktree, self.pages([self.message(code, textTruncated=True)], worktree)),
            ("other project", worktree, self.pages([first], worktree, project=PROJECT_A)),
            ("other thread", worktree, self.pages([first], worktree, thread="another")),
            ("other worktree", worktree, self.pages([first], self.other)),
            ("main checkout", self.other, self.pages([first], self.other)),
            ("Repo A worktree", elsewhere, self.pages([first], elsewhere)),
        ):
            with self.subTest(name), self.assertRaises(ValueError):
                self.bind_state(tree or "", pages) if tree else self.bind_state("", pages, worktree_path=None)
        for fields in ({"status": "queued"}, {"status": "completed"}, {"environment_id": LINKED}, {"launch_client_request_id": "x"}):
            with self.subTest(fields), self.assertRaises(ValueError):
                self.bind_state(worktree, good, **fields)
        self.assertNotIn("workerThreadId", self.group(self.gid)["tasks"]["task-b"])
        attributed = [self.message("Message from another agent:\n" + text), *whole[1:]]
        task = self.bind_state(worktree, self.pages(attributed, worktree, size=1), awaiting_remote_recheck=True)
        self.assertEqual((task["status"], task["environmentId"], task["launchClientRequestId"]),
                         ("awaiting_remote_recheck", "local", args["clientRequestId"]))
        self.assertEqual(self.bind_state(worktree, None, worktree_path=None)["worktreePath"], str(worktree.resolve()))
        with self.assertRaisesRegex(ValueError, "never replaced"):
            self.bind_state(worktree, good, remote_thread_id="another")
        unit = facts.Local(self.repo, LEAD)
        self.assertEqual([place.kind for place in unit.places.values()], [facts.REMOTE])
        group_store.command_file_path(self.repo, self.gid, command).unlink()
        self.assertEqual([place.kind for place in facts.Local(self.repo, LEAD).places.values()], ["foreign"])

    def test_marked_run(self):
        group, command = {"groupId": GROUP}, {"commandId": "steer", "sendIntentAt": "now", "sendIntentBy": DISPATCHER}
        task, text = {"workerThreadId": WORKER}, guard.marker(GROUP, "steer") + "\nGo on"
        read = lambda items, **kwargs: guard._marked_run(group, command, task, self.pages(items, self.other, **kwargs))
        for status in ("completed", "running", "failed"):
            self.assertEqual(read([self.message(text)], runs={1: status}), status)
        self.assertEqual(guard._marked_run(group, command, task, self.pages([self.message(text)], self.other)[0]["page"]), "completed")
        for name, items in {
            "none": [self.message("other")], "without a run": [self.message(text, runId=None)],
            "two runs": [self.message(text), self.message(text, ordinal=2, position=1)],
            "one queued": [self.message(text), self.message(text, position=1, runId=None)],
            "another sender": [self.message(text, sender="someone")],
        }.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, "exactly one run"):
                read(items)
        unknown = self.pages([self.message(text)], self.other)
        unknown[0]["page"]["recentRuns"] = []
        self.assertIsNone(guard._marked_run(group, command, task, unknown))
        with self.assertRaisesRegex(ValueError, "intent"):
            guard._marked_run(group, {**command, "sendIntentAt": None}, task, unknown)

    def bind_check(self, saved):
        """The binding check alone, for a Worker on a linked machine."""
        guard._check_binding({"groupId": GROUP, "commands": {COMMAND: {"sendIntentBy": DISPATCHER}}}, COMMAND,
                             {"projectId": PROJECT_B, "environmentId": LINKED}, WORKER, str(self.other), saved)

    def steer_run(self, saved):
        command = {"commandId": "steer", "op": "task.steer", "sendIntentAt": "now", "sendIntentBy": DISPATCHER}
        return guard._marked_run({"groupId": GROUP}, command, {"workerThreadId": WORKER}, saved)

    def one_page(self, *items, **kwargs):
        return self.pages(list(items), self.other, **kwargs)[0]["page"]

    def reply(self, position, **fields):
        return {**deepcopy(SHAPES["assistantMessage"]), "position": position, **fields}

    def test_a_cut_text_blocks_a_binding_only_in_the_marker_line(self):
        code, cut = guard.marker(GROUP, COMMAND), {"textTruncated": True}
        unknown, whole, offset = self.message(code + "\nGoal"), self.message(code), self.message(code, nextTextOffset=9)
        for item in (unknown, whole, offset):
            del item["textTruncated"]
        launch = self.message(code + "\nGoal")
        for name, items in {
            "cut launch": [self.message(code + "\nGoal", **cut)], "after a host line": [self.message(f"From\n{code}\nGo", **cut)],
            "cut after the line end": [self.message(code + "\n", **cut)], "no flag": [unknown],
            "no flag after the marker line": [whole],
            "cut reply": [launch, self.reply(1, **cut)],
            "cut later messages": [launch, self.message("Go", position=1, **cut), self.message("Go", position=2, sender="x", **cut)],
        }.items():
            with self.subTest(name):
                self.bind_check(self.one_page(*items))
        for name, items in {
            "marker line cut": [self.message(code, **cut)], "invalid flag": [self.message("From\n" + code, textTruncated=None)],
            "offset without a flag": [offset],
            "marker not visible": [self.message("Goal\nGo", **cut)], "quoted": [self.message(f"See {code}\nGo", **cut)],
            "other sender": [self.message(code + "\nGoal", sender="x", **cut)],
            "later marker": [self.message("Hello\nGo", **cut), self.message(code + "\nGoal", ordinal=2, position=1)],
        }.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, "does not come from this launch"):
                self.bind_check(self.one_page(*items))

    def test_a_cut_text_blocks_a_marked_run_only_when_it_can_hide_the_marker(self):
        code, cut = guard.marker(GROUP, "steer"), {"textTruncated": True}
        launch = self.message(guard.marker(GROUP, COMMAND) + "\nGoal", **cut)
        sent = self.message(code + "\nGo on", ordinal=2, position=1)
        later = lambda text, **fields: self.message(text, **{"ordinal": 3, "position": 2, **cut, **fields})
        for name, items in {
            "cut launch": [launch, sent], "cut reply": [launch, sent, self.reply(2, **cut)],
            "other senders": [launch, sent, later("Go", sender="x"), later("Go", position=3, sender=None)],
            "cut marked message": [launch, {**sent, **cut}],
        }.items():
            for status in ("completed", "failed"):
                with self.subTest(name, status=status):
                    self.assertEqual(self.steer_run(self.one_page(*items, runs={2: status})), status)
        command = {"commandId": "steer", "op": "task.steer", "sendIntentAt": "now", "sendIntentBy": DISPATCHER}
        guard._check_rejection({"groupId": GROUP}, command, {"workerThreadId": WORKER}, DISPATCHER, "run_ended: failed",
                               self.one_page(launch, sent, self.reply(2, **cut), runs={2: "failed"}))
        for name, items in {
            "later": [launch, sent, later("Go")], "alone": [launch, later("Go")], "invalid flag": [launch, sent, later("Go", textTruncated=0)],
            "earlier": [launch, self.message("Go", position=1, **cut), {**sent, "position": 2}],
            "marker line cut": [launch, sent, later("Go\n" + code)], "quoted": [launch, sent, later(f"See {code}\nGo")],
        }.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, "maxCharsPerItem: 20000"):
                self.steer_run(self.one_page(*items))
        with self.assertRaisesRegex(ValueError, "exactly one run"):
            self.steer_run(self.one_page(launch, sent, later(code + "\nGo")))

    def test_a_worker_read_is_one_page_or_an_unbroken_chain(self):
        launch, code = self.message(guard.marker(GROUP, COMMAND) + "\nGoal"), guard.marker(GROUP, "steer") + "\nGo"
        items = [launch, *(self.message(code, ordinal=n + 1, position=n) for n in (1, 2))]
        newest, middle, oldest = self.pages(items, self.other, size=1)
        single = self.one_page(*items[:2])
        chain = self.pages(items[:2], self.other, size=1)
        for saved in (single, chain):
            self.bind_check(saved)
            self.assertEqual(self.steer_run(saved), "completed")
        self.bind_check([newest, middle, oldest])
        with self.assertRaisesRegex(ValueError, "exactly one run"):
            self.steer_run([newest, middle, oldest])
        empty = {**middle, "page": {**middle["page"], "items": [], "earlierPosition": 2}}
        shape, gap = "one page or a JSON array", "misses a page"
        for name, text, saved in (
            ("plain array", shape, [item["page"] for item in chain]), ("plain page", shape, [single]), ("empty", shape, []),
            ("plain array with a gap", shape, [newest["page"], oldest["page"]]), ("text", shape, "x"), ("null page", shape, [None]),
            ("no cursor", shape, [{"page": single}]), ("no page", shape, [{"requestedCursor": None}]),
            ("extra key", shape, [{**chain[0], "note": 1}, chain[1]]), ("mixed", shape, [chain[0], chain[1]["page"]]),
            ("missing middle page", gap, [newest, oldest]), ("missing newest page", gap, [middle, oldest]),
            ("first cursor", gap, [{**chain[0], "requestedCursor": 5}, chain[1]]),
            ("second cursor null", gap, [chain[0], {**chain[1], "requestedCursor": None}]),
            ("boolean cursor", gap, [chain[0], {**chain[1], "requestedCursor": True}]),
            ("repeated cursor", "repeats", [newest, empty, middle, oldest]),
            ("page after the oldest", "repeats", [{"requestedCursor": None, "page": single}] * 2),
            ("missing oldest page", "start of the thread", [newest, middle]),
        ):
            for check in (self.bind_check, self.steer_run):
                with self.subTest(name, check=check.__name__), self.assertRaisesRegex(ValueError, text):
                    check(saved)

    def test_settlement_closes_only_the_questions_of_its_task(self):
        item = lambda decision, **fields: {"kind": "notification.deliver", "acked": False,
                                           "frozenPayload": {"decisionId": decision}, **fields}
        group = {"tasks": {"task-b": {"awaitingRemoteRecheck": True}}, "decisions": {
            "mine": {"status": "open", "taskId": "task-b"}, "done": {"status": "resolved", "taskId": "task-b"},
            "other": {"status": "open", "taskId": "task-c"}}, "outbox": [item("mine"), item("other"), item("mine", acked=True)]}
        guard.close_questions(group, "task-b", "settle")
        self.assertIs(group["tasks"]["task-b"]["awaitingRemoteRecheck"], False)
        self.assertEqual({key: row["status"] for key, row in group["decisions"].items()},
                         {"mine": "superseded", "done": "resolved", "other": "open"})
        self.assertEqual([row.get("state") for row in group["outbox"]], ["superseded", None, None])


class OpenNames(KerriganFixture):
    """The rule of `NameTests` through the commands."""

    def listed(self, name, *reads):
        shown = self.project(PROJECT_A, self.repo, name, repositoryIdentity=None)
        hidden = self.project(PROJECT_B, self.other, "Repo B")
        page = self.listing([shown, {**hidden, "repositoryIdentity": reduced(IDENTITIES[name])}])
        return self.saved([*page, *({"read": {**hidden, "repositoryIdentity": identity}} for identity in reads)])

    def test_every_command_waits_for_the_open_identity(self):
        self.start()
        wanted = [{"tool": "t3_project_read", "args": {"projectId": PROJECT_B}}]
        for ordinal, (name, identity) in enumerate(IDENTITIES.items(), 1):
            proof = self.proof([(ordinal, "human", WORDING)], active=ordinal)
            for command, run in (
                    ("resolve", lambda options: self.cross("resolve", *options)),
                    ("discover", lambda options: self.cross("discover", *options)),
                    ("Kerrigan", lambda options: json.loads(self.invoke(
                        "request", *self.hub_args(), *proof, *options).stdout))):
                with self.subTest(name, command=command):
                    seen = [run(["--projects", self.listed(name, *reads), "--name", name])
                            for reads in ((), (None,), (None, identity))]
                    self.assertEqual([found["outcome"] for found in seen],
                                     ["evidence_required", "evidence_required", "ambiguous"])
                    self.assertEqual([found["calls"] for found in seen[:2]], [wanted, wanted])
                    self.assertEqual(len({found.get("label") for found in seen}), 1)


class SessionTests(CrossRepoFixture):
    def setUp(self):
        super().setUp()
        self.gid = self.source()
        self.record = self.group(self.gid)

    def active(self):
        found = guard.enabled_session(self.repo, self.record)
        return found and found[1]

    def test_sessions_of_the_real_script(self):
        self.assertIsNone(self.active())
        before = os.umask(0o022)
        try:
            for selector in (["--coordinator", "default"], ["--coordinator", f"group-{self.gid}"], ["--coordinator", LEAD],
                             ["--group", self.gid, "--target-ref", "refs/heads/main"]):
                self.autonomous("enable", *selector)
                # Each one is earlier in the order of the contract than those before it.
                self.assertEqual(self.active(), selector)
            for selector in ([], ["--group", self.gid, "--target-ref", "refs/heads/main"], ["--coordinator", LEAD],
                             ["--coordinator", f"group-{self.gid}"]):
                self.autonomous("disable", *(selector or ["--coordinator", "default"]))
        finally:
            os.umask(before)
        self.assertIsNone(self.active())
        self.autonomous("enable")
        self.assertEqual(self.active(), ["--coordinator", "default"])
        self.autonomous("enable", "--coordinator", "somebody-else")
        self.autonomous("disable", "--coordinator", "default")
        self.assertIsNone(self.active())

    def test_a_file_that_proves_nothing_is_damage(self):
        path = Path(self.enable(self.gid)["STATE_FILE"])
        good = json.loads(path.read_text())
        disabled = {"enabled": False, "status": "disabled"}
        path.write_text(json.dumps({**good, **disabled}))
        self.assertIsNone(self.active())
        for change in ({"schemaVersion": True}, {"schemaVersion": 2}, {"enabled": 0}, {"status": "active"}, {"sessionId": "a..b"},
                       {"sessionId": ""}, {"coordinatorThreadId": None}, {"projectKey": "x"}, {"coordinatorKey": "x"},
                       {"groupId": "g-x"}, {"targetRef": "refs/heads/dev"}):
            with self.subTest(change):
                path.write_text(json.dumps({**good, **disabled, **change}))
                with self.assertRaisesRegex(ValueError, "cannot verify the autonomous session groups/"):
                    self.active()
        path.write_text("{")
        self.assertRaises(ValueError, self.active)
        real = path.with_name("moved")
        path.rename(real)
        path.symlink_to(real)
        self.assertRaises(ValueError, self.active)

    def test_a_session_of_another_owner_under_this_name_is_damage(self):
        path = Path(self.autonomous("enable", "--coordinator", LEAD)["STATE_FILE"])
        path.write_text(json.dumps({**json.loads(path.read_text()), "coordinatorThreadId": "another"}))
        self.assertRaisesRegex(ValueError, "owner", self.active)

    def test_the_question(self):
        self.enable(self.gid)
        ask = lambda **fields: guard.confirmation(self.repo, self.record, **{
            "route": "launch", "target": [("Project", PROJECT_B)], "request": "r", "trigger": None, **fields})
        self.assertIsNone(ask(trigger="asked"))
        item = ask()["pendingItem"]
        self.assertEqual(item["threadLink"], self.record["leadLink"])
        self.assertEqual(ask()["pendingItem"], item)
        for change in ({"route": "dispatch"}, {"request": "r2"}, {"target": [("Project", "p")]}):
            self.assertNotEqual(ask(**change)["pendingItem"]["dedupeKey"], item["dedupeKey"])
        self.record["leadLink"] = ""
        self.assertEqual(ask()["pendingItem"]["threadLink"], LEAD)


class ReviewTests(CrossRepoFixture):
    """Regressions found in review."""

    def test_one_lead_in_two_active_groups_is_refused(self):
        self.source()
        first = self.coordinator()
        second = self.coordinator("another-lead", stream="v2")
        self.edit(second, lambda group: group.update(leadThreadId=LEAD_B), repo=self.other)
        reads = self.read()
        error = self.run_failure(["python3", "-B", CLI, "discover", *self.selection(), *reads], self.repo)
        self.assertIn("name the same lead", error)
        self.edit(second, lambda group: group.update(status="closed"), repo=self.other)
        found = self.cross("discover", *self.selection(), *reads)
        self.assertEqual([row["groupId"] for row in found["candidates"]], [first])

    def test_a_rejected_launch_is_not_ready_again(self):
        gid = self.source()
        planned = self.dispatch(gid)
        command = planned["command"]["commandId"]
        self.submit_planned(planned)
        self.assertEqual(self.dispatch(gid), planned)
        self.claimed(gid, command)
        self.finish(gid, command, "--status", "rejected")
        self.assertEqual(self.dispatch(gid), {"outcome": "launch_rejected", "commandId": command})
        self.assertEqual(self.dispatch(gid, request="request-2")["outcome"], "ready")

    def test_the_skills_follow_the_routing_contract(self):
        root = Path(__file__).resolve().parents[1]
        skill = (root / "skills/t3-branch-coordinator/SKILL.md").read_text()
        routing = skill.split("### Cross-repo routing", 1)[1].split("\n### ", 1)[0]
        rules = {name: next(line for line in routing.splitlines() if line.strip().startswith(f"- **`{name}`**"))
                 for name in ("one", "many", "none")}
        self.assertRegex(rules["one"], "`handoff` directly, without a routing question")
        for name in ("many", "none"):
            self.assertRegex(rules[name], r"\bask\b")
        recovery = (root / "references/cross-repo.md").read_text().split("## 10. Recovery", 1)[1].split("\n## ", 1)[0]
        for line in recovery.splitlines():
            if "repeat the identical call" in line:
                self.assertIn("on this machine", line)
        dispatcher = (root / "skills/t3-branch-dispatcher/SKILL.md").read_text()
        self.assertIn("Never repeat one to a linked environment", dispatcher)


class SelectionTests(CrossRepoFixture):
    def test_match_order_and_unchecked_projects(self):
        nested, tree = self.other / "sub", self.linked_worktree(self.other, "tree-b")
        nested.mkdir()
        outside = self.tmp / "plain"
        outside.mkdir()
        gone = self.project("gone", self.tmp / "gone")
        rows = self.rows(self.project("tree", tree, "Repo B"), self.project("plain", outside), gone)
        choose = lambda *how, **fields: self.cross("resolve", *self.selection(*how, rows=fields.get("rows", rows)))
        self.assertEqual(choose("--project", "tree")["projectId"], "tree")
        self.assertEqual(choose("--path", tree)["projectId"], "tree")
        found = choose("--path", nested)
        self.assertEqual((found["outcome"], found["projectId"], len(found["projects"])), ("local", PROJECT_B, 2))
        self.assertEqual(found["unchecked"], [{"projectId": "gone", "workspaceRoot": str(self.tmp / "gone")}])
        two = [*rows[:1], rows[2], self.project("tree-2", self.linked_worktree(self.other, "tree-c"))]
        self.assertIsNone(choose("--path", nested, rows=two)["projectId"])
        self.assertEqual(choose("--project", "plain")["outcome"], "not_a_repository")
        self.assertEqual(choose("--path", self.repo)["outcome"], "same_repository")
        self.assertEqual(choose("--name", "repo b")["outcome"], "ambiguous")
        self.assertEqual(choose("--name", "unknown")["outcome"], "not_registered")
        self.cross("resolve", *self.selection("--project", "gone", rows=rows), expected=2)
        self.cross("resolve", *self.selection("--path", self.tmp / "gone", rows=rows), expected=2)

    def test_linked_environments(self):
        self.assertEqual(self.cross("resolve", *self.linked_selection())["outcome"], "remote_only")
        links = self.saved({"environmentId": OWN_ENVIRONMENT, "links": [{"environmentId": LINKED}]})
        listed = self.saved(self.listing([self.project("far", "/srv/b")]))
        common = ["--environment-links", links]
        found = self.cross("resolve", *self.selection("--project", "far"), *common)
        self.assertEqual((found["outcome"], found["linkedUnchecked"]), ("not_registered", [LINKED]))
        far = self.cross("resolve", *self.selection("--project", "far"), *common, "--linked-projects", f"{LINKED}={listed}")
        self.assertEqual((far["outcome"], far["environmentId"]), ("remote_only", LINKED))
        exact = [*self.selection("--path", "/srv/b"), *common, "--environment", LINKED, "--linked-projects", f"{LINKED}={listed}"]
        self.assertEqual(self.cross("resolve", *exact)["projectId"], "far")
        self.cross("resolve", *self.selection(), *common, "--environment", "unknown", expected=2)
        self.cross("resolve", *self.selection(), *common, "--linked-projects", f"{OWN_ENVIRONMENT}={listed}", expected=2)


if __name__ == "__main__":
    unittest.main()
