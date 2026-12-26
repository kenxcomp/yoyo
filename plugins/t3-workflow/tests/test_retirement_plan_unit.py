"""Unit tests of the retirement decisions: ownership, evidence, merge proof, blockers and the plan."""
from copy import deepcopy
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from types import SimpleNamespace
import unittest
import unittest.mock

from retirement_support import CLI, SHAPES, RetirementFixture
from sidebar_support import DISPATCHER, LEAD, LOCAL, REMOTE, ROOT, TASK, WORKER, SidebarFixture

from communication import continuation, group_store
from communication.contracts import digest
from retirement import evidence, execute, facts, gitfacts, plan, preflight

PR = "https://github.com/sample/repo/pull/7"
NOT_FOUND = {"_tag": "OrchestratorMcpFailure", "code": "thread_not_found", "message": "No thread has this ID."}


class UnitFixture(RetirementFixture):
    """The shared fixture with the read commands called in this process, which keeps the many cases fast."""

    def retire(self, *args, at=None, expected=0):
        if args[0] not in ("scope", "preflight") or at or expected:
            return super().retire(*args, at=at, expected=expected)
        gitfacts.isolate_environment()
        if args[0] == "scope":
            result = execute.scope(self.repo, args[2])
        else:
            result = execute.run_preflight(self.repo, args[2], args[4], list(args[6::2]))
        return json.loads(json.dumps(result))

    def setUp(self):
        super().setUp()
        self.deleted = set()

    def delete(self, thread, environment=LOCAL):
        """The host forgets this thread. Only `t3_thread_read` still answers, with an error object."""
        del self.host.threads[environment, thread]
        self.deleted.add((environment, thread))

    def answer(self, request):
        if (request["environmentId"], request["subject"]) in self.deleted:
            return dict(NOT_FOUND) if request["kind"] == "thread" else None
        return super().answer(request)

    def edit(self, gid, change):
        """Damage or reshape a group record in a way that no workflow command offers."""
        path = next(path for path in (self.repo / ".git/t3-project-groups-v1/groups").glob("*.json")
                    if json.loads(path.read_text())["groupId"] == gid)
        data = json.loads(path.read_text())
        change(data)
        group_store.atomic_write_json(path, data)

    def request_refresh(self, gid):
        self.edit(gid, lambda group: group["outbox"].append({
            **deepcopy(group["outbox"][0]), "outboxId": "refresh", "kind": "dispatcher.refresh", "acked": True,
            "state": "requested"}))

    def edit_state(self, path, change):
        file = self.workflow_file(path)
        data = json.loads(file.read_text())
        change(data)
        file.write_text(json.dumps(data))

    def edit_flow(self, coordinator, task, **fields):
        path = self.repo / ".git/t3-flow-v1" / (digest([coordinator, task]) + ".json")
        group_store.atomic_write_json(path, {**json.loads(path.read_text()), **fields})

    def publication(self, gid, head, *, task=TASK):
        """An unprocessed publication receipt."""
        path = continuation.pub_receipt_path(self.repo, gid, task, "a" * 16)
        group_store.atomic_write_json(path, {"version": 1, "kind": "pr.published", "groupId": gid, "taskId": task,
                                             "receiptId": path.stem, "prUrl": PR, "head": head})
        return path.stem

    def rows(self, *accept):
        return {(row["code"], row["subject"]): row for row in self.preflight(*accept)["blockers"]}

    def assert_blocker(self, code, subject, *decisions, among=None):
        """The blocker exists with its decision. A decision solves exactly this blocker, and nothing else does."""
        rows = self.rows()
        self.assertIn((code, subject), rows)
        if among is not None:
            self.assertEqual({name for name, _subject in rows}, among)
        row = rows[code, subject]
        self.assertEqual(row["decisions"], list(decisions))
        self.assertEqual(set(row), {"code", "subject", "record", "evidence", "explanation", "nextSteps", "decisions"})
        self.assertTrue(row["nextSteps"] and all(row["nextSteps"]) and row["evidence"] and row["explanation"])
        after = self.rows(f"{code}:{subject}")
        if decisions and decisions != ("retain",):
            self.assertNotIn((code, subject), after)
        elif not decisions:
            self.assertIn((code, subject), after)
            self.assertIn(("acceptance_invalid", f"{code}:{subject}"), after)
        return row


