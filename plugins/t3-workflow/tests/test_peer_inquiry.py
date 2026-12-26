"""Business integration tests for the public peer inquiry interface."""

import json
import os
import subprocess
import sys
import time

from peer_inquiry_support import (
    DISPATCHER, EVENT, FACT, FLOW, LEAD, LEAD_B, PROJECT_A, PROJECT_B,
    ROOT, SHAPES, TASK, WORKER, WORKFLOW, PeerFixture, iso, run_id, seconds,
)


class Discovery(PeerFixture):
    def test_no_one_and_several_peers(self):
        resource = self.saved({"kind": "sample", "id": "nothing"})
        args = ("--resource", resource)
        self.discover("none", *args)
        self.target()
        one = self.discover("one", *args, *self.read())
        self.assertEqual(one["match"], "only_peer")
        self.assertEqual(one["candidates"], [self.candidate()])
        alternate = "mcp:launch:alternate"
        gid = self.coordinator(alternate, stream="second")
        many = self.discover("many", *args, *self.read(), *self.read(alternate))
        self.assertEqual({row["groupId"] for row in many["candidates"]}, {gid, self.target_gid})

    def test_other_streams_and_other_projects(self):
        self.target()
        same = "mcp:launch:local-other"
        gid = self.bootstrap(lead=same, project=PROJECT_A, dispatcher=None,
                             extra=("--stream", "second", "--lead-link", self.candidate(thread=same)["link"]))
        for project, thread, expected, extra in (
            (PROJECT_A, same, gid, ("--branch", "main", "--stream", "second", "--scope", "same-repo")),
            (PROJECT_B, LEAD_B, self.target_gid, ()),
        ):
            with self.subTest(project=project):
                result = self.discover("one", "--target-project", project, *extra, *self.read(thread, project))
                self.assertEqual(result["match"], "selected")
                self.assertEqual([row["groupId"] for row in result["candidates"]], [expected])

    def test_excluded_roles_and_inactive_leads(self):
        self.target()
        for name, evidence in (
            ("settled", self.read(settled=True)), ("archived", self.read(archived=True)),
            ("deleted", self.deleted()), ("subagent", self.read(parentThreadId=LEAD, relationshipToParent="subagent")),
            ("wrong project", self.read(project=PROJECT_A)),
        ):
            with self.subTest(name=name):
                out = self.discover("none", "--target-project", PROJECT_B, *evidence)
                self.assertFalse(out.get("candidates"))
        self.open_task(self.source_gid, at=self.repo, worker=LEAD_B)
        self.discover("none", "--target-project", PROJECT_B, *self.read())

    def test_own_group_and_unrecorded_holder(self):
        worktree = self.open_task(self.source_gid, at=self.repo)
        holder, resource = self.listener(worktree)
        for peers in (False, True):
            with self.subTest(peers=peers):
                reads = ()
                if peers:
                    self.target()
                    reads = self.read()
                result = self.discover("own_group", "--resource", self.saved(resource), *reads)
                self.assertEqual(result["taskId"], TASK)
        stray, outside = self.listener(self.tmp)
        result = self.discover("none", "--resource", self.saved(outside), *self.read())
        self.assertEqual(result["holder"], "unrecorded")
        self.assertIsNone(holder.poll())
        self.assertIsNone(stray.poll())

    def test_damaged_records_and_missing_evidence(self):
        self.target()
        for evidence in ((), self.read(age=301)):
            with self.subTest(evidence=bool(evidence)):
                result = self.discover("evidence_required", "--target-project", PROJECT_B, *evidence)
                self.assertEqual([call["tool"] for call in result["calls"]], ["t3_thread_read"])
        self.discover("one", "--target-project", PROJECT_B, *self.read())
        paths = list((self.other / ".git/t3-project-groups-v1/groups").glob("*.json"))
        self.assertEqual(len(paths), 1)
        paths[0].write_text("{")
        self.discover("error", "--target-project", PROJECT_B, *self.read())

    def test_linked_unknown_and_uninspectable_projects(self):
        linked = self.linked_selection()
        for options in (linked, linked[:4] + linked[6:]):
            options = ["--target-project" if option == "--project" else option for option in options]
            with self.subTest(environment="--environment" in options):
                self.result(self.invoke("discover", *self.active(), *options), "remote_only")
        self.discover("error", "--target-project", "unknown")
        ghost = self.tmp / "missing"
        projects = self.saved(self.listing(self.rows(self.project("missing", ghost))))
        self.discover("incomplete", "--target-project", "missing", projects=projects)
        self.discover("incomplete", "--resource", self.saved({"kind": "sample", "id": "x"}), projects=projects)


