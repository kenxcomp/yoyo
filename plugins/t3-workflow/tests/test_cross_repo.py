"""Business contracts for cross-repository routing through the public CLI."""

from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

from cross_repo_support import (
    AUTONOMOUS, BRIEF, CLI, DISPATCHER, DISPATCHER_B, LEAD, LEAD_B, LINKED,
    OWN_ENVIRONMENT, PROJECT_A, PROJECT_B, ROOT, SHAPES, CrossRepoFixture, git_snapshot, link,
)
from communication import group_store

sys.path.insert(0, str(ROOT / "model-settings"))
from settings import Settings

MAIN = "refs/heads/main"
SECOND = "mcp:launch:second-b"
TRIGGER = "Send the export requirement to Repo B now."
HEADINGS = {
    "Goal": "goal",
    "Locked decisions": "lockedDecisions",
    "Non-Goals": "nonGoals",
    "Context": "context",
    "Cross-repo contracts": "contracts",
    "Acceptance evidence": "acceptanceEvidence",
    "Remaining assumptions": "assumptions",
}


class RouteFixture(CrossRepoFixture):
    def run_process(self, argv, repo, *, data=None, timeout=20, expected=0):
        if expected != 2 or CLI not in argv:
            return super().run_process(argv, repo, data=data, timeout=timeout, expected=expected)
        result = subprocess.run(list(map(str, argv)), cwd=repo, text=True, input=data,
                                capture_output=True, timeout=timeout)
        self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
        self.assertRegex(result.stderr, r"\At3-cross-repo: [^\n]+\n?\Z")
        return result.stdout

    def outcome(self, name, result):
        self.assertEqual(result["outcome"], name)
        return result

    def discover(self, *args, expected=0, selection=None):
        return self.cross("discover", *(selection or self.selection()), *args, expected=expected)

    def candidate(self, gid, thread=LEAD_B, target=MAIN, stream=""):
        return {"groupId": gid, "threadId": thread, "targetRef": target, "stream": stream,
                "projectId": PROJECT_B, "link": link(thread)}

    def read_without_link(self, thread=LEAD_B, **fields):
        data = self.thread(thread, **fields)
        del data["thread"]["link"]
        return ["--read", f"{thread}={self.saved(data)}"]

    def takeover(self):
        return self.bootstrap(repo=self.other, project=PROJECT_B, lead=SECOND, dispatcher=None,
                              extra=("--takeover",))

    def evidence(self, result, reason, *, thread=LEAD_B, environment=None):
        self.outcome("evidence_required", result)
        args = {"threadId": thread}
        if environment:
            args["environmentId"] = environment
        self.assertEqual(result["calls"], [{"tool": "t3_thread_read", "args": args}])
        self.assertEqual(result["missing"], [{"threadId": thread, "reason": reason}])

    def handoff(self, gid, candidate, *read, expected=0, **request):
        return self.cross("handoff", *self.selection(), "--candidate", self.file(candidate),
                          *read, *self.request(gid, **request), expected=expected)

    def named(self, gid, *read, environment=None, expected=0, **request):
        linked = ("--environment", environment) if environment else ()
        return self.cross("handoff", "--named-thread", LEAD_B, *linked, *read,
                          *self.request(gid, **request), expected=expected)

    def launch(self, gid, *extra, env=None, expected=0, **request):
        return self.cross("launch", *self.selection(), "--branch", "main", *extra,
                          *self.request(gid, **request), env=env, expected=expected)

    def assert_message(self, result, message, form, target, source, *, prefix=""):
        self.assertRegex(result["handoffId"], r"^xh-.+")
        marker = f"T3_CROSS_REPO_HANDOFF_V1 {result['handoffId']}"
        self.assertTrue(message.startswith(prefix + marker + "\n"), message)
        parts = re.split(r"^## (.+)$", message, flags=re.MULTILINE)
        self.assertEqual(parts[1::2], ["Source", "Target", *HEADINGS, "Receiver rules"])
        sections = dict(zip(parts[1::2], parts[2::2]))
        self.assertCountEqual(sections["Source"].strip().splitlines(), [
            f"- Project: {PROJECT_A}", f"- Group: {source}", f"- Lead thread: {LEAD}",
            f"- Link: {link(LEAD)}",
        ])
        self.assertCountEqual(sections["Target"].strip().splitlines(), [f"- Form: {form}", *target])
        for heading, field in HEADINGS.items():
            values = BRIEF[field]
            for value in [values] if isinstance(values, str) else values:
                self.assertIn(value, sections[heading])
        self.assertTrue(sections["Receiver rules"].strip())

    def call_args(self, result, tool, prefix):
        self.outcome("ready", result)
        self.assertEqual(set(result["hostCall"]), {"tool", "args"})
        self.assertEqual(result["hostCall"]["tool"], tool)
        args = result["hostCall"]["args"]
        self.assertRegex(args["clientRequestId"], f"^{prefix}.+")
        return args