class Ownership(UnitFixture):
    def assert_refused(self, thread, reason, at=None):
        result = super().retire("scope", "--thread", thread, at=at)
        self.assertEqual(result, {
            "status": "refused", "threadId": thread, "reasons": [reason], "collection": None,
            "owned": {"groups": [], "workers": [], "dispatchers": []}, "unproven": [], "requests": []})

    def test_a_thread_without_a_coordinator_role_is_refused(self):
        gid = self.unit()
        self.member(gid)
        self.assert_refused("nobody", "unknown_thread")
        self.assert_refused(DISPATCHER, "not_a_coordinator")
        self.assert_refused(WORKER, "not_a_coordinator")
        outside = self.tmp / "outside"
        outside.mkdir()
        self.assert_refused(LEAD, "not_a_repository", at=outside)

    def test_a_coordinator_with_a_background_role_is_refused(self):
        gid = self.unit()
        self.member(gid)
        self.bootstrap(lead=DISPATCHER, target="other", dispatcher="dispatcher-2")
        self.assert_refused(DISPATCHER, "role_conflict")
        # Both roles are proven, so the other Coordinator that this group names stays a claim on the Dispatcher.
        self.assertEqual(self.retire("scope", "--thread", LEAD)["reasons"], ["shared_thread"])

    def test_the_host_must_show_this_thread(self):
        self.unit()
        def change(request, envelope):
            if request["kind"] == "identity":
                envelope["result"]["currentThreadId"] = "other"
        rows = self.preflight(evidence=self.evidence(mutate=change))["blockers"]
        self.assertEqual([(row["code"], row["subject"], row["decisions"]) for row in rows],
                         [("identity_mismatch", LEAD, [])])

    def test_another_coordinator_blocks_only_by_a_shared_thread(self):
        gid = self.unit()
        self.member(gid)
        other = self.bootstrap(lead="lead-2", target="other", dispatcher="dispatcher-2")
        self.submit(other, "open", "task.steer", task="theirs", targetRef="refs/heads/other", summary="Open work")
        self.assertEqual(self.preflight()["verdict"], "clean")
        self.edit(other, lambda group: group["tasks"].update(
            theirs={"taskId": "theirs", "status": "running", "workerThreadId": WORKER}))
        self.assertIn(("shared_thread", WORKER), self.blocked())
        self.edit(other, lambda group: (group["tasks"].clear(), group.update(retiredDispatchers=[DISPATCHER], epoch=2)))
        self.assertIn(("shared_thread", DISPATCHER), self.blocked())

    def test_a_version_1_record_of_another_coordinator_shares_the_worker(self):
        self.version1(state=True)
        self.assertEqual(self.preflight()["verdict"], "clean")
        self.flow_record("lead-2", task="theirs", worker=WORKER)
        self.assertIn(("shared_thread", WORKER), self.blocked())

    def test_an_orphan_of_another_coordinators_group_shares_the_worker(self):
        self.version1(state=True)
        other = self.bootstrap(lead="lead-2", dispatcher="dispatcher-2")
        self.assertEqual(self.preflight()["verdict"], "clean")
        # The archive predicate refuses every thread that such a record names, so the plan must not promise an archive.
        self.flow_record(self.record(other)["groupScopeId"], gid=other, task="theirs", worker=WORKER)
        self.assertIn(("shared_thread", WORKER), self.blocked())

    def test_a_dispatcher_needs_its_start_record(self):
        gid = self.unit()
        self.bind(gid, "dispatcher-2", extra=("--rotate", "--dead-evidence", "gone"))
        self.host.add("dispatcher-2")
        owned = self.retire("scope", "--thread", LEAD)["owned"]["dispatchers"]
        self.assertEqual({(row["threadId"], row["active"]) for row in owned}, {(DISPATCHER, False), ("dispatcher-2", True)})
        self.assertEqual(self.preflight()["verdict"], "clean")

        def lose(group):
            group["outbox"] = [row for row in group["outbox"] if row.get("targetThreadId") != DISPATCHER]
        self.edit(gid, lose)
        self.assertEqual([row["threadId"] for row in self.retire("scope", "--thread", LEAD)["owned"]["dispatchers"]],
                         ["dispatcher-2"])
        self.assertIn(("record_contradiction", f"{gid}/dispatchers"), self.blocked())

    def test_ids_of_an_earlier_group_of_the_slot_are_listed_and_never_touched(self):
        old = self.bootstrap(lead="lead-2", dispatcher="old-dispatcher")
        self.close(old, lead="lead-2")
        gid = self.unit(extra=("--takeover",))
        self.host.add("old-dispatcher")
        for rotation in range(2):
            result = self.retire("scope", "--thread", LEAD)
            self.assertEqual(result["unproven"],
                             [{"threadId": "old-dispatcher", "record": gid, "reason": "unproven_carried_over"}])
            self.assertNotIn("old-dispatcher", [row["subject"] for row in result["requests"]])
            self.assertEqual(self.preflight()["verdict"], "clean")
            self.host.add(f"rotated-{rotation}")
            self.bind(gid, f"rotated-{rotation}", extra=("--rotate", "--dead-evidence", "gone"))

    def test_contradictory_and_unbound_records(self):
        gid = self.unit()
        self.submit(gid, "launch", "task.launch", transportMode="local-direct-legacy")
        self.claim(gid, "launch")
        self.complete(gid, "launch")
        self.assert_blocker("launch_unbound", f"{gid}/{TASK}")
        self.edit(gid, lambda group: group["tasks"][TASK].update(status="rejected"))
        result = self.clean()
        self.assertIn({"kind": "item", "subject": f"{gid}/{TASK}",
                       "reason": "the launch was rejected and never bound a Worker"}, result["dryRun"]["stays"])
        self.edit(gid, lambda group: group["tasks"][TASK].update(
            status="completed", workerThreadId=WORKER, remoteThreadId="worker-2"))
        self.assertIn(("record_contradiction", f"{gid}/{TASK}"), self.blocked())

    def test_an_orphan_of_an_owned_group_blocks(self):
        gid = self.unit()
        self.member(gid, v2=True, state=True)
        self.edit(gid, lambda group: group["tasks"].clear())
        self.assert_blocker("orphan_record", f"{gid}/{TASK}")

    def test_damaged_records_block_and_name_the_file(self):
        self.version1()
        bad = self.repo / ".git/t3-flow-v1/bad.json"
        bad.write_text("{")
        bad.chmod(0o600)
        self.assert_blocker("records_unreadable", "bad.json")