class Asking(PeerFixture):
    def test_one_send_per_event(self):
        self.target()
        first = self.issue()
        call = first["hostCall"]
        self.assertEqual(call["tool"], "t3_thread_send")
        self.assertEqual(call["args"]["mode"], "queue")
        self.assertEqual(call["args"]["threadId"], LEAD_B)
        for terminal in (False, True):
            with self.subTest(terminal=terminal):
                if terminal:
                    self.collect("unreachable", "--send-failed", "expired", shift=16)
                duplicate = self.issue("already_asked")
                self.assertEqual(duplicate["issuedCall"], call)
                self.assertEqual(duplicate["inquiryId"], first["inquiryId"])
        self.issue("event_conflict", subject={"question": "What is the version?"})
        other = "mcp:launch:other-target"
        gid = self.coordinator(other, stream="other")
        self.issue("event_conflict", candidate=self.candidate(group=gid, thread=other, stream="other"))
        resource = {"kind": "sample", "id": "fixture", "details": {"purpose": "one"}}
        pending = self.issue(resource=resource, event="timed-out")
        envelope = json.loads(pending["hostCall"]["args"]["message"].splitlines()[-1])
        self.collect("evidence_required", event="timed-out")
        self.issue("already_asked", resource=resource, event="timed-out")
        self.collect("timeout", "--run-id", run_id(LEAD_B, 2), event="timed-out",
                     page=self.host_page(envelope), shift=91)
        self.issue("already_asked", resource=resource, event="timed-out")
        self.issue("event_conflict", resource={**resource, "details": {"purpose": "two"}}, event="timed-out")

    def test_every_kind_and_a_fact_use_one_contract(self):
        self.target()
        resources = [None, {"kind": "tcp-port", "id": "3000", "details": {}},
                     {"kind": "lockfile", "id": str(self.tmp / "holder.lock"), "details": {}},
                     {"kind": "simulator", "id": "12345678-ABCD-1234-ABCD-123456789ABC", "details": {}},
                     {"kind": "sample", "id": "opaque name", "details": {"number": 2}}]
        for number, resource in enumerate(resources):
            with self.subTest(resource=resource):
                event = f"event-{number}"
                result = self.issue(resource=resource, event=event)
                message = result["hostCall"]["args"]["message"].splitlines()
                envelope = json.loads(message[-1])
                expect = self.envelope(resource=resource, event=event, created=seconds(envelope["createdAt"]))
                self.assertEqual(envelope, expect)
                self.assertEqual(message[0], f"T3_COORDINATOR_INQUIRY_V1 {expect['inquiryId']}")
                self.assertEqual(result["inquiryId"], expect["inquiryId"])

    def test_aliases_have_one_id_or_are_refused(self):
        self.target()
        for invalid in ("03000", "localhost:3000", "0", "65536"):
            with self.subTest(invalid=invalid):
                resource = {"kind": "tcp-port", "id": invalid, "details": {}}
                self.issue("error", resource=resource)
                self.discover("error", "--resource", self.saved(resource))
        directory = self.tmp / "real"
        directory.mkdir()
        alias = self.tmp / "alias"
        alias.symlink_to(directory, target_is_directory=True)
        resource = {"kind": "lockfile", "id": str(directory / "holder.lock"), "details": {}}
        first = self.issue(resource=resource)
        again = self.issue("already_asked", resource={**resource, "id": str(alias / "holder.lock")})
        self.assertEqual(again["inquiryId"], first["inquiryId"])
        self.issue("error", resource={**resource, "id": "./holder.lock"}, event="relative")

    def test_changed_target_lead_is_refused(self):
        self.target()
        candidate = self.candidate()
        self.close(self.target_gid, lead=LEAD_B, repo=self.other)
        self.coordinator("mcp:launch:replacement")
        result = self.issue("target_changed", candidate=candidate)
        self.assertTrue(result["reason"])

    def test_wait_limits(self):
        self.target()
        for number, (override, env, expected) in enumerate((
            (None, None, 90), (None, "120", 120), (30, "120", 30), (300, None, 300),
            (29, None, None), (301, None, None), (None, "bad", None),
        )):
            with self.subTest(override=override, env=env):
                options = ("--wait-seconds", override) if override is not None else ()
                result = self.issue("ready" if expected else "error", event=f"wait-{number}",
                                    extra=options, env={"T3_PEER_INQUIRY_WAIT_SECONDS": env} if env else None)
                if expected:
                    created = seconds(result["sendBefore"]) - 15
                    self.assertAlmostEqual(seconds(result["deadline"]) - created, expected, places=2)

    def test_damaged_session_refuses(self):
        self.target()
        session = self.session(self.source_gid)
        state = self.autonomous("path", "--session", session)["STATE_FILE"]
        with open(state, "w") as file:
            file.write("{")
        self.issue("error")