class DiscoveryTests(RouteFixture):
    def test_candidate_counts_and_order(self):
        with self.subTest(count=0):
            result = self.outcome("none", self.discover())
            self.assertEqual(result["candidates"], [])
            self.assertEqual(result["activeGroups"], [])
        second = self.coordinator(SECOND, target="release")
        with self.subTest(count=1):
            result = self.outcome("one", self.discover(*self.read(SECOND)))
            self.assertEqual(result["candidates"], [
                self.candidate(second, SECOND, "refs/heads/release"),
            ])
        first = self.coordinator()
        with self.subTest(count=2):
            result = self.outcome("many", self.discover(*self.read(SECOND), *self.read()))
            self.assertEqual(result["candidates"], [
                self.candidate(first), self.candidate(second, SECOND, "refs/heads/release"),
            ])
            self.assertCountEqual(result["activeGroups"], [first, second])

    def test_closed_group_needs_no_read(self):
        gid = self.coordinator()
        self.close(gid, repo=self.other, lead=LEAD_B)
        result = self.outcome("none", self.discover())
        self.assertEqual(result["activeGroups"], [])
        self.assertEqual(result["candidates"], [])

    def test_inactive_leads(self):
        gid = self.coordinator()
        for reason, read in (
            ("settled", self.read(settled=True)), ("archived", self.read(archived=True)),
            ("deleted", self.deleted()),
        ):
            with self.subTest(reason=reason):
                result = self.outcome("none", self.discover(*read))
                self.assertEqual(result["inactive"], [
                    {"groupId": gid, "threadId": LEAD_B, "targetRef": MAIN, "stream": "", "reason": reason},
                ])
                self.assertEqual(result["activeGroups"], [gid])

    def test_filters_and_other_active(self):
        default = self.coordinator()
        named = self.coordinator(SECOND, stream="Export")
        third = "release-lead"
        release = self.coordinator(third, target="release")
        evidence = [*self.read(), *self.read(SECOND), *self.read(third)]
        for filters, selected, others in (
            (("--branch", "main"), [default, named], [release]),
            (("--branch", "main", "--stream", "Export"), [named], [default, release]),
            (("--branch", "main", "--stream", "eXPORT"), [named], [default, release]),
            (("--branch", "main", "--stream", ""), [default], [named, release]),
        ):
            with self.subTest(filters=filters):
                result = self.outcome("many" if len(selected) == 2 else "one",
                                      self.discover(*filters, *evidence))
                self.assertEqual([row["groupId"] for row in result["candidates"]], selected)
                self.assertCountEqual([row["groupId"] for row in result["otherActive"]], others)
                self.assertCountEqual(result["activeGroups"], [default, named, release])

    def test_stream_without_branch_is_error(self):
        self.discover("--stream", "Export", expected=2)

    def test_recorded_roles_and_subagents_are_excluded(self):
        source = self.source()
        self.launch_record(source, worker="source-worker")
        self.rotate(source, "rotated-dispatcher")
        self.edit(source, lambda record: record.update(historicalExcludedWorkers=["historical"]))
        self.flow_record("legacy-owner", worker="orphan")
        owner = self.coordinator("other-lead", dispatcher=DISPATCHER_B)
        self.launch_record(owner, repo=self.other, dispatcher=DISPATCHER_B, worker="target-worker")
        cases = {
            DISPATCHER_B: "dispatcher", DISPATCHER: "retired_dispatcher",
            "target-worker": "worker", "source-worker": "worker", "historical": "historical_worker",
            "orphan": "orphan_worker", "child": "subagent",
        }
        groups = {thread: self.coordinator(thread, stream=f"case-{i}")
                  for i, thread in enumerate(cases)}
        result = self.outcome("one", self.discover(
            *self.read("other-lead"), *self.read("child", relationshipToParent="subagent")))
        self.assertEqual([row["groupId"] for row in result["candidates"]], [owner])
        self.assertEqual({row["threadId"]: (row["groupId"], row["reason"]) for row in result["excluded"]},
                         {thread: (groups[thread], reason) for thread, reason in cases.items()})

    def test_unbound_chat_read_does_not_create_candidate(self):
        result = self.outcome("none", self.discover(*self.read("ordinary-chat")))
        self.assertEqual(result["candidates"], [])

    def test_missing_and_stale_read_request_evidence(self):
        gid = self.coordinator()
        for reason, read in (("read", []), ("stale", self.read(age=301))):
            with self.subTest(reason=reason):
                result = self.discover(*read)
                self.evidence(result, reason)
                self.assertEqual(result["activeGroups"], [gid])

    def test_malformed_reads_are_errors(self):
        self.coordinator()
        missing = self.thread(LEAD_B)
        del missing["thread"]["relationshipToParent"]
        for case, read in {
            "missing thread": {}, "wrong thread": self.thread(SECOND),
            "non-boolean status": self.thread(LEAD_B, settled="false"),
            "missing relationship": missing, "bad relationship": self.thread(LEAD_B, relationshipToParent=42),
            "foreign project": self.thread(LEAD_B, PROJECT_A),
        }.items():
            with self.subTest(case=case):
                self.discover("--read", f"{LEAD_B}={self.saved(read)}", expected=2)

    def test_missing_link_requests_evidence(self):
        self.coordinator(lead_link="")
        self.evidence(self.discover(*self.read_without_link()), "link")

    def test_current_recorded_link_fills_missing_host_link(self):
        gid = self.coordinator()
        result = self.outcome("one", self.discover(*self.read_without_link()))
        self.assertEqual(result["candidates"], [self.candidate(gid)])

    def test_takeover_old_link_requests_evidence_for_new_lead(self):
        gid = self.coordinator()
        self.assertEqual(self.takeover(), gid)
        self.assertEqual(self.group(gid, self.other)["leadLink"], link(LEAD_B))
        self.evidence(self.discover(*self.read_without_link(SECOND)), "link", thread=SECOND)

    def test_settled_lead_needs_no_link_beside_candidate(self):
        inactive = self.coordinator(lead_link="")
        healthy = self.coordinator(SECOND, stream="report")
        result = self.outcome("one", self.discover(*self.read_without_link(settled=True), *self.read(SECOND)))
        self.assertEqual(result["candidates"], [self.candidate(healthy, SECOND, stream="report")])
        self.assertEqual([(row["groupId"], row["reason"]) for row in result["inactive"]],
                         [(inactive, "settled")])

    def test_damaged_group_in_another_slot_fails_closed(self):
        self.coordinator()
        self.coordinator(SECOND, target="release")
        path = group_store.group_path(self.other, "release")
        original = path.read_bytes()
        for damage in ("corrupt", "unreadable", "misnamed", "unsafe", "dangling"):
            with self.subTest(damage=damage):
                moved = path.with_name("misnamed.json")
                try:
                    if damage == "corrupt":
                        path.write_text("{")
                    elif damage == "unreadable":
                        path.unlink()
                        path.mkdir(mode=0o700)
                    elif damage == "misnamed":
                        path.rename(moved)
                    else:
                        path.unlink()
                        path.symlink_to(self.file(json.loads(original)) if damage == "unsafe"
                                        else self.tmp / "absent-record")
                    self.discover("--branch", "main", *self.read(), expected=2)
                finally:
                    if moved.exists():
                        moved.rename(path)
                    if path.is_symlink():
                        path.unlink()
                    if path.is_dir():
                        path.rmdir()
                    path.write_bytes(original)
                    path.chmod(0o600)

    def test_dangling_group_store_fails_closed(self):
        root = self.other / ".git/t3-project-groups-v1"
        root.rename(self.tmp / "original-store")
        root.symlink_to(self.tmp / "absent-store", target_is_directory=True)
        self.discover(expected=2)

    def test_corrupt_flow_or_open_envelope_in_either_repository_fails_closed(self):
        source = self.source()
        target = self.coordinator(dispatcher=DISPATCHER_B)
        paths = [self.flow_record("legacy-owner")]
        target_flow = self.other / ".git/t3-flow-v1/damaged.json"
        paths.append(target_flow)
        for repo, gid in ((self.repo, source), (self.other, target)):
            command = self.command(gid, "task.launch", "pending", transportMode="local-direct-legacy")
            self.flow("group", "submit", "--file", self.file(command), "--no-send", repo=repo)
            paths.append(group_store.command_file_path(repo, gid, "pending"))

        for path in paths:
            with self.subTest(path=path.relative_to(self.tmp)):
                original = path.read_bytes() if path.exists() else None
                path.write_text("{")
                path.chmod(0o600)
                try:
                    self.discover(*self.read(), expected=2)
                finally:
                    if original is None:
                        path.unlink()
                    else:
                        path.write_bytes(original)

    def test_missing_bad_status_and_duplicate_id_are_errors(self):
        first = self.coordinator()
        second = self.coordinator(SECOND, stream="report")
        path = group_store.group_path(self.other, "main", stream="report")
        original = path.read_text()
        missing = self.group(second, self.other)
        del missing["status"]
        for case, record in {
            "missing status": missing,
            "bad status": {**missing, "status": "unknown"},
            "duplicate ID": {**missing, "status": "active", "groupId": first,
                             "groupScopeId": f"group-{first}"},
        }.items():
            with self.subTest(case=case):
                path.write_text(json.dumps(record))
                self.discover("--branch", "main", "--stream", "", *self.read(), expected=2)