class EvidenceSources(UnitFixture):
    """`evidence.load` for each kind of request, without a preflight."""

    def setUp(self):
        super().setUp()
        self.member(self.unit())
        self.host.pr(7, "feat/task", self.git("rev-parse", "HEAD", at=self.worktree))
        self.local = facts.Local(self.repo, LEAD)
        self.wanted = self.local.requests({"outstanding": None, "summary": None})
        self.result = self.retire("scope", "--thread", LEAD)

    def load(self, change=None, *, command="confirm", **freshness):
        directory = self.evidence(scope=self.result, mutate=change)
        return evidence.load(directory, self.wanted, command, LEAD, self.local.origin, **freshness)

    def problems(self, kind, change, **fields):
        """The codes of the only broken request."""
        broken = []

        def mutate(request, envelope):
            if request["kind"] == kind and not broken:
                broken.append(request["id"])
                change(envelope)
        found = self.load(mutate, **fields)
        self.assertEqual({request for _code, request, _text in found.problems}, set(broken))
        return [code for code, _request, _text in found.problems]

    def test_every_request_is_answered_once(self):
        found = self.load()
        self.assertEqual(found.problems, [])
        self.assertEqual(len(found.results), len(self.wanted))
        self.assertEqual({row["kind"] for row in self.wanted},
                         {"identity", "schedules", "listing", "thread", "pr_search", "messages", "active_children"})
        self.assertEqual(len({row["id"] for row in self.wanted}), len(self.wanted))

    def test_both_host_forms_are_read(self):
        """`t3` and `gh` print other shapes than the tools of the host."""
        def change(request, envelope):
            if request["kind"] == "listing":
                rows = envelope["result"]
                envelope["result"] = [{"threads": rows[:1], "total": len(rows), "nextCursor": "1"},
                                      {"threads": rows[1:], "total": len(rows), "nextCursor": None}]
            elif request["kind"] == "pr_search":
                envelope["result"] = [{**SHAPES["mcpPr"], "headBranch": "feat/task"}]
        found = self.load(change)
        self.assertEqual(found.problems, [])
        self.assertEqual(set(found.get("listing", self.host.thread(LEAD)["projectId"]) or {}), {LEAD, DISPATCHER, WORKER})
        self.assertEqual([row["state"] for row in found.get("pr_search", "feat/task...main")], ["merged"])

    def test_a_listed_pull_request_must_be_read_too(self):
        """`pull_request_list` finds no branch and shows no head commit."""
        read = {**SHAPES["mcpPr"], "headBranch": "feat/task"}
        row = {name: value for name, value in read.items() if name != "headSha"}
        other = {**row, "url": row["url"] + "2", "headBranch": "feat/other"}

        def page(*rows, cursor=None):
            return {"pullRequests": list(rows), "truncated": cursor is not None, "nextCursor": cursor}
        for result, count in (([page(other)], 0), ([page(other, cursor="1"), page(row), read], 1)):
            found = self.load(lambda request, e: e.update(result=result) if request["kind"] == "pr_search" else None)
            self.assertEqual((found.problems, len(found.get("pr_search", "feat/task...main"))), ([], count))
        cases = [([page(row)], ["evidence_missing"]), ([page(other, cursor="1")], ["evidence_missing"]),
                 ([page(other), page(row), read], ["evidence_missing"]), ([page(other), {}], ["evidence_missing"]),
                 ([page(7)], ["evidence_invalid"]), ([{"pullRequests": 7, "nextCursor": None}], ["evidence_invalid"])]
        for number, (result, codes) in enumerate(cases):
            with self.subTest(case=number):
                self.assertEqual(self.problems("pr_search", lambda e: e.update(result=result)), codes)

    def test_a_recorded_url_names_the_pull_request_itself(self):
        def urls(*found):
            state = {"crState": {"prUrl": found[0]}}
            items = [SimpleNamespace(flow={"completedPublication": {"prUrl": url}}, use=None) for url in found[1:]]
            return facts._recorded_urls(SimpleNamespace(items=items), state, self.local.origin)
        self.assertEqual(urls(PR + "/files", PR, PR + "#issuecomment-1", PR + "?w=1"), [PR])
        self.assertEqual(urls("https://github.com/sample/repo/tree/pull", PR + "x", 7, None), [])
        self.assertEqual(urls("https://github.com/other/repo/pull/7"), [])
        self.assertEqual(facts._PR_URL.fullmatch("https://github.com/pull/5/pull/7/files")[1],
                         "https://github.com/pull/5/pull/7")

    def test_envelope_rules_hold_for_every_kind(self):
        def later(seconds):
            return evidence.iso(evidence.now() + timedelta(seconds=seconds))
        cases = [
            ("evidence_invalid", lambda e: e.update(sha256="0" * 64)),
            ("evidence_invalid", lambda e: e.update(subject="another")),
            ("evidence_invalid", lambda e: e.update(collection="another")),
            ("evidence_invalid", lambda e: e.update(environmentId=REMOTE)),
            ("evidence_invalid", lambda e: e.update(observedAt=later(120))),
            ("evidence_invalid", lambda e: e.update(observedAt="yesterday")),
            ("evidence_stale", lambda e: e.update(observedAt=later(-60))),
            ("evidence_invalid", lambda e: e.update(result=7))]
        for kind in ("identity", "schedules", "listing", "thread", "pr_search", "messages"):
            for number, (code, change) in enumerate(cases):
                with self.subTest(kind=kind, case=number):
                    self.assertEqual(self.problems(kind, change), [code])

    def test_missing_fields_and_contradictions_per_source(self):
        def thread(**fields):
            return lambda e: e["result"]["thread"].update(fields)

        def drop(*path):
            def change(envelope):
                data = envelope["result"]
                for name in path[:-1]:
                    data = data[name]
                del data[path[-1]]
            return change

        def twice(name):
            def change(envelope):
                rows = envelope["result"]
                rows.append({**rows[0], name: "changed"})
            return change

        cases = [
            ("identity", "evidence_missing", drop("currentThreadId")),
            ("thread", "evidence_missing", drop("thread")),
            ("thread", "evidence_missing", drop("thread", "runCount")),
            ("thread", "evidence_missing", drop("thread", "pendingRequestCount")),
            ("thread", "evidence_missing", thread(latestRunId="run without number")),
            ("thread", "evidence_invalid", thread(threadId="another")),
            ("thread", "evidence_invalid", thread(archived="no")),
            ("thread", "evidence_invalid", thread(link=["no text"])),
            ("thread", "evidence_invalid", thread(runCount=-1)),
            ("thread", "evidence_invalid", thread(runCount=True)),
            ("listing", "evidence_invalid", twice("title")),
            ("listing", "evidence_missing",
             lambda e: e.update(result={"threads": e["result"], "total": len(e["result"]), "nextCursor": "more"})),
            ("listing", "evidence_missing",
             lambda e: e.update(result={"threads": e["result"], "total": 99, "nextCursor": None})),
            ("schedules", "evidence_missing", drop("tasks")),
            ("schedules", "evidence_invalid", lambda e: e["result"].update(tasks=[SHAPES["schedule"]] * 2)),
            ("pr_search", "evidence_missing", drop(0, "headRefOid")),
            ("pr_search", "evidence_invalid", lambda e: e["result"][0].update(state="DONE")),
            ("pr_search", "evidence_invalid", lambda e: e["result"][0].update(headRefName="another")),
            ("pr_search", "evidence_invalid",
             lambda e: e["result"][0].update(url="https://github.com/other/repo/pull/7")),
            ("messages", "evidence_invalid", lambda e: e.update(result=[])),
            ("messages", "evidence_invalid", lambda e: e["result"][0].update(hasMore=True)),
            ("messages", "evidence_invalid", lambda e: e.update(result=e["result"] * 2)),
        ]
        for number, (kind, code, change) in enumerate(cases):
            with self.subTest(kind=kind, case=number):
                self.assertEqual(self.problems(kind, change), [code])

    def test_the_collection_expires_and_is_used_once(self):
        def codes(**change):
            freshness = {name: change.pop(name) for name in ("used", "after") if name in change}
            scope = {**self.result, "collection": {**self.result["collection"], **change}}
            directory = self.evidence(scope=scope)
            found = evidence.load(directory, self.wanted, "next", LEAD, self.local.origin, **freshness)
            return {code for code, _request, _text in found.problems}

        now, name = evidence.now(), self.result["collection"]["id"]
        self.assertEqual(codes(), set())
        self.assertEqual(codes(startedAt=evidence.iso(now - timedelta(minutes=16))), {"evidence_stale"})
        self.assertEqual(codes(startedAt=evidence.iso(now - timedelta(minutes=14))), set())
        self.assertEqual(codes(startedAt=evidence.iso(now + timedelta(minutes=5))), {"evidence_invalid"})
        self.assertEqual(codes(used=[name]), {"evidence_stale"})
        self.assertEqual(codes(after=evidence.iso(now + timedelta(seconds=1))), {"evidence_stale"})
        self.assertEqual(codes(threadId="other"), {"evidence_invalid"})

    def test_sources_must_agree_about_a_thread(self):
        def change(status):
            def mutate(request, envelope):
                if request["kind"] == "listing":
                    row = next(row for row in envelope["result"] if row["threadId"] == WORKER)
                    if status:
                        row["status"] = status
                    else:
                        envelope["result"].remove(row)
            return mutate
        for status, code in (("failed", "evidence_invalid"), (None, "evidence_missing")):
            plan_ = self.preflight(evidence=self.evidence(mutate=change(status)))
            self.assertEqual({row["code"] for row in plan_["blockers"]}, {code}, plan_["blockers"])

    def test_a_deleted_thread_is_a_definite_result(self):
        def answer(result):
            return lambda request, e: e.update(result=result) if request["subject"] == WORKER else None
        found = self.load(answer(NOT_FOUND))
        self.assertEqual((found.problems, found.get("thread", WORKER)), ([], None))
        self.assertEqual([found.is_deleted((LOCAL, thread)) for thread in (WORKER, DISPATCHER, "unknown")],
                         [True, False, False])
        for result in ({**NOT_FOUND, "code": "forbidden"}, {"code": "thread_not_found"}, {"error": "thread_not_found"}):
            problems = self.load(answer(result)).problems
            self.assertEqual([code for code, _request, _text in problems], ["evidence_missing"])
        # The listing still shows the thread, and this running thread cannot be a deleted one.
        for thread in (WORKER, LEAD):
            def change(request, envelope, thread=thread):
                if (request["kind"], request["subject"]) == ("thread", thread):
                    envelope["result"] = NOT_FOUND
            plan_ = self.preflight(evidence=self.evidence(mutate=change))
            self.assertIn("evidence_invalid", {row["code"] for row in plan_["blockers"]})

    def test_collect_wraps_saved_results_and_local_reads(self):
        directory = self.tmp / "collected"
        by_kind = {row["kind"]: row for row in self.wanted if row["kind"] != "thread"}
        shown = self.file(self.host.read(LEAD))
        self.shim("t3", f'[ "$2 $3" = "show {LEAD}" ] && cat {shown} || exit 1')
        first = self.retire("collect", "--thread", LEAD, "--dir", directory)
        self.assertEqual(len(first["written"]), 1)
        self.assertEqual(len(first["missing"]), len(self.wanted) - 1)
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        raw = directory / "raw"
        raw.mkdir()
        for request in first["missing"]:
            (raw / f"{request['id']}.json").write_text(json.dumps(self.answer(request)))
        second = self.retire("collect", "--thread", LEAD, "--dir", directory)
        self.assertEqual((second["missing"], second["collection"]), ([], first["collection"]))
        self.assertEqual(self.preflight(evidence=directory)["verdict"], "clean")
        calls = "\n".join(self.local_calls())
        self.assertNotIn("acp-mcp-call", calls)
        self.assertEqual({line.split()[0] + " " + " ".join(line.split()[1:3]) for line in self.local_calls()},
                         {"t3 thread show", "gh pr list"})
        self.assertEqual(by_kind["messages"]["argv"], None)


