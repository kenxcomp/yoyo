"""Kerrigan request selection, receiving, launch claims and protocol boundaries."""

import json
import time

from cross_repo_support import CrossRepoFixture, LEAD, LEAD_B, PROJECT_A, PROJECT_B, link
from kerrigan_support import FLOW, HUB, NEXT, SCRATCH, WORDING, KerriganFixture, numbered
from peer_inquiry_support import EVENT, FACT, INQUIRY


class RequestFixture(KerriganFixture):
    def request_args(self, *args, proof=None, choice=None, text=WORDING, **kwargs):
        if proof is None:
            ordinal = getattr(self, "next_request_run", 1)
            self.next_request_run = ordinal + 10
            proof = self.proof([(ordinal, "human", text)], active=ordinal)
        options = self.selection(*choice, **kwargs) if choice else self.selection(**kwargs)
        return ("request", *self.hub_args(), *proof,
                *options, *args)

    def request(self, outcome, *args, at=None, **kwargs):
        return self.hub(outcome, *self.request_args(*args, **kwargs), at=at)

    def continuation(self, offer, *args, text="Use main", at=None, shown=None, ordinal=None, outcome="ready",
                     base=None):
        if ordinal is None:
            ordinal = getattr(self, "next_request_run", 11)
            self.next_request_run = ordinal + 10
        proof = self.proof([(ordinal - 1, "assistant", offer["text"] if shown is None else shown),
                            (ordinal, "human", text)], active=ordinal, base=base)
        return self.hub(outcome, "request", *self.hub_args(), "--continue", offer["label"],
                        "--projects", self.projects, *proof, *args, at=at)

    def launch(self, *, stream=None, at=None, offer_outcome="none", outcome="ready"):
        offer = self.request(offer_outcome, at=at, text=WORDING if stream is None else f"{WORDING} Stream {stream}.")
        extra = ("--stream", stream) if stream else ()
        result = self.continuation(offer, "--branch", "main", *extra, at=at,
                                   text=f"Use main in {stream}" if stream else "Use main", outcome=outcome)
        return result

    def launch_message(self, result, *, has_origin=True):
        call = result["hostCall"]
        self.assertEqual(call["tool"], "t3_thread_launch")
        args = call["args"]
        self.assertEqual(args["projectId"], PROJECT_B)
        self.assertTrue(args["title"])
        self.assertTrue(args["clientRequestId"])
        if not has_origin:
            self.assertEqual(args["workspaceStrategy"], dict(type="worktree", baseRef="main", startFromOrigin=False))
        message = args["message"]
        self.assertEqual(message.splitlines()[:2], ["/t3-branch-coordinator", ""])
        terminal = json.loads(message.rstrip().splitlines()[-1])
        self.assertEqual(message.splitlines()[2], f"T3_KERRIGAN_REQUEST_V1 {terminal['requestId']}")
        self.assertEqual(terminal["targetRef"], "refs/heads/main")
        self.assertEqual(terminal["epoch"], self.epoch)
        self.assertEqual(terminal["label"], result["label"])
        self.assertIsNone(terminal["groupId"])
        self.assertIn(WORDING, message)
        return message, terminal["requestId"]

    def received_launch(self, result, *, lead=LEAD_B, at=None):
        message, request_id = self.launch_message(result)
        evidence = self.received(message, lead=lead, project=PROJECT_B, root=at or self.other)
        return request_id, evidence

    def bootstrap_args(self, request_id=None, *, lead=LEAD_B, stream=None):
        return ("group", "bootstrap", "--target", "main", "--lead", lead, "--project", PROJECT_B,
                "--no-inherit-prefs", "--no-send", *(("--stream", stream) if stream else ()),
                *(("--kerrigan-request", request_id) if request_id else ()))

    def dismiss_request(self, label, outcome="dismissed"):
        proof = self.proof([(4, "human", f"Dismiss {label}")], active=4)
        return self.hub(outcome, "dismiss", *self.hub_args(), "--item", label, *proof)

    def rejected_bootstrap(self, *args, at=None):
        before = self.records(self.other)
        with self.unchanged():
            proc = self.invoke(*args, at=at or self.other, cli=FLOW)
            self.assertNotEqual(proc.returncode, 0, proc.stdout)
            self.assertNotIn("unrecognized arguments", proc.stderr)
        self.assertEqual(self.records(self.other), before)


