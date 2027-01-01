"""Phase B integration & guard tests: D1(I-23), D5(I-27), D6(I-21), D7(I-28), D8(I-29), D9(I-30), D14(I-32)."""
import argparse
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "model-settings"))

from home_isolation import isolate_home
from communication import (continuation, drift, group_cli, group_commands, group_store, groups, reconcile,
                           run_diagnostics, store as flow_store, watchdog, worker_observations)
from policy import process_identity
from stale_run_support import seed_gate, workflow_file
from test_run_diagnostics_unit import Host, LEADER, RUNNER

FLOW = ROOT / "scripts" / "t3-flow.py"
WORKFLOW_SH = ROOT / "scripts" / "t3-workflow-state.sh"
PANEL = ROOT / "model-settings" / "panel.py"


def _run(cmd, cwd, *, env=None, ok=True):
    p = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)
    if ok and p.returncode != 0:
        raise AssertionError(f"cmd failed ({p.returncode}): {' '.join(map(str, cmd))}\nSTDOUT:{p.stdout}\nSTDERR:{p.stderr}")
    return p


CAPS = {
    "inheritedProviderInstanceId": "antigravity",
    "providers": [{
        "providerInstanceId": "antigravity", "canRunChildTask": True,
        "canRunCrossProviderChildTask": True, "access": "subscribed",
        "models": [{"id": "gemini-4-neon", "version": "gemini-4-neon", "access": "subscribed",
                    "options": [{"id": "thought_level", "values": ["low", "medium", "high"], "default": "high"}]}],
    }],
}

# Beyond the largest process ID of macOS and Linux.
ABSENT = 4999999