class MergeProof(SidebarFixture):
    """`merge_proof` in real repositories."""

    def setUp(self):
        super().setUp()
        for name, value in (("user.name", "Test"), ("user.email", "test@example.invalid"), ("commit.gpgsign", "false")):
            self.git("config", name, value)
        self.commit("code.py", "if ready:\n    run()\n")
        self.git("checkout", "-qb", "feat")

    def git(self, *args):
        return self.run_process(["git", *args], self.repo).strip()

    def commit(self, name, text):
        (self.repo / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", f"Change {name}")
        return self.git("rev-parse", "HEAD")

    def proof(self, *prs, target="main"):
        head = self.git("rev-parse", "feat")
        proof, failure = gitfacts.merge_proof(self.repo, head, "feat", target, list(prs))
        return proof or failure[0]

    def pr(self, state="merged", head=None, base="main", branch="feat"):
        return {"url": PR, "state": state, "base": base, "branch": branch, "head": head or self.git("rev-parse", "feat")}

    def test_ancestor(self):
        self.commit("a.txt", "a\n")
        self.assertEqual(self.proof(), "merge_unproven")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "Merge", "feat")
        self.assertEqual(self.proof(), "ancestor")
        # A revert after a merge does not undo the proof: the commits are kept in the history of the target.
        self.git("revert", "-m1", "--no-edit", "HEAD")
        self.assertEqual(self.proof(), "ancestor")

    def test_an_exact_squash_proves_the_content_also_after_a_revert(self):
        self.commit("a.txt", "a\n")
        self.commit("code.py", "if ready:\n    run()\n    stop()\n")
        self.git("checkout", "-q", "main")
        self.commit("other.txt", "other\n")
        self.git("merge", "-q", "--squash", "feat")
        self.git("commit", "-qm", "Squash")
        self.assertEqual(self.proof(), "exact_content")
        self.git("revert", "--no-edit", "HEAD")
        self.assertEqual(self.proof(), "exact_content")

    def test_a_rebase_proves_the_content(self):
        self.commit("a.txt", "a\n")
        self.commit("b.txt", "b\n")
        self.git("checkout", "-q", "main")
        self.commit("other.txt", "other\n")
        self.git("cherry-pick", "main..feat")
        self.assertEqual(self.proof(), "exact_content")

    def test_an_indentation_or_mode_difference_is_a_difference(self):
        self.commit("code.py", "if ready:\n    run()\nstop()\n")
        self.git("checkout", "-q", "main")
        self.commit("code.py", "if ready:\n    run()\n    stop()\n")
        self.assertEqual(self.proof(), "merge_unproven")
        self.commit("code.py", "if ready:\n    run()\nstop()\n")
        self.assertEqual(self.proof(), "exact_content")
        self.git("checkout", "-q", "feat")
        (self.repo / "code.py").chmod(0o755)
        self.commit("a.txt", "a\n")
        self.assertEqual(self.proof(), "merge_unproven")

    def test_part_of_the_work_and_empty_work_prove_nothing(self):
        self.commit("a.txt", "a\n")
        self.commit("b.txt", "b\n")
        self.git("checkout", "-q", "main")
        self.commit("a.txt", "a\n")
        self.assertEqual(self.proof(), "merge_unproven")
        self.git("checkout", "-qB", "feat", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "Empty")
        self.assertEqual(self.proof(), "merge_unproven")

    def test_pull_requests(self):
        first = self.commit("a.txt", "a\n")
        self.assertEqual(self.proof(self.pr()), "merged_pr")
        self.assertEqual(self.proof(self.pr("open")), "pr_open")
        self.assertEqual(self.proof(self.pr("closed")), "pr_closed_unmerged")
        self.assertEqual(self.proof(self.pr(), self.pr("closed")), "merged_pr")
        self.assertEqual(self.proof(self.pr(base="release")), "merge_unproven")
        self.assertEqual(self.proof(self.pr(branch="other")), "merge_unproven")
        self.assertEqual(self.proof(self.pr(head="1" * 40)), "merge_unproven")
        self.commit("b.txt", "b\n")
        self.assertEqual(self.proof(self.pr(head=first)), "commits_after_merge")

    def test_targets(self):
        head = self.commit("a.txt", "a\n")
        self.assertEqual(self.proof(target="gone"), "target_unproven")
        self.assertEqual(self.proof(target=None), "target_unproven")
        self.assertEqual(self.proof(self.pr(), target=None), "merged_pr")
        # A target that exists only as a remote-tracking ref is enough. Nothing is fetched.
        self.git("update-ref", "refs/remotes/origin/release", head)
        self.assertEqual(self.proof(target="release"), "ancestor")


