"""The native model bridge, worker state and coordinator all see the same reviewed revision."""
import json
import os
from unittest.mock import patch

from test_flow import FlowFixture, state
from communication.contracts import digest
from communication.store import transaction
from observability.insights import policies
from observability.contribution_report import report


class Standard(FlowFixture):
    def start(self, signals=()):
        def native(model):
            return dict(providerInstanceId="demo", model=model, effort="high", effortKey="effort")
        path = self.home / ".config/t3-cr-loop/config.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(version=1, authorizedProviders=["demo"], defaultReviewer=native("c"),
                             council=dict(effortMode="per-model", reviewers=[native("b"), native("c")]))))
        plan = ["Adjust presentation", "Verify layout"]
        risk = dict(v=1, signals=list(signals), complexity="low", impact="low", exposure="low",
                    recoverability="high", uncertainty="low")
        self.launch.update(strategy="standard", risk=risk, plan=plan)
        card = self.prepare(1)
        self.assertIn("references/standard.md", card["message"])
        self.assertEqual(self.prepare(1, "--retry", self.request), card)
        self.bind("r1")
        self.workflow("init", stage="stage2-implementing",
                      taskMeta=dict(self.meta, taskThreadId="worker", planDocRef="standard:" + digest(plan)))
        self.commit()
        self.proof = dict(v=1, head=self.head, base=self.sha, reviewer=self.register("CR_REVIEWER"),
                          tester=None, findings=[], dispositions=[],
                          checks=[dict(item="unit", result="passed", evidence="suite#42")])

    def commit(self):
        state.git(self.worker, "commit", "-qm", "change", "--allow-empty")
        self.head = state.git(self.worker, "rev-parse", "HEAD")
        self.workflow("record-calibration", status="passed", alignmentSummary="aligned",
                      verifiedTests=["unit"], crFocusNotes=["layout"])

    def register(self, role, n=1):
        batch = role + str(n)
        receipt = self.batch(batch, role)
        slot = receipt["targets"][0]
        selection = {k: slot[k] for k in ("providerInstanceId", "model", "options")}
        self.workflow("upsert-delegate", role=role, step="standard", generation=n,
                      clientRequestId=batch, taskId=batch, childThreadId="child" + batch,
                      headSha=self.head, terminalState="completed", disposition="retain", link="",
                      hasWorktree=False, branch="", canonicalWorktreePath="")
        return dict(batch=batch, taskId=batch, selection=selection)

    def checkpoint(self, ok=True):
        return self.child("checkpoint", "--file", self.file("proof", self.proof), ok=ok)

    def finish(self):
        self.workflow("patch", stage="completed", crState=dict(verifiedSha=self.head,
                      reviewedBaseSha=self.sha, lastReviewedHead=self.head, publishStatus="local-only"))

    def checkpoint_rows(self):
        rows = {}
        for path in (self.home / ".t3-workflow-observations").rglob("*.json"):
            row = json.loads(path.read_text())
            if row["kind"] in ("quality", "contribution"):
                rows[path] = row["data"]
        return rows

    def test_checkpoint_replay_cannot_backfill_opted_out_review(self):
        self.start()
        before = self.checkpoint_rows()
        with patch.dict(os.environ, T3_WORKFLOW_METRICS="0"):
            approved = self.checkpoint()
        self.assertTrue(approved["ready"])
        self.assertEqual(approved, self.checkpoint())
        self.assertEqual(self.checkpoint_rows(), before)
        # An older writer may leave the private marker of a previous proof.
        for previous in ({digest("previous"): 123}, None):
            with transaction(self.repo, "coord", "T42") as record:
                if previous is None:
                    record.pop("reviewObservation")
                else:
                    record["reviewObservation"] = previous
            self.assertEqual(approved, self.checkpoint())
            self.assertEqual(self.checkpoint_rows(), before)

    def test_checkpoint_replay_preserves_original_closure_and_live_opt_out(self):
        self.start()
        before = self.checkpoint_rows()
        approved = self.checkpoint()
        rows = self.checkpoint_rows()
        saved = {path: rows[path] for path in rows.keys() - before.keys()}
        self.assertCountEqual([event["kind"] for event in saved.values()],
                              ["test", "cr_start", "cr_slot", "cr_end"])
        for path in saved:
            path.unlink()
        with patch.dict(os.environ, T3_WORKFLOW_METRICS="0"):
            self.assertEqual(self.checkpoint(), approved)
            self.assertEqual(self.checkpoint_rows(), before)
        self.assertEqual(self.checkpoint(), approved)
        self.assertEqual(self.checkpoint_rows(), rows)
        end, = [event for event in saved.values() if event["kind"] == "cr_end"]
        self.assertGreater(end["closed_ms"], 0)

    def test_standard_delivery_and_replay(self):
        self.start(["contract-change"])
        self.assertIn("independent test required", self.checkpoint(False))
        self.proof["tester"] = self.register("RED")
        self.assertIn("independent test result", self.checkpoint(False))
        self.proof["tester"].update(result="passed", evidence="red#1")
        self.proof["reviewer"]["selection"]["model"] = "a"
        self.assertIn("wrong delegate", self.checkpoint(False))
        self.proof["reviewer"]["selection"]["model"] = "c"
        proof = self.checkpoint()
        self.assertTrue(proof["ready"])
        self.assertEqual(proof, self.checkpoint())
        review = report(state.project_key(self.repo), 30)["reviews"]
        participant, = review["models"]
        self.assertEqual((participant["scope"], participant["purpose"], participant["completed"],
                          participant["zero_findings"]), ("bound", "standard", 1, 1))
        self.finish()
        event = self.child("result")
        self.assertEqual(self.consume(event)["action"], "delivered")
        self.prepare(2, ok=False)
        events, _ = policies(state.project_key(self.repo), 30)
        self.assertEqual([(x["actual"], x["recommended"]) for x in events], [("standard", "standard")])

    def test_blocker_and_recheck(self):
        self.start()
        issue = dict(finding="F1", severity="P1")
        self.proof["findings"] = [issue]
        self.assertIn("unresolved reviewer", self.checkpoint(False))
        self.proof["dispositions"] = [dict(issue, v=1, resolution="open", disposition="defer",
                                           reason="not fixed", evidence=["case-1"], head=self.head)]
        self.assertIn("cannot defer", self.checkpoint(False))
        self.proof["dispositions"][0]["disposition"] = "blocking"
        self.assertFalse(self.checkpoint()["ready"])
        self.proof.update(findings=[], dispositions=[], reviewer=self.register("CR_REVIEWER", 2))
        self.assertIn("new commit", self.checkpoint(False))
        self.workflow("patch", stage="stage2-implementing")
        self.commit()
        self.proof.update(head=self.head, reviewer=self.register("CR_REVIEWER", 3))
        self.assertIn("unchanged tree", self.checkpoint(False))
        self.workflow("patch", stage="stage2-implementing")
        (self.worker / "fix").write_text("fixed")
        state.git(self.worker, "add", "fix")
        self.commit()
        self.proof.update(head=self.head, reviewer=self.register("CR_REVIEWER", 4))
        self.assertIn("missing fix verification", self.checkpoint(False))
        self.proof["resolved"] = [dict(finding="F1", evidence="case-1 passed on new head")]
        approved = self.checkpoint()
        self.assertTrue(approved["ready"])
        self.assertEqual(self.checkpoint(), approved)
        self.finish()
        self.assertEqual(self.consume(self.child("result"))["action"], "delivered")

    def test_skipped_checks_do_not_count(self):
        self.start()
        self.proof["checks"][0]["result"] = "skipped"
        self.assertFalse(self.checkpoint()["ready"])
        self.proof["checks"][0]["result"] = "passed"
        self.assertIn("receipt conflict", self.checkpoint(False))
        self.finish()
        self.assertIn("Standard review", self.child("result", ok=False))

    def test_stale_receipt(self):
        self.start()
        self.assertTrue(self.checkpoint()["ready"])
        self.finish()
        event = self.child("result")
        self.register("CR_REVIEWER", 2)
        self.assertIn("Standard review", self.consume(event, ok=False))

    def test_target_progress_requires_new_review_on_current_base(self):
        self.start()
        self.assertTrue(self.checkpoint()["ready"])
        state.git(self.repo, "commit", "-qm", "advance", "--allow-empty")
        tip = state.git(self.repo, "rev-parse", "HEAD")
        state.git(self.worker, "merge", "--no-edit", "main")
        self.workflow("patch", stage="stage2-implementing")
        self.commit()
        self.proof.update(head=self.head, base=tip, reviewer=self.register("CR_REVIEWER", 2))
        self.proof["reviewer"]["batch"] = "CR_REVIEWER1"
        self.assertIn("independently complete", self.checkpoint(False))
        self.proof["reviewer"]["batch"] = "CR_REVIEWER2"
        self.assertTrue(self.checkpoint()["ready"])
        self.workflow("patch", stage="completed", crState=dict(verifiedSha=self.head,
                      reviewedBaseSha=tip, lastReviewedHead=self.head, publishStatus="local-only"))
        self.assertEqual(self.consume(self.child("result"))["action"], "delivered")

    def test_omitted_slot_report_is_replayable(self):
        from policy.routing import replay
        self.start()
        issue = dict(finding="test:0", severity="P0")
        self.proof.update(findings=[issue], dispositions=[
            dict(issue, v=1, resolution="open", disposition="fix-now", reason="data corruption",
                 evidence=["case-1"], head=self.head)])
        self.assertFalse(self.checkpoint()["ready"])
        events, _ = policies(state.project_key(self.repo), 30)
        result = replay(events)
        self.assertEqual(result["actual_to_candidate"], {"standard->direct": 1})
        self.assertEqual(result["observed_discoveries_by_omitted_reviewers"]["omitted_unique_p0_p1"], 1)

    def test_standard_exemption_cannot_change_after_launch(self):
        self.start()
        self.workflow("patch", taskMeta=dict(tddExemptReason="unapproved scope"))
        self.assertIn("approved Standard input changed", self.checkpoint(False))

    def test_earlier_review_cannot_displace_a_newer_attempt(self):
        self.start()
        current = self.register("CR_REVIEWER", 2)
        self.assertIn("superseded", self.checkpoint(False))
        self.proof.update(reviewer=current)
        self.assertTrue(self.checkpoint()["ready"])

    def test_finished_tester_with_failed_result_is_not_a_pass(self):
        self.start(["regression"])
        self.proof["tester"] = dict(self.register("RED"), result="failed", evidence="run-7")
        gate = self.checkpoint()
        self.assertFalse(gate["ready"])
        self.assertFalse(gate["checksPassed"])
        self.finish()
        self.assertIn("Standard review", self.child("result", ok=False))
