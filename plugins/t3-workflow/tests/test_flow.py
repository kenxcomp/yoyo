"""Actual linked worktrees, existing state engine and CLI. No network or active user skills."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "model-settings"))
from home_isolation import isolate_home
from settings import Settings, catalog
from communication import state
from communication.contracts import decode, validate
from communication.store import transaction

CLI = ROOT / "scripts/t3-flow.py"
SCOPE = ["--coordinator", "coord", "--task", "T42"]
T3 = [*SCOPE, "--project", "p1"]


class FlowFixture(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("T3_", "GIT_"))}
        env.update(HOME=str(self.home), PYTHONDONTWRITEBYTECODE="1", T3_WORKFLOW_METRICS="1")
        isolated = patch.dict(os.environ, env, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        self.repo = self.home / "main"
        self.repo.mkdir()
        self.worker = self.home / "linked task"
        state.git(self.repo, "init", "-q", "-b", "main")
        for name, value in (("user.email", "test@example.invalid"), ("user.name", "Test"),
                            ("commit.gpgsign", "false")):
            state.git(self.repo, "config", name, value)
        state.git(self.repo, "commit", "-qm", "base", "--allow-empty")
        state.git(self.repo, "worktree", "add", "-q", "-b", "feat/x", str(self.worker), "main")
        self.sha = state.git(self.worker, "rev-parse", "HEAD")
        option = dict(id="effort", default="low", values=["high", "low"])
        caps = dict(providers=[dict(providerInstanceId="demo", canRunChildTask=True,
                                    models=[dict(id=n, options=[option]) for n in "abcd"])])
        self.caps = self.file("caps", caps)
        self.settings = Settings(self.repo, "coord", "T42", models=catalog(caps))
        self.save_host("a")
        self.pins = self.file("pins", dict(BLUE=self.model("d")))
        self.initial = self.batch("b1")
        self.meta = dict(targetBranch="main", baseRef="main", taskTitle="测试", expectedBaseSha=self.sha,
                         modelConfig=self.initial["modelConfig"], coordinatorThreadId="coord",
                         hasTrellis=False, workflowTier="single-track", implementationAuthorized=True,
                         tddExemptReason="visual", publishAuthorized=False, completionEvidence=["unit"])
        self.launch = dict(meta=self.meta, workspace="worktree", branch="feat/x", dirty="clean", goal="copy")
        self.channel = "message"

    @staticmethod
    def model(name, effort="high"):
        return dict(provider="demo", model=name, effort=effort, effortKey="effort")

    def save_host(self, name, effort="high"):
        roles = dict(HOST=self.model(name, effort), BLUE=self.model("a"), RED=self.model("b"))
        self.settings.change(dict(action="save", scope="task", roles=roles,
                                  revision=self.settings.state()["revision"]))

    def batch(self, name, roles="HOST"):
        private = Path(state.git(self.worker, "rev-parse", "--absolute-git-dir"))
        workflow = private / "t3-workflow-state.json"
        scope = (["--workflow", workflow] if workflow.exists() else
                 ["--thread", "coord", "--task", "T42", "--override", self.pins])
        if roles.startswith("CR_"):
            scope.extend(["--script", ROOT.parent / "t3-cr-loop/scripts/t3-cr-state.sh"])
        return json.loads(subprocess.check_output([
            sys.executable, "-B", ROOT / "model-settings/panel.py", "batch",
            "--repo", self.worker, "--capabilities", self.caps, "--id", name,
            "--roles", roles, *scope], text=True, timeout=15))

    def cli(self, *args, where=None, ok=True, raw=False):
        p = subprocess.run([sys.executable, "-B", CLI, *args], cwd=where or self.repo,
                           capture_output=True, text=True, timeout=20)
        if not ok:
            self.assertNotEqual(p.returncode, 0, p.stdout)
            return p.stderr
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout if raw else json.loads(p.stdout)

    def file(self, name, body):
        f = self.home / name
        f.write_text(json.dumps(body))
        return str(f)

    def workflow(self, op, **obj):
        return state.workflow(self.worker, op, "--file", self.file("input", obj))

    def prepare(self, n, *extra, batch=None, ok=True, selection=None):
        args = ["prepare", *T3, "--channel", self.channel, "--stage", str(n),
                "--batch", batch or "b" + str(n)]
        if n == 1 and "--approve-plan" not in extra and "--resolution" not in extra:
            args.extend(["--launch", self.file("launch", self.launch), "--tier", "ui-light"])
        else:
            expected = self.batch(batch or "b" + str(n))["modelSelection"]
            args.extend(["--selection", self.file("readback", selection or expected)])
        payload = self.cli(*args, *extra, ok=ok)
        if ok:
            self.request = payload["clientRequestId"]
        return payload

    def bind(self, run):
        self.run_id = run
        observed = ["--selection", self.file("launched", self.initial["modelSelection"])] if run == "r1" else []
        self.cli("bind", *observed, *T3, "--worker", str(self.worker), "--thread", "worker",
                 "--run", run, "--request", self.request)

    def first(self, direct=False):
        if direct:
            self.meta["workflowTier"] = "small-direct"
        first = self.prepare(1)
        self.bind("r1")
        self.workflow("init", stage="stage2-implementing" if direct else "stage1-planning",
                      taskMeta=dict(self.meta, taskThreadId="worker", planDocRef="approved"))
        return first

    def child(self, op, *extra, ok=True):
        return self.cli(op, "--request", self.request, "--thread", "worker", *extra,
                        where=self.worker, raw=op == "context", ok=ok)

    def consume(self, event, *, run=None, idle=True, ok=True, thread="worker", channel=None, pr=None):
        return self.cli("consume", *T3, "--run", run or self.run_id, "--thread", thread,
                        "--result", self.file("result", event), "--channel", channel or self.channel,
                        "--status", "completed", *(["--idle"] if idle else []),
                        *(["--publication", self.file("pr", pr)] if pr else []), ok=ok)


class Flow(FlowFixture):
    def test_panel_binds_host_and_pins_to_real_workflow(self):
        missing = self.cli("prepare", *T3, "--stage", "1", "--batch", "unknown",
                           "--launch", self.file("brief", self.launch), ok=False)
        self.assertIn("panel.py batch", missing)
        card = self.first()
        self.assertEqual(card["modelSelection"], self.initial["modelSelection"])
        self.assertIn("T3_MODEL_WORKFLOW", card["message"])
        self.consume(self.child("result"))
        self.save_host("c", "low")
        self.assertIn("idle HOST", self.prepare(2, selection=card["modelSelection"], ok=False))
        observed = dict(instanceId="demo", model="c", options=[dict(id="effort", value="low")])
        self.prepare(2, selection=dict(observed, options={}), ok=False)
        self.cli("prepare", *T3, "--stage", "2", "--batch", "b2", ok=False)
        stage = self.prepare(2, selection=observed)
        self.assertTrue(stage["freshContext"])
        self.assertNotIn("modelSelection", stage)
        self.save_host("b")
        self.assertEqual(self.prepare(2, "--retry", self.request, selection=observed), stage)
        self.assertEqual(self.batch("b3")["modelSelection"]["model"], "b")
        pair = self.batch("pair", "BLUE,RED")
        self.assertEqual([t["model"] for t in pair["targets"]], ["d", "b"])

    def test_context_decision_is_bound_to_handoff(self):
        self.prepare(1, "--fresh-context", ok=False)
        self.first()
        self.consume(self.child("result"))
        payload = self.prepare(2, "--fresh-context")
        self.assertTrue(payload["freshContext"])
        self.assertEqual(self.prepare(2, "--retry", self.request), payload)

    def test_old_dispatch_keeps_original_reset(self):
        self.first()
        self.consume(self.child("result"))
        with transaction(self.repo, "coord", "T42") as r:
            del r["keepContext"]
        self.assertTrue(self.prepare(2)["freshContext"])

    def test_routine_handoff_and_unchanged_retry(self):
        self.meta.update(workflowTier="tdd", hasTrellis=True)
        self.launch.update(routine=True, risk=dict(v=1, complexity="medium", impact="low",
            exposure="low", uncertainty="low", recoverability="high", signals=["full-tdd"]))
        self.prepare(1, "--tier", "high-risk", ok=False)
        card = self.prepare(1)
        self.assertIn("commit-phase0 --routine", card["message"])
        self.assertTrue(self.cli("status", *SCOPE)["routine"])
        self.assertEqual(self.prepare(1, "--retry", self.request), card)
        self.launch.pop("routine")
        self.prepare(1, "--retry", self.request, ok=False)

    def test_routine_tdd_carries_review_policy_through_calibration(self):
        self.meta.update(workflowTier="tdd", expectedTestIds=["drag"], testCommand="runner drag")
        self.launch.update(routine=True, risk=dict(v=1, complexity="medium", impact="low",
            exposure="low", uncertainty="low", recoverability="high", signals=["full-tdd"]))
        self.first()
        self.consume(self.child("result"))
        self.assertFalse(self.prepare(2)["freshContext"])
        self.bind("r2")
        self.assertNotIn("init --routine", self.child("context"))
        self.workflow("patch", stage="stage2-implementing", mergeState=dict(contractSha=self.sha))
        (self.worker / "drag.test").write_text("fixture")
        state.git(self.worker, "add", "drag.test")
        state.git(self.worker, "commit", "-qm", "integration scenario")
        lines = state.workflow(self.worker, "compute-red-tree", "--paths", "drag.test").splitlines()
        tree = next(line.split("=", 1)[1] for line in lines if line.startswith("RED_INPUT_TREE="))
        self.workflow("patch", mergeState=dict(lastRedInputPaths=["drag.test"], lastRedInputTree=tree))
        self.workflow("record-calibration", status="passed", alignmentSummary="aligned",
                      redToGreenEvidence="drag: assertion failed then passed", verifiedTests=["drag"])
        self.consume(self.child("result"))
        self.assertFalse(self.prepare(3)["freshContext"])
        self.bind("r3")
        self.assertIn("init --routine --tier ui-light", self.child("context"))

    def test_coordinator_can_require_strict_review_at_handoff(self):
        self.meta.update(workflowTier="tdd")
        self.launch.update(routine=True, risk=dict(v=1, complexity="medium", impact="low",
            exposure="low", uncertainty="low", recoverability="high", signals=["full-design"]))
        self.first()
        self.consume(self.child("result"))
        stage = self.prepare(2, "--tier", "high-risk")
        self.assertFalse(self.cli("status", *SCOPE)["routine"])
        self.assertEqual(self.prepare(2, "--retry", self.request), stage)
        self.prepare(2, "--retry", self.request, "--tier", "ui-light", ok=False)
        self.bind("r2")
        self.assertIn("CR_LOOP_TIER=high-risk", self.child("context"))

    def test_end_to_end_and_delayed_duplicates(self):
        self.channel = "output"
        card = self.first()
        self.assertIn("outputSchema", card)
        start = self.child("result")
        self.consume(start, idle=False, ok=False)
        self.consume(start, run="other", ok=False)
        self.consume(start, thread="other", ok=False)
        self.consume(start, channel="message", ok=False)
        self.consume(dict(start, task="wrong"), ok=False)
        self.assertEqual(self.consume(start)["action"], "ready")
        self.assertEqual(self.consume(start)["action"], "duplicate")
        self.consume(dict(start, head="1" * 40), ok=False)
        self.prepare(3, ok=False)
        self.assertFalse(self.prepare(2)["freshContext"])
        self.prepare(2, "--retry", self.request, "--fresh-context", ok=False)
        self.bind("r2")
        self.assertEqual(self.consume(start, run="r1")["action"], "duplicate")
        self.workflow("upsert-build-output", path="/fixture", kind="other", disposition="active")
        self.child("context", ok=False)  # ownership drift after preparation
        self.prepare(2, ok=False)
        self.assertEqual(state.git(self.worker, "status", "--porcelain"), "")

    def test_full_chain_with_registered_build_and_evidence(self):
        self.first()
        self.workflow("upsert-build-output", path="/fixture", kind="other", disposition="active")
        self.consume(self.child("result"))
        self.prepare(2)
        self.bind("r2")
        context = self.child("context")
        self.assertIn("/fixture", context)
        self.assertIn("ui-light", context)
        self.assertNotIn("_routing", context)
        self.workflow("patch", stage="stage2-implementing")
        self.child("context", ok=False)
        self.workflow("record-calibration", status="passed", alignmentSummary="aligned",
                      verifiedTests=["unit"], crFocusNotes=["layout"])
        self.consume(self.child("result"))
        self.prepare(3)
        self.bind("r3")
        self.assertIn("layout", self.child("context"))
        self.workflow("patch", stage="stage3-cr-pr")
        self.workflow("patch", stage="completed", crState=dict(verifiedSha=self.sha,
                      reviewedBaseSha=self.sha, lastReviewedHead=self.sha, publishStatus="local-only"))
        event = self.child("result")
        self.assertEqual(self.consume(event)["action"], "delivered")
        self.prepare(3, ok=False)
        self.assertEqual(self.cli("evidence", where=self.worker)["verificationHead"], "current")
        self.assertIn("unit", self.cli("evidence", "--markdown", where=self.worker, raw=True))
        candidate = self.worker / "uncommitted"
        candidate.write_text("adopted patch")
        self.assertEqual(self.cli("evidence", where=self.worker)["verificationHead"], "stale")
        candidate.unlink()
        rows = [json.loads(p.read_text()) for p in
                (self.home / ".t3-workflow-observations").rglob("*.json")]
        self.assertEqual(sum(row["kind"] == "gate" for row in rows), 1)
        self.assertNotIn("copy", json.dumps(rows))
        self.assertEqual(state.git(self.worker, "status", "--porcelain"), "")

    def test_launch_readback_and_failure_accounting(self):
        del self.meta["modelConfig"]
        card = self.prepare(1)
        self.meta["modelConfig"] = self.initial["modelConfig"]
        self.assertIn("_routing", card["message"])
        for selection in (None, dict(card["modelSelection"], model="b")):
            extra = ["--selection", self.file("actual", selection)] if selection else []
            self.cli("bind", *T3, "--thread", "worker", "--request", self.request,
                     "--run", "r1", "--worker", self.worker, *extra, ok=False)
        self.bind("r1")
        event = dict(v=1, task="T42", stage=1, request=self.request, head=self.sha,
                     evidenceRef="incident", event="failed", summary="interrupted", retryable=True)
        self.consume(event, idle=False, ok=False)
        self.consume(dict(event, stage=True), ok=False)
        self.assertEqual(self.consume(event)["action"], "hold")
        self.assertEqual(self.consume(event)["action"], "duplicate")
        rows = [json.loads(p.read_text()) for p in
                (self.home / ".t3-workflow-observations").rglob("*.json")]
        self.assertEqual(sum(row["result"] == "failed" for row in rows), 1)
        self.assertEqual(sum(row["result"] == "invalid" for row in rows), 1)
        self.assertFalse(any(row["kind"] == "gate" for row in rows))

    def test_uncommitted_plan_drift_blocks_approval_and_retry(self):
        self.meta["implementationAuthorized"] = False
        self.first()
        plan = self.worker / "approved"
        plan.write_text("v1")
        incident = dict(event="decision.required", summary="approve plan",
                        options=["accept", "pause"], recommendation="accept")
        self.consume(self.child("result", "--incident", self.file("incident", incident)))
        plan.write_text("v2")
        self.assertIn("plan changed", self.prepare(1, "--approve-plan", batch="approve", ok=False))
        plan.write_text("v1")
        card = self.prepare(1, "--approve-plan", batch="approve")
        self.assertEqual(card, self.prepare(1, "--approve-plan", "--retry", self.request, batch="approve"))
        plan.write_text("v3")
        self.prepare(1, "--approve-plan", "--retry", self.request, batch="approve", ok=False)

    def test_only_explicit_plan_approval_resumes_without_reset(self):
        self.meta["implementationAuthorized"] = False
        self.first()
        self.child("result", ok=False)
        incident = dict(event="decision.required", summary="approve plan",
                        options=["accept", "pause"], recommendation="accept")
        self.assertEqual(self.consume(self.child("result", "--incident",
                         self.file("incident", incident)))["action"], "hold")
        self.prepare(2, ok=False)
        self.assertFalse(self.prepare(1, "--approve-plan", batch="approve")["freshContext"])
        self.bind("r1a")
        failure = dict(event="blocked", summary="activation interrupted")
        self.consume(self.child("result", "--incident", self.file("stopped", failure)))
        self.prepare(2, ok=False)
        self.prepare(1, "--resolution", self.file("continue", "finish activation"), batch="activate")
        self.bind("r1b")
        self.workflow("patch", taskMeta=dict(implementationAuthorized=True))
        self.consume(self.child("result"))
        self.assertFalse(self.prepare(2)["freshContext"])

    def test_direct_does_not_skip_evidence_or_infer_publication(self):
        self.first(direct=True)
        self.child("result", ok=False)
        self.workflow("patch", stage="completed",
                      crState=dict(verifiedSha=self.sha, publishStatus="published", prUrl="https://example.org"))
        self.child("result", ok=False)
        self.workflow("patch", crState=dict(publishStatus="local-only", prUrl=""))
        event = self.child("result")
        (self.worker / "dirty").touch()
        self.consume(event, ok=False)
        (self.worker / "dirty").unlink()
        self.assertEqual(self.consume(event)["action"], "delivered")
        self.prepare(2, ok=False)

    def test_publication_requires_matching_observed_ref(self):
        self.meta["publishAuthorized"] = True
        self.first(direct=True)
        self.workflow("patch", stage="completed",
                      crState=dict(verifiedSha=self.sha, publishStatus="publish-held"))
        self.child("result", ok=False)
        url = "https://example.invalid/demo/pull/1"
        self.workflow("patch", crState=dict(publishStatus="published", prUrl=url))
        event = self.child("result")
        pr = dict(base="main", targetHead=self.sha, branch="feat/x", url=url, head=self.sha, remoteHead=self.sha)
        self.consume(event, ok=False)
        self.consume(event, pr=dict(pr, remoteHead="0" * 40), ok=False)
        self.consume(event, pr=dict(pr, base="other"), ok=False)
        state.git(self.repo, "commit", "-qm", "advance target", "--allow-empty")
        self.consume(event, pr=dict(pr, targetHead=state.git(self.repo, "rev-parse", "HEAD")), ok=False)
        self.assertEqual(self.consume(event, pr=pr)["action"], "delivered")
        self.assertEqual(self.consume(event, pr=pr)["action"], "duplicate")

    def test_simultaneous_transport_requests(self):
        launch = self.file("launch", self.launch)
        def invoke(_):
            return subprocess.run([sys.executable, CLI, "prepare", *T3, "--launch", launch,
                                   "--stage", "1", "--batch", "b1", "--tier", "ui-light"],
                                  cwd=self.repo, capture_output=True, text=True)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            runs = list(pool.map(invoke, range(2)))
        self.assertEqual(sum(p.returncode == 0 for p in runs), 1)
        first = json.loads(next(p.stdout for p in runs if p.returncode == 0))
        status = self.cli("status", *SCOPE)
        request = status["command"]["request"]
        self.assertEqual(first, self.prepare(1, "--retry", request))
        self.launch["goal"] = "another"
        self.prepare(1, "--retry", request, ok=False)
        self.bind("r1")
        self.prepare(1, "--retry", request, ok=False)

    def test_wrong_location_and_older_checkout(self):
        self.launch["workspace"] = dict(type="existing_worktree", worktreePath=str(self.repo))
        self.prepare(1)
        error = self.cli("bind", *T3, "--selection", self.file("launched", self.initial["modelSelection"]),
                         "--worker", str(self.worker), "--thread", "worker",
                         "--run", "r1", "--request", self.request, ok=False)
        self.assertIn("wrong worktree path", error)

    def test_old_baseline(self):
        state.git(self.repo, "commit", "-qm", "new baseline", "--allow-empty")
        self.meta["expectedBaseSha"] = state.git(self.repo, "rev-parse", "HEAD")
        self.prepare(1)
        error = self.cli("bind", *T3, "--selection", self.file("launched", self.initial["modelSelection"]),
                         "--worker", str(self.worker), "--thread", "worker",
                         "--run", "r1", "--request", self.request, ok=False)
        self.assertIn("merge-base", error)

    def test_before_initialization_and_stage_entry(self):
        self.prepare(1)
        self.bind("r1")
        failure = dict(v=1, task="T42", stage=1, request=self.request, head=self.sha,
                       evidenceRef="incident", event="blocked", summary="no state yet")
        self.consume(failure)
        self.prepare(1, "--resolution", self.file("continue", "retry init"), batch="start")
        self.bind("r1a")
        self.workflow("init", stage="stage1-planning",
                      taskMeta=dict(self.meta, taskThreadId="worker", planDocRef="approved"))
        self.consume(self.child("result"))
        self.prepare(2)
        self.bind("r2")
        self.consume(dict(failure, stage=2, request=self.request))
        follow = self.prepare(2, "--resolution", self.file("continue", "retry context"), batch="enter")
        self.assertFalse(follow["freshContext"])
        self.bind("r2a")
        self.assertIn("Stage 2 only", self.child("context"))

    def test_state_and_head_drift(self):
        self.first()
        self.consume(self.child("result"))
        self.workflow("patch", taskMeta={"publishAuthorized": True})
        self.prepare(2, ok=False)
        self.workflow("patch", taskMeta={"publishAuthorized": False})
        state.git(self.worker, "commit", "-qm", "advance", "--allow-empty")
        self.prepare(2, ok=False)

    def test_hold_and_explicit_resolution_are_not_automatic_approval(self):
        self.first()
        incident = self.file("incident", dict(event="blocked", summary="missing dependency"))
        event = self.child("result", "--incident", incident)
        self.assertEqual(self.consume(event)["action"], "hold")
        self.prepare(2, ok=False)
        self.prepare(1, "--approve-plan", batch="other", ok=False)
        follow = self.prepare(1, "--resolution", self.file("answer", "now available"), batch="b4")
        self.assertFalse(follow["freshContext"])
        self.bind("r1b")
        self.assertEqual(self.consume(self.child("result"))["action"], "ready")

    def test_invalid_plan_and_cross_project(self):
        self.meta["expectedBaseSha"] = "a" * 40
        self.prepare(1, ok=False)
        self.meta["expectedBaseSha"] = self.sha
        self.meta["modelConfig"]["_routing"]["project"] = "not-here"
        self.prepare(1, ok=False)

    def test_roles_cannot_see_peer_process(self):
        self.meta["workflowTier"] = "tdd"
        self.meta["expectedTestIds"] = ["private-red-id"]
        self.first()
        self.workflow("patch", stage="stage2-implementing", mergeState=dict(contractSha=self.sha))
        red = self.cli("project", "--role", "red", where=self.worker)
        blue = self.cli("project", "--role", "blue", where=self.worker)
        self.assertEqual(set(blue), {"contractSha", "goal", "testScope", "owns"})
        self.assertIn("unit tests", blue["owns"])
        self.assertIn("integration tests", red["owns"])
        self.assertEqual(blue["testScope"], "focused-only")
        self.assertEqual(red["expectedTestIds"], ["private-red-id"])
        self.assertNotIn("modelConfig", red)

    def test_contract_failures_and_isolation(self):
        self.assertRaises(ValueError, decode, '{"v":1,"v":2}')
        self.first()
        event = self.child("result")
        for bad in (dict(v=True), dict(v=2), dict(stage=1.0), dict(head="deadbeef"),
                    dict(summary="extra"), dict(evidenceRef="../plan"), dict(event="other")):
            self.assertRaises(ValueError, validate, "event", dict(event, **bad))
        with transaction(self.repo, "coord", "other") as row:
            self.assertFalse(row)
        self.cli("status", "--task", "T42", "--coordinator", "other", ok=False)

    def test_auto_from_panel_keeps_original_flow_and_records_the_suggestion(self):
        from observability.insights import policies
        from policy.preferences import read_preferences, save_preferences
        keys = self.settings.keys
        save_preferences(keys, revision=read_preferences(keys)["revision"], scope="task",
                         tier="auto", shadow=None, metrics=None)
        self.launch.update(risk=dict(v=1, complexity="medium", exposure="low", recoverability="high",
                                     impact="low", uncertainty="low", signals=[]),
                           reviewers=["slot1", "slot2"])
        card = self.first()
        self.assertNotIn("standard.md", card["message"])
        self.assertNotIn("slot2", card["message"])
        self.assertEqual(self.consume(self.child("result"))["action"], "ready")
        events, _ = policies(state.project_key(self.repo))
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["actual"], events[0]["recommended"]), ("deep", "standard"))
        self.assertEqual(events[0]["omitted_reviewers"], events[0]["reviewers"][1:])

    def test_recovery_evidence_required_before_stage_three(self):
        self.first()
        self.consume(self.child("result"))
        self.prepare(2)
        self.bind("r2")
        with transaction(self.repo, "coord", "T42") as record:
            # Isolate this gate from the TDD contract and replay engine.
            record.update(recoveryTest=True)
        self.assertIn("recovery:", self.child("context"))
        self.workflow("patch", stage="stage2-implementing")
        self.workflow("record-calibration", status="passed", alignmentSummary="aligned", verifiedTests=["unit"])
        self.assertIn("missing recovery verification", self.child("result", ok=False))
        self.workflow("patch", stage="stage2-implementing")
        self.workflow("record-calibration", status="passed", alignmentSummary="aligned",
                      verifiedTests=["unit", "recovery:restore#1"])
        self.assertEqual(self.consume(self.child("result"))["action"], "ready")

    def test_standard_tier_accepted(self):
        payload = self.cli("prepare", *T3, "--channel", self.channel, "--stage", "1",
                           "--batch", "b1", "--launch", self.file("launch", self.launch),
                           "--tier", "standard")
        self.request = payload["clientRequestId"]
        self.bind("r1")
        self.workflow("init", stage="stage1-planning",
                      taskMeta=dict(self.meta, taskThreadId="worker", planDocRef="approved"))
        self.consume(self.child("result"))
        self.prepare(2)
        self.bind("r2")
        self.assertIn("standard", self.child("context"))