class Blockers(UnitFixture):
    """Every catalog code that the other classes do not cover, with its decision."""

    def test_the_catalog_matches_the_contract(self):
        text = (ROOT / "references/coordinator-cleanup.md").read_text()
        rows = re.findall(r"^\| (none \(fix\)|`retain`|`abandon-at-close`|`acknowledge`|`include`) \| (.*) \|$", text, re.M)
        contract = {(None if "none" in decision else decision.strip("`"), code)
                    for decision, codes in rows for code in re.findall(r"`(\w+)`", codes)}
        ours = {(decision, code) for code, (decision, _text, _step) in preflight.CATALOG.items()}
        # These two are fixed in an active group and only acknowledged where no command can finish them.
        self.assertEqual(contract - ours, {("acknowledge", "launch_unbound"), ("acknowledge", "receipt_unconsumed")})
        self.assertEqual(ours - contract, set())
        for code in preflight.CATALOG:
            row = preflight.blocker(code, "subject", "record", "evidence")
            self.assertTrue(all(row["nextSteps"]) and row["nextSteps"], code)

    def test_worktree_facts(self):
        gid = self.unit()
        path = self.member(gid)
        (path / "new.txt").write_text("new")
        self.assert_blocker("worktree_dirty", WORKER, "retain", among={"worktree_dirty"})
        self.assertEqual(self.preflight(f"worktree_dirty:{WORKER}")["verdict"], "clean")
        (path / "new.txt").unlink()
        moved = path.with_name("moved")
        path.rename(moved)
        self.assert_blocker("worktree_missing", WORKER, "retain")
        path.mkdir()
        self.run_process(["git", "init", "-q"], path)
        self.assert_blocker("worktree_foreign", WORKER)
        shutil.rmtree(path)
        moved.rename(path)
        self.commit(path, "late.txt")
        self.assert_blocker("merge_unproven", WORKER, "retain", among={"merge_unproven"})

    def test_pull_request_and_target_facts(self):
        gid = self.unit()
        path = self.member(gid, merged=False)
        head = self.git("rev-parse", "HEAD", at=path)
        row = self.host.pr(7, "feat/task", head, state="OPEN")
        self.assert_blocker("pr_open", WORKER, "retain")
        row["state"] = "CLOSED"
        self.assert_blocker("pr_closed_unmerged", WORKER, "retain")
        row["state"] = "MERGED"
        self.assertEqual(self.clean()["dryRun"]["threads"][1]["mergeProof"], "merged_pr")
        self.commit(path, "late.txt")
        self.assert_blocker("commits_after_merge", WORKER, "retain")

    def test_stage_state_and_children(self):
        path = self.version1()
        # Only the workflow state names the target of such a task, or its merged PR.
        self.assert_blocker("target_unproven", WORKER, "retain", among={"target_unproven", "state_missing"})
        self.edit_flow(LEAD, TASK, direct=True, completedPublication={"prUrl": PR})
        self.host.pr(7, "feat/task", self.git("rev-parse", "HEAD", at=path))
        self.assertEqual(self.clean()["dryRun"]["threads"][1]["notes"], ["no_workflow_state"])
        self.edit_flow(LEAD, TASK, event="task.accepted")
        self.assert_blocker("stage_unfinished", WORKER, "retain", among={"stage_unfinished"})
        self.edit_flow(LEAD, TASK, event="task.completed")
        self.workflow(path, stage="stage2-implementing")
        self.assert_blocker("stage_unfinished", WORKER, "retain", among={"stage_unfinished"})
        self.workflow_state("patch", "--json", json.dumps({"stage": "completed"}), at=path)
        child = self.child(path)
        self.assertEqual(self.preflight()["verdict"], "clean")
        (child / "new.txt").write_text("new")
        self.assert_blocker("child_dirty", WORKER, "retain", among={"child_dirty"})
        (child / "new.txt").unlink()
        self.git("checkout", "-q", "--detach", at=child)
        self.edit_state(path, lambda state: state["ownership"]["replaySlots"][0].update(branch=""))
        self.assertEqual(self.preflight()["verdict"], "clean")
        self.commit(child, "moved.txt")
        self.assert_blocker("child_mismatch", WORKER, "retain", among={"child_mismatch"})

    def test_a_damaged_workflow_state_is_never_a_traceback(self):
        path = self.version1(state=True)
        file = self.workflow_file(path)
        good = json.loads(file.read_text())
        slot = {"canonicalWorktreePath": 1, "branch": "b", "headSha": "1", "disposition": "retain"}
        for change in ({"crState": 1.5}, {"taskMeta": {"targetBranch": ["main"]}}, {"taskMeta": None}, {"stage": None},
                       {"ownership": {**good["ownership"], "replaySlots": [slot]}},
                       {"ownership": {**good["ownership"], "simulators": {}}}):
            file.write_text(json.dumps({**good, **change}))
            self.assertIn(("evidence_invalid", WORKER), self.blocked(), change)
        file.write_text(json.dumps({**good, "crState": {**(good.get("crState") or {}), "prUrl": [PR]}}))
        self.assertNotIn(PR, json.dumps(self.retire("scope", "--thread", LEAD)["requests"]))
        file.write_text(json.dumps(good))
        file.with_name("t3-workflow-state.lock").unlink()
        # The cleanup gate would create a missing lock, and this check may write nothing.
        self.assertIn(("evidence_invalid", WORKER), self.blocked())

    def test_a_flow_task_needs_its_workflow_state(self):
        gid = self.unit()
        self.member(gid, v2=True)
        self.assert_blocker("state_missing", WORKER, "retain")

    def test_busy_and_lost_work(self):
        gid = self.unit()
        self.member(gid)
        self.host.message(WORKER, "More work")
        self.assert_blocker("thread_busy", WORKER)
        # Not even the retention of all other blockers hides a running Worker.
        self.host.finish(WORKER)
        self.host.message(WORKER, "Waits", pending=True)
        self.host.call("t3_thread_organize", {"action": "archive", "threadId": WORKER}, DISPATCHER)
        self.assertIn("lost_message", {code for code, _subject in self.rows()})
        self.host.call("t3_thread_organize", {"action": "unarchive", "threadId": WORKER}, DISPATCHER)
        self.assert_blocker("lost_message", WORKER, "retain", among={"lost_message"})

    def test_a_busy_worker_cannot_be_retained(self):
        path = self.member(self.unit())
        (path / "new.txt").write_text("new")
        self.host.message(WORKER, "More work")
        rows = self.rows(f"worktree_dirty:{WORKER}")
        self.assertIn(("thread_busy", WORKER), rows)

    def test_every_retain_code_of_a_worker_must_be_accepted(self):
        path = self.member(self.unit(), merged=False)
        (path / "new.txt").write_text("new")
        codes = {f"worktree_dirty:{WORKER}", f"merge_unproven:{WORKER}"}
        self.assertEqual(self.preflight(*codes)["dryRun"]["threads"][1]["lane"], "retained")
        self.assertNotEqual(self.preflight(min(codes))["dryRun"]["threads"][1]["lane"], "retained")

    def test_archived_workers(self):
        path = self.version1()
        self.edit_flow(LEAD, TASK, direct=True, completedPublication={"prUrl": PR})
        self.host.pr(7, "feat/task", self.git("rev-parse", "HEAD", at=path))
        self.host.call("t3_thread_organize", {"action": "archive", "threadId": WORKER})
        # I-6 (D11): without a receipt and without a state nobody knows what it left behind.
        self.assert_blocker("archived_cleanup_unknown", WORKER, "retain", among={"archived_cleanup_unknown"})
        kept = self.clean(f"archived_cleanup_unknown:{WORKER}")
        self.assertEqual([step for step in kept["dryRun"]["actions"] if step["phase"] == "A"], [])
        self.workflow(path)
        self.assertEqual(self.clean()["dryRun"]["threads"][1]["notes"], ["already-archived", "cleanup-not-proven"])
        self.child(path)
        self.assert_blocker("archived_with_leftovers", WORKER, "retain", among={"archived_with_leftovers"})

    def test_an_archived_worker_that_worked_after_its_cleanup(self):
        gid = self.unit()
        self.worktree = self.tree(TASK)
        self.cleaned(gid)
        self.complete(gid, "cleanup")
        for item in self.record(gid)["outbox"]:
            if not item["acked"]:
                self.flow("group", "pending-deliveries", "--group", gid, "--ack", item["outboxId"], "--no-send")
        self.host.call("t3_thread_organize", {"action": "archive", "threadId": WORKER})
        self.assertEqual(self.preflight()["verdict"], "clean")
        self.host.thread(WORKER).update(latestRunId=self.host.run_id(WORKER, 3), runCount=3)
        self.assert_blocker("archived_with_newer_run", WORKER, "retain", among={"archived_with_newer_run"})

    def test_leftovers_of_every_resource_kind(self):
        path = self.version1(state=True)
        self.host.call("t3_thread_organize", {"action": "archive", "threadId": WORKER})
        (path / ".gitignore").write_text("build\n")
        (path / "build").mkdir()

        def simulator(**fields):
            return {"simulators": [{"udid": "S", "origin": "task-created", "disposition": "active", **fields}]}

        def output(path_, disposition):
            return {"buildOutputs": [{"path": path_, "disposition": disposition}]}
        cases = [(simulator(), ["simulator S"]), (simulator(disposition="closed"), ["simulator S"]),
                 (simulator(disposition="closed", origin="pre-existing"), []), (simulator(disposition="deleted"), []),
                 (simulator(disposition="retained"), []), (output("build", "active"), ["build"]),
                 (output("build", "retain"), []), (output("gone", "active"), []),
                 ({"allDelegates": [{"role": "blue", "terminalState": "active", "canonicalWorktreePath": "",
                                     "branch": "", "headSha": "", "disposition": "retain"}]}, ["blue is active"])]
        for ownership, expected in cases:
            with self.subTest(ownership):
                self.edit_state(path, lambda data: data.update(ownership={
                    "allDelegates": [], "replaySlots": [], "simulators": [], "buildOutputs": [], **ownership}))
                local = facts.Local(self.repo, LEAD)
                place = local.places[LOCAL, WORKER]
                tree = gitfacts.read_tree(path, local.common, local.registered, place.state)
                self.assertEqual(preflight.leftovers(SimpleNamespace(tree=tree, place=place)), expected)

    def test_remote_workers(self):
        gid = self.unit()
        self.host.add("remote-worker", environment=REMOTE)
        self.member(gid, worker="remote-worker", environment=REMOTE)
        self.assert_blocker("remote_cleanup_required", f"{REMOTE}/remote-worker", "retain")

    def test_open_items_of_an_active_group(self):
        gid = self.unit()
        self.decision(gid)
        found = self.rows()
        self.assertEqual({code for code, _subject in found}, {"open_decision"})
        subject = f"{gid}/pick"
        self.assert_blocker("open_decision", subject, "abandon-at-close")
        accepted = self.clean(f"open_decision:{subject}")
        self.assertEqual([row["decision"] for row in accepted["accepted"]], ["abandon-at-close"])
        self.submit(gid, "later", "task.steer", task="later", summary="Later")
        self.assert_blocker("open_command", f"{gid}/later", "abandon-at-close")
        # The wake for a grouped cleanup would let the Dispatcher execute this command as well.
        self.member(gid)
        self.assert_blocker("open_command", f"{gid}/later")

    def test_an_open_task_needs_its_worker_retained(self):
        gid = self.unit()
        path = self.member(gid, v2=True, status="running", merged=False)
        self.workflow(path, stage="stage2-implementing")
        rows = self.rows()
        self.assertIn(("open_task", f"{gid}/{TASK}"), rows)
        self.assertIn(("worker_reached", WORKER), rows)
        self.assertEqual(rows["open_task", f"{gid}/{TASK}"]["decisions"], ["abandon-at-close"])
        self.assertEqual(rows["worker_reached", WORKER]["decisions"], ["retain"])
        self.assertIn(("worker_reached", WORKER), self.rows(f"open_task:{gid}/{TASK}"))
        accept = [f"{code}:{subject}" for code, subject in rows]
        self.assertEqual(self.clean(*accept)["dryRun"]["threads"][1]["lane"], "retained")
        self.assertTrue(path.exists())

    def test_items_of_a_closed_group_are_acknowledged(self):
        gid = self.unit()
        path = self.member(gid)
        self.decision(gid)
        self.submit(gid, "later", "task.steer", task="later", summary="Later")
        receipt = self.publication(gid, self.git("rev-parse", "HEAD", at=path))
        self.assert_blocker("receipt_unconsumed", f"{gid}/{receipt}")
        self.close(gid)
        rows = self.rows()
        self.assertTrue(rows)
        for (code, _subject), row in rows.items():
            if code in ("closed_group_item", "receipt_unconsumed", "launch_unbound"):
                self.assertEqual(row["decisions"], ["acknowledge"])
        self.assertIn(("closed_group_item", f"{gid}/pick"), rows)
        self.assertIn(("receipt_unconsumed", f"{gid}/{receipt}"), rows)

    def test_deliveries_and_dispatchers(self):
        gid = self.unit()
        self.member(gid)
        self.flow("group", "notify", "--dispatcher", DISPATCHER, "--no-send", "--file", self.file({
            "version": 1, "groupId": gid, "epoch": 1, "taskId": TASK, "notificationId": "note", "kind": "milestone",
            "terminal": True, "summary": "Half done"}))
        self.assertEqual({code for code, _subject in self.rows()}, {"group_drift"})
        item = next(row for row in self.record(gid)["outbox"] if row["kind"] == "notification.deliver")
        self.assert_blocker("group_drift", f"{gid}/{item['outboxId']}")
        self.flow("group", "pending-deliveries", "--group", gid, "--ack", item["outboxId"], "--no-send")
        self.assertEqual(self.preflight()["verdict"], "clean")
        self.host.call("t3_thread_organize", {"action": "archive", "threadId": DISPATCHER})
        self.assert_blocker("dispatcher_unavailable", DISPATCHER)
        self.host.call("t3_thread_organize", {"action": "unarchive", "threadId": DISPATCHER})
        self.host.message(DISPATCHER, "Work")
        self.assert_blocker("thread_busy", DISPATCHER)

    def test_a_refresh_must_be_claimed(self):
        gid = self.unit()
        self.request_refresh(gid)
        self.assert_blocker("refresh_pending", f"{gid}/refresh")

    def test_the_texts_that_the_user_must_see(self):
        gid = self.unit()
        kept = self.member(gid, merged=False)
        self.member(gid, task="other", worker="worker-2")
        link = "[Other](t3://thread/worker-2)"

        def change(request, envelope):
            if (request["kind"], request["subject"]) == ("thread", "worker-2"):
                envelope["result"]["thread"]["link"] = link
        self.decision(gid)
        accepted = [f"merge_unproven:{WORKER}", f"worker_reached:{WORKER}", f"open_decision:{gid}/pick"]
        blocked, refused = self.preflight(), self.retire("preflight", "--thread", "nobody", "--evidence", self.evidence())
        self.assertEqual([(row["verdict"], row["mustInclude"]) for row in (blocked, refused)],
                         [("blocked", []), ("refused", [])])
        shown = self.preflight(*accepted, evidence=self.evidence(mutate=change))
        self.assertEqual(shown["verdict"], "clean", shown["blockers"])
        texts = shown["mustInclude"]
        self.assertEqual(len(texts), len(set(texts)))
        self.assertEqual(set(texts), {
            shown["code"], "idle_children", LEAD, DISPATCHER, WORKER, link, str(kept), f"1. settle-task {gid}/other",
            "2. archive-worker worker-2", f"3. close-group {gid}", f"4. archive-dispatcher {DISPATCHER}",
            f"5. deliver-summary {LEAD}", f"6. archive-self {LEAD}",
            "feat/task", str(self.worktree), "feat/other", str(self.repo), f"{gid}/pick", *accepted})

    def test_a_child_worktree_that_no_cleanup_removes_is_listed(self):
        gid = self.unit()
        path = self.member(gid, state=True)

        def listed(*accept):
            shown = self.clean(*accept)
            found = [row["subject"] for row in shown["dryRun"]["stays"] if row["kind"] == "child_worktree"]
            self.assertLessEqual(set(found), set(shown["mustInclude"]))
            return found
        early = self.child(path, "early")
        self.assertEqual(listed(), [])
        self.submit(gid, "earlier", "task.settle", workerThreadId=WORKER, payload={
            "worktreePath": str(path), "inputDigest": gitfacts.check_inputs(path, "0" * 64)["digest"]})
        self.dispatch(gid)
        self.assertFalse(early.exists())
        self.assertEqual(listed(), [])
        late = self.child(path, "late")
        self.assertEqual(listed(), [str(late)])
        # Nobody cleans a retained Worker either.
        (path / "new.txt").write_text("new")
        self.assertEqual(listed(f"worktree_dirty:{WORKER}"), [str(late)])

    def test_mixed_lanes(self):
        self.member(self.unit(), state=True)
        self.flow_record(LEAD, task="old", worker=WORKER, event="task.completed")
        self.assert_blocker("mixed_cleanup_lanes", WORKER, "retain", among={"mixed_cleanup_lanes"})

    def test_sessions_and_schedules(self):
        gid = self.unit()
        session = self.session(gid, schedule="patrol")
        self.host.schedule("unknown")
        self.host.schedule("elsewhere", thread="another")
        rows = self.rows()
        self.assertEqual(set(rows), {("session_enabled", session), ("schedule_unknown", "unknown")})
        self.assert_blocker("session_enabled", session, "include")
        self.assert_blocker("schedule_unknown", "unknown")

    def test_a_schedule_of_another_thread_is_never_deleted(self):
        session = self.session(self.unit(), schedule="patrol")
        for thread in ("another", None):
            self.host.schedules[0]["boundThreadId"] = thread
            self.assert_blocker("schedule_foreign", "patrol", among={"session_enabled", "schedule_foreign"})
            unit = SimpleNamespace(workers={}, sessions=[{"id": session, "enabled": True, "schedule": "patrol"}],
                                   schedules={"patrol": thread}, own_key=(LOCAL, LEAD), row=lambda key: None,
                                   scope=SimpleNamespace(thread=LEAD, groups=[], dispatchers=[]))
            self.assertNotIn("delete-schedule", [step.step for step in plan.steps(unit, frozenset())])

    def test_a_worker_in_another_checkout(self):
        self.member(self.unit())
        self.host.thread(WORKER)["worktreePath"] = str(self.tmp / "elsewhere")
        self.assert_blocker("worktree_mismatch", WORKER, "retain", among={"worktree_mismatch"})
        self.clean(f"worktree_mismatch:{WORKER}")
        self.host.call("t3_thread_organize", {"action": "archive", "threadId": WORKER})
        self.assertNotIn(("worktree_mismatch", WORKER), self.rows())

    def test_deleted_threads(self):
        gid = self.unit()
        self.member(gid)
        self.delete(DISPATCHER)
        # The cleanup still needs a Dispatcher, so the group has to rotate first.
        self.assert_blocker("dispatcher_unavailable", DISPATCHER,
                            among={"dispatcher_unavailable", "dispatcher_deleted"})
        self.delete(WORKER)
        self.assert_blocker("thread_deleted", WORKER, "retain",
                            among={"thread_deleted", "dispatcher_deleted", "dispatcher_unavailable"})
        rows = self.rows(f"thread_deleted:{WORKER}")
        self.assertEqual(set(rows), {("dispatcher_deleted", DISPATCHER)})
        self.assertEqual(rows["dispatcher_deleted", DISPATCHER]["decisions"], ["acknowledge"])
        shown = self.clean(f"thread_deleted:{WORKER}", f"dispatcher_deleted:{DISPATCHER}")["dryRun"]
        self.assertEqual([step["step"] for step in shown["actions"]], ["close-group", "deliver-summary", "archive-self"])
        self.assertEqual([row["lane"] for row in shown["threads"]], ["archive-only", "retained", "none"])

    def test_a_damaged_session_blocks_and_a_foreign_one_does_not(self):
        gid = self.unit()
        self.session(gid)
        path = group_store.autonomous_group_paths(self.repo, gid, "refs/heads/main")[0]
        path.write_text("{")
        self.assertEqual({code for code, _subject in self.rows()}, {"session_unreadable"})
        path.unlink()
        other = path.with_name("another-coordinator.json")
        other.write_text("{")
        self.assertEqual(self.preflight()["verdict"], "clean")

    def test_the_coordinator_checkout(self):
        self.version1(state=True)
        path = self.tree("own", merged=False)
        self.host.thread(LEAD)["worktreePath"] = str(path)
        self.assert_blocker("coordinator_commits_unpushed", LEAD, "acknowledge", among={"coordinator_commits_unpushed"})
        self.merge("own")
        self.assertEqual(self.preflight()["verdict"], "clean")
        (path / "new.txt").write_text("new")
        self.assert_blocker("coordinator_checkout_dirty", LEAD, "acknowledge", among={"coordinator_checkout_dirty"})
        self.host.thread(LEAD)["worktreePath"] = str(self.tmp / "home")
        self.assert_blocker("worktree_foreign", LEAD)

    def test_the_coordinator_must_be_quiet(self):
        self.unit()
        self.host.add("helper", parentThreadId=LEAD)
        self.host.message("helper", "Work")
        self.assert_blocker("coordinator_busy", LEAD, among={"coordinator_busy"})
        self.host.finish("helper")
        self.host.message(LEAD, "Later", pending=True)
        self.assert_blocker("coordinator_busy", LEAD, among={"coordinator_busy"})

    def test_an_invalid_acceptance_blocks(self):
        self.unit()
        self.assertEqual(self.blocked("worktree_dirty:nobody"), {("acceptance_invalid", "worktree_dirty:nobody")})

    def test_a_rejected_path_is_never_opened(self):
        """I-3 (D17): receipts and deliveries are still reported, also with a Stop marker of the Worker."""
        gid = self.unit()
        path = self.member(gid, v2=True, state=True)
        receipt = self.publication(gid, self.git("rev-parse", "HEAD", at=path))
        marker = self.repo / ".git/t3-project-groups-v1/hook-state" / f"drift-{gid}-worker-x.json"
        marker.parent.mkdir(mode=0o700, exist_ok=True)
        group_store.atomic_write_json(marker, {"groupId": gid, "taskId": TASK, "role": "worker", "debts": [],
                                               "debtKeys": ["any"]})
        self.git("worktree", "remove", "--force", path)
        for foreign in (False, True):
            if foreign:
                path.mkdir()
                self.run_process(["git", "init", "-q"], path)
            with self.traced_git() as calls:
                found = self.blocked()
            self.assertIn(("worktree_foreign" if foreign else "worktree_missing", WORKER), found)
            self.assertIn(("receipt_unconsumed", f"{gid}/{receipt}"), found)
            self.assertTrue(calls)
            self.assertEqual([line for line in calls if str(path) in line], [])