class ReconcileSuiteTest(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        self.tmp = Path(tempfile.mkdtemp(prefix="yoyo-reconcile-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = {
            **os.environ, "HOME": str(self.home), "T3_FLOW_AUTO_DELIVER": "0",
            "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@e.st",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@e.st",
        }
        _run(["git", "init", "-b", "main"], self.repo, env=self.env)
        (self.repo / "README.md").write_text("hi\n")
        _run(["git", "add", "."], self.repo, env=self.env)
        _run(["git", "commit", "-m", "init"], self.repo, env=self.env)
        self.base_sha = _run(["git", "rev-parse", "HEAD"], self.repo, env=self.env).stdout.strip()
        self.worker = self.tmp / "wt-task1"
        _run(["git", "worktree", "add", "-b", "feat/task-1", str(self.worker), "main"], self.repo, env=self.env)
        self.caps_file = self._wjson("caps", CAPS)
        boot = groups.bootstrap(self.repo, target_ref="main", lead_thread="L1", project="proj-1", environment="local")
        self.gid = boot["groupId"]
        self.scope = boot["groupScopeId"]
        groups.bind_dispatcher(self.repo, group_id=self.gid, dispatcher_thread="D1")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _wjson(self, name, obj):
        p = self.tmp / f"{name}.json"
        p.write_text(json.dumps(obj))
        return p

    def _flow(self, cwd, *args, ok=True):
        return _run([sys.executable, "-B", str(FLOW), *args], cwd, env=self.env, ok=ok)

    def _batch(self, task_id, batch_id):
        out = _run([
            sys.executable, "-B", str(PANEL), "batch", "--repo", str(self.repo),
            "--thread", self.scope, "--task", task_id, "--id", batch_id,
            "--roles", "HOST", "--group", self.gid, "--capabilities", str(self.caps_file),
        ], self.repo, env=self.env)
        return json.loads(out.stdout)

    def _launch_task(self, task_id="task-1", *, authorized=False, publish_auth=True, cmd_id="c-launch"):
        b = self._batch(task_id, f"b-{task_id}-1")
        launch = {
            "goal": "Implement feature",
            "dirty": "clean worktree",
            "branch": "feat/task-1",
            "workspace": {"type": "existing_worktree", "worktreePath": str(self.worker)},
            "meta": {
                "taskTitle": f"Task {task_id}", "baseRef": "main", "targetBranch": "main",
                "expectedBaseSha": self.base_sha, "completionEvidence": ["unit tests"],
                "workflowTier": "single-track", "tddExemptReason": "focused module",
                "publishAuthorized": publish_auth, "implementationAuthorized": authorized,
                "hasTrellis": False, "coordinatorThreadId": "D1", "modelConfig": b["modelConfig"],
            },
        }
        cmd = {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": cmd_id, "op": "task.launch", "taskId": task_id,
            "transportMode": "local-v2", "authSource": "user-confirmed", "evidenceRef": "u:1",
        }
        group_commands.submit(self.repo, cmd, payload=launch)
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id=cmd_id)
        p = self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", task_id,
            "--project", "proj-1", "--stage", "1", "--tier", "ui-light",
            "--launch", str(self._wjson(f"launch-{task_id}", launch)), "--batch", f"b-{task_id}-1",
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1", "--command-id", cmd_id,
        )
        prep = json.loads(p.stdout)
        req = prep["clientRequestId"]
        self._flow(
            self.repo, "bind", "--coordinator", self.scope, "--task", task_id,
            "--project", "proj-1", "--thread", "W1", "--run", "R1", "--worker", str(self.worker),
            "--request", req, "--selection", str(self._wjson(f"sel-{task_id}", b["modelSelection"])),
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
        )
        init_payload = {
            "taskTitle": f"Task {task_id}", "baseRef": "main", "targetBranch": "main",
            "expectedBaseSha": self.base_sha, "completionEvidence": ["unit tests"],
            "workflowTier": "single-track", "tddExemptReason": "focused module",
            "publishAuthorized": publish_auth, "implementationAuthorized": authorized,
            "hasTrellis": False, "coordinatorThreadId": "D1", "taskThreadId": "W1",
            "modelConfig": b["modelConfig"],
        }
        p_init = subprocess.run(
            ["bash", str(WORKFLOW_SH), "init"],
            cwd=self.worker, env=self.env, input=json.dumps({"taskMeta": init_payload}), text=True, capture_output=True,
        )
        self.assertEqual(p_init.returncode, 0, p_init.stderr)
        group_commands.complete(self.repo, group_id=self.gid, command_id=cmd_id, dispatcher_thread="D1", epoch=1)
        return req, b["modelSelection"]

    def _parse_delivery_stderr(self, stderr):
        for line in stderr.splitlines():
            if line.startswith("T3_FLOW_DELIVERY_JSON="):
                return json.loads(line.split("=", 1)[1])
        raise AssertionError(f"missing T3_FLOW_DELIVERY_JSON in stderr:\n{stderr}")

    def test_grouped_prepare_stores_one_policy_event_outside_the_flow_record(self):
        store = self.home / ".t3-workflow-observations"
        self.env["T3_WORKFLOW_METRICS"] = "1"
        self._launch_task()
        with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as r:
            self.assertEqual(r["strategy"], "deep")
            self.assertNotIn("assessmentStatus", r)
            self.assertNotIn("slot1", json.dumps(r))
        rows = [json.loads(path.read_text()) for path in store.rglob("*") if path.is_file()]
        events = [row["data"] for row in rows if row["kind"] == "quality"]
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["assessment_source"], events[0]["reviewer_order_source"]), ("derived", "default"))
        self.assertEqual((events[0]["actual"], events[0]["recommended"], len(events[0]["reviewers"])), ("deep", "deep", 3))

    def test_two_unconsumed_human_direct_op_keys_same_head_identical_bytes_get_distinct_receipts_and_retries(self):
        """D1 -> I-23 & I-28: identical bytes on two opKeys, out-of-order R3 before R2, and reconcile.confirm."""
        req, _ = self._launch_task(authorized=True)
        inc1 = {"event": "decision.required", "summary": "Need input", "options": ["A", "B"], "recommendation": "A"}
        r1 = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                        "--incident", str(self._wjson("inc1", inc1)))
        ev1 = json.loads(r1.stdout)
        self._flow(self.repo, "consume", "--coordinator", self.scope, "--task", "task-1",
                   "--project", "proj-1", "--thread", "W1", "--run", "R1", "--channel", "message",
                   "--result", str(self._wjson("ev1", ev1)), "--status", "completed", "--idle",
                   "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1")
        # Open worker-pause notification for R1
        with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as rec:
            r1_rcpt = rec["receipt"]
        group_commands.notify(self.repo, {
            "version": 1, "groupId": self.gid, "notificationId": "n-pause-1", "kind": "decision.required",
            "terminal": False, "epoch": 1, "taskId": "task-1", "decisionId": "dec-w1",
            "summary": "Need input", "options": ["A", "B"], "recommendation": "A",
            "originKind": "worker-pause", "originReceiptId": r1_rcpt,
        }, dispatcher_thread="D1")

        # Two unconsumed human-direct runs R2 & R3 with IDENTICAL incident bytes on same request & same HEAD
        inc_same = {"event": "decision.required", "summary": "Still need detail", "options": ["X", "Y"], "recommendation": "X"}
        inc_same_f = self._wjson("inc-same", inc_same)
        p_r2 = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                          "--human-direct", "--op-key", "op-r2", "--incident", str(inc_same_f))
        m_r2 = self._parse_delivery_stderr(p_r2.stderr)
        p_r3 = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                          "--human-direct", "--op-key", "op-r3", "--incident", str(inc_same_f))
        m_r3 = self._parse_delivery_stderr(p_r3.stderr)
        self.assertNotEqual(m_r2["receiptId"], m_r3["receiptId"])
        # Lost-response retry with same op-key replays exact receiptId & recordedAt
        p_r2_retry = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                                "--human-direct", "--op-key", "op-r2", "--incident", str(inc_same_f))
        m_r2_retry = self._parse_delivery_stderr(p_r2_retry.stderr)
        self.assertEqual(m_r2_retry["receiptId"], m_r2["receiptId"])
        self.assertTrue(m_r2_retry["replayed"])
        # Conflicting payload on same op-key fails closed
        inc_diff = self._wjson("inc-diff", dict(inc_same, summary="Different"))
        bad_retry = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                               "--human-direct", "--op-key", "op-r2", "--incident", str(inc_diff), ok=False)
        self.assertNotEqual(bad_retry.returncode, 0)

        # Reconcile R3 FIRST without attestation -> confirm_required -> reconcile.confirm settles cleanly
        res_conf = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=m_r3["receiptId"],
            run_observation={"runId": "R3", "status": "completed", "idle": True, "runOrdinal": 3,
                             "currentRecordRunOrdinal": 1, "triggerSource": "user", "assistantMessages": ["no marker"]},
        )
        self.assertEqual(res_conf["action"], "confirm_required")
        conf_did = res_conf["confirmDecisionId"]
        ccmd = {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-conf-1", "op": "reconcile.confirm", "taskId": "task-1",
            "confirmDecisionId": conf_did, "supersededWorkerDecisionId": "dec-w1",
            "receiptId": m_r3["receiptId"], "payloadDigest": m_r3["payloadDigest"],
            "observedRunId": "R3", "expectedHeadSha": self.base_sha,
            "authSource": "user-confirmed", "evidenceRef": "user:confirm",
        }
        group_commands.submit(self.repo, ccmd, lead_thread="L1")
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id="c-conf-1")
        res_r3 = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=m_r3["receiptId"], confirm_command_id="c-conf-1",
            run_observation={"runId": "R3", "status": "completed", "idle": True, "runOrdinal": 3,
                             "currentRecordRunOrdinal": 1, "triggerSource": "user", "assistantMessages": ["no marker"]},
        )
        self.assertEqual(res_r3["action"], "hold")
        g = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertEqual(g["commands"]["c-conf-1"]["status"], "completed")
        self.assertEqual(g["decisions"][conf_did]["status"], "resolved")
        self.assertEqual(g["decisions"]["dec-w1"]["status"], "superseded")

        # Late R2 (runOrdinal=2 after R3=3) MUST be rejected and write late-conflict-* audit
        with self.assertRaises(ValueError) as ctx:
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=m_r2["receiptId"],
                run_observation={"runId": "R2", "status": "completed", "idle": True, "runOrdinal": 2,
                                 "currentRecordRunOrdinal": 3, "triggerSource": "user",
                                 "assistantMessages": [m_r2["reportAttestation"]]},
            )
        self.assertIn("late receipt rejected", str(ctx.exception))
        late_files = list(group_store.receipts_dir(self.repo).glob(f"late-conflict-{self.gid}-*.json"))
        self.assertTrue(late_files)

    def test_early_wake_wait_next_timeout_terminal_error_and_unsupported_host(self):
        """D5 -> I-27: all 4 branches of early-wake continuation handling."""
        req, _ = self._launch_task(authorized=True)
        inc = self._wjson("inc", {"event": "blocked", "summary": "waiting"})
        p = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                       "--human-direct", "--op-key", "op-ew", "--incident", str(inc))
        meta = self._parse_delivery_stderr(p.stderr)
        rid = meta["receiptId"]

        r_wait = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=rid, run_observation={"runId": "R2", "status": "running", "idle": False, "hostSupportsWait": True},
        )
        self.assertEqual(r_wait["action"], "await_run_completion")
        r_to = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=rid, run_observation={"runId": "R2", "status": "running", "idle": False, "waitOutcome": "timeout_no_next"},
        )
        self.assertEqual(r_to["action"], "wait_timeout_no_next")
        self.assertIsNotNone(r_to["outbox"])
        r_unsup = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=rid, run_observation={"runId": "R2", "status": "running", "idle": False, "hostSupportsWait": False},
        )
        self.assertEqual(r_unsup["action"], "host_wait_unsupported")
        self.assertIsNotNone(r_unsup["outbox"])
        r_err = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=rid, run_observation={"runId": "R2", "status": "failed", "idle": True},
        )
        self.assertEqual(r_err["action"], "terminal_error")
        self.assertIsNotNone(r_err["outbox"])

    def test_legacy_baseline_result_sidecar_ac2_recovery_vs_advanced_generation_rejection(self):
        """D7 -> I-28: baseline v1 result-* sidecar allowed on unconsumed slot, rejected after flow advances."""
        req, _ = self._launch_task(authorized=True)
        ev = {"v": 1, "stage": 1, "task": "task-1", "request": req, "head": self.base_sha,
              "event": "blocked", "summary": "legacy sidecar", "evidenceRef": "incident"}
        spath = Path(group_commands.write_result_sidecar(
            self.repo, group_id=self.gid, task_id="task-1", request_id=req, event=ev, worker_thread="W1"
        ))
        rid = spath.stem
        pdig = continuation.canonical_payload_digest(ev)
        att = continuation.format_report_attestation(self.gid, rid, pdig)
        # Initial unconsumed slot -> AC-2 recovery succeeds!
        res = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=rid,
            run_observation={"runId": "R2", "status": "completed", "idle": True, "runOrdinal": 2,
                             "currentRecordRunOrdinal": 1, "triggerSource": "user", "assistantMessages": [att]},
        )
        self.assertEqual(res["action"], "hold")
        # Now write a SECOND baseline legacy sidecar on a fresh run while flow is already advanced -> MUST fail closed!
        ev2 = dict(ev, summary="stale legacy")
        legacy_path = group_store.receipts_dir(self.repo) / f"result-{self.gid}-legacy-stale.json"
        group_store.atomic_write_json(legacy_path, {
            "version": 1, "groupId": self.gid, "taskId": "task-1", "request": req,
            "workerThreadId": "W1", "event": ev2, "recordedAt": group_store.now_iso(),
        })
        att2 = continuation.format_report_attestation(self.gid, legacy_path.stem, continuation.canonical_payload_digest(ev2))
        with self.assertRaises(ValueError) as ctx:
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=legacy_path.stem,
                run_observation={"runId": "R3", "status": "completed", "idle": True, "runOrdinal": 3,
                                 "currentRecordRunOrdinal": 2, "triggerSource": "user", "assistantMessages": [att2]},
            )
        self.assertIn("legacy baseline result sidecar", str(ctx.exception))
        self.assertTrue(legacy_path.exists())

    def test_prepare_approve_and_resolution_retry_after_crash_same_and_rotated_epoch(self):
        """D8 -> I-29: authorizedBy retry across same & rotated epoch, late notify rejection, held guard."""
        req, sel = self._launch_task(authorized=False)
        plan_file = self.worker / "plan.md"
        plan_file.write_text("# Plan v1\n")
        _run(["bash", str(WORKFLOW_SH), "patch", "--file",
              str(self._wjson("patch-plan", {"taskMeta": {"planDocRef": "plan.md"}}))],
             self.worker, env=self.env)
        inc = {"event": "decision.required", "decisionKind": "plan-approval", "summary": "Approve plan",
               "options": ["Approve", "Revise"], "recommendation": "Approve"}
        r1 = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                        "--incident", str(self._wjson("inc-plan", inc)))
        ev1 = json.loads(r1.stdout)
        self._flow(self.repo, "consume", "--coordinator", self.scope, "--task", "task-1",
                   "--project", "proj-1", "--thread", "W1", "--run", "R1", "--channel", "message",
                   "--result", str(self._wjson("ev-plan", ev1)), "--status", "completed", "--idle",
                   "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1")
        with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as rec:
            rcpt1 = rec["receipt"]
            pg1 = rec["planGuard"]
            self.assertEqual(rec["pauseKind"], "plan-approval")
            self.assertTrue(pg1)
        group_commands.notify(self.repo, {
            "version": 1, "groupId": self.gid, "notificationId": "n-plan-1", "kind": "decision.required",
            "terminal": False, "epoch": 1, "taskId": "task-1", "decisionId": "dec-plan-1",
            "summary": "Approve plan", "options": ["Approve", "Revise"], "recommendation": "Approve",
            "originKind": "worker-pause", "originReceiptId": rcpt1, "pauseKind": "plan-approval",
            "expectedPlanGuard": pg1,
        }, dispatcher_thread="D1")
        approve_cmd = {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-app-1", "op": "plan.approve", "taskId": "task-1",
            "decisionId": "dec-plan-1", "originReceiptId": rcpt1, "expectedPlanGuard": pg1,
            "expectedHeadSha": self.base_sha, "authSource": "user-confirmed", "evidenceRef": "u:ok",
        }
        group_commands.submit(self.repo, approve_cmd)
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id="c-app-1")
        b2 = self._batch("task-1", "b-app-2")
        sel_f = self._wjson("sel-app", b2["modelSelection"])
        first_prep = json.loads(self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", "task-1",
            "--project", "proj-1", "--stage", "1", "--batch", "b-app-2", "--selection", str(sel_f),
            "--approve-plan", "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
            "--command-id", "c-app-1",
        ).stdout)
        app_req = first_prep["clientRequestId"]
        # Same-epoch retry after crash before send -> byte-identical!
        retry_same = json.loads(self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", "task-1",
            "--project", "proj-1", "--stage", "1", "--batch", "b-app-2", "--selection", str(sel_f),
            "--approve-plan", "--retry", app_req, "--group", self.gid,
            "--dispatcher-thread", "D1", "--epoch", "1", "--command-id", "c-app-1",
        ).stdout)
        self.assertEqual(first_prep, retry_same)
        # Rotate dispatcher to D2 (epoch 2), re-claim c-app-1, retry -> STILL byte-identical!
        groups.bind_dispatcher(self.repo, group_id=self.gid, dispatcher_thread="D2", rotate=True,
                               old_dispatcher_dead_evidence="crashed")
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D2", epoch=2, command_id="c-app-1")
        retry_rot = json.loads(self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", "task-1",
            "--project", "proj-1", "--stage", "1", "--batch", "b-app-2", "--selection", str(sel_f),
            "--approve-plan", "--retry", app_req, "--group", self.gid,
            "--dispatcher-thread", "D2", "--epoch", "2", "--command-id", "c-app-1",
        ).stdout)
        self.assertEqual(first_prep, retry_rot)
        # Plan drift breaks retry!
        plan_file.write_text("# Plan v2 tampered\n")
        bad_drift = self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", "task-1",
            "--project", "proj-1", "--stage", "1", "--batch", "b-app-2", "--selection", str(sel_f),
            "--approve-plan", "--retry", app_req, "--group", self.gid,
            "--dispatcher-thread", "D2", "--epoch", "2", "--command-id", "c-app-1", ok=False,
        )
        self.assertNotEqual(bad_drift.returncode, 0)
        # Complete c-app-1 closes dec-plan-1 as resolved; late notify with NEW notificationId MUST NOT reopen it!
        group_commands.complete(self.repo, group_id=self.gid, command_id="c-app-1", dispatcher_thread="D2", epoch=2)
        g = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertEqual(g["decisions"]["dec-plan-1"]["status"], "resolved")
        with self.assertRaises(ValueError):
            group_commands.notify(self.repo, {
                "version": 1, "groupId": self.gid, "notificationId": "n-plan-late", "kind": "decision.required",
                "terminal": False, "epoch": 2, "taskId": "task-1", "decisionId": "dec-plan-1",
                "summary": "Late dup", "options": ["Approve", "Revise"], "recommendation": "Approve",
            }, dispatcher_thread="D2")

    def test_settled_publications_exact_replay_after_convergence_and_subsequent_pr_head_update(self):
        """D9 -> I-30: pub-* Gate 1 zero-write, Gate 2 mandatory remote, settledPublications[] exact replay."""
        req, _ = self._launch_task(authorized=True, publish_auth=True)
        _run(["bash", str(WORKFLOW_SH), "patch", "--file",
              str(self._wjson("patch-pub", {
                  "crState": {"publishStatus": "published", "prUrl": "https://github.com/org/repo/pull/990"},
              }))], self.worker, env=self.env)
        p_pub = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--pr-published")
        out_pub = json.loads(p_pub.stdout)
        self.assertEqual(out_pub["kind"], "pr.published")
        rid = out_pub["receiptId"]

        # Gate 1 mismatch -> strict zero writes!
        gpath = group_store.group_path(self.repo, "refs/heads/main")
        before_g = gpath.read_bytes()
        with self.assertRaises(ValueError):
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=rid,
                run_observation={"runId": "R1", "status": "completed", "idle": True},
                publication={"url": "https://github.com/org/repo/pull/999", "branch": "feat/task-1",
                             "base": "main", "head": self.base_sha, "remoteHead": self.base_sha},
            )
        self.assertEqual(gpath.read_bytes(), before_g)

        # Gate 2 missing --publication -> pending_remote_pr_verification, zero settledPublications writes!
        r_pend = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=rid, run_observation={"runId": "R1", "status": "completed", "idle": True},
            publication=None,
        )
        self.assertEqual(r_pend["action"], "pending_remote_pr_verification")
        with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as rec:
            self.assertFalse(rec.get("settledPublications"))

        # Valid Gate 2 -> commits settledPublications[] + single milestone notification
        valid_pub = {"url": "https://github.com/org/repo/pull/990", "branch": "feat/task-1",
                     "base": "main", "head": self.base_sha, "remoteHead": self.base_sha}
        r_ok = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=rid, run_observation={"runId": "R1", "status": "completed", "idle": True},
            publication=valid_pub,
        )
        self.assertEqual(r_ok["action"], "published")
        nid1 = r_ok["notification"]["notificationId"]
        # Exact duplicate replay after pendingGroupConvergence cleared -> returns original notificationId
        r_dup = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=rid, run_observation={"runId": "R1", "status": "completed", "idle": True},
            publication=valid_pub,
        )
        self.assertEqual(r_dup["action"], "duplicate")
        self.assertEqual(r_dup["notificationId"], nid1)
        # Mismatched observedRunId rejected!
        with self.assertRaises(ValueError):
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=rid, run_observation={"runId": "R99", "status": "completed", "idle": True},
                publication=valid_pub,
            )
        # Subsequent new PR HEAD updates reportedPublication -> replaying old pub-* STILL returns exact duplicate!
        (self.worker / "f2.txt").write_text("v2\n")
        _run(["git", "add", "."], self.worker, env=self.env)
        _run(["git", "commit", "-m", "c2"], self.worker, env=self.env)
        head2 = _run(["git", "rev-parse", "HEAD"], self.worker, env=self.env).stdout.strip()
        p_pub2 = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--pr-published")
        rid2 = json.loads(p_pub2.stdout)["receiptId"]
        reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=rid2, run_observation={"runId": "R1", "status": "completed", "idle": True},
            publication=dict(valid_pub, head=head2, remoteHead=head2),
        )
        r_old_dup = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=rid, run_observation={"runId": "R1", "status": "completed", "idle": True},
            publication=valid_pub,
        )
        self.assertEqual(r_old_dup["action"], "duplicate")
        self.assertEqual(r_old_dup["notificationId"], nid1)
        # Already-consumed H1 pub-* stays 'consumed' even after worktree HEAD advanced to head2
        with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as f_after_h2:
            _p1, d1 = continuation.find_receipt_by_id(self.repo, self.gid, rid)
            self.assertEqual(
                continuation.classify_receipt_state(
                    d1, f_after_h2, receipt_id=rid,
                    current_pr_url="https://github.com/org/repo/pull/990", current_head=head2,
                ),
                "consumed",
            )
        # Unconsumed pub-* at H3 MUST retire to 'superseded_stale' once worktree advances to H4 (same request & PR URL)
        from communication import drift
        from policy import stop_debt
        (self.worker / "f3.txt").write_text("v3\n")
        _run(["git", "add", "."], self.worker, env=self.env)
        _run(["git", "commit", "-m", "c3"], self.worker, env=self.env)
        p_pub3 = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--pr-published")
        rid3 = json.loads(p_pub3.stdout)["receiptId"]
        self.assertIn(rid3, [c["receiptId"] for c in reconcile.list_candidates(self.repo, group_id=self.gid)["candidates"]])
        (self.worker / "f4.txt").write_text("v4\n")
        _run(["git", "add", "."], self.worker, env=self.env)
        _run(["git", "commit", "-m", "c4"], self.worker, env=self.env)
        head4 = _run(["git", "rev-parse", "HEAD"], self.worker, env=self.env).stdout.strip()
        p_pub4 = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--pr-published")
        rid4 = json.loads(p_pub4.stdout)["receiptId"]
        cands_h4 = [c["receiptId"] for c in reconcile.list_candidates(self.repo, group_id=self.gid)["candidates"]]
        self.assertNotIn(rid3, cands_h4)
        self.assertIn(rid4, cands_h4)
        g_h4 = groups.find_group(self.repo, group_id=self.gid, strict=True)
        drifts_h4 = drift.compute_task_drift(self.repo, g_h4, "task-1", g_h4["tasks"]["task-1"])["drifts"]
        self.assertFalse(any(d.get("receiptId") == rid3 for d in drifts_h4))
        self.assertTrue(any(d.get("code") == "unconsumed_publication_receipt" and d.get("receiptId") == rid4 for d in drifts_h4))
        w_debts_h4 = stop_debt.evaluate_role_debt(
            self.repo, {"role": "worker", "groupId": self.gid, "taskId": "task-1",
                        "threadId": "W1", "worktreePath": str(self.worker)},
        )
        wake_h4 = [d for d in w_debts_h4 if d["debtCode"] == "worker_wake_unacked"]
        self.assertEqual(len(wake_h4), 1)
        self.assertTrue(all(f"wake:{rid3}:" not in k for k in wake_h4[0]["debtKeys"]))
        self.assertTrue(any(f"wake:{rid4}:" in k for k in wake_h4[0]["debtKeys"]))
        # Replaying retired rid3 with --receipt-id reports receiptState == superseded_stale (no wake delivered)
        p_rep3 = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--receipt-id", rid3, "--deliver")
        m_rep3 = self._parse_delivery_stderr(p_rep3.stderr)
        self.assertEqual(m_rep3["receiptState"], "superseded_stale")
        self.assertEqual(m_rep3["delivery"]["status"], "skipped")
        self.assertEqual(head4, json.loads(p_pub4.stdout)["head"])

    def test_decision_kind_worker_production_legacy_grouped_and_v1_compat_vs_product_pause_rejection(self):
        """D14 -> I-32: product-decision rejects plan.approve even with plan file; duplicate options zero-write reject."""
        req, _ = self._launch_task(authorized=False)
        (self.worker / "plan.md").write_text("# Plan exists\n")
        _run(["bash", str(WORKFLOW_SH), "patch", "--file",
              str(self._wjson("patch-prod-plan", {"taskMeta": {"planDocRef": "plan.md"}}))],
             self.worker, env=self.env)
        # Product pause WITHOUT decisionKind="plan-approval" -> pauseKind="product-decision", planGuard cleared!
        inc_prod = {"event": "decision.required", "summary": "Which DB?", "options": ["PG", "SQLite"], "recommendation": "PG"}
        r1 = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                        "--incident", str(self._wjson("inc-prod", inc_prod)))
        ev1 = json.loads(r1.stdout)
        self._flow(self.repo, "consume", "--coordinator", self.scope, "--task", "task-1",
                   "--project", "proj-1", "--thread", "W1", "--run", "R1", "--channel", "message",
                   "--result", str(self._wjson("ev-prod", ev1)), "--status", "completed", "--idle",
                   "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1")
        with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as rec:
            self.assertEqual(rec["pauseKind"], "product-decision")
            self.assertIsNone(rec.get("planGuard"))
        # plan.approve MUST be rejected on product-decision pause!
        app_cmd = {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-bad-app", "op": "plan.approve", "taskId": "task-1",
            "expectedHeadSha": self.base_sha, "authSource": "user-confirmed", "evidenceRef": "u:1",
        }
        group_commands.submit(self.repo, app_cmd)
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id="c-bad-app")
        b2 = self._batch("task-1", "b-bad-2")
        bad_prep = self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", "task-1",
            "--project", "proj-1", "--stage", "1", "--batch", "b-bad-2",
            "--selection", str(self._wjson("sel-bad", b2["modelSelection"])),
            "--approve-plan", "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
            "--command-id", "c-bad-app", ok=False,
        )
        self.assertNotEqual(bad_prep.returncode, 0)

        # Duplicate options in decision.required -> pre-flow group-notification validation fails with ZERO writes!
        inc_dup_opt = {"event": "decision.required", "summary": "Dup opts", "options": ["Same", "Same"], "recommendation": "Same"}
        p_dup = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                           "--human-direct", "--op-key", "op-dup", "--incident", str(self._wjson("inc-dup", inc_dup_opt)))
        m_dup = self._parse_delivery_stderr(p_dup.stderr)
        with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as before_rec:
            snap_before = json.dumps(before_rec, sort_keys=True)
        with self.assertRaises(ValueError):
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=m_dup["receiptId"],
                run_observation={"runId": "R2", "status": "completed", "idle": True, "runOrdinal": 2,
                                 "currentRecordRunOrdinal": 1, "triggerSource": "user",
                                 "assistantMessages": [m_dup["reportAttestation"]]},
            )
        with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as after_rec:
            self.assertEqual(json.dumps(after_rec, sort_keys=True), snap_before)

    def test_crash_after_flow_commit_blocks_normal_close_and_resumes_cleanly(self):
        """D6 -> I-21: pendingGroupConvergence blocks normal group close, resume_convergence drains it."""
        req, _ = self._launch_task(authorized=True)
        inc = self._wjson("inc-c", {"event": "blocked", "summary": "crash test"})
        p = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                       "--human-direct", "--op-key", "op-crash", "--incident", str(inc))
        m = self._parse_delivery_stderr(p.stderr)
        with self.assertRaises(RuntimeError):
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=m["receiptId"], _simulate_crash_after_flow=True,
                run_observation={"runId": "R2", "status": "completed", "idle": True, "runOrdinal": 2,
                                 "currentRecordRunOrdinal": 1, "triggerSource": "user",
                                 "assistantMessages": [m["reportAttestation"]]},
            )
        # Even if task were marked completed/settled, pendingGroupConvergence MUST keep is_open_task == True!
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g:
            g["tasks"]["task-1"]["status"] = "settled"
        with self.assertRaises(ValueError) as ctx:
            groups.close_group(self.repo, group_id=self.gid, lead_thread="L1")
        self.assertIn("open", str(ctx.exception))
        # Resume convergence clears pendingGroupConvergence and commits notification
        res = reconcile.resume_convergence(self.repo, group_id=self.gid, task_id="task-1",
                                           dispatcher_thread="D1", epoch=1)
        self.assertTrue(res["resumed"])
        self.assertIsNotNone(res["outbox"])
        # Now normal close succeeds!
        closed = groups.close_group(self.repo, group_id=self.gid, lead_thread="L1")
        self.assertTrue(closed["closed"])

    def test_c1_c5_c8_c12_c13_c14_c15_c19_round1_regressions(self):
        """Regression guard for CR Round 1 classes C1, C5, C8, C12, C13, C14, C15, C19."""
        from communication import cards, drift

        # C8: v1 PLAN card keeps exact baseline wording (no decisionKind text), v2 adds decisionKind hint!
        self.assertNotIn("decisionKind", cards.PLAN)
        self.assertIn("decisionKind", cards.PLAN_V2)

        # C14: two independent unconsumed human-direct runs at same HEAD with DIFFERENT summaries do NOT mutually block!
        req, _ = self._launch_task(authorized=True)
        inc_a = self._wjson("inc-c14-a", {"event": "decision.required", "summary": "Option A?", "options": ["1", "2"], "recommendation": "1"})
        inc_b = self._wjson("inc-c14-b", {"event": "decision.required", "summary": "Option B?", "options": ["3", "4"], "recommendation": "3"})
        pa = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--human-direct", "--op-key", "c14-a", "--incident", str(inc_a))
        pb = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--human-direct", "--op-key", "c14-b", "--incident", str(inc_b))
        ma = self._parse_delivery_stderr(pa.stderr)
        mb = self._parse_delivery_stderr(pb.stderr)

        # C1: crash after flow commit on `mb` -> retrying `mb` resumes convergence instead of duplicate;
        # reconciling DIFFERENT receipt `ma` MUST fail closed and NEVER overwrite pendingGroupConvergence!
        with self.assertRaises(RuntimeError):
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=mb["receiptId"], _simulate_crash_after_flow=True,
                run_observation={"runId": "R3", "status": "completed", "idle": True, "runOrdinal": 3,
                                 "currentRecordRunOrdinal": 1, "triggerSource": "user",
                                 "assistantMessages": [mb["reportAttestation"]]},
            )
        with self.assertRaises(ValueError) as ctx_ow:
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=ma["receiptId"],
                run_observation={"runId": "R2", "status": "completed", "idle": True, "runOrdinal": 2,
                                 "currentRecordRunOrdinal": 1, "triggerSource": "user",
                                 "assistantMessages": [ma["reportAttestation"]]},
            )
        self.assertIn("pendingGroupConvergence", str(ctx_ow.exception))
        # Retrying the SAME crashed receipt `mb` resumes and finishes convergence (non-null outbox)!
        res_resume = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=mb["receiptId"],
            run_observation={"runId": "R3", "status": "completed", "idle": True, "runOrdinal": 3,
                             "currentRecordRunOrdinal": 1, "triggerSource": "user",
                             "assistantMessages": [mb["reportAttestation"]]},
        )
        self.assertEqual(res_resume["action"], "resumed_convergence")
        self.assertIsNotNone(res_resume["outbox"])
        with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as rec_after:
            self.assertIsNone(rec_after.get("pendingGroupConvergence"))

        # C12: reconcile.confirm cannot target worker-pause decision, wrong receiptId, or be closed via direct group complete!
        g_now = groups.find_group(self.repo, group_id=self.gid, strict=True)
        worker_pause_did = [d["decisionId"] for d in g_now["decisions"].values() if d.get("originKind") == "worker-pause"][0]
        with self.assertRaises(ValueError):
            group_commands.submit(self.repo, {
                "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
                "commandId": "c-bad-conf-kind", "op": "reconcile.confirm", "taskId": "task-1",
                "confirmDecisionId": worker_pause_did,
                "receiptId": ma["receiptId"], "payloadDigest": ma["payloadDigest"],
                "observedRunId": "R2", "expectedHeadSha": self.base_sha,
                "authSource": "user-confirmed", "evidenceRef": "u:bad",
            }, lead_thread="L1")

        # C13: human-direct pub-* MUST NOT bypass provenance via bound-run shortcut!
        subprocess.run(
            ["bash", str(WORKFLOW_SH), "patch", "--file", str(self._wjson("p-pub", {
                "crState": {"publishStatus": "published", "prUrl": "https://github.com/o/r/pull/13"},
            }))],
            cwd=self.worker, env=self.env, check=True,
        )
        p_pub = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                           "--pr-published", "--human-direct", "--op-key", "pub-hd-1")
        m_pub = self._parse_delivery_stderr(p_pub.stderr)
        with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as rec_cur:
            bound_run = rec_cur["run"]
        # Passing the same runId as bound_run WITHOUT attestation must ask confirm_required (NOT bypass!)
        res_pub_conf = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=m_pub["receiptId"],
            run_observation={"runId": bound_run, "status": "completed", "idle": True,
                             "triggerSource": "user", "assistantMessages": ["no attestation"]},
        )
        self.assertEqual(res_pub_conf["action"], "confirm_required")
        # Direct `group complete --status completed` on a reconcile.confirm command MUST fail!
        conf_did = res_pub_conf["confirmDecisionId"]
        group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-conf-direct-blk", "op": "reconcile.confirm", "taskId": "task-1",
            "confirmDecisionId": conf_did,
            "receiptId": m_pub["receiptId"], "payloadDigest": m_pub["payloadDigest"],
            "observedRunId": bound_run, "expectedHeadSha": self.base_sha,
            "authSource": "user-confirmed", "evidenceRef": "u:conf",
        }, lead_thread="L1")
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id="c-conf-direct-blk")
        with self.assertRaises(ValueError):
            group_commands.complete(self.repo, group_id=self.gid, command_id="c-conf-direct-blk",
                                    dispatcher_thread="D1", epoch=1, status="completed")

        # C19: path-traversal receiptId rejected & cross-task pub replay rejected!
        self.assertEqual(continuation.find_receipt_by_id(self.repo, self.gid, "../groups/evil"), (None, None))
        with self.assertRaises(ValueError):
            continuation.publish_pr_milestone(
                self.repo, group_id=self.gid, group_scope_id=self.scope, task_id="other-task",
                request_id=req, worker_thread="W1", stage=1, head=self.base_sha,
                pr_url="https://github.com/o/r/pull/13", branch="feat/task-1", target_branch="main",
                record={}, receipt_id=m_pub["receiptId"],
            )

        # C5 & C15: normal consume() persists sidecarReceiptId so list_candidates/plan.approve/drift agree,
        # and replaying an archived request with --human-direct --op-key NEVER writes under current cmd["request"]!
        b_res = self._batch("task-1", "b-res-c5")
        group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-res-c5", "op": "task.resolve", "taskId": "task-1",
            "decisionId": worker_pause_did, "choice": "3",
            "authSource": "user-confirmed", "evidenceRef": "u:res",
        }, payload={"resolution": "Pick 3"}, lead_thread="L1")
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id="c-res-c5")
        res_f1 = self.tmp / "res-txt-c5.txt"
        res_f1.write_text("3")
        p_next = json.loads(self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", "task-1",
            "--project", "proj-1", "--stage", "1", "--batch", "b-res-c5",
            "--selection", str(self._wjson("sel-c5", b_res["modelSelection"])),
            "--resolution", str(res_f1),
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1", "--command-id", "c-res-c5",
        ).stdout)
        req2 = p_next["clientRequestId"]
        self._flow(
            self.repo, "bind", "--coordinator", self.scope, "--task", "task-1",
            "--project", "proj-1", "--thread", "W1", "--run", "R4", "--worker", str(self.worker),
            "--request", req2, "--selection", str(self._wjson("sel-c5b", b_res["modelSelection"])),
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
        )
        # C15: replaying archived `req` with --human-direct --op-key c14-b replays archived receipt without creating a file under req2!
        before_conts = sorted(p.name for p in group_store.receipts_dir(self.repo).glob(f"cont-{self.gid}-*.json"))
        p_arch = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                            "--human-direct", "--op-key", "c14-b")
        m_arch = self._parse_delivery_stderr(p_arch.stderr)
        self.assertTrue(m_arch["replayed"])
        self.assertEqual(m_arch["receiptId"], mb["receiptId"])
        after_conts = sorted(p.name for p in group_store.receipts_dir(self.repo).glob(f"cont-{self.gid}-*.json"))
        self.assertEqual(before_conts, after_conts)
        # Missing archived op-key fails closed instead of writing under req2!
        p_arch_bad = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                                "--human-direct", "--op-key", "nonexistent-op", ok=False)
        self.assertNotEqual(p_arch_bad.returncode, 0)
        self.assertEqual(sorted(p.name for p in group_store.receipts_dir(self.repo).glob(f"cont-{self.gid}-*.json")), before_conts)

        # C5: normal result + consume sets sidecarReceiptId so list_candidates excludes it and task.resolve matches it!
        inc_r4 = self._wjson("inc-r4", {"event": "decision.required", "summary": "Confirm?", "options": ["Y", "N"], "recommendation": "Y"})
        p_r4 = self._flow(self.worker, "result", "--request", req2, "--thread", "W1", "--incident", str(inc_r4))
        ev_r4 = json.loads(p_r4.stdout)
        m_r4 = self._parse_delivery_stderr(p_r4.stderr)
        cons_r4 = json.loads(self._flow(
            self.repo, "consume", "--coordinator", self.scope, "--task", "task-1",
            "--project", "proj-1", "--thread", "W1", "--run", "R4", "--channel", "message",
            "--result", str(self._wjson("ev-r4", ev_r4)), "--status", "completed", "--idle",
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
        ).stdout)
        self.assertEqual(cons_r4["receiptId"], m_r4["receiptId"])
        cands = reconcile.list_candidates(self.repo, group_id=self.gid)["candidates"]
        self.assertNotIn(m_r4["receiptId"], [c["receiptId"] for c in cands])
        # Notify with sidecar receiptId as originReceiptId -> task.resolve check_flow_write_fence accepts it!
        group_commands.notify(self.repo, {
            "version": 1, "groupId": self.gid, "notificationId": "n-c5-r4", "kind": "decision.required",
            "terminal": False, "epoch": 1, "taskId": "task-1", "decisionId": "dec-c5-r4",
            "summary": "Confirm?", "options": ["Y", "N"], "recommendation": "Y",
            "originKind": "worker-pause", "originReceiptId": m_r4["receiptId"],
        }, dispatcher_thread="D1")
        b_c5_2 = self._batch("task-1", "b-res-c5-2")
        group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-res-c5-2", "op": "task.resolve", "taskId": "task-1",
            "decisionId": "dec-c5-r4", "choice": "Y", "originReceiptId": m_r4["receiptId"],
            "authSource": "user-confirmed", "evidenceRef": "u:res2",
        }, payload={"resolution": "Yes"}, lead_thread="L1")
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id="c-res-c5-2")
        res_f2 = self.tmp / "res-txt-c5-2.txt"
        res_f2.write_text("Y")
        p_ok_c5 = self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", "task-1",
            "--project", "proj-1", "--stage", "1", "--batch", "b-res-c5-2",
            "--selection", str(self._wjson("sel-c5-2", b_c5_2["modelSelection"])),
            "--resolution", str(res_f2),
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1", "--command-id", "c-res-c5-2",
        )
        self.assertEqual(p_ok_c5.returncode, 0)
        # Drift also does not report consumed sidecar m_r4 as unconsumed_result_receipt
        g_live = groups.find_group(self.repo, group_id=self.gid, strict=True)
        td = drift.compute_task_drift(self.repo, g_live, "task-1", g_live["tasks"]["task-1"])
        self.assertNotIn("unconsumed_result_receipt", [d["code"] for d in td["drifts"]])

    def test_r2_c24_c5_legacy_c14_same_run_and_c1_confirm_crash_regressions(self):
        """CR Round 2 regressions: C24 (2nd continuation same request), C5 (pre-upgrade sidecar), C14 (same-run dual attestation), C1 (completed confirm retry)."""
        from communication import drift
        from policy import stop_debt

        req, _ = self._launch_task(authorized=True)
        # 1. Normal pause R1 consumed, then simulate PRE-UPGRADE flow record (delete sidecarReceiptId & receiptPayloadDigest)!
        inc1 = self._wjson("r2-inc1", {"event": "decision.required", "summary": "Initial?", "options": ["A", "B"], "recommendation": "A"})
        p1 = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--incident", str(inc1))
        ev1 = json.loads(p1.stdout)
        m1 = self._parse_delivery_stderr(p1.stderr)
        self._flow(self.repo, "consume", "--coordinator", self.scope, "--task", "task-1",
                   "--project", "proj-1", "--thread", "W1", "--run", "R1", "--channel", "message",
                   "--result", str(self._wjson("r2-ev1", ev1)), "--status", "completed", "--idle",
                   "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1")
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as rec:
            rec.pop("sidecarReceiptId", None)
            rec.pop("receiptPayloadDigest", None)

        # C5: pre-upgrade record matches baseline result sidecar in reconcile (duplicate, NOT conflict) & fence & consume backfill!
        rep_r1 = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=m1["receiptId"],
            run_observation={"runId": "R1", "status": "completed", "idle": True,
                             "triggerSource": "user", "assistantMessages": [m1["reportAttestation"]]},
        )
        self.assertEqual(rep_r1["action"], "duplicate")
        def _load_rec():
            with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as _r:
                return dict(_r) if _r else {}

        self.assertTrue(continuation.matches_flow_receipt(self.repo, _load_rec(), m1["receiptId"]))
        # Re-running consume() backfills sidecarReceiptId cleanly
        cons_dup = json.loads(self._flow(
            self.repo, "consume", "--coordinator", self.scope, "--task", "task-1",
            "--project", "proj-1", "--thread", "W1", "--run", "R1", "--channel", "message",
            "--result", str(self._wjson("r2-ev1b", ev1)), "--status", "completed", "--idle",
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
        ).stdout)
        self.assertEqual(cons_dup["action"], "duplicate")
        self.assertEqual(_load_rec().get("sidecarReceiptId"), m1["receiptId"])

        # C14: single run emitting TWO conflicting candidates with BOTH attestations in assistantMessages
        # records conflict marker and returns confirm_required so reconcile.confirm can settle the chosen winner!
        inc_x = self._wjson("r2-inc-x", {"event": "decision.required", "summary": "X?", "options": ["1", "2"], "recommendation": "1"})
        inc_y = self._wjson("r2-inc-y", {"event": "decision.required", "summary": "Y?", "options": ["3", "4"], "recommendation": "3"})
        px = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--human-direct", "--op-key", "op-x", "--incident", str(inc_x))
        py = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--human-direct", "--op-key", "op-y", "--incident", str(inc_y))
        mx = self._parse_delivery_stderr(px.stderr)
        my = self._parse_delivery_stderr(py.stderr)
        res_same = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=mx["receiptId"],
            run_observation={"runId": "R2", "status": "completed", "idle": True, "runOrdinal": 2,
                             "currentRecordRunOrdinal": 1, "triggerSource": "user",
                             "assistantMessages": [mx["reportAttestation"] + " " + my["reportAttestation"]]},
        )
        self.assertEqual(res_same["action"], "confirm_required")
        self.assertEqual(res_same["reason"], "same_run_conflicting_candidates")
        # Conflict marker is persisted on disk!
        rdir = group_store.receipts_dir(self.repo)
        self.assertTrue(any(rdir.glob(f"conflict-{self.gid}-*.json")))

        # C14 (Step-Back): omitting assistantMessages with reportAttestationFound=True MUST NOT auto-promote
        # when a conflicting sibling exists (returns confirm_required instead of blind boolean trust)!
        res_bool = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=mx["receiptId"],
            run_observation={"runId": "R2", "status": "completed", "idle": True, "runOrdinal": 2,
                             "currentRecordRunOrdinal": 1, "triggerSource": "user",
                             "reportAttestationFound": True},
        )
        self.assertEqual(res_bool["action"], "confirm_required")
        self.assertEqual(res_bool["reason"], "sibling_conflict_requires_messages_or_confirm")

        # Now settle mx cleanly via reconcile.confirm despite the recorded conflict marker (full C14 recovery)!
        cid_x = "c-conf-x"
        group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": cid_x, "op": "reconcile.confirm", "taskId": "task-1",
            "confirmDecisionId": res_same["confirmDecisionId"],
            "receiptId": mx["receiptId"], "payloadDigest": mx["payloadDigest"],
            "observedRunId": "R2", "expectedHeadSha": self.base_sha,
            "authSource": "user-confirmed", "evidenceRef": "u:x",
        }, lead_thread="L1")
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id=cid_x)
        res_x = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=mx["receiptId"], confirm_command_id=cid_x,
            run_observation={"runId": "R2", "status": "completed", "idle": True, "runOrdinal": 2,
                             "currentRecordRunOrdinal": 1, "triggerSource": "user",
                             "assistantMessages": [mx["reportAttestation"] + " " + my["reportAttestation"]]},
        )
        self.assertEqual(res_x["action"], "hold")

        # C14 (Step-Back): attempting to reconcile superseded sibling `my` after `mx` committed records late-conflict
        # and fails with stale_predecessor (predecessor staleness checked BEFORE sibling conflict arbitration)!
        with self.assertRaises(ValueError) as ctx_stale:
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=my["receiptId"],
                run_observation={"runId": "R2B", "status": "completed", "idle": True, "runOrdinal": 3,
                                 "currentRecordRunOrdinal": 2, "triggerSource": "user",
                                 "assistantMessages": [my["reportAttestation"]]},
            )
        self.assertIn("late receipt rejected", str(ctx_stale.exception))
        late_files = list(rdir.glob(f"late-conflict-{self.gid}-*.json"))
        self.assertTrue(late_files)
        self.assertTrue(any(
            json.loads(p.read_text()).get("reason") == "stale_predecessor_or_non_monotonic_ordinal"
            for p in late_files
        ))

        # C24 (Round 3): superseded sibling `my` (frozen predecessor R1 != current R2) MUST NOT be listed as actionable
        # in list_candidates, drift, or stop_debt!
        self.assertEqual(continuation.classify_receipt_state(
            continuation.find_receipt_by_id(self.repo, self.gid, my["receiptId"])[1], _load_rec()
        ), "superseded_stale")
        self.assertNotIn(my["receiptId"], [c["receiptId"] for c in reconcile.list_candidates(self.repo, group_id=self.gid)["candidates"]])
        g_after_x = groups.find_group(self.repo, group_id=self.gid, strict=True)
        td_after_x = drift.compute_task_drift(self.repo, g_after_x, "task-1", g_after_x["tasks"]["task-1"])
        self.assertNotIn("unconsumed_continuation_receipt", [d["code"] for d in td_after_x["drifts"]])
        self.assertNotIn("worker_wake_unacked", [d["code"] for d in td_after_x["drifts"]])
        w_debts_after_x = stop_debt.evaluate_role_debt(
            self.repo, {"role": "worker", "groupId": self.gid, "taskId": "task-1", "threadId": "W1", "worktreePath": str(self.worker)}
        )
        self.assertEqual(w_debts_after_x, [])

        # C24: publish a SECOND human-direct continuation under the SAME active request `req`!
        # Even though `req` is in history[] (from R1 being superseded), this new `cont-*` MUST still be
        # listed by list_candidates, drift, and stop_debt!
        inc_z = self._wjson("r2-inc-z", {"event": "decision.required", "summary": "Z?", "options": ["5", "6"], "recommendation": "5"})
        pz = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--human-direct", "--op-key", "op-z", "--incident", str(inc_z))
        mz = self._parse_delivery_stderr(pz.stderr)
        cand_ids = [c["receiptId"] for c in reconcile.list_candidates(self.repo, group_id=self.gid)["candidates"]]
        self.assertIn(mz["receiptId"], cand_ids)
        self.assertNotIn(mx["receiptId"], cand_ids)
        g_live = groups.find_group(self.repo, group_id=self.gid, strict=True)
        td = drift.compute_task_drift(self.repo, g_live, "task-1", g_live["tasks"]["task-1"])
        self.assertIn("unconsumed_continuation_receipt", [d["code"] for d in td["drifts"]])
        self.assertIn("worker_wake_unacked", [d["code"] for d in td["drifts"]])
        w_debts = stop_debt.evaluate_role_debt(
            self.repo, {"role": "worker", "groupId": self.gid, "taskId": "task-1", "threadId": "W1", "worktreePath": str(self.worker)}
        )
        self.assertIn("worker_wake_unacked", [d["debtCode"] for d in w_debts])

        # C1: reconcile mz via reconcile.confirm, simulate post-group-commit crash leaving confirm command COMPLETED
        # and pendingGroupConvergence still set on flow -> retrying with the SAME confirm_command_id clears the marker!
        r_conf = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=mz["receiptId"],
            run_observation={"runId": "R3", "status": "completed", "idle": True, "runOrdinal": 3,
                             "currentRecordRunOrdinal": 2, "triggerSource": "user",
                             "assistantMessages": ["no attestation"]},
        )
        self.assertEqual(r_conf["action"], "confirm_required")
        # Round 5 C12: generic task.resolve & plan.approve MUST NOT submit against or close a dispatcher-gate confirm card!
        with self.assertRaises(ValueError) as ctx_tr:
            group_commands.submit(self.repo, {
                "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
                "commandId": "c-bad-tr", "op": "task.resolve", "taskId": "task-1",
                "decisionId": r_conf["confirmDecisionId"], "choice": "Confirm and apply receipt",
                "authSource": "user-confirmed", "evidenceRef": "u:bad-tr",
            }, lead_thread="L1")
        self.assertIn("reconcile.confirm", str(ctx_tr.exception))
        with self.assertRaises(ValueError) as ctx_pa:
            group_commands.submit(self.repo, {
                "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
                "commandId": "c-bad-pa", "op": "plan.approve", "taskId": "task-1",
                "decisionId": r_conf["confirmDecisionId"], "expectedHeadSha": self.base_sha,
                "authSource": "user-confirmed", "evidenceRef": "u:bad-pa",
            }, lead_thread="L1")
        self.assertIn("reconcile.confirm", str(ctx_pa.exception))
        # Confirmation decision MUST remain open so reconcile.confirm succeeds cleanly!
        self.assertEqual(
            groups.find_group(self.repo, group_id=self.gid, strict=True)["decisions"][r_conf["confirmDecisionId"]]["status"],
            "open",
        )
        # Queue a stale task.resolve for the prior open worker-pause decision BEFORE crash-after-flow to verify C1 claim guard!
        open_w_decs = [
            did for did, d in (groups.find_group(self.repo, group_id=self.gid, strict=True).get("decisions") or {}).items()
            if d.get("status") == "open" and d.get("originKind", "worker-pause") != "dispatcher-gate"
        ]
        stale_tr_cid = None
        if open_w_decs:
            stale_tr_cid = "c-stale-tr-before-crash"
            group_commands.submit(self.repo, {
                "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
                "commandId": stale_tr_cid, "op": "task.resolve", "taskId": "task-1",
                "decisionId": open_w_decs[0], "choice": "1",
                "authSource": "user-confirmed", "evidenceRef": "u:stale-tr",
            }, lead_thread="L1")
        cid_z = "c-conf-z"
        group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": cid_z, "op": "reconcile.confirm", "taskId": "task-1",
            "confirmDecisionId": r_conf["confirmDecisionId"],
            "receiptId": mz["receiptId"], "payloadDigest": mz["payloadDigest"],
            "observedRunId": "R3", "expectedHeadSha": self.base_sha,
            "authSource": "user-confirmed", "evidenceRef": "u:z",
        }, lead_thread="L1")
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id=cid_z)
        with self.assertRaises(RuntimeError):
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=mz["receiptId"], confirm_command_id=cid_z, _simulate_crash_after_flow=True,
                run_observation={"runId": "R3", "status": "completed", "idle": True, "runOrdinal": 3,
                                 "currentRecordRunOrdinal": 2, "triggerSource": "user",
                                 "assistantMessages": ["no attestation"]},
            )
        # C1 (Step-Back): while pendingGroupConvergence is present, BOTH rejecting the confirm command
        # via group_commands.complete AND running any grouped flow write (check_flow_write_fence) MUST fail closed!
        with self.assertRaises(ValueError) as ctx_rej_cmd:
            group_commands.complete(
                self.repo, group_id=self.gid, command_id=cid_z,
                dispatcher_thread="D1", epoch=1, status="rejected",
            )
        self.assertIn("pendingGroupConvergence", str(ctx_rej_cmd.exception))
        with self.assertRaises(ValueError) as ctx_fence:
            from communication import group_receipts
            g_cur = groups.find_group(self.repo, group_id=self.gid, strict=True)
            group_receipts.check_flow_write_fence(
                g_cur, _load_rec(), op="prepare",
                dispatcher_thread="D1", epoch=1, group_id=self.gid, task_id="task-1",
            )
        self.assertIn("pendingGroupConvergence", str(ctx_fence.exception))
        # Round 5 C1: while pendingGroupConvergence reserves stale_tr_cid for rejection,
        # bulk claim skips it and explicit claim rejects it!
        if stale_tr_cid:
            bulk_res = group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1)
            self.assertNotIn(stale_tr_cid, [c["commandId"] for c in bulk_res["claimed"]])
            with self.assertRaises(ValueError) as ctx_claim_res:
                group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id=stale_tr_cid)
            self.assertIn("pendingGroupConvergence", str(ctx_claim_res.exception))
        # Apply group actions manually (simulating crash AFTER group commit, BEFORE clearing flow pendingGroupConvergence)
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g_tx:
            conv_z = _load_rec()["pendingGroupConvergence"]
            reconcile.apply_group_convergence_actions(g_tx, "task-1", conv_z, epoch=1)
        self.assertEqual(groups.find_group(self.repo, group_id=self.gid, strict=True)["commands"][cid_z]["status"], "completed")
        # Retrying original reconcile_receipt with ALREADY-COMPLETED confirm_command_id MUST succeed and clear marker!
        r_retry = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=mz["receiptId"], confirm_command_id=cid_z,
            run_observation={"runId": "R3", "status": "completed", "idle": True, "runOrdinal": 3,
                             "currentRecordRunOrdinal": 2, "triggerSource": "user",
                             "assistantMessages": ["no attestation"]},
        )
        self.assertEqual(r_retry["action"], "resumed_convergence")
        self.assertIsNone(_load_rec().get("pendingGroupConvergence"))
        # C1 (Round 3): retrying AGAIN after marker cleared (concurrent duplicate with already-completed confirm_command_id)
        # MUST return duplicate cleanly!
        r_dup = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=mz["receiptId"], confirm_command_id=cid_z,
            run_observation={"runId": "R3", "status": "completed", "idle": True, "runOrdinal": 3,
                             "currentRecordRunOrdinal": 2, "triggerSource": "user",
                             "assistantMessages": ["no attestation"]},
        )
        self.assertEqual(r_dup["action"], "duplicate")
        if stale_tr_cid:
            self.assertEqual(
                groups.find_group(self.repo, group_id=self.gid, strict=True)["commands"][stale_tr_cid]["status"],
                "rejected",
            )

        # Round 5 C22: corrupt cont-* missing event.summary raises clean ValueError (NOT KeyError) on direct reconcile!
        bad_cont_rid = f"cont-{self.gid}-corrupt-nosum"
        group_store.atomic_write_json(rdir / f"{bad_cont_rid}.json", {
            "version": 1, "kind": "continuation", "groupId": self.gid, "taskId": "task-1",
            "receiptId": bad_cont_rid, "request": req,
            "event": {"v": 1, "stage": 1, "task": "task-1", "request": req, "head": self.base_sha,
                      "event": "decision.required", "evidenceRef": "incident",
                      "options": ["A", "B"], "recommendation": "A"},
        })
        with self.assertRaises(ValueError):
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=bad_cont_rid,
                run_observation={"runId": "R99", "status": "completed", "idle": True,
                                 "triggerSource": "user", "assistantMessages": ["x"]},
            )

        # Round 5 C25: pre-upgrade grouped Stage 1 dispatch (dispatchRenderVersion < 2) consuming decision.required
        # WITHOUT decisionKind preserves legacy planGuard (pauseKind=None) instead of coercing to product-decision!
        (self.worker / "plan-c25.md").write_text("# Legacy Plan\n")
        _run(["git", "add", "plan-c25.md"], self.worker, env=self.env)
        _run(["git", "commit", "-m", "legacy plan"], self.worker, env=self.env)
        c25_head = _run(["git", "rev-parse", "HEAD"], self.worker, env=self.env).stdout.strip()
        _run(["bash", str(WORKFLOW_SH), "patch", "--file",
              str(self._wjson("c25-patch", {"taskMeta": {"planDocRef": "plan-c25.md"}}))],
             self.worker, env=self.env)
        from communication import delivery
        legacy_rec = {
            "version": 2, "groupId": self.gid, "task": "task-1", "worker": str(self.worker),
            "authorized": False, "direct": False, "command": {"stage": 1, "request": req},
        }
        ev_legacy = {
            "v": 1, "stage": 1, "task": "task-1", "request": req, "head": c25_head,
            "event": "decision.required", "evidenceRef": "incident",
            "summary": "Review legacy plan", "options": ["Approve", "Revise"], "recommendation": "Approve",
        }
        delivery.apply_event_transition(legacy_rec, ev_legacy)
        self.assertIsNone(legacy_rec.get("pauseKind"))
        self.assertTrue(legacy_rec.get("planGuard"))
        # Round 6 C25: convergence notification for legacy planning pause omits pauseKind (keeps expectedPlanGuard)
        # so plan.approve with matching expectedPlanGuard succeeds (and mismatched guard is rejected)!
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g_c25:
            conv_c25 = reconcile._build_convergence_plan(
                g_c25, legacy_rec,
                receipt={"receiptId": "rcpt-legacy-c25", "payloadDigest": "d" * 64, "event": ev_legacy},
                observed_run_id="R-C25", is_pub=False, epoch=1,
                pause_kind=legacy_rec.get("pauseKind"), plan_guard=legacy_rec.get("planGuard"),
            )
            reconcile.apply_group_convergence_actions(g_c25, "task-1", conv_c25, epoch=1)
        dec_c25_id = conv_c25["groupActions"]["notification"]["decisionId"]
        dec_c25 = groups.find_group(self.repo, group_id=self.gid, strict=True)["decisions"][dec_c25_id]
        self.assertNotIn("pauseKind", dec_c25)
        self.assertEqual(dec_c25["expectedPlanGuard"], legacy_rec["planGuard"])
        with self.assertRaises(ValueError):
            group_commands.submit(self.repo, {
                "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
                "commandId": "c-c25-bad-pg", "op": "plan.approve", "taskId": "task-1",
                "decisionId": dec_c25_id, "originReceiptId": "rcpt-legacy-c25",
                "expectedHeadSha": c25_head, "expectedPlanGuard": "wrong-guard",
                "authSource": "user-confirmed", "evidenceRef": "u:c25-bad",
            }, lead_thread="L1")
        ok_c25 = group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-c25-ok-pg", "op": "plan.approve", "taskId": "task-1",
            "decisionId": dec_c25_id, "originReceiptId": "rcpt-legacy-c25",
            "expectedHeadSha": c25_head, "expectedPlanGuard": legacy_rec["planGuard"],
            "authSource": "user-confirmed", "evidenceRef": "u:c25-ok",
        }, lead_thread="L1")
        self.assertTrue(ok_c25["submitted"])

        # Round 7 C25: pre-fix ALREADY-PERSISTED mislabeled card (pauseKind='product-decision' + expectedPlanGuard)
        # AND pre-fix FROZEN convergence plan both recover cleanly for legacy pause, while explicit product-decision stays rejected!
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_c25:
            f_c25.pop("pauseKind", None)
            f_c25["planGuard"] = legacy_rec["planGuard"]
            f_c25["receipt"] = "rcpt-legacy-c25"
            f_c25["receivedHead"] = c25_head
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g_pre:
            # 1) Pre-fix frozen convergence notification with mislabeled pauseKind='product-decision' + expectedPlanGuard
            frozen_conv = copy.deepcopy(conv_c25)
            frozen_conv["convergenceId"] = "conv-pre-fix-c25"
            frozen_conv["groupActions"]["notification"]["notificationId"] = "notif-pre-fix-c25"
            frozen_conv["groupActions"]["notification"]["decisionId"] = "dec-pre-fix-frozen"
            frozen_conv["groupActions"]["notification"]["pauseKind"] = "product-decision"
            reconcile.apply_group_convergence_actions(g_pre, "task-1", frozen_conv, epoch=1)
            # 2) Pre-fix already-persisted decision card on disk with mislabeled pauseKind='product-decision' + expectedPlanGuard
            g_pre["decisions"]["dec-pre-fix-disk"] = dict(
                g_pre["decisions"][dec_c25_id],
                decisionId="dec-pre-fix-disk",
                pauseKind="product-decision",
            )
        self.assertNotIn(
            "pauseKind",
            groups.find_group(self.repo, group_id=self.gid, strict=True)["decisions"]["dec-pre-fix-frozen"],
        )
        # Pre-fix persisted card approves cleanly with matching expectedPlanGuard!
        ok_pre = group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-c25-pre-ok", "op": "plan.approve", "taskId": "task-1",
            "decisionId": "dec-pre-fix-disk", "originReceiptId": "rcpt-legacy-c25",
            "expectedHeadSha": c25_head, "expectedPlanGuard": legacy_rec["planGuard"],
            "authSource": "user-confirmed", "evidenceRef": "u:c25-pre-ok",
        }, lead_thread="L1")
        self.assertTrue(ok_pre["submitted"])
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id="c-c25-pre-ok")
        from communication import group_receipts
        g_live_c25 = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertEqual(
            group_receipts.check_flow_write_fence(
                g_live_c25, _load_rec(), op="prepare", approve=True, command_id="c-c25-pre-ok",
                dispatcher_thread="D1", epoch=1, group_id=self.gid, task_id="task-1", repo=self.repo,
            ),
            "command-track",
        )
        # Explicit product-decision flow record (pauseKind='product-decision') MUST STILL be rejected!
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_prod:
            f_prod["pauseKind"] = "product-decision"
            f_prod.pop("planGuard", None)
        with self.assertRaises(ValueError):
            group_commands.submit(self.repo, {
                "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
                "commandId": "c-c25-prod-rej", "op": "plan.approve", "taskId": "task-1",
                "decisionId": "dec-pre-fix-disk", "originReceiptId": "rcpt-legacy-c25",
                "expectedHeadSha": c25_head, "expectedPlanGuard": legacy_rec["planGuard"],
                "authSource": "user-confirmed", "evidenceRef": "u:c25-prod-rej",
            }, lead_thread="L1")
        # Contrast: v2 dispatch (dispatchRenderVersion=2) without decisionKind STILL maps to product-decision!
        v2_rec = dict(legacy_rec, dispatchRenderVersion=2)
        v2_rec.pop("planGuard", None)
        delivery.apply_event_transition(v2_rec, ev_legacy)
        self.assertEqual(v2_rec.get("pauseKind"), "product-decision")
        self.assertIsNone(v2_rec.get("planGuard"))

        # Cycle 2 C1 (Step-Back): empty, hostless, whitespace/control-char, or invalid-port prUrl MUST fail with zero pub-*!
        for bad_pr_url in (
            "", "https://", " https://github.com/o/r/pull/1 ",
            "https://git hub.com/o/r/pull/1", "https://github.com/o/r\n/pull/1",
            "https://github.com:abc/o/r/pull/1", "https://github.com:99999/o/r/pull/1",
            "https://github.com:/o/r/pull/1",
        ):
            _run(["bash", str(WORKFLOW_SH), "patch", "--file", str(self._wjson("bad-pr", {
                "taskMeta": {"publishAuthorized": True},
                "crState": {"publishStatus": "published", "prUrl": bad_pr_url},
            }))], self.worker, env=self.env)
            pubs_before = sorted(p.name for p in rdir.glob(f"pub-{self.gid}-*.json"))
            p_empty_pr = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--pr-published", ok=False)
            self.assertNotEqual(p_empty_pr.returncode, 0, bad_pr_url)
            self.assertIn("https://", p_empty_pr.stderr, bad_pr_url)
            self.assertEqual(sorted(p.name for p in rdir.glob(f"pub-{self.gid}-*.json")), pubs_before)

        # Cycle 2 C4: legacy baseline unbound plan.approve retry (pauseKind=None, planGuard set, no authorizedBy) succeeds!
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_c4:
            f_c4.pop("pauseKind", None)
            f_c4.pop("authorizedBy", None)
            f_c4.pop("run", None)
            f_c4["planGuard"] = legacy_rec["planGuard"]
            f_c4["receivedHead"] = c25_head
            f_c4["command"] = {"v": 1, "task": "task-1", "op": "decision.resolved", "stage": 1,
                               "channel": "message", "request": "req-c4-retry", "head": c25_head, "tier": "standard"}
        c4_meta = {}
        g_c4 = groups.find_group(self.repo, group_id=self.gid, strict=True)
        group_receipts.check_flow_write_fence(
            g_c4, _load_rec(), op="prepare", retry="req-c4-retry", approve=True, command_id="c-c25-pre-ok",
            dispatcher_thread="D1", epoch=1, group_id=self.gid, task_id="task-1", repo=self.repo, out_meta=c4_meta,
        )
        self.assertTrue(c4_meta.get("legacyPlanConfirmed"))

        # Cycle 2 C6 & C10: reconcile.confirm supports decision='reject' (closes card, zero flow event, clears candidate),
        # and direct group complete on reconcile.confirm mentions --confirm-command-id!
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_c6:
            f_c6["run"] = "R-BASE-C6"
            f_c6["receipt"] = "rcpt-base-c6"
            f_c6["event"] = "decision.required"
            f_c6["command"] = {"v": 1, "task": "task-1", "op": "task.start", "stage": 1,
                               "channel": "message", "request": req, "head": c25_head, "tier": "standard"}
        inc_rej = self._wjson("inc-c6-rej", {"event": "decision.required", "summary": "Reject me?", "options": ["A", "B"], "recommendation": "A"})
        p_rej = self._flow(self.worker, "result", "--request", req, "--thread", "W1", "--human-direct", "--op-key", "op-c6-rej", "--incident", str(inc_rej))
        m_rej = self._parse_delivery_stderr(p_rej.stderr)
        conf_rej = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=m_rej["receiptId"],
            run_observation={"runId": "R-C6-REJ", "status": "completed", "idle": True,
                             "triggerSource": "user", "assistantMessages": ["no att"]},
        )
        self.assertEqual(conf_rej["action"], "confirm_required")
        cid_rej = "c-conf-reject-c6"
        group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": cid_rej, "op": "reconcile.confirm", "taskId": "task-1",
            "confirmDecisionId": conf_rej["confirmDecisionId"],
            "receiptId": m_rej["receiptId"], "payloadDigest": m_rej["payloadDigest"],
            "observedRunId": "R-C6-REJ", "expectedHeadSha": c25_head,
            "decision": "reject", "authSource": "user-confirmed", "evidenceRef": "u:rej",
        }, lead_thread="L1")
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id=cid_rej)
        with self.assertRaises(ValueError) as ctx_c10:
            group_commands.complete(
                self.repo, group_id=self.gid, command_id=cid_rej,
                dispatcher_thread="D1", epoch=1, status="completed",
            )
        self.assertIn("--confirm-command-id", str(ctx_c10.exception))
        res_rej = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=m_rej["receiptId"], confirm_command_id=cid_rej,
            run_observation={"runId": "R-C6-REJ", "status": "completed", "idle": True,
                             "triggerSource": "user", "assistantMessages": ["no att"]},
        )
        self.assertEqual(res_rej["action"], "rejected_receipt")
        self.assertEqual(_load_rec()["receipt"], "rcpt-base-c6")  # ZERO flow event mutation!
        self.assertEqual(
            groups.find_group(self.repo, group_id=self.gid, strict=True)["decisions"][conf_rej["confirmDecisionId"]]["status"],
            "resolved",
        )
        self.assertNotIn(
            m_rej["receiptId"],
            [c["receiptId"] for c in reconcile.list_candidates(self.repo, group_id=self.gid)["candidates"]],
        )

        # Cycle 2 Round 2 C6: (a) crash-safe two-phase reject on a legacy normal result-* (no internal receiptId),
        # blocks delivery.consume(), clears list_candidates/drift/stop_debt, and does NOT block sibling candidates!
        req_c6b = "req-c6b-norm"
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_c6b:
            f_c6b["run"] = "R-C6B-INIT"
            f_c6b.pop("receipt", None)
            f_c6b.pop("sidecarReceiptId", None)
            f_c6b.pop("event", None)
            f_c6b["command"] = {"v": 1, "task": "task-1", "op": "task.start", "stage": 1,
                                "channel": "message", "request": req_c6b, "head": c25_head, "tier": "standard"}
        norm_ev = {
            "v": 1, "stage": 1, "task": "task-1", "request": req_c6b, "head": c25_head,
            "event": "decision.required", "evidenceRef": "incident",
            "summary": "Legacy result reject?", "options": ["X", "Y"], "recommendation": "X",
        }
        norm_path = continuation.normal_result_path(self.repo, self.gid, "task-1", req_c6b)
        norm_rid = norm_path.stem
        # Deliberately omit internal "receiptId" key to simulate baseline result-* sidecar!
        group_store.atomic_write_json(norm_path, {
            "version": 1, "groupId": self.gid, "taskId": "task-1", "request": req_c6b,
            "workerThreadId": "W1", "payloadDigest": continuation.canonical_payload_digest(norm_ev),
            "event": norm_ev,
        })
        conf_n = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=norm_rid,
            run_observation={"runId": "R-C6B-NORM", "status": "completed", "idle": True,
                             "triggerSource": "user", "assistantMessages": ["no att"]},
        )
        self.assertEqual(conf_n["action"], "confirm_required")
        cid_rejn = "c-conf-reject-norm"
        group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": cid_rejn, "op": "reconcile.confirm", "taskId": "task-1",
            "confirmDecisionId": conf_n["confirmDecisionId"],
            "receiptId": norm_rid, "payloadDigest": continuation.canonical_payload_digest(norm_ev),
            "observedRunId": "R-C6B-NORM", "expectedHeadSha": c25_head,
            "decision": "reject", "authSource": "user-confirmed", "evidenceRef": "u:rejn",
        }, lead_thread="L1")
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id=cid_rejn)
        # Crash after flow commit on reject MUST leave pendingGroupConvergence and open confirmDecisionId!
        with self.assertRaises(RuntimeError):
            reconcile.reconcile_receipt(
                self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
                receipt_id=norm_rid, confirm_command_id=cid_rejn, _simulate_crash_after_flow=True,
                run_observation={"runId": "R-C6B-NORM", "status": "completed", "idle": True,
                                 "triggerSource": "user", "assistantMessages": ["no att"]},
            )
        self.assertIsNotNone(_load_rec().get("pendingGroupConvergence"))
        self.assertEqual(
            groups.find_group(self.repo, group_id=self.gid, strict=True)["decisions"][conf_n["confirmDecisionId"]]["status"],
            "open",
        )
        # Retrying reconcile_receipt resumes convergence cleanly and closes confirmDecisionId + confirmCommandId!
        res_rejn = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=norm_rid, confirm_command_id=cid_rejn,
            run_observation={"runId": "R-C6B-NORM", "status": "completed", "idle": True,
                             "triggerSource": "user", "assistantMessages": ["no att"]},
        )
        self.assertEqual(res_rejn["action"], "resumed_convergence")
        self.assertIsNone(_load_rec().get("pendingGroupConvergence"))
        g_after_rejn = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertEqual(g_after_rejn["decisions"][conf_n["confirmDecisionId"]]["status"], "resolved")
        self.assertEqual(g_after_rejn["commands"][cid_rejn]["status"], "completed")
        # Legacy result-* without internal receiptId MUST be excluded from list_candidates, drift, and delivery.consume()!
        self.assertNotIn(norm_rid, [c["receiptId"] for c in reconcile.list_candidates(self.repo, group_id=self.gid)["candidates"]])
        td_rejn = drift.compute_task_drift(self.repo, g_after_rejn, "task-1", g_after_rejn["tasks"]["task-1"])
        self.assertNotIn("unconsumed_result_receipt", [d["code"] for d in td_rejn["drifts"]])
        with self.assertRaises(ValueError) as ctx_cons_rej:
            rec_c6b = _load_rec()
            delivery.consume(
                rec_c6b, norm_ev, host=rec_c6b["host"], thread="W1", run="R-C6B-INIT",
                channel="message", idle=True, status="completed", repo=self.repo,
            )
        self.assertIn("rejected", str(ctx_cons_rej.exception))
        # Rejected normal result-* MUST NOT block a sibling candidate OR publishing corrected --human-direct --op-key (C6 Step-Back)!
        lkey_c6b = continuation.compute_logical_key(
            self.scope, "task-1", req_c6b, "R-C6B-INIT", "", "decision.required", c25_head,
        )
        sib_ev = dict(norm_ev, summary="Alternative sibling after reject")
        sib_dig = continuation.canonical_payload_digest(sib_ev)
        self.assertEqual(
            continuation.list_conflicting_siblings(
                self.repo, group_id=self.gid, task_id="task-1",
                logical_key=lkey_c6b, payload_digest=sib_dig, receipt_id="cont-other",
                record=_load_rec(),
            ),
            [],
        )
        # Direction A: normal result-* was rejected -> Worker publishes corrected --human-direct --op-key on same logicalKey!
        pub_after_norm_rej = continuation.publish_human_direct_event(
            self.repo, group_id=self.gid, group_scope_id=self.scope, task_id="task-1",
            request_id=req_c6b, worker_thread="W1", op_key="op-c6-corrected",
            event=sib_ev, record=_load_rec(),
        )
        self.assertFalse(pub_after_norm_rej["replayed"])
        # Record a historical conflict marker between rejected norm_rid and pub_after_norm_rej -> marker stays for audit
        # but is_conflict_marker_live==False, drift clears receipt_conflict, and assert_no_receipt_conflict succeeds unconfirmed!
        cm_path, _ = continuation.record_conflict_marker(
            self.repo, group_id=self.gid, task_id="task-1", logical_key=lkey_c6b,
            existing_receipt_id=norm_rid, existing_digest=continuation.canonical_payload_digest(norm_ev),
            incoming_receipt_id=pub_after_norm_rej["receiptId"], incoming_digest=pub_after_norm_rej["payloadDigest"],
            reason="historical-conflict-before-reject",
        )
        self.assertTrue(cm_path.is_file())
        self.assertFalse(continuation.is_conflict_marker_live(group_store.read_private_json(cm_path), _load_rec()))
        g_cm = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertNotIn(
            lkey_c6b,
            [
                d.get("logicalKey")
                for d in drift.compute_task_drift(self.repo, g_cm, "task-1", g_cm["tasks"]["task-1"])["drifts"]
                if d.get("code") == "receipt_conflict"
            ],
        )
        # C6 Step-Back: apply-resolved earlier conflict marker (mx vs my) is ALSO retired in drift!
        self.assertNotIn(
            "receipt_conflict",
            [d["code"] for d in drift.compute_task_drift(self.repo, g_cm, "task-1", g_cm["tasks"]["task-1"])["drifts"]],
        )
        continuation.assert_no_receipt_conflict(
            self.repo, group_id=self.gid, task_id="task-1", request_id=req_c6b,
            logical_key=lkey_c6b, payload_digest=pub_after_norm_rej["payloadDigest"],
            receipt_id=pub_after_norm_rej["receiptId"], prior_receipt="",
            observed_run_id="R-C6B-FIXED", confirmed=False, record=_load_rec(),
        )
        # C6 Step-Back: exact rejected normal payload fails closed, while corrected normal payload on a clean rejected slot writes independent revision!
        with self.assertRaises(ValueError):
            continuation.publish_normal_result(
                self.repo, group_id=self.gid, group_scope_id=self.scope, task_id="task-1",
                request_id=req_c6b, worker_thread="W1", event=norm_ev, record=_load_rec(),
            )
        # Reject pub_after_norm_rej so no active competing cont-* exists on req_c6b, then corrected normal result succeeds!
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_rej_sib:
            f_rej_sib.setdefault("rejectedReceipts", []).append({
                "receiptId": pub_after_norm_rej["receiptId"], "payloadDigest": pub_after_norm_rej["payloadDigest"],
                "observedRunId": "R-C6B-FIXED", "confirmCommandId": "c-rej-sib", "rejectedAt": group_store.now_iso(),
            })
        corr_norm_ev = dict(norm_ev, summary="Corrected normal payload after reject")
        pub_corr_norm = continuation.publish_normal_result(
            self.repo, group_id=self.gid, group_scope_id=self.scope, task_id="task-1",
            request_id=req_c6b, worker_thread="W1", event=corr_norm_ev, record=_load_rec(),
        )
        self.assertFalse(pub_corr_norm["replayed"])
        self.assertNotEqual(pub_corr_norm["receiptId"], norm_rid)
        # Cycle 2 R5 C6: active revised normal result blocks a 2nd conflicting revision AND conflicting human-direct,
        # resolves in build_wake & archived lookup, AND duplicate delivery.consume() after reconcile returns duplicate!
        with self.assertRaises(ValueError):
            continuation.publish_normal_result(
                self.repo, group_id=self.gid, group_scope_id=self.scope, task_id="task-1",
                request_id=req_c6b, worker_thread="W1",
                event=dict(norm_ev, summary="Second conflicting normal revision"), record=_load_rec(),
            )
        with self.assertRaises(ValueError):
            continuation.publish_human_direct_event(
                self.repo, group_id=self.gid, group_scope_id=self.scope, task_id="task-1",
                request_id=req_c6b, worker_thread="W1", op_key="op-c6-conflict-rev",
                event=dict(norm_ev, summary="Conflicting hd against active normal rev"), record=_load_rec(),
            )
        wake_rev = groups.wake(
            self.repo, group_id=self.gid, kind="result", task_id="task-1", request_id=req_c6b,
        )
        self.assertEqual(wake_rev["receiptId"], pub_corr_norm["receiptId"])
        # Simulate reconciling pub_corr_norm into flow, then verify duplicate delivery.consume() succeeds cleanly!
        rec_dup_test = copy.deepcopy(_load_rec())
        rec_dup_test["receipt"] = pub_corr_norm["receiptId"]
        rec_dup_test["sidecarReceiptId"] = pub_corr_norm["receiptId"]
        rec_dup_test["receiptPayloadDigest"] = pub_corr_norm["payloadDigest"]
        rec_dup_test["event"] = corr_norm_ev["event"]
        dup_cons = delivery.consume(
            rec_dup_test, corr_norm_ev, host=rec_dup_test["host"], thread="W1", run="R-C6B-INIT",
            channel="message", idle=True, status="completed", repo=self.repo,
        )
        self.assertEqual(dup_cons["action"], "duplicate")
        found_arch_p, _ = continuation.find_active_normal_result(
            self.repo, self.gid, "task-1", req_c6b, rec_dup_test,
        )
        self.assertEqual(found_arch_p.stem, pub_corr_norm["receiptId"])
        # Commit pub_corr_norm on flow so subsequent human-direct continuations on req_c6b advance from it cleanly!
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_commit_rev:
            f_commit_rev["receipt"] = pub_corr_norm["receiptId"]
            f_commit_rev["sidecarReceiptId"] = pub_corr_norm["receiptId"]
            f_commit_rev["receiptPayloadDigest"] = pub_corr_norm["payloadDigest"]
            f_commit_rev["event"] = corr_norm_ev["event"]
        # C6 Step-Back: replaying rejected receiptId via CLI with --no-send skips wake delivery (ZERO wake)!
        p_rej_rep = self._flow(self.worker, "result", "--request", req_c6b, "--thread", "W1",
                               "--receipt-id", norm_rid, "--no-send")
        m_rej_rep = self._parse_delivery_stderr(p_rej_rep.stderr)
        self.assertEqual(m_rej_rep["delivery"]["status"], "skipped")
        # C6 Step-Back: rejecting an open confirmDecisionId AFTER predecessor advances succeeds with ZERO late-conflict!
        inc_stale_rej = self._wjson("inc-stale-rej", {"event": "decision.required", "summary": "Stale reject?", "options": ["1", "2"], "recommendation": "1"})
        p_sr = self._flow(self.worker, "result", "--request", req_c6b, "--thread", "W1", "--human-direct", "--op-key", "op-stale-rej", "--incident", str(inc_stale_rej))
        m_sr = self._parse_delivery_stderr(p_sr.stderr)
        conf_sr = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=m_sr["receiptId"],
            run_observation={"runId": "R-SR-1", "status": "completed", "idle": True,
                             "triggerSource": "user", "assistantMessages": ["no att"]},
        )
        self.assertEqual(conf_sr["action"], "confirm_required")
        # Advance flow generation BEFORE rejecting conf_sr!
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_adv:
            f_adv["run"] = "R-ADVANCED-GEN"
            f_adv["receipt"] = "rcpt-advanced-gen"
            f_adv["event"] = "decision.required"
        late_before = sorted(p.name for p in rdir.glob(f"late-conflict-{self.gid}-*.json"))
        cid_sr = "c-conf-reject-stale"
        group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": cid_sr, "op": "reconcile.confirm", "taskId": "task-1",
            "confirmDecisionId": conf_sr["confirmDecisionId"],
            "receiptId": m_sr["receiptId"], "payloadDigest": m_sr["payloadDigest"],
            "observedRunId": "R-SR-1", "expectedHeadSha": c25_head,
            "decision": "reject", "authSource": "user-confirmed", "evidenceRef": "u:sr",
        }, lead_thread="L1")
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id=cid_sr)
        res_sr = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=m_sr["receiptId"], confirm_command_id=cid_sr,
            run_observation={"runId": "R-SR-1", "status": "completed", "idle": True,
                             "triggerSource": "user", "assistantMessages": ["no att"]},
        )
        self.assertEqual(res_sr["action"], "rejected_receipt")
        self.assertEqual(sorted(p.name for p in rdir.glob(f"late-conflict-{self.gid}-*.json")), late_before)
        self.assertEqual(
            groups.find_group(self.repo, group_id=self.gid, strict=True)["decisions"][conf_sr["confirmDecisionId"]]["status"],
            "resolved",
        )
        # C1 + C6 Step-Back: same-HEAD PR URL correction creates independent slot, old pub-* retires,
        # invalid prUrl stays silent in BOTH drift & stop_debt, and rejecting pub-* after URL/HEAD change succeeds!
        _run(["bash", str(WORKFLOW_SH), "patch", "--file", str(self._wjson("bad-pr-drift", {
            "taskMeta": {"publishAuthorized": True},
            "crState": {"publishStatus": "published", "prUrl": "https://git hub.com/o/r/pull/42"},
        }))], self.worker, env=self.env)
        g_bpr = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertNotIn(
            "worktree_pr_published_unreported",
            [d["code"] for d in drift.compute_task_drift(self.repo, g_bpr, "task-1", g_bpr["tasks"]["task-1"])["drifts"]],
        )
        self.assertNotIn(
            "worker_pr_published_unreported",
            [d["debtCode"] for d in stop_debt.evaluate_role_debt(
                self.repo, {"role": "worker", "groupId": self.gid, "taskId": "task-1", "threadId": "W1", "worktreePath": str(self.worker)}
            )],
        )
        _run(["bash", str(WORKFLOW_SH), "patch", "--file", str(self._wjson("frag-pr", {
            "taskMeta": {"publishAuthorized": True},
            "crState": {"publishStatus": "published", "prUrl": "https://github.com/o/r/pull/42#issuecomment-1"},
        }))], self.worker, env=self.env)
        p_pub1 = self._flow(self.worker, "result", "--request", req_c6b, "--thread", "W1", "--pr-published")
        m_pub1 = self._parse_delivery_stderr(p_pub1.stderr)
        conf_pub1 = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=m_pub1["receiptId"],
            run_observation={"runId": "R-PUB-1", "status": "completed", "idle": True,
                             "triggerSource": "user", "assistantMessages": ["no att"]},
        )
        self.assertEqual(conf_pub1["action"], "confirm_required")
        # Now correct prUrl to canonical URL on the SAME HEAD!
        _run(["bash", str(WORKFLOW_SH), "patch", "--file", str(self._wjson("canon-pr", {
            "taskMeta": {"publishAuthorized": True},
            "crState": {"publishStatus": "published", "prUrl": "https://github.com/o/r/pull/42"},
        }))], self.worker, env=self.env)
        p_pub2 = self._flow(self.worker, "result", "--request", req_c6b, "--thread", "W1", "--pr-published")
        m_pub2 = self._parse_delivery_stderr(p_pub2.stderr)
        self.assertNotEqual(m_pub2["receiptId"], m_pub1["receiptId"])
        cand_pub_ids = [c["receiptId"] for c in reconcile.list_candidates(self.repo, group_id=self.gid)["candidates"]]
        self.assertIn(m_pub2["receiptId"], cand_pub_ids)
        self.assertNotIn(m_pub1["receiptId"], cand_pub_ids)
        # Rejecting old pub1 confirmDecisionId STILL succeeds even after crState.prUrl changed!
        cid_pub_rej = "c-conf-reject-pub1"
        group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": cid_pub_rej, "op": "reconcile.confirm", "taskId": "task-1",
            "confirmDecisionId": conf_pub1["confirmDecisionId"],
            "receiptId": m_pub1["receiptId"], "payloadDigest": m_pub1["payloadDigest"],
            "observedRunId": "R-PUB-1", "expectedHeadSha": c25_head,
            "decision": "reject", "authSource": "user-confirmed", "evidenceRef": "u:pubrej",
        }, lead_thread="L1")
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id=cid_pub_rej)
        res_pub_rej = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1,
            receipt_id=m_pub1["receiptId"], confirm_command_id=cid_pub_rej,
            run_observation={"runId": "R-PUB-1", "status": "completed", "idle": True,
                             "triggerSource": "user", "assistantMessages": ["no att"]},
        )
        self.assertEqual(res_pub_rej["action"], "rejected_receipt")
        # Cycle 2 R5 C1: after PR A is settled at c25_head, updating crState.prUrl to PR B on the SAME HEAD
        # keeps PR B actionable in list_candidates, drift, and stop_debt!
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_pub_a:
            f_pub_a.setdefault("settledPublications", []).append({
                "receiptId": m_pub2["receiptId"], "payloadDigest": m_pub2["payloadDigest"],
                "observedRunId": "R-PUB-2", "notificationId": "n-pub-2",
                "prUrl": "https://github.com/o/r/pull/42", "head": c25_head,
                "recordedAt": group_store.now_iso(),
            })
        _run(["bash", str(WORKFLOW_SH), "patch", "--file", str(self._wjson("pr-b-same-head", {
            "taskMeta": {"publishAuthorized": True},
            "crState": {"publishStatus": "published", "prUrl": "https://github.com/o/r/pull/99"},
        }))], self.worker, env=self.env)
        p_pub_b = self._flow(self.worker, "result", "--request", req_c6b, "--thread", "W1", "--pr-published")
        m_pub_b = self._parse_delivery_stderr(p_pub_b.stderr)
        self.assertIn(
            m_pub_b["receiptId"],
            [c["receiptId"] for c in reconcile.list_candidates(self.repo, group_id=self.gid)["candidates"]],
        )
        g_pub_b = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertIn(
            "unconsumed_publication_receipt",
            [d["code"] for d in drift.compute_task_drift(self.repo, g_pub_b, "task-1", g_pub_b["tasks"]["task-1"])["drifts"]],
        )
        # Direction B: cont-* rejected on an unconsumed slot -> Worker publishes normal result-* on same logicalKey!
        req_c6c = "req-c6c-rev"
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_c6c:
            f_c6c["run"] = "R-C6C-INIT"
            f_c6c.pop("receipt", None)
            f_c6c.pop("sidecarReceiptId", None)
            f_c6c.pop("event", None)
            f_c6c["command"] = {"v": 1, "task": "task-1", "op": "task.start", "stage": 1,
                                "channel": "message", "request": req_c6c, "head": c25_head, "tier": "standard"}
        ev_c6c_hd = dict(norm_ev, request=req_c6c, summary="Bad human-direct cont")
        pub_c6c_hd = continuation.publish_human_direct_event(
            self.repo, group_id=self.gid, group_scope_id=self.scope, task_id="task-1",
            request_id=req_c6c, worker_thread="W1", op_key="op-c6c-bad",
            event=ev_c6c_hd, record=_load_rec(),
        )
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_c6c_rej:
            f_c6c_rej.setdefault("rejectedReceipts", []).append({
                "receiptId": pub_c6c_hd["receiptId"], "payloadDigest": pub_c6c_hd["payloadDigest"],
                "observedRunId": "R-C6C-BAD", "confirmCommandId": "c-c6c-rej", "rejectedAt": group_store.now_iso(),
            })
        ev_c6c_norm = dict(norm_ev, request=req_c6c, summary="Clean normal result after cont reject")
        pub_c6c_norm = continuation.publish_normal_result(
            self.repo, group_id=self.gid, group_scope_id=self.scope, task_id="task-1",
            request_id=req_c6c, worker_thread="W1", event=ev_c6c_norm, record=_load_rec(),
        )
        self.assertFalse(pub_c6c_norm["replayed"])

        # Cycle 2 C8 (Round 1 + Round 2 + Step-Back): submit/claim/resume guard covers closeDecisions,
        # supersededWorkerDecisionId, implicit plan.approve (NO decisionId), AND confirmDecisionId!
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g_c8:
            g_c8["decisions"]["dec-closing-c8"] = {
                "decisionId": "dec-closing-c8", "notificationId": "n-c8", "taskId": "task-1",
                "status": "open", "options": ["1", "2"], "recommendation": "1", "originKind": "worker-pause",
            }
            g_c8["decisions"]["dec-sup-c8"] = {
                "decisionId": "dec-sup-c8", "notificationId": "n-c8-sup", "taskId": "task-1",
                "status": "open", "options": ["1", "2"], "recommendation": "1", "originKind": "worker-pause",
            }
            g_c8["decisions"]["dec-conf-c8"] = {
                "decisionId": "dec-conf-c8", "notificationId": "n-c8-conf", "taskId": "task-1",
                "status": "open", "options": ["Confirm", "Reject"], "recommendation": "Confirm",
                "originKind": "dispatcher-gate", "originReceiptId": "rcpt-c8", "originRunId": "R-C8",
                "expectedHeadSha": c25_head,
            }
            # Pre-existing queued commands BEFORE convergence crash: implicit plan.approve, task.resolve, & duplicate reconcile.confirm
            g_c8["commands"]["c-pre-implicit-plan"] = {
                "commandId": "c-pre-implicit-plan", "op": "plan.approve", "taskId": "task-1",
                "decisionId": None, "status": "queued", "createdAt": group_store.now_iso(),
            }
            g_c8["commands"]["c-pre-sup-resolve"] = {
                "commandId": "c-pre-sup-resolve", "op": "task.resolve", "taskId": "task-1",
                "decisionId": "dec-sup-c8", "status": "queued", "createdAt": group_store.now_iso(),
            }
            g_c8["commands"]["c-active-conf-c8"] = {
                "commandId": "c-active-conf-c8", "op": "reconcile.confirm", "taskId": "task-1",
                "confirmDecisionId": "dec-conf-c8", "status": "claimed", "claimedEpoch": 1,
                "createdAt": group_store.now_iso(),
            }
            g_c8["commands"]["c-pre-dup-conf"] = {
                "commandId": "c-pre-dup-conf", "op": "reconcile.confirm", "taskId": "task-1",
                "confirmDecisionId": "dec-conf-c8", "status": "queued", "createdAt": group_store.now_iso(),
            }
        with flow_store.transaction(self.repo, self.scope, "task-1", write=True) as f_c8:
            f_c8["pendingGroupConvergence"] = {
                "convergenceId": "conv-c8",
                "closesTaskPause": True,
                "confirmSettlement": {
                    "confirmCommandId": "c-active-conf-c8",
                    "confirmDecisionId": "dec-conf-c8",
                    "supersededWorkerDecisionId": "dec-sup-c8",
                },
                "groupActions": {"closeDecisions": [{"decisionId": "dec-closing-c8", "action": "superseded"}],
                                 "rejectQueuedCommands": [], "notification": None},
            }
        # 1) Explicit task.resolve targeting closeDecisions OR supersededWorkerDecisionId fails closed on submit
        for bad_did, cid_bad in (("dec-closing-c8", "c-c8-closing"), ("dec-sup-c8", "c-c8-sup")):
            with self.assertRaises(ValueError) as ctx_c8:
                group_commands.submit(self.repo, {
                    "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
                    "commandId": cid_bad, "op": "task.resolve", "taskId": "task-1",
                    "decisionId": bad_did, "choice": "1",
                    "authSource": "user-confirmed", "evidenceRef": "u:c8",
                }, lead_thread="L1")
            self.assertIn("pendingGroupConvergence", str(ctx_c8.exception))
        # 2) Implicit plan.approve (NO decisionId) AND duplicate reconcile.confirm targeting confirmDecisionId fail closed!
        with self.assertRaises(ValueError) as ctx_c8_imp:
            group_commands.submit(self.repo, {
                "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
                "commandId": "c-c8-implicit-plan", "op": "plan.approve", "taskId": "task-1",
                "expectedHeadSha": c25_head, "authSource": "user-confirmed", "evidenceRef": "u:c8-imp",
            }, lead_thread="L1")
        self.assertIn("pendingGroupConvergence", str(ctx_c8_imp.exception))
        with self.assertRaises(ValueError) as ctx_c8_conf:
            group_commands.submit(self.repo, {
                "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
                "commandId": "c-c8-dup-conf", "op": "reconcile.confirm", "taskId": "task-1",
                "confirmDecisionId": "dec-conf-c8", "receiptId": "rcpt-c8", "payloadDigest": "a" * 64,
                "observedRunId": "R-C8", "expectedHeadSha": c25_head,
                "authSource": "user-confirmed", "evidenceRef": "u:c8-conf",
            }, lead_thread="L1")
        self.assertIn("pendingGroupConvergence", str(ctx_c8_conf.exception))
        # 3) Pre-existing queued commands are skipped/blocked by claim(), and rejected cleanly on resume_convergence!
        bulk_c8 = group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1)
        claimed_c8_ids = [c["commandId"] for c in bulk_c8["claimed"]]
        for pre_cid in ("c-pre-implicit-plan", "c-pre-sup-resolve", "c-pre-dup-conf"):
            self.assertNotIn(pre_cid, claimed_c8_ids)
            with self.assertRaises(ValueError):
                group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id=pre_cid)
        reconcile.resume_convergence(self.repo, group_id=self.gid, task_id="task-1", dispatcher_thread="D1", epoch=1)
        g_post_c8 = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertEqual(g_post_c8["commands"]["c-pre-implicit-plan"]["status"], "rejected")
        self.assertEqual(g_post_c8["commands"]["c-pre-sup-resolve"]["status"], "rejected")
        self.assertEqual(g_post_c8["commands"]["c-pre-dup-conf"]["status"], "rejected")
        self.assertEqual(g_post_c8["commands"]["c-active-conf-c8"]["status"], "completed")

    def test_task_completed_pr_url_replacement_on_same_head_redetects_debt_and_drift(self):
        """PR URL replacement on the same HEAD after task.completed MUST re-trigger stop_debt and drift."""
        from communication import drift
        from policy import stop_debt

        b = self._batch("task-direct-pr", "b-direct-1")
        launch = {
            "goal": "Direct feature with PR",
            "dirty": "clean worktree",
            "branch": "feat/task-1",
            "workspace": {"type": "existing_worktree", "worktreePath": str(self.worker)},
            "meta": {
                "taskTitle": "Task direct PR", "baseRef": "main", "targetBranch": "main",
                "expectedBaseSha": self.base_sha, "completionEvidence": ["unit tests"],
                "workflowTier": "small-direct",
                "publishAuthorized": True, "implementationAuthorized": True,
                "hasTrellis": False, "coordinatorThreadId": "D1", "modelConfig": b["modelConfig"],
            },
        }
        cmd = {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-launch-direct", "op": "task.launch", "taskId": "task-direct-pr",
            "transportMode": "local-v2", "authSource": "user-confirmed", "evidenceRef": "u:direct",
        }
        group_commands.submit(self.repo, cmd, payload=launch)
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id="c-launch-direct")
        prep = json.loads(self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", "task-direct-pr",
            "--project", "proj-1", "--stage", "1", "--tier", "ui-light",
            "--launch", str(self._wjson("launch-direct", launch)), "--batch", "b-direct-1",
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1", "--command-id", "c-launch-direct",
        ).stdout)
        req = prep["clientRequestId"]
        self._flow(
            self.repo, "bind", "--coordinator", self.scope, "--task", "task-direct-pr",
            "--project", "proj-1", "--thread", "W1", "--run", "R-DIR-1", "--worker", str(self.worker),
            "--request", req, "--selection", str(self._wjson("sel-direct", b["modelSelection"])),
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
        )
        init_payload = dict(launch["meta"], taskThreadId="W1")
        p_init = subprocess.run(
            ["bash", str(WORKFLOW_SH), "init"],
            cwd=self.worker, env=self.env, input=json.dumps({"taskMeta": init_payload}), text=True, capture_output=True,
        )
        self.assertEqual(p_init.returncode, 0, p_init.stderr)
        group_commands.complete(self.repo, group_id=self.gid, command_id="c-launch-direct", dispatcher_thread="D1", epoch=1)

        (self.worker / "direct.txt").write_text("done\n")
        _run(["git", "add", "."], self.worker, env=self.env)
        _run(["git", "commit", "-m", "direct impl"], self.worker, env=self.env)
        head_sha = _run(["git", "rev-parse", "HEAD"], self.worker, env=self.env).stdout.strip()
        pr_a = "https://github.com/o/r/pull/101"
        pr_b = "https://github.com/o/r/pull/202"
        _run(["bash", str(WORKFLOW_SH), "patch", "--file", str(self._wjson("patch-direct-s2", {
            "stage": "stage2-implementing",
        }))], self.worker, env=self.env)
        _run(["bash", str(WORKFLOW_SH), "patch", "--file", str(self._wjson("patch-direct-a", {
            "stage": "completed",
            "crState": {"verifiedSha": head_sha, "publishStatus": "published", "prUrl": pr_a},
        }))], self.worker, env=self.env)

        # 1) Worker publishes task.completed -> sidecar records prUrl == pr_a and discharges PR debt for (pr_a, head_sha)
        p_res = self._flow(self.worker, "result", "--request", req, "--thread", "W1")
        ev_done = json.loads(p_res.stdout)
        self.assertEqual(ev_done["event"], "task.completed")
        meta_done = self._parse_delivery_stderr(p_res.stderr)
        _rp, rdata = continuation.find_receipt_by_id(self.repo, self.gid, meta_done["receiptId"])
        self.assertEqual(rdata.get("prUrl"), pr_a)

        w_bind = {"role": "worker", "groupId": self.gid, "taskId": "task-direct-pr",
                  "threadId": "W1", "worktreePath": str(self.worker)}
        self.assertNotIn("worker_pr_published_unreported",
                         [d["debtCode"] for d in stop_debt.evaluate_role_debt(self.repo, w_bind)])

        # 2) Dispatcher consumes task.completed -> flow record persists completedPublication == (pr_a, head_sha)
        pub_a_obs = {
            "url": pr_a, "head": head_sha, "remoteHead": head_sha,
            "branch": "feat/task-1", "base": "main", "targetHead": self.base_sha,
        }
        self._flow(
            self.repo, "consume", "--coordinator", self.scope, "--task", "task-direct-pr",
            "--project", "proj-1", "--thread", "W1", "--run", "R-DIR-1", "--channel", "message",
            "--result", str(self._wjson("ev-done", ev_done)),
            "--publication", str(self._wjson("pub-a", pub_a_obs)),
            "--status", "completed", "--idle",
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
        )
        with flow_store.transaction(self.repo, self.scope, "task-direct-pr", write=False) as f_done:
            self.assertEqual(f_done.get("completedPublication"), {"prUrl": pr_a, "head": head_sha})
        g_now = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertNotIn(
            "worktree_pr_published_unreported",
            [d["code"] for d in drift.compute_task_drift(self.repo, g_now, "task-direct-pr", g_now["tasks"]["task-direct-pr"])["drifts"]],
        )

        # 3) Replace crState.prUrl to pr_b on the SAME HEAD -> BOTH stop_debt and drift MUST flag pr_b!
        _run(["bash", str(WORKFLOW_SH), "patch", "--file", str(self._wjson("patch-direct-b", {
            "crState": {"publishStatus": "published", "prUrl": pr_b},
        }))], self.worker, env=self.env)
        debts_b = stop_debt.evaluate_role_debt(self.repo, w_bind)
        pr_debts_b = [d for d in debts_b if d["debtCode"] == "worker_pr_published_unreported"]
        self.assertEqual(len(pr_debts_b), 1)
        self.assertEqual(pr_debts_b[0]["debtKeys"], [f"pr:{pr_b}:{head_sha}"])
        g_b = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertIn(
            "worktree_pr_published_unreported",
            [d["code"] for d in drift.compute_task_drift(self.repo, g_b, "task-direct-pr", g_b["tasks"]["task-direct-pr"])["drifts"]],
        )

        # 4) Worker emits --pr-published for pr_b -> stop_debt discharges; Dispatcher reconciles -> drift clears!
        p_pub_b = self._flow(self.worker, "result", "--request", req, "--thread", "W1",
                             "--pr-published", "--human-direct", "--op-key", "op-pr-b")
        m_pub_b = self._parse_delivery_stderr(p_pub_b.stderr)
        self.assertNotIn("worker_pr_published_unreported",
                         [d["debtCode"] for d in stop_debt.evaluate_role_debt(self.repo, w_bind)])
        pub_b_obs = dict(pub_a_obs, url=pr_b)
        att_b = continuation.format_report_attestation(self.gid, m_pub_b["receiptId"], m_pub_b["payloadDigest"])
        res_b = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id="task-direct-pr", dispatcher_thread="D1", epoch=1,
            receipt_id=m_pub_b["receiptId"], publication=pub_b_obs,
            run_observation={"runId": "R-DIR-2", "status": "completed", "idle": True,
                             "triggerSource": "user", "assistantMessages": [att_b]},
        )
        self.assertEqual(res_b["action"], "published")
        g_after = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertNotIn(
            "worktree_pr_published_unreported",
            [d["code"] for d in drift.compute_task_drift(self.repo, g_after, "task-direct-pr", g_after["tasks"]["task-direct-pr"])["drifts"]],
        )

    def test_standard_reconcile_confirm_apply_acquires_standard_evidence_under_slot_lock(self):
        """reconcile.confirm (decision: apply) on a Standard-tier task.completed receipt must validate standard_evidence cleanly."""
        from batches import receipt_path as b_receipt_path
        from settings import Settings

        task_id = "task-std-reconcile"
        b = self._batch(task_id, "b-std-1")
        plan = ["Implement focused change", "Verify Standard evidence"]
        launch = {
            "goal": "Implement Standard feature",
            "dirty": "clean worktree",
            "branch": "feat/task-1",
            "workspace": {"type": "existing_worktree", "worktreePath": str(self.worker)},
            "strategy": "standard",
            "risk": {
                "v": 1, "signals": [], "complexity": "low", "impact": "low",
                "exposure": "low", "recoverability": "high", "uncertainty": "low",
            },
            "plan": plan,
            "meta": {
                "taskTitle": "Task Standard reconcile", "baseRef": "main", "targetBranch": "main",
                "expectedBaseSha": self.base_sha, "completionEvidence": ["unit tests"],
                "workflowTier": "single-track", "tddExemptReason": "focused single-module fix",
                "publishAuthorized": False, "implementationAuthorized": True,
                "hasTrellis": False, "coordinatorThreadId": "D1", "modelConfig": b["modelConfig"],
            },
        }
        cmd = {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-launch-std", "op": "task.launch", "taskId": task_id,
            "transportMode": "local-v2", "authSource": "user-confirmed", "evidenceRef": "u:std",
        }
        group_commands.submit(self.repo, cmd, payload=launch)
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id="c-launch-std")
        prep = json.loads(self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", task_id,
            "--project", "proj-1", "--stage", "1", "--tier", "standard",
            "--launch", str(self._wjson("launch-std", launch)), "--batch", "b-std-1",
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1", "--command-id", "c-launch-std",
        ).stdout)
        req = prep["clientRequestId"]
        self._flow(
            self.repo, "bind", "--coordinator", self.scope, "--task", task_id,
            "--project", "proj-1", "--thread", "W1", "--run", "R-STD-1", "--worker", str(self.worker),
            "--request", req, "--selection", str(self._wjson("sel-std", b["modelSelection"])),
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
        )
        group_commands.complete(self.repo, group_id=self.gid, command_id="c-launch-std", dispatcher_thread="D1", epoch=1)

        st0 = json.loads(self._flow(self.repo, "status", "--coordinator", self.scope, "--task", task_id).stdout)
        plan_digest = st0["standard"]["planDigest"]

        (self.worker / "std_feature.txt").write_text("implemented\n", encoding="utf-8")
        _run(["git", "add", "."], self.worker, env=self.env)
        _run(["git", "commit", "-m", "feat: standard impl"], self.worker, env=self.env)
        head_sha = _run(["git", "rev-parse", "HEAD"], self.worker, env=self.env).stdout.strip()

        init_meta = dict(launch["meta"], taskThreadId="W1", planDocRef="standard:" + plan_digest)
        _run(
            ["bash", str(WORKFLOW_SH), "init", "--file", str(self._wjson("wf-std-init", {
                "stage": "stage2-implementing", "taskMeta": init_meta,
            }))],
            self.worker, env=self.env,
        )

        # Register independent CR_REVIEWER batch receipt + delegate and pass Standard checkpoint.
        from unittest.mock import patch
        with patch.dict(os.environ, {"HOME": str(self.home)}):
            s_std = Settings(self.repo, self.scope, task_id)
            rp = b_receipt_path(s_std, "b-std-rev-1")
            rp.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            rp.write_text(json.dumps({
                "version": 1, "batch": "b-std-rev-1", "roles": ["CR_REVIEWER"],
                "targets": [{
                    "role": "CR_REVIEWER", "providerInstanceId": "codex", "driverKind": "codex",
                    "model": "gpt-6.2-sol", "effortKey": "reasoningEffort", "effort": "medium",
                    "options": {"reasoningEffort": "medium"},
                }],
            }), encoding="utf-8")
        _run(["bash", str(WORKFLOW_SH), "upsert-delegate", "--json", json.dumps({
            "role": "CR_REVIEWER", "step": "standard", "generation": 1, "clientRequestId": "b-std-rev-1",
            "taskId": "rev-std-1", "childThreadId": "rev-std-child-1", "headSha": head_sha,
            "hasWorktree": False, "terminalState": "completed", "disposition": "integrated",
        })], self.worker, env=self.env)
        _run(["bash", str(WORKFLOW_SH), "record-calibration", "--json", json.dumps({
            "status": "passed", "implementedSha": head_sha, "verifiedTests": ["unit tests"],
            "alignmentSummary": "calibrated Standard task",
        })], self.worker, env=self.env)

        proof = {
            "v": 1, "head": head_sha, "base": self.base_sha,
            "reviewer": {
                "taskId": "rev-std-1", "batch": "b-std-rev-1",
                "selection": {"providerInstanceId": "codex", "model": "gpt-6.2-sol", "options": {"reasoningEffort": "medium"}},
            },
            "tester": None, "findings": [], "dispositions": [],
            "checks": [{"item": "unit tests", "result": "passed", "evidence": "suite#1"}],
        }
        cp = json.loads(self._flow(
            self.worker, "checkpoint", "--request", req, "--thread", "W1",
            "--file", str(self._wjson("std-proof", proof)),
        ).stdout)
        self.assertTrue(cp["ready"])
        sidecar_path, sidecar_lock = group_commands.standard_evidence_path(self.repo, self.gid, task_id)
        self.assertTrue(sidecar_path.is_file())
        self.assertTrue(sidecar_lock.is_file())

        _run(["bash", str(WORKFLOW_SH), "patch", "--file", str(self._wjson("wf-std-done", {
            "stage": "completed",
            "crState": {
                "verifiedSha": head_sha, "reviewedBaseSha": self.base_sha,
                "lastReviewedHead": head_sha, "publishStatus": "local-only", "prUrl": "",
            },
        }))], self.worker, env=self.env)

        # Worker publishes a human-direct Standard delivery receipt.
        p_res = self._flow(
            self.worker, "result", "--request", req, "--thread", "W1",
            "--human-direct", "--op-key", "op-std-delivery",
        )
        ev_done = json.loads(p_res.stdout)
        self.assertEqual(ev_done["event"], "task.completed")
        meta_done = self._parse_delivery_stderr(p_res.stderr)
        rid = meta_done["receiptId"]
        pdig = meta_done["payloadDigest"]

        # 1) Dispatcher observes completed run without attestation -> confirm_required.
        obs_unverified = {
            "runId": "R-STD-2", "status": "completed", "idle": True,
            "triggerSource": "user", "assistantMessages": ["finished without attestation token"],
        }
        r1 = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id=task_id, dispatcher_thread="D1", epoch=1,
            receipt_id=rid, run_observation=obs_unverified,
        )
        self.assertEqual(r1["action"], "confirm_required")
        cdid = r1["confirmDecisionId"]

        # 2) Lead confirms via reconcile.confirm (decision: apply) and Dispatcher claims + applies it.
        group_commands.submit(self.repo, {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-confirm-std-apply", "op": "reconcile.confirm", "taskId": task_id,
            "confirmDecisionId": cdid, "receiptId": rid, "payloadDigest": pdig,
            "observedRunId": "R-STD-2", "expectedHeadSha": head_sha, "decision": "apply",
            "authSource": "user-confirmed", "evidenceRef": "u:confirm-std-apply",
        })
        group_commands.claim(
            self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id="c-confirm-std-apply",
        )
        r2 = reconcile.reconcile_receipt(
            self.repo, group_id=self.gid, task_id=task_id, dispatcher_thread="D1", epoch=1,
            receipt_id=rid, run_observation=obs_unverified, confirm_command_id="c-confirm-std-apply",
        )
        self.assertEqual(r2["action"], "delivered")
        self.assertEqual(r2["receiptId"], rid)
        self.assertEqual(r2["confirmDecisionId"], cdid)

        g_after = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertEqual(g_after["commands"]["c-confirm-std-apply"]["status"], "completed")
        self.assertEqual(g_after["decisions"][cdid]["status"], "resolved")
        with flow_store.transaction(self.repo, self.scope, task_id, write=False) as f_after:
            self.assertEqual(f_after["event"], "task.completed")
            self.assertEqual(f_after["receipt"], rid)
            self.assertEqual(f_after["run"], "R-STD-2")
            self.assertIsNone(f_after.get("pendingGroupConvergence"))


    # ---- runtime diagnosis of the drift scan ----
    def _utc(self, later=0):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + later))

    def _capture(self, *, drop=(), age=0, **changes):
        """A saved read of the idle Worker, `age` seconds old."""
        thread = {"threadId": "W1", "projectId": "proj-1", "worktreePath": str(self.worker), "status": "completed",
                  "latestRunId": "R1", "activeRunId": None, "pendingRequestCount": 0, **changes}
        thread = {name: value for name, value in thread.items() if name not in drop}
        return str(self._wjson("capture", {"answers": [{
            "tool": "t3_thread_read", "args": {"threadId": "W1"}, "observedAt": self._utc(-age), "result": {"thread": thread}}]}))

    def _seed_run(self, *, started=-60, **changes):
        """Record a run of the processes of `Host`. The tests pass that table, so no proof depends on this machine."""
        limits = {"quietTimeoutSeconds": 300, "wallTimeoutSeconds": 3600, "quietSource": "default",
                  "wallSource": "default", "activity": "running", "lockWaitProtectedMs": 0,
                  "progressAfterLastLockWait": False, "executionStartedAt": self._utc(started)}
        run = {"runId": "gate-1", "pid": RUNNER, "pgid": LEADER, "startedAt": self._utc(started),
               "runnerStart": f"start-{RUNNER}", "groupStart": f"start-{LEADER}", "commandSummary": "pytest -q",
               "watch": limits, **changes}
        seed_gate(self.worker, activeRun=run)
        return run

    def _drifts(self, *paths, system=None, task="task-1"):
        group = groups.find_group(self.repo, group_id=self.gid, strict=True)
        scan = run_diagnostics.Scan(worker_observations.load(paths), system=system or Host())
        found = drift.compute_group_drift(self.repo, group, scan=scan)
        return found["taskDrifts"].get(task, {"drifts": []})["drifts"]

    def _diagnosed(self, *paths, **options):
        return [item["code"] for item in self._drifts(*paths, **options) if item["code"] in run_diagnostics.CODES]

    def _receipt(self, slot, *, drop=(), **fields):
        """A result receipt in the slot of the request `slot`. Fields replace those of a receipt without a predecessor."""
        event = {"v": 1, "stage": 1, "task": "task-1", "request": slot, "head": self.base_sha,
                 "event": "decision.required", "summary": "Need input", "options": ["A", "B"], "recommendation": "A",
                 "evidenceRef": "incident"}
        data = {"version": 1, "kind": "result", "groupId": self.gid, "taskId": "task-1", "workerThreadId": "W1",
                "event": event, **fields}
        data = {name: value for name, value in data.items() if name not in drop}
        path = continuation.normal_result_path(self.repo, self.gid, "task-1", slot)
        group_store.ensure_private_dir(path.parent, create=True)
        group_store.atomic_write_json(path, data)
        return path

    def test_partial_or_mismatched_predecessor_result_never_suppresses_orphan(self):
        """I-38 and D8: in the first scan and in the last look, only a report of the open request covers it."""
        req, _ = self._launch_task()
        capture = self._capture()
        self.assertEqual(self._diagnosed(capture), ["orphan_running_task"])
        scan_receipts = drift._scan_task_event_sidecars_failsoft
        full = {"request": req, "priorRequest": req, "priorBoundRun": "R1", "priorReceipt": ""}
        for name, fields, expected in (
                ("complete", full, []),
                ("no prior receipt key", {"request": req, "priorRequest": req, "priorBoundRun": "R1"}, []),
                ("other run", {**full, "priorBoundRun": "R0"}, ["orphan_running_task"]),
                ("other receipt", {**full, "priorReceipt": "x"}, ["orphan_running_task"]),
                ("other Worker", {**full, "workerThreadId": "W2"}, ["orphan_running_task"]),
                ("no Worker", {**full, "drop": ("workerThreadId",)}, ["orphan_running_task"]),
                ("no group", {**full, "drop": ("groupId",)}, ["orphan_running_task"]),
                ("other group", {**full, "groupId": "g-other"}, ["orphan_running_task"]),
                ("own group scope", {**full, "groupScopeId": self.scope}, []),
                ("other group scope", {**full, "groupScopeId": "s-other"}, ["orphan_running_task"]),
                ("null group scope", {**full, "groupScopeId": None}, ["orphan_running_task"]),
                ("legacy without a Worker", {"request": req, "drop": ("workerThreadId",)}, ["orphan_running_task"]),
                ("partial", {"request": req, "priorBoundRun": "R1"}, ["orphan_receipt_uncertain"]),
                ("partial mismatch", {"request": req, "priorBoundRun": "R0"}, ["orphan_running_task"]),
                ("legacy", {"request": req}, []),
                ("legacy with the request in its event", {}, []),
                ("legacy of an archived request", {"event": None}, ["orphan_running_task"])):
            if "event" in fields:
                fields = {"event": {"v": 1, "stage": 1, "task": "task-1", "request": "req-archived",
                                    "head": self.base_sha, "event": "decision.required", "summary": "s",
                                    "options": ["A", "B"], "recommendation": "A", "evidenceRef": "incident"}}
            for arrival in ("before the scan", "during the scan"):
                with self.subTest(case=name, arrival=arrival):
                    if arrival == "before the scan":
                        path = self._receipt(req, **fields)
                        found = self._diagnosed(capture)
                    else:
                        arrived = []
                        def scanned(*args):
                            arrived.append(self._receipt(req, **fields))
                            return scan_receipts(*args)
                        with mock.patch.object(drift, "_scan_task_event_sidecars_failsoft", side_effect=scanned):
                            found = self._diagnosed(capture)
                        path, = arrived
                    path.unlink()
                    self.assertEqual(found, expected)

    def test_the_last_look_opens_only_the_event_receipts_of_its_task(self):
        """C8: the files of other tasks and other kinds cost nothing in the second scan."""
        req, _ = self._launch_task()
        capture = self._capture()
        event = {"request": req, "priorRequest": req, "priorBoundRun": "R1", "priorReceipt": ""}
        folder = group_store.ensure_private_dir(group_store.receipts_dir(self.repo), create=True)
        unrelated = [continuation.normal_result_path(self.repo, self.gid, "task-2", req),
                     continuation.cont_receipt_path(self.repo, self.gid, "task-2", req, "op"),
                     continuation.pub_receipt_path(self.repo, self.gid, "task-1", "0" * 16),
                     folder / f"cleanup-{self.gid}-c1.json"]
        for path in unrelated:
            path.write_text("{}")
            path.chmod(0o600)
        opened, read, scan = [], drift.read_private_json, drift._scan_task_event_sidecars_failsoft
        def spy(path):
            opened.append(Path(path).name)
            return read(path)
        def look(*args):
            self.assertLessEqual({path.name for path in unrelated}, set(opened))
            opened.clear()
            arrived.append(self._receipt(req, **event))
            return scan(*args)
        arrived = []
        with mock.patch.object(drift, "read_private_json", side_effect=spy), \
                mock.patch.object(drift, "_scan_task_event_sidecars_failsoft", side_effect=look):
            self.assertEqual(self._diagnosed(capture), [])
        self.assertEqual(opened, [arrived[0].name])

    def test_an_answer_from_before_the_gate_run_is_no_orphan_and_hides_no_deadline(self):
        """C1, C2 and I-39: the Worker has started the run after the answer, so the answer is out of date."""
        self._launch_task()
        capture = self._capture(age=110)
        self.assertEqual(self._diagnosed(capture), ["orphan_running_task"])
        for name, quiet, wall, expected in (("healthy", 300, 3600, []), ("stalled", 60, 3600, ["test_gate_run_stalled"]),
                                            ("timed out", 300, 60, ["test_gate_run_timed_out"])):
            with self.subTest(case=name), mock.patch.object(process_identity, "SYSTEM", Host()):
                run = self._seed_run(started=-100)
                seed_gate(self.worker, activeRun={**run, "watch": {
                    **run["watch"], "quietTimeoutSeconds": quiet, "wallTimeoutSeconds": wall}})
                found = reconcile.list_candidates(self.repo, group_id=self.gid, thread_observations=[capture])
                items = found["diagnostics"]
                self.assertEqual([item["code"] for item in items], expected + ["worker_observation_error"])
                self.assertEqual((items[-1]["reason"], items[-1]["gateRunId"]), ("observation_predates_gate_run", "gate-1"))
                self.assertEqual(["notification" in item for item in items], [True] * len(expected) + [False])
        # C2: a malformed pid on an owned run with a valid newer startedAt still suppresses orphan_running_task.
        run = self._seed_run(started=-100)
        seed_gate(self.worker, activeRun={**run, "pid": "bad"})
        found = reconcile.list_candidates(self.repo, group_id=self.gid, thread_observations=[capture])
        self.assertEqual([(item["code"], item["reason"]) for item in found["diagnostics"]],
                         [("test_gate_probe_error", "malformed_active_run"),
                          ("worker_observation_error", "observation_predates_gate_run")])
        self.assertFalse(any("notification" in item for item in found["diagnostics"]))

    def test_a_damaged_flow_record_hides_nothing_of_its_siblings(self):
        """C5 and I-31: one broken record is one drift of its own task, in every read-only command."""
        req, _ = self._launch_task()
        self._seed_run(started=-900)
        receipt = self._receipt(req, request=req)
        with flow_store.transaction(self.repo, self.scope, "task-1", write=False) as rec:
            whole = {**rec, "task": "task-0", "thread": "W0", "run": "R0"}
        entry = groups.find_group(self.repo, group_id=self.gid, strict=True)["tasks"]["task-1"]
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as group:
            group["tasks"]["task-0"] = {**entry, "taskId": "task-0", "workerThreadId": "W0", "worktreePath": None}
        broken = continuation.cont_receipt_path(self.repo, self.gid, "task-0", "r0", "op")
        event = {"v": 1, "stage": 1, "task": "task-0", "request": "r0", "head": self.base_sha, "event": "blocked",
                 "summary": "s", "evidenceRef": "incident"}
        group_store.atomic_write_json(broken, {"version": 1, "kind": "continuation", "groupId": self.gid,
                                               "taskId": "task-0", "workerThreadId": "W0", "event": event})
        for field, detail in (("pendingGroupConvergence", "invalid_pending_group_convergence"),
                              ("command", "damaged record (AttributeError)"), ("history", "damaged record (TypeError)")):
            with self.subTest(field=field), mock.patch.object(process_identity, "SYSTEM", Host()):
                with flow_store.transaction(self.repo, self.scope, "task-0") as rec:
                    rec.clear()
                    rec.update({**whole, "worker": None, field: True})
                listed = reconcile.list_candidates(self.repo, group_id=self.gid)
                self.assertIn(receipt.name, [row["file"] for row in listed["candidates"]])
                self.assertIn("test_gate_run_stalled",
                              [item["code"] for item in listed["diagnostics"] if item["taskId"] == "task-1"])
                watched, = watchdog.run_watchdog(self.repo)["groupsWithDrift"]
                board = groups.board(self.repo, group_id=self.gid)["group"]["drift"]
                for report in (watched, board):
                    found = {task: result["drifts"] for task, result in report["taskDrifts"].items()}
                    self.assertIn({"code": "flow_read_error", "detail": detail}, found["task-0"])
                    self.assertLessEqual({"unconsumed_result_receipt", "test_gate_run_stalled"},
                                         {item["code"] for item in found["task-1"]})

    def test_a_dispatcher_lists_the_reads_of_an_autonomous_group(self):
        """C9: the patrol leaves an autonomous group alone, but its own Dispatcher can still diagnose it."""
        self._launch_task()
        with mock.patch.dict(os.environ, {"HOME": self.env["HOME"]}):
            session, _ = group_store.autonomous_group_paths(self.repo, self.gid, "refs/heads/main")
        session.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        group_store.atomic_write_json(session, {"enabled": True, "groupId": self.gid, "targetRef": "refs/heads/main"})
        command = ("group", "watchdog", "--list-thread-reads", "--json")
        patrol = json.loads(self._flow(self.repo, *command).stdout)
        self.assertEqual((patrol["threadReads"], [row["groupId"] for row in patrol["skippedAutonomousGroups"]]),
                         ([], [self.gid]))
        own = json.loads(self._flow(self.repo, *command, "--include-autonomous").stdout)
        self.assertEqual((own["threadReads"], own["skippedAutonomousGroups"]),
                         ([{"tool": "t3_thread_read", "args": {"threadId": "W1"}}], []))
        text = (ROOT / "skills/t3-branch-dispatcher/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("group watchdog --list-thread-reads --include-autonomous --json", text)

    def test_unreadable_archived_result_does_not_hide_current_orphan(self):
        """I-41: the slot in the file name tells whether an unreadable file can hold the open report."""
        req, _ = self._launch_task()
        capture = self._capture()
        read_flow = drift._read_flow_readonly
        def with_history(*args):
            rec, error = read_flow(*args)
            return {**rec, "history": [{"request": name, "run": "R0"} for name in ("old", f"{req}-deadbeef")]}, error
        result = lambda request: continuation.normal_result_path(self.repo, self.gid, "task-1", request)
        revision = lambda request: continuation.normal_result_revision_path(
            self.repo, self.gid, "task-1", request, "0a1b2c3d" + "0" * 56)
        orphan, uncertain = ["orphan_running_task"], ["orphan_receipt_uncertain"]
        for name, path, expected in (
                ("open request", result(req), uncertain), ("its revision", revision(req), uncertain),
                ("archived request", result("old"), orphan), ("archived revision", revision("old"), orphan),
                ("archived request that looks like a revision", result(f"{req}-deadbeef"), uncertain),
                ("unknown request", result("other"), uncertain),
                ("continuation", continuation.cont_receipt_path(self.repo, self.gid, "task-1", "old", "op"), uncertain)):
            with self.subTest(case=name), mock.patch.object(drift, "_read_flow_readonly", side_effect=with_history):
                group_store.ensure_private_dir(path.parent, create=True)
                path.write_text("{broken")
                path.chmod(0o600)
                try:
                    self.assertEqual(self._diagnosed(capture), expected)
                    group = groups.find_group(self.repo, group_id=self.gid, strict=True)
                    report = drift.compute_group_drift(self.repo, group)
                    self.assertIn({"code": "corrupt_sidecar", "count": 1}, report["groupDrifts"])
                finally:
                    path.unlink()

    def test_sanitized_git_env_blocks_git_dir_redirect_on_state_lookup(self):
        """I-40: an inherited Git directory cannot make the scan read another checkout."""
        self._launch_task()
        self._seed_run()
        capture = self._capture()
        other = self.tmp / "other"
        _run(["git", "init", "-b", "main", str(other)], self.tmp, env=self.env)
        expected = self._diagnosed(capture)
        self.assertEqual(expected, ["orphan_running_task", "test_gate_run_orphaned"])
        head = drift._read_worktree_head_readonly(self.worker)
        for name in ("GIT_DIR", "GIT_COMMON_DIR"):
            with self.subTest(variable=name), mock.patch.dict(os.environ, {name: str(other / ".git"),
                                                                           "GIT_WORK_TREE": str(other)}):
                found, error = drift._read_worktree_state_readonly(self.worker)
                self.assertEqual((found["testGate"]["activeRun"]["runId"], error), ("gate-1", None))
                self.assertEqual(drift._reread_gate(self.worker)["activeRun"]["runId"], "gate-1")
                self.assertEqual(drift._read_worktree_head_readonly(self.worker), head)
                self.assertEqual(self._diagnosed(capture), expected)

    def test_sibling_corrupt_group_scope_and_non_object_state_root_single_error(self):
        """I-37: another broken group hides nothing, and a broken state is one error."""
        self._launch_task()
        self._seed_run()
        capture = self._capture()
        sibling = group_store.groups_dir(self.repo) / "broken.json"
        sibling.write_text("{")
        sibling.chmod(0o600)
        group = group_store.find_groups(self.repo, strict=False)[0]
        scan = run_diagnostics.Scan(worker_observations.load([capture]), system=Host())
        found = drift.compute_group_drift(self.repo, group, scan=scan)["taskDrifts"]["task-1"]["drifts"]
        self.assertEqual([item["code"] for item in found], ["orphan_running_task", "test_gate_run_orphaned"])
        self.assertEqual(watchdog.run_watchdog(self.repo)["checkedGroupsCount"], 1)
        for command in (groups.board, reconcile.list_candidates):
            with self.assertRaisesRegex(ValueError, "corrupt project group file"):
                command(self.repo, group_id=self.gid)
        sibling.unlink()
        for root in ("[]", "null", "7"):
            with self.subTest(root=root):
                workflow_file(self.worker).write_text(root)
                orphan, error = sorted(self._drifts(capture), key=lambda item: item["code"])
                self.assertEqual(error, {"code": "worktree_probe_error", "detail": "invalid_state_root"})
                # Nothing is known about a run then, which is not the same as no run.
                self.assertEqual((orphan["code"], orphan["hasActiveRun"]), ("orphan_running_task", None))

    def test_a_state_of_another_task_is_refused_before_any_probe(self):
        self._launch_task()
        self._seed_run()
        state = json.loads(workflow_file(self.worker).read_text())
        for name, change in (("wrong thread", {"taskMeta": {**state["taskMeta"], "taskThreadId": "W2"}}),
                             ("wrong branch", {"taskBranch": "feat/other"}),
                             ("wrong worktree path", {"worktreeRoot": str(self.repo)}),
                             ("repository mismatch", {"gitCommonDir": str(self.tmp)}),
                             ("damaged record (KeyError)", {"taskMeta": {}})):
            with self.subTest(case=name):
                workflow_file(self.worker).write_text(json.dumps({**state, **change}))
                host = Host()
                items = self._drifts(system=host)
                self.assertEqual([(item["code"], item["reason"], item["detail"]) for item in items],
                                 [("test_gate_probe_error", "ownership_mismatch", name)])
                self.assertEqual(host.limits, [])

    def test_diagnostic_notification_id_tracks_recovery_eligibility_and_replays_idempotently(self):
        """I-34: a repeated relay is a replay, and a new way to recover is a new message."""
        self._launch_task()
        run = self._seed_run(started=-900)
        seed_gate(self.worker, activeRun={**run, "watch": {**run["watch"], "termination": {
            "phase": "incomplete", "status": "stalled", "triggeredAt": self._utc(-60), "elapsedMs": 1, "quietMs": 1,
            "members": [{"pid": LEADER, "start": f"start-{LEADER}"}]}}})
        seen = []
        for host, expected in ((Host(is_readable=False), "unknown_inspect"), (Host(), "owned_live_killable"),
                               (Host(leader=False), "group_ended_settle")):
            with self.subTest(recovery=expected), mock.patch.object(process_identity, "SYSTEM", host):
                def relayed():
                    listed = reconcile.list_candidates(self.repo, group_id=self.gid)["diagnostics"]
                    found = [item for item in listed if item["code"] == "test_gate_termination_unsettled"]
                    self.assertEqual([item["terminationRecoveryClass"] for item in found], [expected])
                    return group_commands.notify(self.repo, found[0]["notification"], dispatcher_thread="D1")
                first, again = relayed(), relayed()
                self.assertEqual((first["idempotent"], again["idempotent"]), (False, True))
                self.assertEqual(first["notification"], again["notification"])
                seen.append(first["notification"]["notificationId"])
        self.assertEqual(len(set(seen)), 3)

    def test_an_answer_without_liveness_leaves_only_the_worktree_diagnosis(self):
        """D13: an incomplete answer proves nothing about the Worker."""
        self._launch_task()
        self._seed_run(started=-900)
        found = self._drifts(self._capture(drop=("pendingRequestCount",)))
        self.assertEqual([item["code"] for item in found], ["test_gate_run_stalled", "worker_observation_error"])
        self.assertEqual(found[1]["reason"], "missing_liveness_evidence")
        orphan = self._drifts(self._capture())[0]
        self.assertEqual((orphan["code"], orphan["gateRunId"], orphan["runId"], orphan["latestRunRelation"]),
                         ("orphan_running_task", "gate-1", "R1", "equal"))

    def test_the_commands_read_observations_and_write_nothing(self):
        self._launch_task()
        self._seed_run(started=-900, pid=ABSENT, pgid=ABSENT)
        capture = self._capture()
        def inventory():
            roots = (self.repo / ".git", self.worker)
            return {str(path): (path.lstat().st_mtime_ns, path.read_bytes()) for root in roots
                    for path in root.rglob("*") if path.is_file()}
        before = inventory()
        plain = json.loads(self._flow(self.repo, "group", "watchdog", "--json").stdout)
        self.assertFalse({"threadReads", "observationErrors"} & plain.keys())
        listed = json.loads(self._flow(self.repo, "group", "watchdog", "--list-thread-reads", "--json").stdout)
        self.assertEqual(listed["threadReads"], [{"tool": "t3_thread_read", "args": {"threadId": "W1"}}])
        option = ("--thread-observations", capture, "--thread-observations", str(self.tmp / "missing"))
        found = json.loads(self._flow(self.repo, "group", "watchdog", *option, "--json").stdout)
        board = json.loads(self._flow(self.repo, "group", "board", "--group", self.gid, *option, "--json").stdout)
        one = json.loads(self._flow(self.repo, "group", "board", "--group", self.gid, "--task", "task-1", *option,
                                    "--json").stdout)
        candidates = json.loads(self._flow(self.repo, "group", "reconcile", "--group", self.gid, *option).stdout)
        self.assertEqual(inventory(), before)
        codes = lambda items: [item["code"] for item in items if item["code"] in run_diagnostics.CODES]
        for name, answer, items in (
                ("watchdog", found, found["groupsWithDrift"][0]["taskDrifts"]["task-1"]["drifts"]),
                ("board", board, board["group"]["drift"]["taskDrifts"]["task-1"]["drifts"]),
                ("board of one task", one, one["group"]["drift"]["taskDrifts"]["task-1"]["drifts"]),
                ("reconcile", candidates, candidates["diagnostics"])):
            with self.subTest(command=name):
                self.assertEqual(codes(items), ["orphan_running_task", "test_gate_run_stale"])
                self.assertEqual(answer["observationErrors"], [{"source": 1, "reason": "unreadable_input"}])
        group = groups.find_group(self.repo, group_id=self.gid, strict=True)
        receipts = reconcile.candidates_of(self.repo, group)
        self.assertNotIn("diagnostics", receipts)
        self.assertEqual({name: candidates[name] for name in receipts}, receipts)
        for write in (("--task", "task-1"), ("--receipt-id", "x"), ("--resume-convergence",)):
            with self.subTest(write=write):
                refused = self._flow(self.repo, "group", "reconcile", "--group", self.gid, *write, *option, ok=False)
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn("--thread-observations is only for the read-only listing", refused.stderr)

    def test_callers_without_the_new_options_still_work(self):
        """D12: a caller can build the namespace of an older version."""
        self._launch_task()
        none = dict(group=self.gid, json=True)
        for name, fields in (("watchdog", dict(include_autonomous=False)),
                             ("board", dict(target=None, stream=None, all_streams=False, lead=None, task=None, page=1, page_size=20)),
                             ("reconcile", dict(task=None, receipt_id=None, resume_convergence=False))):
            with self.subTest(command=name):
                args = argparse.Namespace(group_op=name, **none, **fields)
                self.assertIsInstance(group_cli.dispatch_group(self.repo, args), dict)

    def test_the_sidebar_probes_no_process_and_no_diagnosis_blocks(self):
        self._launch_task()
        self._seed_run(started=-900)
        from sidebar import records
        group = groups.find_group(self.repo, group_id=self.gid, strict=True)
        with mock.patch.object(run_diagnostics, "examine", side_effect=AssertionError("probed")):
            work = records._drift_work(argparse.Namespace(cwd=self.repo), group, frozenset())
        self.assertFalse([row for row in work if row[1] in run_diagnostics.CODES or row[0] == "unreadable"])
        self.assertLessEqual(set(run_diagnostics.CODES), set(records.ADVISORY_DRIFT))


if __name__ == "__main__":
    unittest.main()
