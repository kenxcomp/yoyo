import json
from pathlib import Path

from visual_gate_support import ROOT, VisualGroup


PR = "https://example.invalid/example/project/pull/42"
SOURCE = dict(headRepository="example/project", headBranch="feat/task-1")


class Merging(VisualGroup):
    def launch_candidate(self):
        # Frozen source identity comes from origin, and no command contacts it.
        self.git("remote", "add", "origin", "git@example.invalid:example/project.git")
        self.obj(self.queue_launch(), "submit launch")
        self.prepare_launch()
        self.bind_launch()

    def publish_pass(self):
        self.install_contract()
        self.capture()
        self.judge()
        head = self.publish_receipt(PR)
        record = json.loads(self.flow_path().read_text())
        self.assertFalse(record.get("completedPublication"))
        entry = record["settledPublications"][-1]
        self.assertEqual(entry["visual"]["status"], "pass")
        self.assertEqual(entry["visual"]["runTaskId"], "judge-task-1")
        return head

    def publish_receipt(self, url, *, task="task-1", run="R1"):
        head = self.head()
        self.success(self.wf("patch", body=dict(crState=dict(publishStatus="published", prUrl=url))))
        publication = self.obj(self._flow(self.worker, "result", "--request", self.request,
                                          "--thread", "W1", "--pr-published"), "publish receipt")
        observation = dict(runId=run, status="completed", idle=True)
        remote = dict(url=url, branch=SOURCE["headBranch"], base="main", head=head, remoteHead=head)
        accepted = self.obj(self.group("reconcile", "--group", self.gid, "--task", task,
                                       "--dispatcher", self.dispatcher, "--epoch", str(self.epoch), "--receipt-id",
                                       publication["receiptId"], "--run-observation",
                                       self.file("run-observation", observation), "--publication",
                                       self.file("publication", remote), "--no-send", "--json"),
                            "accept publication receipt")
        self.assertEqual(accepted["action"], "published")
        return head

    def test_accepted_verdict_without_the_worktree(self):
        with self.subTest(verdict="pass"):
            self.assert_pass_survives_removal()
        with self.subTest(verdict="waived"):
            waived = Merging()
            self.addCleanup(waived.doCleanups)
            waived.setUp()
            waived.assert_waiver_survives_removal()

    def assert_pass_survives_removal(self):
        self.launch_candidate()
        head = self.publish_pass()
        self.git("worktree", "remove", self.worker, at=self.repo)
        merged = self.merge(sha=head, observation=SOURCE)
        self.assertTrue(merged["allowed"], merged)
        url = PR.rsplit("/", 1)[0] + "/43"
        external = self.command_envelope("unrelated", "pr.merge", expectedHeadSha=head,
                                         prNumber=43, prUrl=url)
        external["taskId"] = "unowned"
        other = self.merge(cid="unrelated", sha=head, command=external,
                           observation=dict(prUrl=url, prNumber=43, headRepository="other/project",
                                            headBranch="feat/unrelated"))
        self.assertTrue(other["allowed"], other)

    def assert_waiver_survives_removal(self):
        self.launch_candidate()
        self.install_contract()
        self.capture()
        self.judge(failed=True)
        self.check("failed", "judge_failed")
        waiver = self.request_waiver()
        self.approve_group_waiver(waiver)
        verdict = self.check("waived", "waiver_covers_findings")
        self.assertEqual(verdict["waiverId"], waiver["waiverId"])
        head = self.publish_receipt(PR, run="R2")
        record = json.loads(self.flow_path().read_text())
        self.assertFalse(record.get("completedPublication"))
        self.assertEqual(record["settledPublications"][-1]["visual"],
                         dict(status="waived", waiverId=waiver["waiverId"],
                              fingerprint=verdict["fingerprint"]))
        live = self.merge(cid="waived-live", sha=head, observation=SOURCE)
        self.assertTrue(live["allowed"], live)
        self.git("worktree", "remove", self.worker, at=self.repo)
        removed = self.merge(cid="waived-removed", sha=head, observation=SOURCE)
        self.assertTrue(removed["allowed"], removed)

    def approve_group_waiver(self, waiver):
        incident = dict(event="decision.required", summary="A localized spacing mismatch.",
                        options=waiver["options"], recommendation=waiver["token"])
        event, meta = self.publish(incident)
        self.consume_notify(event, meta, incident)
        decision, = self.record()["decisions"].values()
        cid = "approve-waiver"
        command = self.command_envelope(cid, "task.resolve", choice=waiver["token"],
                                        decisionId=decision["decisionId"])
        self.obj(self.submit_command(command), "submit waiver approval")
        self.obj(self.group("claim", *self.command_args(cid)), "claim waiver approval")
        selection = self._batch("task-1", cid)["modelSelection"]
        answer = self.home / "waiver-answer.txt"
        answer.write_text(waiver["token"])
        flow = ROOT / "scripts/t3-flow.py"
        card = self.object(self.python(flow, "prepare", *self.scope_args, "--stage", "1",
                                       "--tier", "ui-light", "--batch", cid, "--command-id", cid,
                                       "--resolution", answer, "--selection", self.file("selection", selection),
                                       at=self.repo))
        self.request = card["clientRequestId"]
        self.success(self.python(flow, "bind", *self.scope_args, "--thread", "W1", "--worker",
                                 self.worker, "--run", "R2", "--request", self.request, at=self.repo))

    def test_missing_or_later_commit_holds(self):
        self.launch_candidate()
        missing = self.merge(cid="missing", observation=SOURCE)
        self.merge_hold(missing, "visual_gate_evidence_unavailable")
        missing_source = self.merge(cid="no-source")
        self.merge_hold(missing_source, "pr_source_missing")
        self.install_contract()
        self.success(self.wf("patch", body=dict(crState=dict(publishStatus="published", prUrl=PR))))
        self.assert_publication_refused("run_missing")
        self.capture()
        self.judge(failed=True)
        self.assert_publication_refused("judge_failed")
        item = self.section()["captures"]["items"][0]
        capture = Path(item["path"])
        original = capture.read_bytes()
        capture.write_bytes(b"modified capture")
        self.assert_publication_refused("capture_changed")
        capture.write_bytes(original)
        original = self.design().read_bytes()
        self.design().write_bytes(b"modified design")
        self.assert_publication_refused("design_changed")
        self.design().write_bytes(original)
        self.capture(serial=2)
        self.judge(number=2)
        self.publish_receipt(PR)
        later = self.commit("app.css")
        self.git("worktree", "remove", self.worker, at=self.repo)
        result = self.merge(cid="later", sha=later, observation=SOURCE)
        self.merge_hold(result, "visual_gate_evidence_unavailable")

    def assert_publication_refused(self, reason):
        result = self.python(ROOT / "scripts/t3-flow.py", "result", "--request", self.request,
                             "--thread", "W1", "--pr-published")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(reason, result.stderr)

    def test_wrong_task_and_unreadable_records(self):
        self.launch_candidate()
        command = self.command_envelope("foreign", "pr.merge", expectedHeadSha=self.head(),
                                        prNumber=42, prUrl=PR)
        command["taskId"] = "another-task"
        self.merge_hold(self.merge(cid="foreign", command=command, observation=SOURCE),
                        "visual_gate_task_mismatch")
        path = self.flow_path()
        path.write_text("{")
        command["commandId"] = "foreign-damaged"
        self.merge_hold(self.merge(cid=command["commandId"], command=command, observation=SOURCE),
                        "visual_gate_record_unreadable")
        command["commandId"] = "unrelated"
        unrelated = self.merge(cid="unrelated", command=command,
                               observation=dict(headRepository="unrelated/project", headBranch="other"))
        self.assertTrue(unrelated["allowed"], unrelated)

    def open_group(self, *, stream=None):
        args = ("--stream", stream) if stream else ()
        result = self.obj(self.group("bootstrap", "--target", "main", "--lead", "L2",
                                     "--project", "proj-1", "--no-send", *args), "open group")
        self.gid = result["groupId"]
        self.scope = result["groupScopeId"]
        self.dispatcher = "D2"
        self.scope_args = ("--coordinator", self.scope, "--task", "task-1", "--project", "proj-1",
                           "--group", self.gid, "--dispatcher-thread", self.dispatcher,
                           "--epoch", str(self.epoch))
        self.obj(self.group("bind-dispatcher", "--group", self.gid,
                            "--dispatcher", self.dispatcher, "--no-send"), "bind Dispatcher")

    def test_reopened_slot_keeps_the_owner(self):
        self.launch_candidate()
        self.obj(self.group("close", "--group", self.gid, "--lead", "L1", "--force", "--reason",
                            "Abandon task with open PR"), "force close group")
        self.open_group()
        self.merge_hold(self.merge(observation=SOURCE), "visual_gate_evidence_unavailable")
        history = self.record()["historicalVisualGates"]
        self.assertTrue(any(row["taskId"] == "task-1" and row["branch"] == "feat/task-1"
                            for row in history))

        self.success(self.wf("reset", "--confirm"))
        self.obj(self.queue_launch(required=False), "relaunch the same branch without a mockup")
        self.prepare_launch()
        self.bind_launch()
        self.check("not_required", "no_marker")
        self.assertNotIn("visualGate", json.loads(self.flow_path().read_text()))
        reused = PR.rsplit("/", 1)[0] + "/44"
        head = self.publish_receipt(reused)
        command = self.command_envelope("reused-branch", "pr.merge", expectedHeadSha=head,
                                        prNumber=44, prUrl=reused)
        allowed = self.merge(cid="reused-branch", command=command,
                             observation=dict(SOURCE, prUrl=reused, prNumber=44))
        self.assertTrue(allowed["allowed"], allowed)

        accepted = Merging()
        self.addCleanup(accepted.doCleanups)
        accepted.setUp()
        accepted.assert_verdict_survives_reopening()

    def assert_verdict_survives_reopening(self):
        self.launch_candidate()
        head = self.publish_pass()
        self.obj(self.group("close", "--group", self.gid, "--lead", "L1", "--force", "--reason",
                            "Rotate the group with an accepted PR"), "force close group")
        self.open_group()
        result = self.merge(sha=head, observation=SOURCE)
        self.assertTrue(result["allowed"], result)

    def test_sibling_stream_fork_and_removed_remote(self):
        self.launch_candidate()
        self.open_group(stream="release")
        self.merge_hold(self.merge(cid="sibling", observation=SOURCE), "visual_gate_evidence_unavailable")
        self.git("remote", "add", "fork", "git@example.invalid:fork/project.git")
        command = self.command_envelope("fork", "pr.merge", expectedHeadSha=self.head(),
                                        prNumber=42, prUrl=PR)
        command["taskId"] = "unowned"
        result = self.merge(cid="fork", command=command, observation=dict(SOURCE, headRepository="fork/project"))
        self.assertTrue(result["allowed"], result)
        self.git("remote", "remove", "origin")
        self.merge_hold(self.merge(cid="removed-remote", observation=SOURCE),
                        "visual_gate_evidence_unavailable")


class Preserved(VisualGroup):
    def test_ungated_merges_equal_the_baseline(self):
        self.obj(self.queue_launch(required=False), "submit ungated launch")
        self.prepare_launch()
        self.bind_launch()
        old = self.merge(cid="baseline", root=self.legacy())
        new = self.merge(cid="current")
        self.assertTrue(old["allowed"], old)
        for value in (old, new):
            value.pop("commandId")
        self.assertEqual(old, new)