class ResolutionTests(RouteFixture):
    def test_select_by_id_path_and_linked_worktree_path(self):
        tree = self.linked_worktree(self.other, "repo-b-worktree")
        other_row = self.project("worktree-project", tree)
        rows = self.rows(other_row)
        expected_projects = [
            {"projectId": row["id"], "title": row["title"], "workspaceRoot": row["workspaceRoot"]}
            for row in rows[1:]
        ]
        for selection, project, directory in (
            (("--project", PROJECT_B), PROJECT_B, self.other),
            (("--path", self.other), PROJECT_B, self.other),
            (("--path", tree), "worktree-project", tree),
            (("--project", "worktree-project"), "worktree-project", tree),
        ):
            with self.subTest(selection=selection):
                result = self.outcome("local", self.cross("resolve", *self.selection(*selection, rows=rows)))
                self.assertEqual(result["repository"], str(self.other / ".git"))
                self.assertEqual(result["projectId"], project)
                self.assertEqual(result["workspaceRoot"], str(directory))
                self.assertCountEqual(result["projects"], expected_projects)

    def test_path_prefers_the_main_registered_checkout(self):
        tree = self.linked_worktree(self.other, "unregistered-worktree")
        registered = self.linked_worktree(self.other, "registered-worktree")
        rows = self.rows(self.project("other-worktree-project", registered))
        result = self.outcome("local", self.cross("resolve", *self.selection("--path", tree, rows=rows)))
        self.assertEqual(result["projectId"], PROJECT_B)

    def test_multiple_projects_without_preferred_checkout_require_launch_choice(self):
        given = self.linked_worktree(self.other, "unregistered")
        roots = [self.linked_worktree(self.other, name) for name in ("first", "second")]
        rows = [self.project(f"project-{index}", root) for index, root in enumerate(roots)]
        selection = self.selection("--path", given, rows=rows)
        gid = self.source()
        with self.subTest(command="resolve"):
            result = self.outcome("local", self.cross("resolve", *selection))
            self.assertIsNone(result["projectId"])
            self.assertIsNone(result["workspaceRoot"])
        with self.subTest(command="discover"):
            coord = self.coordinator()
            result = self.outcome("one", self.discover(*self.read(), selection=selection))
            self.assertEqual([row["groupId"] for row in result["candidates"]], [coord])
        with self.subTest(command="launch"):
            self.outcome("ambiguous", self.cross("launch", *selection, "--branch", "report",
                                               *self.request(gid)))

    def test_name_match_requires_confirmation(self):
        other = self.new_repo("second-match")
        duplicate = self.project("same-title", other, "Repo B")
        for name, rows, identities in (
            ("Repo B", self.rows(), [PROJECT_B]),
            ("repo-b", self.rows(), [PROJECT_B]),
            ("Repo B", self.rows(duplicate), [PROJECT_B, "same-title"]),
        ):
            with self.subTest(name=name, identities=identities):
                result = self.outcome("ambiguous", self.cross("resolve", *self.selection("--name", name,
                                                                                        rows=rows)))
                self.assertCountEqual([row["projectId"] for row in result["candidates"]], identities)

    def test_inactive_projects_are_unregistered(self):
        for field in ("archivedAt", "deletedAt"):
            with self.subTest(field=field):
                rows = [self.project(PROJECT_B, self.other, **{field: "2026-01-01T00:00:00Z"})]
                self.outcome("not_registered", self.cross("resolve", *self.selection(rows=rows)))

    def test_unlisted_project_reports_unchecked_linked_environment(self):
        links = {**SHAPES["environmentLinks"], "links": [{"environmentId": LINKED}]}
        result = self.outcome("not_registered", self.cross(
            "resolve", *self.selection(rows=self.rows()[:1]), "--environment-links", self.file(links)))
        self.assertEqual(result["unchecked"], [])
        self.assertIsInstance(result["linkedUnchecked"], list)
        self.assertEqual(len(result["linkedUnchecked"]), 1)
        self.assertIn(json.dumps(LINKED), json.dumps(result["linkedUnchecked"]))

    def test_linked_selection_by_path_or_id_needs_no_local_checkout(self):
        remote_root = "/srv/sample/repo-b"
        for method in ("explicit ID", "implicit ID", "exact path"):
            with self.subTest(method=method):
                selection = self.linked_selection(root=remote_root)
                if method == "implicit ID":
                    del selection[4:6]
                elif method == "exact path":
                    selection[2:4] = ["--path", remote_root]
                result = self.outcome("remote_only", self.cross("resolve", *selection))
                self.assertEqual({key: result[key] for key in ("environmentId", "projectId", "workspaceRoot")},
                                 {"environmentId": LINKED, "projectId": "project-linked",
                                  "workspaceRoot": remote_root})

    def test_discover_returns_resolution_outcome_without_reads(self):
        for name, selection in (
            ("remote_only", self.linked_selection()),
            ("same_repository", self.selection("--project", PROJECT_A)),
            ("not_registered", self.selection("--project", "unknown")),
        ):
            with self.subTest(name=name):
                self.outcome(name, self.discover(selection=selection))

    def test_same_repository_via_worktree(self):
        worktree = self.linked_worktree(self.repo, "source-worktree")
        self.outcome("same_repository", self.cross("resolve", *self.selection("--path", worktree)))

    def test_registered_folder_outside_git(self):
        folder = self.tmp / "folder"
        folder.mkdir()
        result = self.outcome("not_a_repository", self.cross(
            "resolve", *self.selection(rows=[self.project(PROJECT_B, folder)])))
        self.assertEqual((result["projectId"], result["workspaceRoot"]), (PROJECT_B, str(folder)))

    def test_unrelated_broken_checkouts_are_only_unchecked(self):
        for name, root in self.broken_checkouts().items():
            with self.subTest(case=name):
                rows = self.rows(self.project("broken", root))
                result = self.outcome("local", self.cross("resolve", *self.selection(rows=rows)))
                self.assertEqual(result["unchecked"], [{"projectId": "broken", "workspaceRoot": str(root)}])
                self.assertEqual(result["projectId"], PROJECT_B)

    def test_requested_broken_checkout_is_error(self):
        for name, root in self.broken_checkouts().items():
            for how in (("--project", "broken"), ("--path", root)):
                with self.subTest(case=name, selector=how[0]):
                    rows = self.rows(self.project("broken", root))
                    self.cross("resolve", *self.selection(*how, rows=rows), expected=2)

    def broken_checkouts(self):
        repo = self.new_repo("broken-worktree-owner")
        worktree = self.linked_worktree(repo, "broken-worktree")
        (repo / ".git").rename(self.tmp / "moved-git")
        return {"missing folder": self.tmp / "absent-project", "broken worktree": worktree}

    def test_complete_project_page_chain(self):
        pages = self.listing(self.rows()[:1], self.rows()[1:])
        result = self.outcome("local", self.cross("resolve", "--projects", self.file(pages),
                                                 "--project", PROJECT_B))
        self.assertEqual(result["projectId"], PROJECT_B)

    def test_incomplete_or_conflicting_project_listings_are_errors(self):
        pages = self.listing(self.rows()[:1], self.rows()[1:])
        skipped = deepcopy(pages)
        skipped[1]["requestedCursor"] = 19
        repeated = deepcopy(pages)
        repeated[1]["page"]["nextCursor"] = 2
        repeated.append(deepcopy(pages[1]))
        missing_key = deepcopy(pages)
        del missing_key[1]["page"]["nextCursor"]
        invalid = self.project(PROJECT_B, self.other, deletedAt=False)
        conflict = self.project(PROJECT_B, self.other, "Other title")
        for name, listing in {
            "missing first": pages[1:], "missing last": pages[:1], "cursor gap": skipped,
            "repeated cursor": repeated, "missing nextCursor": missing_key,
            "conflicting rows": self.listing(self.rows(), [conflict]),
            "malformed project": self.listing([invalid]),
        }.items():
            with self.subTest(case=name):
                self.cross("resolve", "--projects", self.file(listing), "--project", PROJECT_B, expected=2)

    def test_malformed_environment_links_are_errors(self):
        for value in ({}, {"environmentId": False, "links": []},
                      {"environmentId": OWN_ENVIRONMENT, "links": {}},
                      {"environmentId": OWN_ENVIRONMENT, "links": [False]},
                      {"environmentId": OWN_ENVIRONMENT, "links": [{"environmentId": 42}]}):
            with self.subTest(value=value):
                self.cross("resolve", *self.selection(), "--environment-links", self.file(value), expected=2)