class Collecting(PeerFixture):
    def opened(self, **options):
        if self.target_gid is None:
            self.target()
        result = self.issue(**options)
        message = result["hostCall"]["args"]["message"]
        return json.loads(message.splitlines()[-1]), message

    def test_waits_never_pass_the_deadline(self):
        envelope, _ = self.opened(extra=("--wait-seconds", "30"))
        run = run_id(LEAD_B, 2)
        for shift, maximum in ((0, 30000), (25, 5000)):
            with self.subTest(shift=shift):
                waiting = self.collect("waiting", *(("--run-id", run) if not shift else ()), shift=shift)
                call, = waiting["calls"]
                self.assertEqual(call["tool"], "t3_thread_wait")
                self.assertIsNone(call["save"])
                self.assertEqual(call["args"]["runId"], run)
                self.assertGreater(call["args"]["timeoutMs"], 0)
                self.assertLessEqual(call["args"]["timeoutMs"], maximum)
        expired = self.collect("timeout", page=self.host_page(envelope), shift=31)
        self.assertEqual(expired["reason"], "not_finished")
        after_grace = self.collect("timeout", page=self.host_page(envelope), shift=61)
        self.assertEqual(after_grace["reason"], expired["reason"])
        self.assertIsNone(after_grace["resume"])

    def test_reply_forms(self):
        for name in ("followed", "split", "repeated", "conflicting"):
            with self.subTest(name=name):
                envelope, message = self.opened(event=name)
                reply = self.reply_text(envelope)
                forms = {"followed": [reply, "Additional summary"],
                         "split": [reply[:len(reply) // 2], reply[len(reply) // 2:]],
                         "repeated": [reply, reply],
                         "conflicting": [reply, self.reply_text(envelope, "declined", evidence={},
                                                               reason="fact_declined")]}
                page = self.host_page(envelope, text=message, state="completed", replies=forms[name])
                outcome = "unreachable" if name == "conflicting" else "fact_answered"
                result = self.collect(outcome, "--run-id", run_id(LEAD_B, 2), page=page, event=name)
                if name == "conflicting":
                    self.assertEqual(result["reason"], "no_valid_reply")
                else:
                    self.assertEqual(result["reply"]["evidence"]["answer"], "JSON")

    def test_late_foreign_and_unknown_replies_change_nothing(self):
        for variant in ("late", "foreign", "unknown"):
            with self.subTest(variant=variant):
                envelope, message = self.opened(event=variant)
                deadline = seconds(envelope["deadline"])
                if variant == "late":
                    prior = self.collect("timeout", "--run-id", run_id(LEAD_B, 2),
                                         page=self.host_page(envelope, text=message), event=variant, shift=91)
                    text = self.reply_text(envelope, at=deadline + 1)
                    page = self.host_page(envelope, text=message, state="completed", replies=[text], at=deadline + 1)
                    result = self.collect("timeout", page=page, event=variant, shift=92)
                    self.assertTrue(result["late"])
                    self.assertEqual(result["reason"], prior["reason"])
                    self.assertIsNone(result["resume"])
                else:
                    unrelated = ({"answeredBy": envelope["source"]} if variant == "foreign" else
                                 {"inquiryId": "pi-" + "0" * 32})
                    text = self.reply_text(envelope, **unrelated)
                    page = self.host_page(envelope, text=message, state="completed", replies=[text])
                    result = self.collect("unreachable", page=page, event=variant)
                    self.assertIsNone(result["reply"])

    def test_lost_run_is_found_by_its_marker(self):
        envelope, message = self.opened()
        page = self.host_page(envelope, text=message, state="completed", replies=[self.reply_text(envelope)])
        result = self.collect("fact_answered", page=page)
        self.assertEqual(result["inquiryId"], envelope["inquiryId"])
        self.assertEqual(self.issue("already_asked")["inquiryId"], envelope["inquiryId"])

    def test_unproven_delivery_and_cut_text_end(self):
        for variant in ("missing marker", "cut reply", "older marker", "older conflict"):
            with self.subTest(variant=variant):
                envelope, message = self.opened(event=variant)
                reply = self.reply_text(envelope)
                page = self.host_page(envelope, state="completed",
                                      text="Other message" if variant == "missing marker" else message,
                                      replies=[{"text": reply[:60], "textTruncated": True}] if variant == "cut reply"
                                      else [reply], incomplete=variant.startswith("older"))
                if variant.startswith("older"):
                    if variant == "older marker":
                        page["items"].pop(0)
                    page["items"].extend([
                        self.message("Later message", ordinal=3, position=position, thread=LEAD_B)
                        for position in range(12, 12 + 100 - len(page["items"]))
                    ])
                    page["earlierPosition"] = page["items"][0]["position"]
                    page["nextPosition"] = page["items"][-1]["position"]
                result = self.collect("unreachable", page=page, event=variant)
                expected = "delivery_unproven" if variant == "missing marker" else "evidence_incomplete"
                self.assertEqual(result["reason"], expected)
                self.assertFalse(result.get("calls"))

    def test_failed_and_silent_runs(self):
        for status, reason in (("failed", "run_failed"), ("completed", "no_valid_reply")):
            with self.subTest(status=status):
                envelope, message = self.opened(event=status)
                page = self.host_page(envelope, text=message, state=status)
                result = self.collect("unreachable", "--run-id", run_id(LEAD_B, 2), page=page, event=status)
                self.assertEqual(result["reason"], reason)


class Answering(PeerFixture):
    def test_only_the_running_inquiry_is_answered(self):
        self.target()
        envelope = self.envelope()
        old = self.envelope(event="answered", subject={"question": "Old question", "references": []},
                            created=time.time() - 15)
        queued = self.envelope(event="queued", subject={"question": "Queued question", "references": []})
        old_item = self.message(self.inquiry_text(old), thread=LEAD_B, sender=LEAD, position=1)
        old_reply = {**SHAPES["assistantMessage"], "sourceThreadId": LEAD_B, "position": 2,
                     "runId": run_id(LEAD_B, 1), "text": self.reply_text(old)}
        pending = self.message(self.inquiry_text(queued), thread=LEAD_B, sender=LEAD, position=20,
                               runId=None, status="queued")
        old_run = {**SHAPES["run"], "runId": run_id(LEAD_B, 1)}
        page = self.host_page(envelope, earlier=[old_item, old_reply], later=[pending], extra=[old_run])
        page["thread"]["pendingRequestCount"] = 1
        self.answer("evidence_required", envelope, page=page, age=61)
        result = self.answer("fact_required", envelope, page=page)
        self.assertEqual(result["question"], FACT["question"])
        reply = self.answer("reply", envelope, page=page, status="fact_answered",
                            extra=("--fact", self.saved({"answer": "JSON", "references": ["format.txt"]})))
        self.assertEqual(reply["reply"]["inquiryId"], envelope["inquiryId"])

    def test_ineligible_sources_are_ignored(self):
        self.target(dispatcher=DISPATCHER)
        envelope = self.envelope()
        for name, read in (
            ("settled", self.thread(LEAD, PROJECT_A, settled=True)),
            ("archived", self.thread(LEAD, PROJECT_A, archived=True)),
            ("deleted", SHAPES["deletedThread"]),
            ("wrong-project", self.thread(LEAD, PROJECT_B)),
            ("subagent", self.thread(LEAD, PROJECT_A, parentThreadId=LEAD_B, relationshipToParent="subagent")),
        ):
            with self.subTest(name=name):
                self.answer("ignore", envelope, source_read=read)
        self.answer("ignore", envelope, page=self.host_page(envelope, sender="mcp:launch:foreign"))
        same = self.envelope(source=envelope["target"])
        self.answer("ignore", same, page=self.host_page(same, sender=LEAD_B))
        self.open_task(self.target_gid, at=self.other, worker=LEAD)
        self.answer("ignore", envelope)

    def test_malformed_inquiries_are_declined(self):
        self.target()
        envelope = self.envelope()
        for changes, reason in (
            ({"version": 2}, "unsupported_version"),
            *(({"hop": hop}, "hop_limit") for hop in (0, 2, True, "1")),
            ({"extra": 1}, "invalid_inquiry"),
            ({"source": {**envelope["source"], "extra": 1}}, "ignore"),
            ({"target": {**envelope["target"], "projectId": PROJECT_A}}, "wrong_target"),
        ):
            with self.subTest(changes=changes):
                value = {**envelope, **changes}
                outcome = "ignore" if reason == "ignore" else "reply"
                self.answer(outcome, value, status="declined", reason=reason)
        expired = self.envelope(created=time.time() - 100)
        self.answer("reply", expired, status="declined", reason="deadline_passed")
        invalid = self.envelope(resource={"kind": "tcp-port", "id": "03000", "details": {}})
        self.answer("reply", invalid, status="declined", reason="invalid_resource")
        duplicate = self.inquiry_text(envelope).replace('"hop": 1', '"hop": 1, "hop": 1')
        self.answer("ignore", envelope, page=self.host_page(envelope, text=duplicate))
        for changes in ({"visibility": "inherited"}, {"textTruncated": True}):
            page = self.host_page(envelope)
            page["items"][0].update(changes)
            self.answer("error", envelope, page=page)

    def test_repeated_inquiry_returns_the_first_answer(self):
        self.target()
        envelope = self.envelope()
        fact = ("--fact", self.saved({"answer": "JSON", "references": []}))
        self.answer("fact_required", envelope)
        first = self.answer("reply", envelope, status="fact_answered", extra=fact)
        again = self.answer("reply", envelope, status="fact_answered",
                            extra=("--fact", self.saved({"answer": "CSV"})))
        self.assertEqual(first["text"], again["text"])

    def test_fact_is_read_at_the_target_ref(self):
        self.target()
        self.git(self.other, "config", "user.email", "test@example.invalid")
        self.git(self.other, "config", "user.name", "Test")
        path = self.other / "format.txt"
        path.write_text("JSON\n")
        self.git(self.other, "add", "format.txt")
        self.git(self.other, "commit", "-qm", "Record format")
        commit = self.git(self.other, "rev-parse", "refs/heads/main")
        path.write_text("CSV\n")
        envelope = self.envelope()
        result = self.answer("fact_required", envelope)
        self.assertEqual((result["ref"], result["commit"]), ("refs/heads/main", commit))
        answer = self.git(self.other, "show", f"{result['commit']}:format.txt")
        reply = self.answer("reply", envelope, status="fact_answered",
                            extra=("--fact", self.saved({"answer": answer, "references": ["format.txt"]})))
        self.assertEqual(reply["reply"]["evidence"]["answer"], "JSON")
        self.assertEqual(reply["reply"]["evidence"]["commit"], commit)
        moved = self.envelope(event="moved")
        self.answer("fact_required", moved)
        self.git(self.other, "commit", "-qam", "Change format")
        self.answer("reply", moved, status="declined", reason="ref_moved",
                    extra=("--fact", self.saved({"answer": answer, "references": ["format.txt"]})))

    def test_no_answer_sends(self):
        self.target()
        envelope = self.envelope()
        self.answer("fact_required", envelope)
        result = self.answer("reply", envelope, status="declined", reason="fact_declined",
                             extra=("--fact", self.saved({"declined": "No authority for this fact"})))
        self.assertNotIn("issuedCall", result)
        self.assertFalse(result.get("calls"))


class Resuming(PeerFixture):
    def flow_task_args(self):
        return ["--coordinator", self.scope, "--task", TASK, "--project", PROJECT_A,
                "--group", self.source_gid, "--dispatcher-thread", DISPATCHER, "--epoch", "1"]

    def model_batch(self, batch):
        caps = {"inheritedProviderInstanceId": "antigravity",
                "providers": [{"providerInstanceId": "antigravity", "canRunChildTask": True,
                               "canRunCrossProviderChildTask": True, "access": "subscribed",
                               "models": [{"id": "gemini-4-neon", "version": "gemini-4-neon",
                                           "access": "subscribed", "options": [
                                               {"id": "thought_level", "values": ["low", "medium", "high"],
                                                "default": "high"}]}]}]}
        return json.loads(self.run_process([sys.executable, "-B", ROOT / "model-settings/panel.py",
                                           "batch", "--repo", self.repo, "--thread", self.scope,
                                           "--task", TASK, "--id", batch, "--roles", "HOST",
                                           "--group", self.source_gid, "--capabilities", self.saved(caps)], self.repo))

    def paused_task(self, choice, *, decision=EVENT):
        worktree = self.task_worktree(self.repo, TASK)
        self.scope = self.flow("group", "board", "--group", self.source_gid)["group"]["groupScopeId"]
        batch = self.model_batch("launch-batch")
        payload = self.launch_payload()
        payload.update(branch=f"feat/{TASK}",
                       workspace={"type": "existing_worktree", "worktreePath": str(worktree)})
        payload["meta"].update(modelConfig=batch["modelConfig"], coordinatorThreadId=DISPATCHER,
                               workflowTier="single-track", tddExemptReason="fixture")
        launch = self.file(payload)
        self.flow("group", "submit", "--file", self.file(self.command(
            self.source_gid, "task.launch", "launch", transportMode="local-v2")),
            "--payload", launch, "--no-send")
        self.claim(self.source_gid, "launch")
        card = self.flow("prepare", *self.flow_task_args(), "--stage", "1", "--tier", "ui-light",
                         "--batch", "launch-batch", "--launch", launch, "--command-id", "launch")
        request = card["clientRequestId"]
        run = run_id(WORKER, 1)
        self.flow("bind", *self.flow_task_args(), "--worker", worktree, "--thread", WORKER, "--run", run,
                  "--request", request, "--selection", self.file(batch["modelSelection"]))
        self.run_process(["bash", WORKFLOW, "init", "--file",
                          self.file({"taskMeta": {**payload["meta"], "taskThreadId": WORKER}})], worktree)
        self.complete(self.source_gid, "launch")
        incident = {"event": "decision.required", "summary": "A peer fact or resource is needed",
                    "options": [choice, "Use another option"], "recommendation": choice}
        event = self.flow("result", "--request", request, "--thread", WORKER,
                          "--incident", self.file(incident), "--no-send", repo=worktree)
        self.flow("consume", *self.flow_task_args(), "--thread", WORKER, "--run", run, "--channel",
                  "message", "--result", self.file(event), "--status", "completed", "--idle")
        record = self.flow("status", "--coordinator", self.scope, "--task", TASK)
        self.pause(choice, decision=decision, originKind="worker-pause", originReceiptId=record["receipt"])
        return worktree

    def verify_resume(self, result, choice, *, grouped=False):
        resume = result["resume"]
        command = resume["command"]
        self.assertTrue(command["commandId"].startswith("peer-resume-"))
        self.assertEqual((command["op"], command["taskId"], command["decisionId"]), ("task.resolve", TASK, EVENT))
        self.assertEqual(command["choice"], choice)
        self.assertEqual(command["authSource"], "autonomous-policy" if grouped else "user-confirmed")
        self.assertEqual(resume["cardLineRequired"], not grouped)
        self.flow("group", "submit", "--file", self.file(command), "--no-send")
        self.claim(self.source_gid, command["commandId"])
        permit = ("group", "permit", *self.owner(self.source_gid, command["commandId"]))
        if grouped:
            self.assertTrue(self.flow(*permit)["permitted"])
        else:
            process = subprocess.run([sys.executable, "-B", FLOW, *map(str, permit)], cwd=self.repo,
                                     text=True, capture_output=True, timeout=10)
            self.assertNotEqual(process.returncode, 0, process.stdout)
        text = self.tmp / "resolution.txt"
        text.write_text(choice)
        batch = self.model_batch("resume-batch")
        prepared = self.flow("prepare", *self.flow_task_args(), "--stage", "1", "--batch", "resume-batch",
                             "--selection", self.file(batch["modelSelection"]), "--resolution", text,
                             "--command-id", command["commandId"])
        self.assertIn(choice, prepared["message"])

    def collect_answer(self, *, resource=None, fact="JSON", event=EVENT, shift=0):
        ready = self.issue(decision=True, event=event, resource=resource)
        message = ready["hostCall"]["args"]["message"]
        envelope = json.loads(message.splitlines()[-1])
        status = "released" if resource else "fact_answered"
        evidence = ({"gates": [{"gate": gate, "name": name, "passed": True, "code": None, "evidence": {}}
                               for gate, name in enumerate(("ownership", "lifecycle", "stale", "bounded"), 1)],
                     "holderBefore": {"pid": os.getpid(), "startTime": iso(time.time()), "program": "fixture"},
                     "stateAfter": "free", "taskId": TASK, "auditId": None} if resource else
                    {"answer": fact, "references": ["format.txt"], "ref": "refs/heads/main",
                     "commit": self.git(self.other, "rev-parse", "HEAD")})
        page = self.host_page(envelope, text=message, state="completed",
                              replies=[self.reply_text(envelope, status, evidence=evidence)])
        return self.collect(status, "--run-id", run_id(LEAD_B, 2), page=page, event=event, shift=shift)

    def test_release_resumes_the_paused_worker(self):
        for mode in ("none", "standalone", "grouped"):
            with self.subTest(mode=mode):
                fixture = Resuming()
                fixture.setUp()
                try:
                    fixture.target()
                    holder, resource = fixture.listener(fixture.tmp)
                    choice = f"resume-after-verified-release tcp-port {resource['id']}"
                    fixture.paused_task(choice)
                    if mode != "none":
                        fixture.session(fixture.source_gid if mode == "grouped" else None)
                    fixture.stop(holder)
                    result = fixture.collect_answer(resource=resource)
                    fixture.assertEqual(result["resourceNow"], "free")
                    fixture.verify_resume(result, choice, grouped=mode == "grouped")
                finally:
                    fixture.doCleanups()

    def test_fact_reaches_the_worker_with_its_source(self):
        self.target()
        self.paused_task("resume-after-peer-fact")
        result = self.collect_answer()
        choice = result["resume"]["command"]["choice"]
        self.assertTrue(choice.startswith("resume-after-peer-fact"))
        for part in ("JSON", "format.txt", self.target_gid, "refs/heads/main",
                     self.git(self.other, "rev-parse", "HEAD"), result["inquiryId"]):
            self.assertIn(part, choice)
        self.verify_resume(result, choice)

    def test_long_fact_leaves_the_pause_open(self):
        self.target()
        self.paused_task("resume-after-peer-fact")
        result = self.collect_answer(fact="A" * 2400)
        self.assertIsNone(result["resume"])
        board = self.flow("group", "board", "--group", self.source_gid)["group"]
        self.assertIn(EVENT, [row["decisionId"] for row in board["openDecisions"]])

    def test_reserved_texts_need_a_result(self):
        self.open_task(self.source_gid, at=self.repo)
        self.pause("resume-after-peer-fact")
        for op, fields in (("task.steer", {"summary": " \tresume-after-peer-fact wrong"}),
                           ("task.resolve", {"decisionId": EVENT, "choice": " \tresume-after-peer-fact wrong"})):
            with self.subTest(op=op):
                command = self.command(self.source_gid, op, "reserved-steer" if op == "task.steer" else "reserved-resolve", **fields)
                process = subprocess.run([sys.executable, "-B", FLOW, "group", "submit", "--file",
                                          self.file(command), "--no-send"], cwd=self.repo, text=True,
                                         capture_output=True, timeout=10)
                self.assertNotEqual(process.returncode, 0, process.stdout)
        self.submit_in(self.source_gid, "ordinary-steer", "task.steer", summary="Read the format")
        self.submit_in(self.source_gid, "ordinary-choice", "task.resolve", decisionId=EVENT, choice="Use JSON")

    def test_other_pauses_are_never_resumed(self):
        self.target()
        self.paused_task("Use CSV")
        self.issue("error", decision=True)
        self.pause("resume-after-peer-fact", decision="replacement")
        ready = self.issue(event="unbound")
        envelope = json.loads(ready["hostCall"]["args"]["message"].splitlines()[-1])
        page = self.host_page(envelope, state="completed", replies=[self.reply_text(envelope)])
        self.assertIsNone(self.collect("fact_answered", page=page, event="unbound")["resume"])


class Auditing(PeerFixture):
    def panel_state(self, session, *, owner=False):
        from autonomous_audit import panel, sessions
        from standing import context

        ctx = context.resolve(self.other if owner else self.repo)
        source = sessions.find(ctx, sessions.Selector(session=session))
        self.assertIsNotNone(source)
        return panel.AuditPanelApp(ctx, source).state()

    def audit_outcomes(self, session, *, owner=False):
        return [row["peerInquiry"]["outcome"] for category in self.panel_state(session, owner=owner)["categories"]
                for row in category["decisions"] if "peerInquiry" in row]

    def roundtrip(self, *, before_answer=None, before_collect=None):
        ready = self.issue()
        message = ready["hostCall"]["args"]["message"]
        envelope = json.loads(message.splitlines()[-1])
        self.answer("fact_required", envelope)
        if before_answer:
            before_answer()
        reply = self.answer("reply", envelope, status="fact_answered",
                            extra=("--fact", self.saved({"answer": "JSON", "references": ["format.txt"]})))
        if before_collect:
            before_collect()
        page = self.host_page(envelope, text=message, replies=[reply["text"]], state="completed")
        self.collect("fact_answered", page=page)
        return envelope

    def disable(self, session, *, owner=False):
        self.autonomous("disable", "--session", session, "--schedule-cleanup-status", "none",
                        repo=self.other if owner else self.repo)

    def test_both_sides_leave_one_entry_with_its_outcome(self):
        self.target()
        source = self.session(self.source_gid)
        target = self.session(self.target_gid, owner=True)
        envelope = self.roundtrip()
        for session, owner in ((source, False), (target, True)):
            with self.subTest(owner=owner):
                self.assertEqual(self.audit_outcomes(session, owner=owner), ["fact_answered"])
                output = self.autonomous("status", "--session", session, repo=self.other if owner else self.repo)
                self.assertEqual(output["AUTO_DECISIONS_COUNT"], "2", envelope["inquiryId"])

    def test_session_ends_before_the_outcome(self):
        self.target()
        source = self.session(self.source_gid)
        target = self.session(self.target_gid, owner=True)
        replacement = []

        def replace():
            self.disable(target, owner=True)
            replacement.append(self.session(self.target_gid, owner=True))

        self.roundtrip(before_answer=replace, before_collect=lambda: self.disable(source))
        self.assertEqual(self.audit_outcomes(source), ["fact_answered"])
        self.assertEqual(self.audit_outcomes(target, owner=True), ["fact_answered"])
        self.assertEqual(self.audit_outcomes(replacement[0], owner=True), [])

    def test_stop_after_the_entry_is_recovered(self):
        for owner in (False, True):
            for replace_session in (False, True):
                with self.subTest(owner=owner, replace_session=replace_session):
                    fixture = Auditing()
                    fixture.setUp()
                    try:
                        fixture.audit_interruption(owner, replace_session=replace_session)
                    finally:
                        fixture.doCleanups()

    def audit_interruption(self, owner, *, replace_session):
        self.target()
        session = self.session(self.target_gid if owner else self.source_gid, owner=owner)
        envelope = self.envelope()
        # Wait outside the real audit script after it commits the entry. Kill only
        # the CLI started by this test, then let the temporary wrapper exit.
        barrier = self.tmp / "audit-committed"
        proceed = self.tmp / "audit-proceed"
        shim = self.tmp / "bin"
        shim.mkdir()
        import shutil
        bash = shutil.which("bash")
        wrapper = shim / "bash"
        wrapper.write_text(f"""#!{sys.executable}
import pathlib, subprocess, sys, time
result = subprocess.run([{bash!r}, *sys.argv[1:]], capture_output=True)
if "record-decision" in sys.argv and result.returncode == 0:
    pathlib.Path({str(barrier)!r}).touch()
    end = time.monotonic() + 8
    while not pathlib.Path({str(proceed)!r}).exists() and time.monotonic() < end:
        time.sleep(.01)
sys.stdout.buffer.write(result.stdout)
sys.stderr.buffer.write(result.stderr)
raise SystemExit(result.returncode)
""")
        wrapper.chmod(0o700)
        if owner:
            args = self.answer_args(envelope)
        else:
            args = ("ask", *self.active(), "--projects", self.projects, "--candidate",
                    self.saved(self.candidate()), *self.read(), "--event", EVENT, "--question", self.saved(FACT))
        child = self.invoke(*args, at=self.other if owner else self.repo, background=True,
                            env={"PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"})
        try:
            if child.poll() is None:
                until = time.monotonic() + 8
                while child.poll() is None and not barrier.exists() and time.monotonic() < until:
                    time.sleep(.01)
            if child.poll() is not None:
                self.result(child, "fact_required" if owner else "ready")
            self.assertTrue(barrier.exists(), "real audit entry did not commit before interruption")
            child.kill()
        finally:
            proceed.touch()
            child.communicate(timeout=10)
        self.disable(session, owner=owner)
        replacement = (self.session(self.target_gid if owner else self.source_gid, owner=owner)
                       if replace_session else None)
        if owner:
            self.answer("fact_required", envelope)
            self.answer("reply", envelope, status="fact_answered",
                        extra=("--fact", self.saved({"answer": "JSON", "references": []})))
        else:
            self.issue()
            self.collect("unreachable", "--send-failed", "refused")
        self.assertEqual(self.audit_outcomes(session, owner=owner), ["fact_answered" if owner else "unreachable"])
        if replacement:
            self.assertEqual(self.audit_outcomes(replacement, owner=owner), [])

    def test_shared_default_session_keeps_both_outcomes(self):
        self.other = self.repo
        self.target_gid = self.bootstrap(lead=LEAD_B, project=PROJECT_A, dispatcher=DISPATCHER,
                                         extra=("--stream", "peer", "--lead-link", self.candidate()["link"]))
        self.projects = self.saved(self.listing([self.project(PROJECT_A, self.repo)]))
        worktree, _, resource = self.release_case()
        session = self.autonomous("enable", "--target-branch", "main")["SESSION_ID"]
        candidate = self.candidate(project=PROJECT_A, stream="peer")
        ready = self.issue(candidate=candidate, resource=resource)
        envelope = json.loads(ready["hostCall"]["args"]["message"].splitlines()[-1])
        source = self.thread(LEAD, PROJECT_A)
        self.answer("reply", envelope, status="released", source_read=source,
                    extra=self.owner_evidence(worktree, project=PROJECT_A, others=[source], already_read=[LEAD]))
        self.collect("timeout", "--run-id", run_id(LEAD_B, 2), shift=121)
        self.assertCountEqual(self.audit_outcomes(session), ["released", "timeout"])

    def test_work_routes_still_need_the_user(self):
        self.target()
        self.session(self.source_gid)
        self.issue()
        self.assertEqual(self.dispatch(self.source_gid)["outcome"], "confirmation_required")
        for mode, args in (
            ("selected", ("--candidate", self.file(self.candidate()), *self.read())),
            ("named", ("--named-thread", LEAD_B, *self.read())),
        ):
            with self.subTest(mode=mode):
                selection = self.selection() if mode == "selected" else ()
                blocked = self.cross("handoff", *selection, *args, *self.request(self.source_gid))
                self.assertEqual(blocked["outcome"], "confirmation_required")
        blocked = self.cross("launch", *self.selection(), "--branch", "main", "--stream", "separate",
                             "--shown-group", self.target_gid, *self.request(self.source_gid))
        self.assertEqual(blocked["outcome"], "confirmation_required")


class Keeping(PeerFixture):
    def test_completed_task_keeps_its_listener(self):
        worktree = self.owner_task()
        holder, resource = self.listener(worktree)
        self.register(worktree, resource)

        def retain_listener():
            registration = self.register(worktree, resource, "keep")
            self.assertEqual(registration["taskId"], TASK)
            self.assertEqual(registration["holder"]["pid"], holder.pid)

        self.close_owner_task(worktree, during_cleanup=retain_listener)
        inquiry = self.envelope(resource=resource)
        self.answer("reply", inquiry, status="idle_retained", extra=self.owner_evidence(worktree))
        self.assertIsNone(holder.poll())


class Preserved(PeerFixture):
    def test_ordinary_choices_and_steers_pass(self):
        self.open_task(self.source_gid, at=self.repo)
        self.pause()
        self.submit_in(self.source_gid, "ordinary-steer", "task.steer", summary="Read the format")
        self.submit_in(self.source_gid, "ordinary-choice", "task.resolve", decisionId=EVENT, choice="Use JSON")
        board = self.flow("group", "board", "--group", self.source_gid)["group"]
        self.assertEqual(len(board["pendingCommands"]), 2)

    def test_other_tools_ignore_the_journal(self):
        def observations():
            return (self.flow("group", "board", "--group", self.source_gid),
                    self.sidebar("stage", "--thread", LEAD))

        before = observations()
        directory = self.repo / ".git/t3-peer-inquiry-v1/received"
        directory.mkdir(parents=True, mode=0o700)
        (directory / f"pi-{'0' * 32}.json").write_text('{"state":"releasing"}')
        self.assertEqual(observations(), before)
        result = self.close(self.source_gid)
        self.assertTrue(result)