class PlanFacts(unittest.TestCase):
    """The comparison of a unit with its confirmed facts."""

    WORKER = {"items": ["g/a"], "archived": False, "latestRunId": "r:ordinal:3", "runCount": 3,
              "worktree": "/w", "class": "valid", "threadWorktree": "/w", "head": "1", "branch": "b", "stage": "completed",
              "ownership": {**dict.fromkeys(gitfacts.OWNED_KINDS, []), "replaySlots": [{"id": 1, "disposition": "x"}]},
              "children": [["/c", "valid", "t", "1"]]}

    def worker(self, cleaned=(), proven=False, **changes):
        return plan._worker_changes(self.WORKER, {**deepcopy(self.WORKER), **changes}, cleaned, proven)

    def owned(self, **changes):
        rows = [{"id": 1, "disposition": "x", **changes}]
        return {**self.WORKER["ownership"], "replaySlots": rows}

    def test_a_worker_may_only_change_by_its_cleanup(self):
        run = {"latestRunId": "r:ordinal:4", "runCount": 4}
        done = {**run, "stage": "cleaned-up", "ownership": self.owned(disposition="cleaned"),
                "children": [["/c", "missing", None, None]]}
        self.assertEqual(self.worker(), [])
        # An archive needs the proof of its own step or of the archive predicate.
        self.assertEqual(self.worker(archived=True), ["archived"])
        self.assertEqual(self.worker(archived=True, proven=True), [])
        self.assertEqual(self.worker(["r:ordinal:4"], **done), [])
        for kept in gitfacts.KEPT:
            self.assertEqual(self.worker(["r:ordinal:4"], **{**done, "ownership": self.owned(disposition=kept)}), [])
        self.assertEqual(self.worker(**done), ["ownership", "stage", "children", "runs"])
        self.assertEqual(self.worker(["r:ordinal:4"], **{**done, "latestRunId": "r:ordinal:5", "runCount": 5}), ["runs"])
        # A second run that an archive cancelled leaves only its number.
        self.assertEqual(self.worker(["r:ordinal:4"], **{**done, "runCount": 5}), ["runs"])
        self.assertEqual(self.worker(["r:ordinal:4"], **{**done, "head": "2"}), ["head"])
        self.assertEqual(self.worker(["r:ordinal:4"], **{**done, "stage": "stage1"}), ["stage"])
        self.assertEqual(self.worker(["r:ordinal:4"], **{**done, "ownership": self.owned(id=2)}), ["ownership"])
        self.assertEqual(self.worker(["r:ordinal:4"], **{**done, "children": [["/new", "valid", "t", "1"]]}), ["children"])
        self.assertEqual(self.worker(["r:ordinal:4"], **{**done, "children": [["/c", "valid", "t", "2"]]}), ["children"])
        for proven in (False, True):
            before = {**self.WORKER, "archived": True}
            self.assertEqual(plan._worker_changes(before, self.WORKER, (), proven), ["archived"])

    def test_open_steps_are_a_subsequence_of_the_confirmed_ones(self):
        def step(name, target=None):
            return SimpleNamespace(step=name, phase="D" if name.endswith("self") else "A", action=[name, "w", target])
        settle, archive, pin, end = map(step, ("settle-worker", "archive-worker", "unpin-self", "archive-self"))
        first, second = step("send-cleanup", "a"), step("send-cleanup", "b")
        here, elsewhere = step("ungroup-worker", "g"), step("ungroup-worker", "h")
        both = [first, settle, second, settle, archive, end]
        cases = [
            (both, both, both, []), (both, both[1:], both[1:], []), (both, both[2:], both[2:], []),
            # The first `settle-worker` was used, and the open one belongs to the second cleanup.
            (both[2:], both[1:], both[2:], ["settled"]), (both[4:], both[3:], both[4:], ["settled"]),
            ([settle, archive, end], [first, settle, archive, end], [settle, archive, end], ["cleanup"]),
            ([here, end], [elsewhere, end], [end], ["sidebarGroup"]),
            # Only phase D has a step for the pin, but the pin can be used up before it.
            ([archive, end], [archive, pin, end], [archive, end], []), ([end], [pin, end], [end], ["pinned"]),
            ([archive, pin, end], [archive, end], [archive, end], [])]
        for number, (confirmed, left, kept, fields) in enumerate(cases):
            with self.subTest(number):
                self.assertEqual(plan.still_open([row.action for row in confirmed], left), (
                    [row.action for row in kept], [{"subject": "w", "field": name} for name in fields]))

    def test_a_deleted_worker_has_no_runs_to_count(self):
        gone = {**self.WORKER, "archived": None, "latestRunId": None, "runCount": None, "threadWorktree": None}
        self.assertEqual(plan._worker_changes(gone, deepcopy(gone), (), False), [])
        self.assertEqual(plan._worker_changes(gone, {**gone, "head": "2"}, (), False), ["head"])
        self.assertEqual(plan._worker_changes(gone, self.WORKER, (), False), ["threadWorktree", "archived", "runs"])
        self.assertEqual(plan._worker_changes(self.WORKER, gone, (), False), ["threadWorktree", "archived", "runs"])

    def test_a_group_may_only_change_by_the_expected_command(self):
        before = {"status": "active", "epoch": 1, "targetRef": "t", "dispatcher": "d", "commands": {"old": ["x", "completed"]},
                  "decisions": {}, "tasks": {"a": ["completed", None, None]}, "bindings": {"a": []}, "flows": {"a": "1"}}

        def changes(**fields):
            return plan._group_changes(before, {**deepcopy(before), **fields}, {"ours": "a"})
        commands = {**before["commands"], "ours": ["task.settle", "completed"]}
        self.assertEqual(changes(commands=commands, tasks={"a": ["settled", "ours", True]}), [])
        self.assertEqual(changes(status="closed"), [])
        self.assertEqual(changes(commands={**commands, "other": ["task.settle", "queued"]}), ["commands"])
        self.assertEqual(changes(commands={}), ["commands"])
        self.assertEqual(changes(tasks={"a": ["running", None, None]}), ["tasks"])
        self.assertEqual(changes(tasks={"a": ["settled", "other", True]}), ["tasks"])
        self.assertEqual(changes(tasks={**before["tasks"], "b": ["running", None, None]}), ["tasks"])
        for name, value in (("epoch", 2), ("targetRef", "u"), ("dispatcher", "e"), ("decisions", {"p": "pending"}),
                            ("bindings", {"a": [["local", "w"]]}), ("flows", {"a": "2"})):
            self.assertEqual(changes(**{name: value}), [name])