class HandoffTests(RouteFixture):
    def test_existing_exact_call_and_message(self):
        gid = self.source()
        candidate = self.candidate(self.coordinator())
        result = self.handoff(gid, candidate, *self.read())
        args = self.call_args(result, "t3_thread_send", "xrepo-send-")
        self.assertEqual(set(args), {"threadId", "mode", "clientRequestId", "message"})
        self.assertEqual((args["threadId"], args["mode"]), (LEAD_B, "queue"))
        self.assertEqual(result["target"]["link"], candidate["link"])
        self.assert_message(result, args["message"], "existing", [
            f"- Group: {candidate['groupId']}", f"- Target ref: {MAIN}", "- Stream: (default)",
            f"- Lead thread: {LEAD_B}",
        ], gid)

    def test_identical_repeat_uses_same_handoff_and_call(self):
        gid = self.source()
        candidate = self.candidate(self.coordinator())
        one = self.outcome("ready", self.handoff(gid, candidate, *self.read()))
        two = self.outcome("ready", self.handoff(gid, candidate, *self.read()))
        self.assertEqual((one["handoffId"], one["hostCall"]), (two["handoffId"], two["hostCall"]))

    def assert_changed(self, change):
        gid = self.source()
        candidate = self.candidate(self.coordinator())
        original = self.handoff(gid, candidate, *self.read())
        read = change(candidate["groupId"])
        changed = self.outcome("target_changed", self.handoff(gid, candidate, *read))
        self.outcome("ready", original)
        self.assertEqual(changed["handoffId"], original["handoffId"])
        self.assertTrue(changed["reason"])

    def test_closed_target_preserves_original_handoff_id(self):
        def close_target(gid):
            self.close(gid, repo=self.other, lead=LEAD_B)
            return self.read()
        self.assert_changed(close_target)

    def test_taken_over_target_preserves_original_handoff_id(self):
        def replace_target(_gid):
            self.takeover()
            return self.read()
        self.assert_changed(replace_target)

    def test_settled_and_archived_target_preserve_original_handoff_id(self):
        gid = self.source()
        candidate = self.candidate(self.coordinator())
        original = self.handoff(gid, candidate, *self.read())
        for status in ("settled", "archived"):
            with self.subTest(status=status):
                changed = self.outcome("target_changed",
                                       self.handoff(gid, candidate, *self.read(**{status: True})))
                self.outcome("ready", original)
                self.assertEqual(changed["handoffId"], original["handoffId"])
                self.assertTrue(changed["reason"])

    def test_dispatcher_rotation_preserves_delivery(self):
        gid = self.source()
        target = self.coordinator(dispatcher=DISPATCHER_B)
        candidate = self.candidate(target)
        original = self.handoff(gid, candidate, *self.read())
        self.bind(target, "dispatcher-replacement", repo=self.other,
                  extra=("--rotate", "--dead-evidence", "test"))
        repeated = self.outcome("ready", self.handoff(gid, candidate, *self.read()))
        self.outcome("ready", original)
        self.assertEqual((repeated["handoffId"], repeated["hostCall"]),
                         (original["handoffId"], original["hostCall"]))

    def test_rebootstrap_under_same_lead_changes_identity(self):
        gid = self.source()
        first = self.coordinator()
        original = self.handoff(gid, self.candidate(first), *self.read())
        self.close(first, repo=self.other, lead=LEAD_B)
        second = self.coordinator()
        self.assertNotEqual(first, second)
        current = self.outcome("ready", self.handoff(gid, self.candidate(second), *self.read()))
        self.outcome("ready", original)
        self.assertNotEqual(current["handoffId"], original["handoffId"])
        self.assertNotEqual(current["hostCall"]["args"]["clientRequestId"],
                            original["hostCall"]["args"]["clientRequestId"])

    def test_handoff_uses_sixty_second_evidence_limit(self):
        gid = self.source()
        candidate = self.candidate(self.coordinator())
        self.evidence(self.handoff(gid, candidate, *self.read(age=61)), "stale")

    def test_handoff_requires_a_current_link(self):
        gid = self.source()
        candidate = self.candidate(self.coordinator(lead_link=""))
        self.evidence(self.handoff(gid, candidate, *self.read_without_link()), "link")

    def test_requirement_brief_is_closed_and_nonempty(self):
        gid = self.source()
        candidate = self.candidate(self.coordinator())
        for case, brief in {
            "missing": {key: value for key, value in BRIEF.items() if key != "goal"},
            "empty text": {**BRIEF, "goal": ""},
            "empty list": {**BRIEF, "contracts": []},
            "empty item": {**BRIEF, "nonGoals": [""]},
            "extra": {**BRIEF, "extra": "not allowed"},
        }.items():
            with self.subTest(case=case):
                self.handoff(gid, candidate, *self.read(), brief=brief, expected=2)

    def test_named_target_uses_only_read_evidence(self):
        gid = self.source()
        # A corrupt Repo B store must not influence either named form.
        self.coordinator()
        group_store.group_path(self.other, "main").write_text("{")
        for env in (None, LINKED):
            with self.subTest(environment=env):
                result = self.named(gid, *self.read(), environment=env)
                args = self.call_args(result, "t3_thread_send", "xrepo-send-")
                self.assertEqual(result["targetSource"], "user_named")
                self.assertEqual(result["target"]["link"], link(LEAD_B))
                expected = {"threadId": LEAD_B, "mode": "queue"}
                if env:
                    expected["environmentId"] = env
                self.assertEqual({key: value for key, value in args.items()
                                  if key not in ("message", "clientRequestId")}, expected)
                self.assert_message(result, args["message"], "named", [
                    f"- Thread: {LEAD_B}", f"- Environment: {env or 'local'}",
                ], gid)

    def test_named_target_requires_read_in_selected_environment(self):
        gid = self.source()
        for env in (None, LINKED):
            with self.subTest(environment=env):
                self.evidence(self.named(gid, environment=env), "read", environment=env)

    def test_named_dead_thread_is_refused(self):
        gid = self.source()
        for reason, evidence in (
            ("deleted", self.deleted()), ("settled", self.read(settled=True)),
            ("archived", self.read(archived=True)), ("subagent", self.read(relationshipToParent="subagent")),
        ):
            with self.subTest(reason=reason):
                self.outcome("target_changed", self.named(gid, *evidence, environment=LINKED))