class Requesting(RequestFixture):
    def test_one_match_gets_one_send(self):
        self.start()
        gid = self.coordinator()
        args = self.request_args(*self.read())
        first = self.hub("ready", *args)
        self.assertEqual(self.hub("ready", *args)["hostCall"], first["hostCall"])
        message = self.send(first, LEAD_B, "T3_KERRIGAN_REQUEST_V1 ")
        terminal = json.loads(message.rstrip().splitlines()[-1])
        self.assertEqual(message.splitlines()[0], f"T3_KERRIGAN_REQUEST_V1 {terminal['requestId']}")
        for key, value in (("label", first["label"]), ("groupId", gid), ("targetRef", "refs/heads/main"),
                           ("epoch", self.epoch), ("quotes", [WORDING])):
            self.assertEqual(terminal[key], value)

    def test_many_matches_need_a_choice(self):
        self.start()
        self.coordinator()
        self.coordinator(lead=NEXT, stream="parallel")
        reads = (*self.read(), *self.read(NEXT))
        offer = self.request("many", *reads)
        self.assertNotIn("hostCall", offer)
        for word in ("main", "parallel", link(LEAD_B), link(NEXT)):
            self.assertIn(word, offer["text"])
        chosen = self.continuation(offer, "--choose", "1", *reads, text="Choose option 1")
        self.assertEqual(chosen["hostCall"]["tool"], "t3_thread_send")
        self.assertIn(chosen["hostCall"]["args"]["threadId"], (LEAD_B, NEXT))
        self.assertIn(WORDING, chosen["hostCall"]["args"]["message"])

    def test_no_match_launches_after_the_branch_is_confirmed(self):
        self.start()
        offer = self.request("none")
        self.assertIn("main", offer["text"])
        self.assertNotIn("hostCall", offer)
        result = self.continuation(offer, "--branch", "main")
        _, request_id = self.launch_message(result)
        self.assertTrue(request_id)
        self.assertEqual(result["hostCall"]["args"]["workspaceStrategy"],
                         dict(type="worktree", baseRef="origin/main", startFromOrigin=True))

    def test_same_repository_and_outside_git(self):
        self.start()
        self.coordinator()
        for index, at in enumerate((self.other, self.scratch, self.repo), 1):
            with self.subTest(at=at):
                if at == self.repo:
                    record = next((self.repo / ".git/t3-project-groups-v1/groups").glob("*.json"))
                    record.write_text("{damaged source record")
                text = f"{WORDING} Case {index}"
                proof = self.proof([(index, "human", text)], active=index)
                result = self.request("ready", *self.read(), at=at, proof=proof)
                self.send(result, LEAD_B, "T3_KERRIGAN_REQUEST_V1 ")

    def test_names_and_unusable_projects(self):
        self.start()
        cases = (("ambiguous", ("--name", "Repo B"), ()),
                 ("not_registered", ("--project", "missing-project"), ()),
                 ("not_a_repository", ("--project", SCRATCH), ()))
        rows = self.rows(self.project(SCRATCH, self.scratch))
        for ordinal, (outcome, choice, extras) in enumerate(cases, 1):
            with self.subTest(outcome=outcome):
                proof = self.proof([(ordinal, "human", f"{WORDING} {ordinal}")], active=ordinal)
                result = self.request(outcome, *extras, choice=choice, rows=rows, proof=proof)
                self.assertNotIn("hostCall", result)
        proof = self.proof([(4, "human", WORDING)], active=4)
        result = self.hub("remote_only", "request", *self.hub_args(), *proof, *self.linked_selection())
        self.assertNotIn("hostCall", result)

    def test_damaged_records_are_never_none(self):
        self.start()
        self.coordinator()
        path = next((self.other / ".git/t3-project-groups-v1/groups").glob("*.json"))
        original = path.read_bytes()
        path.write_text("{broken")
        proof = self.proof([(5, "human", WORDING)], active=5)
        for _ in range(2):
            self.error(self.invoke(*self.request_args(*self.read(), proof=proof)))
            # The user's words are kept once, although nothing could be decided.
            kept = json.loads(self.state_file.read_text())["requests"]
            self.assertEqual([[quote["text"] for quote in row["quotes"]] for row in kept], [[WORDING]])
        path.write_bytes(original)
        self.send(self.request("ready", *self.read(), proof=proof), LEAD_B, "T3_KERRIGAN_REQUEST_V1 ")

    def test_occupied_slot_and_changed_groups(self):
        self.start()
        self.coordinator(stream="inactive")
        offer = self.request("none", *self.read(settled=True))
        newcomer = self.coordinator(lead=NEXT)
        result = self.continuation(offer, "--branch", "main", *self.read(settled=True), *self.read(NEXT),
                                   outcome="groups_changed")
        self.assertNotIn("hostCall", result)
        self.assertTrue(newcomer)
        proof = self.proof([(5, "human", "Choose main in inactive")], active=5)
        result = self.request("slot_occupied", "--branch", "main", "--stream", "inactive",
                              *self.read(settled=True), *self.read(NEXT), proof=proof)
        self.assertEqual(result["link"], link(LEAD_B))

    def test_repository_without_origin(self):
        self.start()
        self.git(self.other, "remote", "remove", "origin")
        result = self.launch(offer_outcome="origin_missing")
        self.launch_message(result, has_origin=False)

        probes = (
            ("origin_unreachable", self.other, ("remote", "add", "origin", self.tmp / "absent-remote")),
            ("remote_head_missing", self.remote, ("update-ref", "--no-deref", "HEAD", "refs/heads/main")),
            ("local_head_missing", self.other, ("remote", "set-head", "origin", "--delete")),
            ("head_stale", self.remote, ("symbolic-ref", "HEAD", "refs/heads/develop")),
        )
        for outcome, at, git_args in probes:
            with self.subTest(outcome=outcome):
                if outcome == "remote_head_missing":
                    self.git(self.other, "remote", "set-url", "origin", self.remote)
                if outcome == "local_head_missing":
                    self.git(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")
                    self.git(self.other, "fetch", "-q", "origin")
                    self.git(self.other, "remote", "set-head", "origin", "main")
                if outcome == "head_stale":
                    self.git(self.other, "remote", "set-head", "origin", "main")
                    self.git(self.other, "push", "-q", "origin", "main:refs/heads/develop")
                self.git(at, *git_args)
                result = self.request(outcome)
                self.assertTrue(result["text"])
                self.assertNotIn("hostCall", result)

    def test_old_offers_and_agent_messages_are_refused(self):
        self.start()
        old = self.request("none")
        earlier = time.time() - 30
        self.state_file.write_text("{")
        self.start("registered", "--recover")
        current = self.request("none", proof=self.proof([(5, "human", WORDING)], active=5))
        self.assertNotEqual(current["label"], old["label"])
        with self.unchanged():
            self.continuation(current, "--branch", "main", shown=old["text"], ordinal=7, base=earlier,
                              outcome="not_shown")
            proof = self.proof([(8, NEXT, WORDING)], active=8)
            self.request("not_human", proof=proof)

    def test_choice_after_a_refresh_continues_the_request(self):
        self.start()
        offer = self.request("none")
        for _ in range(12):
            self.turn()
        self.start("reentered")
        self.assertIn(offer["label"], json.dumps(self.turn()["requests"]))
        result = self.continuation(offer, "--branch", "main")
        self.launch_message(result)

    def test_enabled_session_is_reported(self):
        self.start()
        gid = self.coordinator()
        self.autonomous("enable", "--group", gid, "--target-ref", "refs/heads/main",
                        "--coordinator", LEAD_B, repo=self.other)
        result = self.request("ready", *self.read())
        self.assertTrue(result["autonomous"])
        self.assertEqual(result["link"], link(LEAD_B))


class Receiving(RequestFixture):
    def test_existing_coordinator_claims_once(self):
        self.start()
        gid = self.coordinator()
        result = self.request("ready", "--group", gid, *self.read())
        message = self.send(result, LEAD_B, "T3_KERRIGAN_REQUEST_V1 ")
        request_id = json.loads(message.splitlines()[-1])["requestId"]
        args = ("--request", request_id, *self.received(message, lead=LEAD_B, project=PROJECT_B, root=self.other))
        self.accept("accepted", *args, lead=LEAD_B, group=gid, at=self.other)
        self.accept("already_accepted", *args, lead=LEAD_B, group=gid, at=self.other)
        self.accept("done", "--done", result["label"], lead=LEAD_B, group=gid, at=self.other)

    def test_launched_coordinator_claims_and_bootstraps(self):
        self.start()
        result = self.launch()
        request_id, evidence = self.received_launch(result)
        self.accept("accepted", "--request", request_id, *evidence, lead=LEAD_B, group=False, at=self.other)
        self.accept("already_accepted", "--request", request_id, *evidence, lead=LEAD_B, group=False, at=self.other)
        _, other_evidence = self.received_launch(result, lead=NEXT)
        with self.unchanged():
            self.accept("already_claimed", "--request", request_id, *other_evidence,
                        lead=NEXT, group=False, at=self.other)
            self.accept("not_leading_slot", "--done", result["label"], lead=LEAD_B, group=False, at=self.other)
        record = self.flow(*self.bootstrap_args(request_id), repo=self.other)
        self.accept("done", "--done", result["label"], lead=LEAD_B, group=record["groupId"], at=self.other)

    def test_failed_start_reaches_the_hub(self):
        self.start()
        result = self.launch()
        request_id, evidence = self.received_launch(result)
        self.accept("accepted", "--request", request_id, *evidence, lead=LEAD_B, group=False, at=self.other)
        self.rejected_bootstrap(*self.bootstrap_args(request_id, stream="wrong-slot"))
        failure = self.accept("failed", "--failed", result["label"], "--reason", "Intake aborted",
                              lead=LEAD_B, group=False, at=self.other)
        self.send(failure, HUB, "T3_KERRIGAN_ITEM_V1 ")
        self.assertIn("Intake aborted", json.dumps(self.turn()["closed"]))

    def test_one_unfinished_launch_per_slot(self):
        self.start()
        first = self.launch()
        offer = self.request("none", proof=self.proof([(4, "human", "Create a second export tool")], active=4))
        pending = self.continuation(offer, "--branch", "main", ordinal=5, outcome="launch_pending")
        self.assertEqual(pending["pending"], first["label"])
        self.assertNotIn("hostCall", pending)

    def test_dismissed_launch_never_takes_the_slot(self):
        for claimed in (False, True):
            with self.subTest(claimed=claimed):
                self.state_file.unlink(missing_ok=True)
                target = self.other if not claimed else self.new_repo("dismissed-claimed")
                if claimed:
                    self.git(target, "remote", "add", "origin", self.remote)
                    self.git(target, "fetch", "-q", "origin")
                    self.git(target, "remote", "set-head", "origin", "main")
                    self.other = target
                    self.projects = self.saved(self.listing(self.rows()))
                self.start()
                result = self.launch()
                worktree = self.linked_worktree(target, "late-claim" if claimed else "late-send")
                request_id, evidence = self.received_launch(result, at=worktree)
                if claimed:
                    self.accept("accepted", "--request", request_id, *evidence, lead=LEAD_B, group=False, at=worktree)
                self.dismiss_request(result["label"])
                self.rejected_bootstrap(*self.bootstrap_args(request_id), at=worktree)
                if claimed:
                    self.rejected_bootstrap(*self.bootstrap_args(), at=worktree)
                replacement = self.launch()
                replacement_id, evidence = self.received_launch(replacement, lead=NEXT)
                self.accept("accepted", "--request", replacement_id, *evidence, lead=NEXT, group=False, at=target)
                self.flow(*self.bootstrap_args(replacement_id, lead=NEXT), repo=target)

    def test_dismissal_races_bootstrap(self):
        self.start()
        result = self.launch()
        request_id, evidence = self.received_launch(result)
        self.accept("accepted", "--request", request_id, *evidence, lead=LEAD_B, group=False, at=self.other)
        with self.paused(*self.bootstrap_args(request_id), destination=".json",
                         at=self.other, cli=FLOW) as (bootstrap, release):
            proof = self.proof([(4, "human", f"Dismiss {result['label']}")], active=4)
            dismiss = self.invoke("dismiss", *self.hub_args(), "--item", result["label"], *proof, background=True)
            release.touch()
            completed = self.collect_process(bootstrap)
            self.assertEqual(completed.returncode, 0, (completed.stdout, completed.stderr))
            self.result(self.collect_process(dismiss), "applied")

    def test_dismissed_launch_after_a_recovery(self):
        self.start()
        result = self.launch()
        message, request_id = self.launch_message(result)
        evidence = self.received(message, lead=LEAD_B, project=PROJECT_B, root=self.other)
        self.accept("accepted", "--request", request_id, *evidence, lead=LEAD_B, group=False, at=self.other)
        self.dismiss_request(result["label"])
        self.state_file.write_text("{")
        self.start("registered", "--recover")
        self.rejected_bootstrap(*self.bootstrap_args(request_id))

        # The resumed context has a new running turn. Its first message is only in an older host page.
        transcript = self.transcript(LEAD_B, [(1, HUB, message), (3, "human", "Resume the intake")],
                                     active=3, project=PROJECT_B, root=self.other)
        newest = dict(transcript, items=transcript["items"][1:], nextPosition=1, earlierPosition=1)
        oldest = dict(transcript, items=transcript["items"][:1], nextPosition=0, hasMore=True)
        pages = [{"requestedCursor": None, "page": newest}, {"requestedCursor": 1, "page": oldest}]
        with self.unchanged():
            resumed = self.invoke("accept", "--lead", LEAD_B, "--request", request_id,
                                  "--own-read", self.file(pages), at=self.other)
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertIn(json.loads(resumed.stdout)["outcome"], ("stale_epoch", "unknown_request", "dismissed"))


class Separating(RequestFixture):
    def test_peer_protocols_ignore_the_hub(self):
        self.start()
        gid = self.coordinator()
        candidate = dict(projectId=PROJECT_B, groupId=gid, threadId=LEAD_B, targetRef="refs/heads/main",
                         stream="", link=link(LEAD_B))
        with self.unchanged():
            self.assertEqual(self.cross("discover", *self.selection(), *self.read())["outcome"], "one")
            handoff = self.cross("handoff", *self.selection(), "--candidate", self.file(candidate),
                                 *self.read(), *CrossRepoFixture.request(self, self.gid))
            self.send(handoff, LEAD_B, "T3_CROSS_REPO_HANDOFF_V1 ")
            proc = self.invoke("ask", *self.coord_args(), "--projects", self.projects,
                               "--candidate", self.file(candidate), *self.read(), "--event", EVENT,
                               "--question", self.file(FACT), cli=INQUIRY, at=self.repo)
            self.send(self.result(proc, "ready"), LEAD_B, "T3_COORDINATOR_INQUIRY_V1 ")
        self.assertEqual(self.turn()["items"], [])


class Preserved(RequestFixture):
    def test_ordinary_bootstrap_needs_no_registry(self):
        self.assertFalse(self.state.exists())
        gid = self.flow(*self.bootstrap_args(), repo=self.other)["groupId"]
        self.assertEqual(self.flow("group", "board", "--group", gid, repo=self.other)["group"]["groupId"], gid)
        self.assertFalse(self.state.exists())