class CommandLine(UnitFixture):
    def test_wrong_usage_exits_2_and_the_output_is_one_line(self):
        for args in (["scope"], ["next", "--thread", LEAD], ["confirm", "--thread", LEAD, "--plan", "x", "--evidence", "."],
                     ["preflight", "--thread", LEAD, "--evidence", ".", "--accept", "nothing"]):
            process = subprocess.run(["python3", "-B", str(CLI), *args], cwd=self.repo, capture_output=True, text=True)
            self.assertEqual((process.returncode, process.stdout), (2, ""), process.stderr)

    def test_a_caller_cannot_redirect_git(self):
        self.version1()
        other = self.new_repo("other")
        with unittest.mock.patch.dict(os.environ, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other)):
            result = RetirementFixture.retire(self, "scope", "--thread", LEAD)
        self.assertEqual([row["threadId"] for row in result["owned"]["workers"]], [WORKER])

    def test_a_file_name_that_is_not_utf_8(self):
        path = self.version1()
        try:
            Path(os.fsdecode(os.fsencode(path) + b"/bad-\xff")).write_text("x")
        except OSError:
            self.skipTest("this file system stores only valid names")
        self.assertIn(("worktree_dirty", WORKER), {(r["code"], r["subject"]) for r in RetirementFixture.retire(
            self, "preflight", "--thread", LEAD, "--evidence", self.evidence())["blockers"]})

    def test_the_workflow_commands_never_load_this_package(self):
        script = ("import runpy, sys\nsys.argv = ['t3-flow.py', '--help']\n"
                  f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
                  f"try:\n    runpy.run_path({str(ROOT / 'scripts/t3-flow.py')!r}, run_name='__main__')\n"
                  "except SystemExit:\n    pass\n"
                  "assert not [name for name in sys.modules if name.split('.')[0] == 'retirement']\n")
        self.run_process(["python3", "-B", "-c", script], self.repo)
        for path in [*(ROOT / "communication").glob("*.py"), *(ROOT / "sidebar").glob("*.py"),
                     ROOT / "scripts/t3-flow.py"]:
            self.assertNotRegex(path.read_text(), r"(?m)^\s*(from|import) retirement", path.name)


if __name__ == "__main__":
    unittest.main()