class DefaultBranchTests(RouteFixture):
    def probe(self, outcome, **fields):
        before = git_snapshot(self.remote)
        result = self.cross("default-branch", *self.selection())
        self.assertEqual(git_snapshot(self.remote), before)
        self.outcome(outcome, result)
        self.assertEqual({key: result[key] for key in fields}, fields)

    def change_remote_head(self):
        self.git(self.other, "push", "-q", "origin", "main:refs/heads/develop")
        self.git(self.remote, "symbolic-ref", "HEAD", "refs/heads/develop")

    def test_local_and_remote_default_agree(self):
        with self.subTest(branch="main"):
            self.probe("resolved", branch="main")
        self.change_remote_head()
        self.git(self.other, "fetch", "-q", "origin")
        self.git(self.other, "remote", "set-head", "origin", "develop")
        with self.subTest(branch="develop"):
            self.probe("resolved", branch="develop")

    def test_missing_local_head_suggests_remote_branch(self):
        self.change_remote_head()
        self.git(self.other, "remote", "set-head", "origin", "--delete")
        self.probe("local_head_missing", suggested="develop")

    def test_stale_cached_head_reports_both_branches(self):
        self.change_remote_head()
        self.probe("head_stale", local="main", remote="develop")

    def test_unreachable_origin_suggests_cached_branch(self):
        self.git(self.other, "remote", "set-url", "origin", self.tmp / "missing-remote")
        self.probe("origin_unreachable", suggested="main")

    def test_remote_without_symbolic_head_suggests_cached_branch(self):
        self.git(self.remote, "update-ref", "--no-deref", "HEAD", "refs/heads/main")
        self.probe("remote_head_missing", suggested="main")

    def test_missing_origin_has_own_outcome(self):
        self.git(self.other, "remote", "remove", "origin")
        self.probe("origin_missing")


