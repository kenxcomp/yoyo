"""Only explicit outcomes with exact launch evidence become verified feedback."""
import json
from pathlib import Path
import re
from concurrent.futures import ThreadPoolExecutor

from observation_support import ObservationFixture, SCRIPTS, digest, inventory


class DeliveryFeedback(ObservationFixture):
    def feedback(self, *selector, outcome="clean", event_id=None, repo=None, env=None):
        args = [*selector, "--outcome", outcome]
        if event_id:
            args += ["--event-id", event_id]
        return self.quality("delivery-feedback", *args, repo=repo, env=env)

    def group_selector(self):
        return ("--group", self.group_id, "--task", self.task)

    def scope_selector(self):
        return ("--coordinator", self.scope, "--task", self.task)

    def accepted(self, result, evidence, *, outcome="clean", state="created", final_gate=False,
                 event_id="delivery-feedback:initial"):
        self.assertEqual(result.returncode, int(state == "conflict"),
                         f"verified delivery feedback must return {state}: {result.stderr}")
        self.assertEqual(json.loads(result.stdout), {
            "result": state, "event_id": event_id, "outcome": outcome,
            "evidence": evidence, "final_gate_observed": final_gate,
        })

    def refuse(self, code, *selector, **kwargs):
        before = inventory(self.store)
        result = self.feedback(*selector, **kwargs)
        self.assertEqual((result.returncode, result.stdout), (1, ""),
                         f"verified feedback must refuse with {code}: {result.stderr}")
        self.assertRegex(result.stderr, rf"(?m)^t3-quality: {re.escape(code)}: ")
        self.assertEqual(inventory(self.store), before, "a refused feedback call must leave the store untouched")
        return result.stderr

    def merge(self, *, reconciled=False, launch=True):
        if launch:
            self.submit("legacy-" + self.task, "task.launch", transportMode="local-direct-legacy")
            self.flow("group", "task-state", *self.group_flags(), "--task", self.task,
                      "--environment", "local", "--remote-thread", "legacy-worker",
                      "--remote-run", "legacy-run", "--worktree", self.worker,
                      "--launch-request-id", "legacy-request")
            self.flow("group", "complete", *self.group_flags("legacy-" + self.task))
        self.git(self.worker, "commit", "-qm", "worker delivery " + self.task, "--allow-empty")
        head = self.git(self.worker, "rev-parse", "HEAD")
        command = "merge-" + self.task
        number = 8 if reconciled else 7
        url = f"https://example.invalid/owner/repo/pull/{number}"
        self.submit(command, "pr.merge", expectedHeadSha=head, prNumber=number, prUrl=url)
        observation = dict(prNumber=number, prUrl=url, prState="merged" if reconciled else "open",
                           baseRef="main", headSha=head, isDraft=False, hasMergeConflicts=False,
                           targetBranchAllowed=True, codexReviewClean=True, unresolvedThreads=0,
                           blockingCommentsCount=0, ciAllRequiredPassed=True)
        if reconciled:
            self.git(self.repo, "merge", "--ff-only", "feat/observation")
            observation["mergedHeadSha"] = head
        gate = self.flow("group", "verify-merge", *self.group_flags(command), "--no-send",
                         "--pr-observation", self.file("pr", observation))
        self.assertEqual(gate["action"], "reconciled_merged" if reconciled else "merge")
        if not reconciled:
            self.git(self.repo, "merge", "--ff-only", "feat/observation")
            self.flow("group", "complete", *self.group_flags(command), "--result-ref", url)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), head)

    def test_group_feedback_after_legacy_merge(self):
        other = self.repository("other")
        self.boot()
        for label, reconciled in (("normal", False), ("reconciled", True)):
            with self.subTest(label):
                self.task = label
                self.merge(reconciled=reconciled)
                self.assertEqual(list((self.repo / ".git/t3-flow-v1").glob("*.json")), [])
                self.accepted(self.feedback(*self.group_selector()), "group-task")
                self.assertEqual(len(self.rows(path=self.task_path(), kind="feedback")), 1)
                for selector, repo in (
                    (("--group", "unrelated", "--task", self.task), self.repo),
                    (("--group", self.group_id, "--task", "unrelated"), self.repo),
                    (self.group_selector(), other),
                ):
                    self.refuse("unverified-scope", *selector, repo=repo)
        self.dispatcher = "independent-dispatcher"
        self.boot(stream="independent", lead="independent-lead")
        with self.subTest("existing unrelated group"):
            self.refuse("unverified-scope", *self.group_selector())

    def workflow_path(self):
        return Path(self.git(self.worker, "rev-parse", "--absolute-git-dir")) / "t3-workflow-state.json"

    def mark_worker_complete(self, pr_url=""):
        proc = self.run_command(["bash", SCRIPTS / "t3-workflow-state.sh", "patch"], cwd=self.worker,
                                payload=json.dumps(dict(stage="completed", crState=dict(
                                    verifiedSha=self.head, publishStatus="published" if pr_url else "local-only",
                                    prUrl=pr_url))))
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def complete_local(self, *, gate=True):
        self.mark_worker_complete()
        event = self.worker_result()
        result = self.consume(event, env=dict(self.env, T3_WORKFLOW_METRICS="1" if gate else "0"))
        self.assertEqual(result["action"], "delivered")
        return event

    def test_feedback_scope_evidence(self):
        self.launch(workflow="single-track")
        self.prepare()
        unbound = self.flow_path().read_bytes()
        self.bind()
        observed = self.worker_result()
        self.assertEqual(observed["event"], "stage.completed")
        result_rows = self.rows(path=self.task_path(), kind="result")
        self.assertEqual([(row["direction"], row["role"]) for row in result_rows], [("out", "host")])
        flow = self.flow_path()
        saved = flow.read_bytes()
        selector = self.scope_selector()
        cases = (
            ("workflow", ("--workflow", self.workflow_path()), "flow-record"),
            ("group-like ungrouped coordinator", selector, "flow-record"),
        )
        for index, (label, args, evidence) in enumerate(cases):
            with self.subTest(label):
                event_id = f"evidence-{index}"
                self.accepted(self.feedback(*args, event_id=event_id), evidence, event_id=event_id)

        with self.subTest("v1 under a group selector"):
            self.refuse("contradictory-record", "--group", self.scope.removeprefix("group-"), "--task", self.task)
        flow.write_text("{")
        with self.subTest("damaged flow"):
            self.refuse("contradictory-record", *selector)
        flow.write_bytes(unbound)
        with self.subTest("unbound flow defeats a surviving result"):
            self.refuse("task-without-launch", *selector)
        flow.write_bytes(saved)
        other = self.repository("wrong-repository")
        for options, kwargs, code in (
            (selector, {"repo": other}, "unverified-scope"),
            (("--coordinator", "other", "--task", self.task), {}, "unverified-scope"),
            (selector, {"env": dict(self.env, T3_WORKFLOW_METRICS="0")}, "collection-disabled"),
        ):
            with self.subTest(options=options, code=code):
                self.refuse(code, *options, **kwargs)
        for args in (("--coordinator", self.scope), ("--workflow", self.workflow_path(), "--task", self.task)):
            before = inventory(self.store)
            self.assertNotEqual(self.feedback(*args).returncode, 0)
            self.assertEqual(inventory(self.store), before)
        self.git(self.repo, "worktree", "remove", str(self.worker))
        with self.subTest("removed worktree"):
            self.accepted(self.feedback(*selector, event_id="worktree-removed"), "flow-record",
                          event_id="worktree-removed")
        flow.unlink()
        self.assertEqual(self.rows(path=self.task_path(), kind="gate"), [])
        with self.subTest("only the Worker's outbound result remains"):
            self.accepted(self.feedback(*selector, event_id="worker-result-only"), "observed-task",
                          event_id="worker-result-only")

        # A grouped delivery and a later incident use the same real flow.
        # Recreate the linked checkout after testing that its removal is harmless.
        self.git(self.repo, "worktree", "add", str(self.worker), "feat/observation")
        self.boot()
        self.task = "completed-grouped"
        self.batch_id = "completed-batch"
        self.launch()
        self.prepare()
        self.bind()
        self.complete_local()
        with self.subTest("grouped local-only completion"):
            self.accepted(self.feedback(*self.group_selector()), "flow-record", final_gate=True)
        self.reconcile_worker_result({"event": "blocked", "summary": "Later incident"})
        with self.subTest("completion followed by a reconciled blocked event"):
            self.accepted(self.feedback(*self.group_selector(), event_id="after-block"), "flow-record",
                          final_gate=True, event_id="after-block")
        old_scope = self.scope
        self.flow("group", "close", "--group", self.group_id, "--lead", "lead-A",
                  "--force", "--reason", "replace the group")
        self.dispatcher = "replacement-dispatcher"
        self.boot()
        self.assertNotEqual(self.scope, old_scope)
        self.git(self.repo, "worktree", "remove", str(self.worker))
        with self.subTest("group replacement after worktree removal"):
            self.accepted(self.feedback("--coordinator", old_scope, "--task", self.task, event_id="replacement"),
                          "flow-record", final_gate=True, event_id="replacement")

        with self.subTest("published completion"):
            self.start_fresh_worktree("published-completion", publish_authorized=True)
            url = "https://example.invalid/owner/repo/pull/31"
            self.mark_worker_complete(url)
            publication = dict(url=url, head=self.head, remoteHead=self.head, branch="feat/observation",
                               base="main", targetHead=self.head)
            self.assertEqual(self.consume(self.worker_result(), publication=publication)["action"], "delivered")
            self.accepted(self.feedback(*self.group_selector()), "flow-record", final_gate=True)
        self.git(self.repo, "worktree", "remove", str(self.worker))
        with self.subTest("reconciled completion without a gate observation"):
            self.start_fresh_worktree("reconciled-completion")
            self.mark_worker_complete()
            self.reconcile_worker_result()
            self.accepted(self.feedback(*self.group_selector()), "flow-record", final_gate=False)

    def start_fresh_worktree(self, name, **brief):
        self.git(self.repo, "worktree", "add", str(self.worker), "feat/observation")
        self.task, self.batch_id, self.launch_id = name, f"batch-{name}", f"launch-{name}"
        self.launch(**brief)
        self.prepare()
        self.bind()

    def reconcile_worker_result(self, incident=None):
        extra = ["--incident", self.file("blocked-incident", incident)] if incident else []
        result = self.script("t3-flow.py", "result", "--request", self.payload["clientRequestId"],
                             "--thread", "worker-A", "--human-direct", "--op-key", "post-delivery",
                             "--no-send", *extra, cwd=self.worker)
        event = incident["event"] if incident else "task.completed"
        self.assertEqual(self.json_ok(result)["event"], event)
        meta = next(line.split("=", 1)[1] for line in result.stderr.splitlines()
                    if line.startswith("T3_FLOW_DELIVERY_JSON="))
        delivery = json.loads(meta)
        run = dict(runId="run-B", status="completed", idle=True, runOrdinal=2, currentRecordRunOrdinal=1,
                   triggerSource="user", assistantMessages=[delivery["reportAttestation"]])
        self.flow("group", "reconcile", *self.group_flags(), "--task", self.task,
                  "--receipt-id", delivery["receiptId"], "--run-observation", self.file("run", run), "--no-send")
        self.assertEqual(self.status()["event"], event)

    def test_prepared_but_unbound_task_is_refused(self):
        self.boot()
        self.launch()
        self.prepare()
        self.assertTrue(self.rows(path=self.task_path(), kind="start"))
        self.assertTrue(self.rows(path=self.task_path(), kind="command"))
        self.assertIn("feedback", self.refuse("task-without-launch", *self.group_selector()))
        self.bind(initialize=False)
        self.accepted(self.feedback(*self.group_selector()), "flow-record")
        valid = self.flow_path()
        original = valid.read_bytes()
        valid.write_bytes(b"invalid")
        self.refuse("contradictory-record", *self.group_selector())
        valid.write_bytes(original)
        original_store = self.home / "original-store"
        self.store.rename(original_store)
        self.store.symlink_to(original_store, target_is_directory=True)
        self.refuse("storage-unavailable", *self.group_selector())
        self.store.unlink()
        original_store.rename(self.store)
        self.task = "queued"
        self.submit("queued-only", "task.launch", claim=False, transportMode="local-direct-legacy")
        self.refuse("task-without-launch", *self.group_selector())
        self.task = "legacy-feedback-only"
        legacy = self.quality("feedback", *self.scope_selector(), "--event-id", "old", "--outcome", "clean")
        self.assertEqual(self.json_ok(legacy), {"accepted": 1, "rejected": 0})
        self.refuse("task-without-launch", *self.scope_selector())

    def test_second_incident_after_conflict(self):
        self.boot()
        self.launch()
        self.prepare()
        self.bind(initialize=False)
        selector = self.group_selector()
        self.accepted(self.feedback(*selector), "flow-record")
        self.accepted(self.feedback(*selector), "flow-record", state="replayed")
        self.accepted(self.feedback(*selector, outcome="regression"), "flow-record",
                      outcome="regression", state="conflict")
        data = [row["data"] for row in self.rows(path=self.task_path(), kind="feedback")]
        self.assertEqual([row["outcome"] for row in data], ["clean"])
        for outcome in ("regression", "rollback", "reopen"):
            with self.subTest(outcome):
                self.accepted(self.feedback(*selector, outcome=outcome, event_id=outcome),
                              "flow-record", event_id=outcome, outcome=outcome)
                self.accepted(self.feedback(*selector, outcome=outcome, event_id=outcome),
                              "flow-record", event_id=outcome, outcome=outcome, state="replayed")
        self.assertEqual({row["data"]["outcome"] for row in self.rows(kind="feedback")},
                         {"clean", "regression", "rollback", "reopen"})
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(self.feedback, *selector, outcome=outcome, event_id="concurrent")
                        for outcome in ("clean", "regression")]
            answers = [request.result(timeout=150) for request in requests]
        self.assertEqual(sorted(answer.returncode for answer in answers), [0, 1])
        self.assertEqual({json.loads(answer.stdout)["result"] for answer in answers}, {"created", "conflict"})
        rows = [row["data"] for row in self.rows(kind="feedback") if row["event_id"] == digest("concurrent")]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["outcome"], json.loads(next(a.stdout for a in answers if a.returncode == 0))["outcome"])

    def settle_delivery(self):
        command = f"settle-{self.task}"
        self.submit(command, "task.settle", {"worktreePath": str(self.worker)}, workerThreadId="worker-A")
        flags = self.group_flags(command)
        task = ("--task", self.task)
        self.flow("group", "freeze-cleanup", *flags, *task, "--worker-thread", "worker-A",
                  "--worktree", self.worker)
        self.flow("group", "bind-cleanup", *flags, *task, "--run", "cleanup-run")
        self.assertEqual(self.git(self.worker, "status", "--porcelain"), "")
        receipt = dict(worktreePath=str(self.worker), gitStatusClean=True, removedWorktrees=[],
                       deletedBranches=[], diskFreeSummary="Fixture cleanup complete")
        self.flow("group", "cleanup-receipt", "--group", self.group_id, "--command", command,
                  "--thread", "worker-A", "--file", self.file("cleanup-receipt", receipt),
                  "--no-send", cwd=self.worker)
        settle = ("group", "settle-cleanup", *flags, *task, "--run", "cleanup-run",
                  "--status", "completed", "--idle")
        self.assertEqual(self.flow(*settle)["action"], "organize_once")
        self.assertEqual(self.flow(*settle, "--confirm-organized")["action"], "settled")

    def test_silence_stays_unknown(self):
        self.boot()
        for gate in (True, False):
            self.task = f"delivery-{gate}"
            self.batch_id = f"delivery-{gate}"
            self.launch_id = f"launch-{gate}"
            self.launch()
            self.prepare(env=dict(self.env, T3_WORKFLOW_METRICS="0"))
            self.bind()
            self.complete_local(gate=gate)
            self.settle_delivery()
            if gate:
                # A second workflow can use the checkout after removing its old state.
                self.workflow_path().unlink()
        self.assertEqual(self.rows(kind="feedback"), [], "completion must never infer feedback")
        coverage = self.report()["coverage"]
        self.assertEqual(coverage.get("delivered_without_feedback"), 1,
                         "a final gate without feedback must count as a silent delivery")
        self.assertEqual(coverage.get("tasks_without_feedback"), 2)
        self.assertEqual(coverage.get("feedback_without_gate"), 0)
        self.accepted(self.feedback(*self.scope_selector(), outcome="rollback"), "flow-record", outcome="rollback")
        self.task = "delivery-True"
        self.accepted(self.feedback(*self.scope_selector()), "flow-record", final_gate=True)
        report = self.report()
        self.assertEqual(report["coverage"]["feedback_without_gate"], 1)
        self.assertEqual(report["coverage"]["delivered_without_feedback"], 0)
        self.assertEqual(report["coverage"]["tasks_without_feedback"], 0)
        outcomes = {"clean": 1, "regression": 0, "reopen": 0, "rollback": 1}
        self.assertEqual({outcome: report["feedback"].get(outcome, 0) for outcome in outcomes}, outcomes)
        md = self.report(markdown=True).lower()
        for outcome, count in outcomes.items():
            self.assertRegex(md, rf"{outcome}[^\n]*\b{count}\b|\b{count}\b[^\n]*{outcome}")
        self.assertRegex(md, r"delivered[^\n]*observed final gate")