class LaunchTests(RouteFixture):
    def save_role(self, repo, model, *, effort="", thread="", task=""):
        settings = Settings(repo, thread, task)
        scope = settings.scope
        with settings.locked():
            data = settings.load()
            data[scope + "s"][settings.keys[scope]] = {
                "HANDOFF": {"provider": "codex", "model": model,
                            "effort": effort, "effortKey": "reasoningEffort"},
            }
            settings.write(data)
        return settings

    def assert_launch(self, gid, result, *, stream="", model=None):
        args = self.call_args(result, "t3_thread_launch", "xrepo-launch-")
        self.assertEqual({key: value for key, value in args.items()
                          if key not in ("message", "clientRequestId")}, {
            "projectId": PROJECT_B,
            "title": "Coordinator main" + (f" / {stream}" if stream else ""),
            "workspaceStrategy": {"type": "worktree", "baseRef": "origin/main", "startFromOrigin": True},
            **({"modelSelection": model} if model else {}),
        })
        self.assert_message(result, args["message"], "new", [
            f"- Project: {PROJECT_B}", f"- Target ref: {MAIN}", f"- Stream: {stream or '(default)'}",
        ], gid, prefix="/t3-branch-coordinator\n\n")
        self.assertNotIn("takeover", args["message"].lower())

    def test_launch_default_and_named_slots_when_role_is_unset(self):
        gid = self.source()
        for stream in ("", "export"):
            with self.subTest(stream=stream):
                args = ("--stream", stream) if stream else ()
                self.assert_launch(gid, self.launch(gid, *args), stream=stream)

    def test_saved_handoff_model_with_optional_reasoning_effort(self):
        gid = self.source()
        for effort in ("", "high"):
            with self.subTest(effort=effort):
                self.save_role(self.other, "gpt-6.2-sol", effort=effort)
                model = {"instanceId": "codex", "model": "gpt-6.2-sol"}
                if effort:
                    model["options"] = {"reasoningEffort": effort}
                self.assert_launch(gid, self.launch(gid), model=model)

    def test_repo_a_model_environment_does_not_scope_repo_b_panel(self):
        gid = self.source()
        source = self.save_role(self.repo, "source-task-model", thread=LEAD, task="task-a")
        self.save_role(self.other, "wrong-thread-model", thread=LEAD, task="task-a")
        self.save_role(self.other, "repo-b-project-model")
        snapshot = self.file({"_routing": {"version": 1, "project": source.keys["project"],
                                           "thread": LEAD, "task": "task-a"}})
        env = {"T3_MODEL_THREAD": LEAD, "T3_MODEL_TASK": "task-a",
               "T3_MODEL_WORKFLOW": snapshot, "T3_MODEL_SNAPSHOT": snapshot}
        self.assert_launch(gid, self.launch(gid, env=env),
                           model={"instanceId": "codex", "model": "repo-b-project-model"})

    def test_panel_failure_is_a_route_error(self):
        gid = self.source()
        settings = self.save_role(self.other, "gpt-6.2-sol")
        settings.path.write_text("{")
        self.launch(gid, expected=2)

    def test_occupied_slot_refuses_for_live_or_inactive_lead(self):
        source = self.source()
        target = self.coordinator()
        for settled in (False, True):
            read = self.read(settled=settled)
            with self.subTest(settled=settled, command="discover"):
                self.outcome("none" if settled else "one", self.discover(*read))
            with self.subTest(settled=settled, command="launch"):
                result = self.outcome("slot_occupied", self.launch(source))
                self.assertEqual({key: result[key] for key in ("groupId", "targetRef", "stream", "threadId", "link")},
                                 {"groupId": target, "targetRef": MAIN, "stream": "",
                                  "threadId": LEAD_B, "link": link(LEAD_B)})
                self.assertNotIn("takeover", json.dumps(result).lower())

    def test_shown_group_on_another_slot_allows_launch(self):
        gid = self.source()
        shown = self.coordinator(target="release")
        self.assert_launch(gid, self.launch(gid, "--shown-group", shown))

    def test_new_unshown_group_requires_rediscovery(self):
        gid = self.source()
        shown = self.coordinator(target="release")
        unshown = self.coordinator(SECOND, stream="export")
        result = self.outcome("groups_changed", self.launch(gid, "--shown-group", shown))
        self.assertCountEqual(result["activeGroups"], [shown, unshown])
        self.assertEqual(result["unshown"], [unshown])

    def test_same_launch_input_produces_stable_output(self):
        gid = self.source()
        one = self.outcome("ready", self.launch(gid))
        two = self.outcome("ready", self.launch(gid))
        self.assertEqual(one, two)

    def test_saved_call_survives_bootstrap_and_model_reconfiguration(self):
        gid = self.source()
        self.save_role(self.other, "first-model")
        plan = self.launch(gid, "--stream", "export")
        saved = self.file(plan)
        original_bytes = saved.read_bytes()
        self.coordinator(stream="export")
        self.save_role(self.other, "replacement-model")
        self.assertEqual(saved.read_bytes(), original_bytes)
        replay = json.loads(saved.read_bytes())
        self.assert_launch(gid, replay, stream="export",
                           model={"instanceId": "codex", "model": "first-model"})
        self.assertEqual(replay["hostCall"], plan["hostCall"])


class AutonomousRouteTests(RouteFixture):
    def route_cases(self, gid, candidate):
        return {
            "existing": lambda **kwargs: self.handoff(gid, candidate, *self.read(), **kwargs),
            "named": lambda **kwargs: self.named(gid, *self.read(), **kwargs),
            "launch": lambda **kwargs: self.launch(gid, "--stream", "separate",
                                                  "--shown-group", candidate["groupId"], **kwargs),
        }

    def assert_queue(self, result, session, *, duplicate=False):
        self.outcome("confirmation_required", result)
        args = result["queuePending"]
        self.assertEqual(args[:3], ["queue-pending", "--session", session["SESSION_ID"]])
        item = result["pendingItem"]
        self.assertEqual(item["threadId"], LEAD)
        self.assertTrue(item["dedupeKey"])
        queued = self.autonomous(*args, "--file", self.file(item))
        self.assertEqual(queued["DEDUPLICATED"], "1" if duplicate else "0")
        return queued

    def test_group_session_queues_and_deduplicates_each_unattended_route(self):
        gid = self.source(lead_link="")
        routes = self.route_cases(gid, self.candidate(self.coordinator()))
        session = self.enable(gid)
        for name, route in routes.items():
            with self.subTest(route=name):
                result = self.outcome("confirmation_required", route())
                self.assertEqual(result["pendingItem"]["threadLink"], LEAD)
                first = self.assert_queue(result, session)
                repeated = self.assert_queue(route(), session, duplicate=True)
                self.assertEqual(repeated["PENDING_ID"], first["PENDING_ID"])
                self.assertEqual(repeated["PENDING_DECISIONS_COUNT"], first["PENDING_DECISIONS_COUNT"])

    def test_user_trigger_allows_each_guarded_route(self):
        gid = self.source()
        self.enable(gid)
        for name, route in self.route_cases(gid, self.candidate(self.coordinator())).items():
            with self.subTest(route=name):
                self.outcome("ready", route(trigger=TRIGGER))

    def test_real_default_sessions_are_recognized_and_can_queue(self):
        gid = self.source()
        routes = self.route_cases(gid, self.candidate(self.coordinator()))
        for options in ((), ("--coordinator", "default")):
            session = self.autonomous("enable", *options)
            try:
                for name, route in routes.items():
                    with self.subTest(options=options, route=name):
                        result = self.outcome("confirmation_required", route())
                        args = result["queuePending"]
                        index = args.index("--coordinator")
                        self.assertEqual(args[index + 1], "default")
                        self.assert_queue(result, session)
            finally:
                self.autonomous("disable", "--coordinator", "default", "--session", session["SESSION_ID"])

    def test_umask_022_session_from_released_script_is_valid(self):
        gid = self.source()
        previous = os.umask(0o022)
        try:
            session = self.autonomous("enable")
        finally:
            os.umask(previous)
        self.assert_queue(self.launch(gid), session)

    def test_malformed_sessions_fail_even_with_user_trigger(self):
        gid = self.source()
        routes = self.route_cases(gid, self.candidate(self.coordinator()))
        session = self.enable(gid)
        path = Path(session["STATE_FILE"])
        original = path.read_bytes()
        value = json.loads(original)
        for case, damaged in {
            "contradictory": {**value, "enabled": True, "status": "disabled"},
            "wrong group": {**value, "groupId": "foreign-group"},
            "wrong project": {**value, "projectKey": "foreign-project"},
            "boolean version": {**value, "schemaVersion": True},
            "symlink": None,
        }.items():
            try:
                if damaged is None:
                    path.unlink()
                    twin = self.file(value)
                    path.symlink_to(twin)
                else:
                    path.write_text(json.dumps(damaged))
                for name, route in routes.items():
                    with self.subTest(case=case, route=name):
                        route(expected=2, trigger=TRIGGER)
            finally:
                if path.is_symlink():
                    path.unlink()
                path.write_bytes(original)
                path.chmod(0o600)

    def test_disabled_session_preserves_interactive_flow(self):
        gid = self.source()
        session = self.enable(gid)
        self.autonomous("disable", "--group", gid, "--target-ref", MAIN, "--session", session["SESSION_ID"])
        for name, route in self.route_cases(gid, self.candidate(self.coordinator())).items():
            with self.subTest(route=name):
                self.outcome("ready", route())


class CoordinatorIntakeTests(unittest.TestCase):
    def test_skill_names_marker_all_intake_forms_and_reference(self):
        skill = (ROOT / "skills/t3-branch-coordinator/SKILL.md").read_text()
        self.assertTrue("T3_CROSS_REPO_HANDOFF_V1" in skill, "The handoff marker is missing from the skill.")
        self.assertTrue("references/cross-repo.md" in skill, "The routing reference is missing from the skill.")
        marker = skill.index("T3_CROSS_REPO_HANDOFF_V1")
        start = skill.rfind("\n#", 0, marker)
        end = skill.find("\n#", marker)
        intake = skill[max(start, 0):end if end != -1 else len(skill)]
        for form in ("existing", "new", "named"):
            with self.subTest(form=form):
                self.assertRegex(intake, rf"\b{form}\b")
