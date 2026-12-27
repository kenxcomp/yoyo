"""Phase D Stop Hook guard tests: D3(I-25a/b/c), D9(I-25b), AC-4 3-harness & v1 compat."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "model-settings"))

from home_isolation import isolate_home
from communication import continuation, delivery, group_commands, group_outbox, group_store, groups, store as flow_store
from communication.contracts import digest, encode
from policy import stop_debt, stop_guard

FLOW = ROOT / "scripts" / "t3-flow.py"
GUARD = ROOT / "scripts" / "t3-reporting-guard.py"
WORKFLOW_SH = ROOT / "scripts" / "t3-workflow-state.sh"
PANEL = ROOT / "model-settings" / "panel.py"

CAPS = {
    "inheritedProviderInstanceId": "antigravity",
    "providers": [{
        "providerInstanceId": "antigravity", "canRunChildTask": True,
        "canRunCrossProviderChildTask": True, "access": "subscribed",
        "models": [{"id": "gemini-4-neon", "version": "gemini-4-neon", "access": "subscribed",
                    "options": [{"id": "thought_level", "values": ["low", "medium", "high"], "default": "high"}]}],
    }],
}


def _run(cmd, cwd, *, env=None, input_text=None, ok=True):
    p = subprocess.run(cmd, cwd=cwd, env=env, input=input_text, text=True, capture_output=True)
    if ok and p.returncode != 0:
        raise AssertionError(f"cmd failed ({p.returncode}): {' '.join(map(str, cmd))}\nSTDOUT:{p.stdout}\nSTDERR:{p.stderr}")
    return p


class StopGuardSuiteTest(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        self.tmp = Path(tempfile.mkdtemp(prefix="yoyo-stopguard-"))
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
        self.worker = self.tmp / "wt-t1"
        _run(["git", "worktree", "add", "-b", "feat/t1", str(self.worker), "main"], self.repo, env=self.env)
        self.caps_file = self._wjson("caps", CAPS)
        boot = groups.bootstrap(self.repo, target_ref="main", lead_thread="L1", project="p1")
        self.gid = boot["groupId"]
        self.scope = boot["groupScopeId"]
        groups.bind_dispatcher(self.repo, group_id=self.gid, dispatcher_thread="D1")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _wjson(self, name, obj):
        p = self.tmp / f"{name}.json"
        p.write_text(json.dumps(obj))
        return p

    def _batch(self, task_id, batch_id):
        return json.loads(_run([
            sys.executable, "-B", str(PANEL), "batch", "--repo", str(self.repo),
            "--thread", self.scope, "--task", task_id, "--id", batch_id,
            "--roles", "HOST", "--group", self.gid, "--capabilities", str(self.caps_file),
        ], self.repo, env=self.env).stdout)

    def _launch_v2(self, task_id="t1", channel="message", cmd_id="c-l1"):
        b = self._batch(task_id, f"b-{task_id}-1")
        launch = {
            "goal": "Feature", "dirty": "clean", "branch": "feat/t1",
            "workspace": {"type": "existing_worktree", "worktreePath": str(self.worker)},
            "meta": {
                "taskTitle": "T1", "baseRef": "main", "targetBranch": "main",
                "expectedBaseSha": self.base_sha, "completionEvidence": ["tests"],
                "workflowTier": "single-track", "tddExemptReason": "small",
                "publishAuthorized": True, "implementationAuthorized": True,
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
        p = _run([
            sys.executable, "-B", str(FLOW), "prepare", "--coordinator", self.scope, "--task", task_id,
            "--project", "p1", "--stage", "1", "--tier", "ui-light", "--channel", channel,
            "--launch", str(self._wjson(f"l-{task_id}", launch)), "--batch", f"b-{task_id}-1",
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1", "--command-id", cmd_id,
        ], self.repo, env=self.env)
        prep = json.loads(p.stdout)
        return prep, launch, b

    def test_v1_output_channel_retry_schema_frozen_and_legacy_group_wake_skips_v2_refresh(self):
        """D3 -> I-25a: v1 outputSchema retry byte-identical, legacy wake skips v2 refresh, zero token leak."""
        # 1. Non-group v1 output channel prepare + retry on an ungrouped branch preserves v1 schema WITHOUT decisionKind or HMAC token!
        _run(["git", "branch", "legacy-base", "main"], self.repo, env=self.env)
        b_v1 = json.loads(_run([
            sys.executable, "-B", str(PANEL), "batch", "--repo", str(self.repo),
            "--thread", "C-v1", "--task", "t-v1", "--id", "bv1",
            "--roles", "HOST", "--capabilities", str(self.caps_file),
        ], self.repo, env=self.env).stdout)
        launch_v1 = {
            "goal": "Legacy v1", "dirty": "clean", "branch": "feat/v1",
            "workspace": "worktree",
            "meta": {
                "taskTitle": "V1", "baseRef": "legacy-base", "targetBranch": "legacy-base",
                "expectedBaseSha": self.base_sha, "completionEvidence": ["tests"],
                "workflowTier": "single-track", "tddExemptReason": "small",
                "publishAuthorized": False, "implementationAuthorized": True,
                "hasTrellis": False, "coordinatorThreadId": "C-v1", "modelConfig": b_v1["modelConfig"],
            },
        }
        l1_f = self._wjson("lv1", launch_v1)
        p1 = json.loads(_run([
            sys.executable, "-B", str(FLOW), "prepare", "--coordinator", "C-v1", "--task", "t-v1",
            "--project", "p1", "--stage", "1", "--tier", "ui-light", "--channel", "output",
            "--launch", str(l1_f), "--batch", "bv1",
        ], self.repo, env=self.env).stdout)
        self.assertNotIn("decisionKind", p1["outputSchema"]["properties"])
        self.assertNotIn("[t3-bind:", p1["message"])
        p1_retry = json.loads(_run([
            sys.executable, "-B", str(FLOW), "prepare", "--coordinator", "C-v1", "--task", "t-v1",
            "--project", "p1", "--stage", "1", "--tier", "ui-light", "--channel", "output",
            "--launch", str(l1_f), "--batch", "bv1", "--retry", p1["clientRequestId"],
        ], self.repo, env=self.env).stdout)
        self.assertEqual(p1, p1_retry)

        # 2. v2 grouped prepare HAS HMAC header in authorized output, but ZERO tokens in board/status/pending-deliveries/JSON!
        prep_v2, _, _ = self._launch_v2(channel="output")
        self.assertIn(f"[t3-bind:worker:{self.gid}:t1:{prep_v2['clientRequestId']}:", prep_v2["message"])
        self.assertIn("decisionKind", prep_v2["outputSchema"]["properties"])

        # Enqueue v2 dispatcher.refresh -> legacy groups.wake() MUST skip v2 refresh & return worker.result!
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g:
            ref_item = group_outbox.enqueue_refresh_outbox(g, reason="threshold")
            self.assertEqual(ref_item["dispatchRenderVersion"], 2)
        w = groups.wake(self.repo, group_id=self.gid, task_id="t1", request_id=prep_v2["clientRequestId"], kind="result")
        self.assertFalse(w["carriedRefresh"])
        self.assertNotIn("[t3-bind:", w["message"])

        # Zero plaintext token leakage in read-only board, bare pending-deliveries, status, or disk JSON!
        board_str = json.dumps(groups.board(self.repo, group_id=self.gid))
        pd_str = json.dumps(group_commands.pending_deliveries(self.repo, group_id=self.gid))
        g_disk = group_store.group_path(self.repo, "refs/heads/main").read_text()
        self.assertNotIn("[t3-bind:", board_str)
        self.assertNotIn("[t3-bind:", pd_str)
        self.assertNotIn("[t3-bind:", g_disk)

        # Pre-upgrade v1 outbox item (no dispatchRenderVersion) stays byte-identical on render_authorized_dispatch!
        g_live = groups.find_group(self.repo, group_id=self.gid, strict=True)
        legacy_ob = {
            "outboxId": "ob-v1-init", "kind": "dispatcher.init", "epoch": 1,
            "targetThreadId": "D1", "deliveryClientRequestId": "crid-v1",
            "frozenPayload": {"kind": "dispatcher.init", "groupId": self.gid, "epoch": 1},
        }
        rendered_v1 = group_outbox.render_authorized_dispatch(self.repo, g_live, legacy_ob)
        self.assertNotIn("[t3-bind:", rendered_v1["serializedMessage"])

    def test_three_harness_hmac_bind_block_turn_breaker_anti_spoof_and_all_six_debts(self):
        """AC-4 & I-25a/b/c: 3 harnesses bind+block+breaker, anti-spoof, and all 6 single-role self-discharges."""
        prep, launch, b = self._launch_v2()
        req = prep["clientRequestId"]
        _run([
            sys.executable, "-B", str(FLOW), "bind", "--coordinator", self.scope, "--task", "t1",
            "--project", "p1", "--thread", "W1", "--run", "R1", "--worker", str(self.worker),
            "--request", req, "--selection", str(self._wjson("sel1", b["modelSelection"])),
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
        ], self.repo, env=self.env)
        subprocess.run(
            ["bash", str(WORKFLOW_SH), "init"], cwd=self.worker, env=self.env,
            input=json.dumps({"taskMeta": dict(launch["meta"], taskThreadId="W1")}), text=True, check=True,
        )
        # Create reportable Stage 1 plan on disk (Worker has NOT called `result` yet!)
        (self.worker / "plan.md").write_text("# Plan\n")
        _run(["git", "add", "plan.md"], self.worker, env=self.env)
        _run(["git", "commit", "-m", "plan"], self.worker, env=self.env)
        subprocess.run(
            ["bash", str(WORKFLOW_SH), "patch", "--file", str(self._wjson("pp", {"taskMeta": {"planDocRef": "plan.md"}}))],
            cwd=self.worker, env=self.env, check=True,
        )

        # Table-driven test across Claude, Codex, and Antigravity!
        for harness, prompt_field, stop_active_field in (
            ("claude", "prompt", "stop_hook_active"),
            ("codex", "user_prompt", "stop_hook_active"),
            ("antigravity", "lastUserInput", "continuationActive"),
        ):
            with self.subTest(harness=harness):
                sid = f"sess-{harness}-1"
                bind_payload = {"sessionId": sid, "cwd": str(self.worker), prompt_field: prep["message"]}
                if harness == "antigravity":
                    bind_payload["invocationNum"] = 0
                _run([sys.executable, "-B", str(GUARD), "hook", "--event", "prompt-bind", "--harness", harness],
                     self.worker, env=self.env, input_text=json.dumps(bind_payload))

                expected_block_dec = "continue" if harness == "antigravity" else "block"
                # 1st Stop in turn T1 -> BLOCKED with worker_milestone_unreported!
                stop1 = json.loads(_run(
                    [sys.executable, "-B", str(GUARD), "hook", "--event", "stop", "--harness", harness],
                    self.worker, env=self.env,
                    input_text=json.dumps({"sessionId": sid, "cwd": str(self.worker), "turnId": "T1"}),
                ).stdout)
                self.assertEqual(stop1.get("decision"), expected_block_dec)
                self.assertIn("worker_milestone_unreported", stop1.get("reason", ""))
                self.assertIn(str(FLOW.resolve()), stop1.get("reason", ""))
                if harness == "antigravity":
                    # Strict protojson: ONLY decision & reason (no continue / systemMessage)!
                    self.assertEqual(set(stop1.keys()), {"decision", "reason"})

                # 2nd Stop in SAME turn T1 (circuit breaker) -> ALLOWS & writes drift marker!
                stop2 = json.loads(_run(
                    [sys.executable, "-B", str(GUARD), "hook", "--event", "stop", "--harness", harness],
                    self.worker, env=self.env,
                    input_text=json.dumps({"sessionId": sid, "cwd": str(self.worker), "turnId": "T1",
                                           stop_active_field: True}),
                ).stdout)
                self.assertEqual(stop2, {})

                # New turn T2 resets budget -> BLOCKS again!
                stop3 = json.loads(_run(
                    [sys.executable, "-B", str(GUARD), "hook", "--event", "stop", "--harness", harness],
                    self.worker, env=self.env,
                    input_text=json.dumps({"sessionId": sid, "cwd": str(self.worker), "turnId": "T2"}),
                ).stdout)
                self.assertEqual(stop3.get("decision"), expected_block_dec)

                # USER_CANCELED via stopReason OR Antigravity terminationReason unconditionally allows!
                reason_key = "terminationReason" if harness == "antigravity" else "stopReason"
                stop_cancel = json.loads(_run(
                    [sys.executable, "-B", str(GUARD), "hook", "--event", "stop", "--harness", harness],
                    self.worker, env=self.env,
                    input_text=json.dumps({"sessionId": sid, "cwd": str(self.worker), "turnId": "T3",
                                           reason_key: "USER_CANCELED"}),
                ).stdout)
                self.assertEqual(stop_cancel, {})

        # Anti-spoof: second ordinary session with NO token or FORGED token -> zero writes, immediate allow!
        hdir = group_store.hook_state_dir(self.repo)
        before_sessions = sorted(p.name for p in hdir.glob("session-*.json"))
        forged_prompt = f"[t3-bind:worker:{self.gid}:t1:{req}:{'0'*32}]\nspoofed"
        _run([sys.executable, "-B", str(GUARD), "hook", "--event", "prompt-bind", "--harness", "claude"],
             self.worker, env=self.env,
             input_text=json.dumps({"session_id": "ordinary-sess", "cwd": str(self.worker), "prompt": forged_prompt}))
        stop_ord = json.loads(_run(
            [sys.executable, "-B", str(GUARD), "hook", "--event", "stop", "--harness", "claude"],
            self.worker, env=self.env,
            input_text=json.dumps({"session_id": "ordinary-sess", "cwd": str(self.worker), "turn_id": "T1"}),
        ).stdout)
        self.assertEqual(stop_ord, {})
        self.assertEqual(sorted(p.name for p in hdir.glob("session-*.json")), before_sessions)

        # Verify ALL 6 debt codes exist in stop_debt.DEBT_REGISTRY and self-discharge cleanly!
        self.assertEqual(
            {s.debt_code for s in stop_debt.DEBT_REGISTRY},
            {
                "worker_milestone_unreported", "worker_pr_published_unreported", "worker_wake_unacked",
                "dispatcher_outbox_unacked", "dispatcher_convergence_pending", "lead_outbox_unacked",
            },
        )
        # Worker publishes result -> worker_milestone_unreported discharges immediately WITHOUT Dispatcher consuming!
        p_res = _run([sys.executable, "-B", str(FLOW), "result", "--request", req, "--thread", "W1"],
                     self.worker, env=self.env)
        meta = json.loads([l for l in p_res.stderr.splitlines() if l.startswith("T3_FLOW_DELIVERY_JSON=")][0].split("=", 1)[1])
        w_bind = {"role": "worker", "groupId": self.gid, "taskId": "t1", "threadId": "W1", "worktreePath": str(self.worker)}
        debts_after_pub = [d["debtCode"] for d in stop_debt.evaluate_role_debt(self.repo, w_bind)]
        self.assertNotIn("worker_milestone_unreported", debts_after_pub)
        self.assertIn("worker_wake_unacked", debts_after_pub)
        # Worker acks wake with canonical clientRequestId -> worker_wake_unacked discharges!
        from communication import transport
        g_live = groups.find_group(self.repo, group_id=self.gid, strict=True)
        w_wake = transport.build_worker_wake(
            g_live, task_id="t1", receipt_id=meta["receiptId"],
            receipt_digest=meta["payloadDigest"], wake_kind="result", request_id=req,
        )
        continuation.write_wake_ack(
            self.repo, group_id=self.gid, task_id="t1", receipt_id=meta["receiptId"],
            receipt_digest=meta["payloadDigest"], target_thread="D1", epoch=1,
            client_request_id=w_wake["clientRequestId"], via="host",
        )
        self.assertEqual(stop_debt.evaluate_role_debt(self.repo, w_bind), [])

        # Lead outbox debt -> lead_outbox_unacked present, discharges when acked!
        l_bind = {"role": "lead", "groupId": self.gid, "threadId": "L1"}
        l_debts = stop_debt.evaluate_role_debt(self.repo, l_bind)
        self.assertEqual([d["debtCode"] for d in l_debts], ["lead_outbox_unacked"])
        self.assertIn(str(FLOW.resolve()), l_debts[0]["remedyCommand"])

        # C6: once result is consumed and Dispatcher rotates to epoch 2, historical consumed receipt MUST NOT fire worker_wake_unacked!
        ev_s1 = json.loads(p_res.stdout)
        _run([
            sys.executable, "-B", str(FLOW), "consume", "--coordinator", self.scope, "--task", "t1",
            "--project", "p1", "--thread", "W1", "--run", "R1", "--channel", "message",
            "--result", str(self._wjson("ev-s1", ev_s1)), "--status", "completed", "--idle",
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
        ], self.repo, env=self.env)
        groups.bind_dispatcher(
            self.repo, group_id=self.gid, dispatcher_thread="D2",
            rotate=True, old_dispatcher_dead_evidence="D1 closed",
        )
        self.assertEqual(stop_debt.evaluate_role_debt(self.repo, w_bind), [])

        # C25 (Step-Back): Stage 1 reported at HEAD H1 -> worktree advances to stage2-calibrated at SAME HEAD H1
        # MUST still report worker_milestone_unreported (event+stage+head all checked)!
        wf_path = Path(_run(["git", "rev-parse", "--git-path", "t3-workflow-state.json"], self.worker, env=self.env).stdout.strip())
        if not wf_path.is_absolute():
            wf_path = self.worker / wf_path
        cur_state = json.loads(wf_path.read_text())
        cur_state["stage"] = "stage2-calibrated"
        wf_path.write_text(json.dumps(cur_state))
        debts_s2_same_head = stop_debt.evaluate_role_debt(self.repo, w_bind)
        self.assertIn("worker_milestone_unreported", [d["debtCode"] for d in debts_s2_same_head])
        cur_state["stage"] = "completed"
        wf_path.write_text(json.dumps(cur_state))
        debts_done_same_head = stop_debt.evaluate_role_debt(self.repo, w_bind)
        self.assertIn("worker_milestone_unreported", [d["debtCode"] for d in debts_done_same_head])
        cur_state["stage"] = "stage1-planning"
        wf_path.write_text(json.dumps(cur_state))

        # C16 (Step-Back): unacked cleanup receipt emits concrete on-disk file path in remedyCommand (NOT <cleanup.json>)!
        cln_rid = f"cleanup-{self.gid}-c-cln-stop"
        cln_path = group_store.receipts_dir(self.repo) / f"{cln_rid}.json"
        group_store.atomic_write_json(cln_path, {
            "version": 1, "groupId": self.gid, "commandId": "c-cln-stop", "taskId": "t1", "status": "ok",
        })
        cln_debts = [d for d in stop_debt.evaluate_role_debt(self.repo, w_bind) if d["debtCode"] == "worker_wake_unacked"]
        self.assertEqual(len(cln_debts), 1)
        self.assertIn(str(cln_path), cln_debts[0]["remedyCommand"])
        self.assertNotIn("<cleanup.json>", cln_debts[0]["remedyCommand"])

        # Round 5 C16: once Dispatcher writes verified cleanup receipt, Worker Stop debt & drift MUST NOT fire worker_wake_unacked!
        group_store.atomic_write_json(cln_path, {
            "version": 1, "groupId": self.gid, "commandId": "c-cln-stop", "taskId": "t1",
            "status": "verified", "source": "dispatcher",
        })
        self.assertEqual(
            [d for d in stop_debt.evaluate_role_debt(self.repo, w_bind) if d["debtCode"] == "worker_wake_unacked"],
            [],
        )
        from communication import drift
        g_ver = groups.find_group(self.repo, group_id=self.gid, strict=True)
        td_ver = drift.compute_task_drift(self.repo, g_ver, "t1", g_ver["tasks"]["t1"])
        self.assertNotIn("worker_wake_unacked", [d["code"] for d in td_ver["drifts"]])

        # Round 5 C27: stage2-calibrated incident receipt (decision.required/blocked/failed) at matching HEAD discharges debt!
        cur_state["stage"] = "stage2-calibrated"
        wf_path.write_text(json.dumps(cur_state))
        w_head = _run(["git", "rev-parse", "HEAD"], self.worker, env=self.env).stdout.strip()
        inc_s2_rid = f"cont-{self.gid}-s2-inc"
        group_store.atomic_write_json(group_store.receipts_dir(self.repo) / f"{inc_s2_rid}.json", {
            "version": 1, "kind": "continuation", "groupId": self.gid, "taskId": "t1",
            "receiptId": inc_s2_rid, "request": req,
            "event": {
                "v": 1, "stage": 2, "task": "t1", "request": req, "head": w_head,
                "event": "blocked", "evidenceRef": "incident", "summary": "waiting for dependency",
            },
        })
        self.assertNotIn(
            "worker_milestone_unreported",
            [d["debtCode"] for d in stop_debt.evaluate_role_debt(self.repo, w_bind)],
        )

        # Round 5 C26: valid taskIds containing ':' and '+' bind and HMAC-verify cleanly for worker & cleanup!
        special_tid = "ui:sync+v2"
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g_sp:
            g_sp["tasks"][special_tid] = {
                "taskId": special_tid, "transportMode": "local-v2", "status": "running",
                "worktreePath": str(self.worker),
                "cleanupIntent": {
                    "commandId": "c-cln-sp", "workerThreadId": "W-SP",
                    "expectedWorktree": str(self.worker), "settled": False,
                },
            }
        from communication import store as flow_store
        with flow_store.transaction(self.repo, self.scope, special_tid, write=True) as frec:
            frec.update({
                "version": 2, "coordinator": self.scope, "groupScopeId": self.scope,
                "writerRole": "dispatcher", "groupId": self.gid, "task": special_tid,
                "thread": "W-SP", "worker": str(self.worker),
                "command": {"request": "req-sp-1", "stage": 1}, "history": [],
            })
        w_hdr = stop_guard.format_worker_bind_header(self.repo, group_id=self.gid, task_id=special_tid, request_id="req-sp-1")
        parsed_w = stop_guard.parse_bind_headers(w_hdr)
        self.assertEqual(len(parsed_w), 1)
        v_w = stop_guard.verify_bind_claim(self.repo, parsed_w[0], cwd=str(self.worker))
        self.assertIsNotNone(v_w)
        self.assertEqual(v_w["taskId"], special_tid)
        c_hdr = stop_guard.format_cleanup_bind_header(self.repo, group_id=self.gid, task_id=special_tid, command_id="c-cln-sp")
        parsed_c = stop_guard.parse_bind_headers(c_hdr)
        self.assertEqual(len(parsed_c), 1)
        v_c = stop_guard.verify_bind_claim(self.repo, parsed_c[0], cwd=str(self.worker))
        self.assertIsNotNone(v_c)
        self.assertEqual(v_c["taskId"], special_tid)
        self.assertEqual(v_c["commandId"], "c-cln-sp")

        # Cycle 2 C2: Antigravity PostToolUse (no inline output) + Stop transcript fallback MUST bind Lead as 'lead',
        # NEVER as 'dispatcher' from bind-dispatcher --deliver hostCall stdout!
        lead_tok = stop_guard.format_lead_bind_token(self.repo, group_id=self.gid, lead_thread="L1", nonce="n-ag-1")
        g_ag = groups.find_group(self.repo, group_id=self.gid, strict=True)
        disp_ob = [o for o in g_ag.get("outbox", []) if o.get("kind") == "dispatcher.init"][-1]
        disp_hdr = stop_guard.format_dispatcher_bind_header(
            self.repo, group_id=self.gid, epoch=g_ag["epoch"], outbox_id=disp_ob["outboxId"],
        )
        ag_transcript = self.tmp / "ag-lead-transcript.jsonl"
        ag_transcript.write_text(
            "\n".join([
                json.dumps({"role": "user", "content": "Bootstrap group"}),
                json.dumps({"role": "assistant", "content": [{"type": "tool_result", "text": f"T3_FLOW_BIND_TOKEN={lead_tok}"}]}),
                json.dumps({"role": "user", "content": [{"type": "tool_result", "content": json.dumps({
                    "hostCall": {"tool": "t3_thread_send", "args": {"message": f"{disp_hdr}\n{{\"kind\":\"dispatcher.init\"}}"}}
                })}]}),
            ]) + "\n",
            encoding="utf-8",
        )
        stop_guard.handle_lead_bind(
            self.repo, harness="antigravity",
            payload={"sessionId": "ag-lead-1", "cwd": str(self.repo), "transcriptPath": str(ag_transcript)},
        )
        sp_ag, _ = stop_guard._session_paths(self.repo, "antigravity", "ag-lead-1")
        self.assertEqual(json.loads(sp_ag.read_text())["role"], "lead")
        # Even if hooks were installed AFTER bootstrap (unbound session), handle_stop MUST bind as 'lead', NEVER 'dispatcher'!
        stop_guard.handle_stop(
            self.repo, harness="antigravity",
            payload={"sessionId": "ag-lead-late", "cwd": str(self.repo), "turnId": "T-late",
                     "transcriptPath": str(ag_transcript)},
        )
        sp_late, _ = stop_guard._session_paths(self.repo, "antigravity", "ag-lead-late")
        self.assertEqual(json.loads(sp_late.read_text())["role"], "lead")

        # Cycle 2 C3: Stop breaker drift markers clear in drift.py once live debt discharges, AND handle_stop unlinks them!
        # Acknowledge all Lead outbox items so Lead has zero live debt; write a stale lead drift marker and verify hasDrift==False!
        from communication import group_commands
        for ob_item in transport.select_deliverable_outbox(groups.find_group(self.repo, group_id=self.gid, strict=True), role="lead"):
            group_commands.pending_deliveries(self.repo, group_id=self.gid, ack_outbox_id=ob_item["outboxId"])
        stale_lead_drift = stop_guard._drift_marker_path(self.repo, self.gid, "lead-L1")
        group_store.atomic_write_json(stale_lead_drift, {
            "version": 1, "groupId": self.gid, "role": "lead", "threadId": "L1", "debts": [{"debtCode": "lead_outbox_unacked"}],
        })
        g_clean = groups.find_group(self.repo, group_id=self.gid, strict=True)
        gd_after_ack = drift.compute_group_drift(self.repo, g_clean)
        self.assertNotIn("stop_breaker_tripped_group", [d["code"] for d in gd_after_ack["groupDrifts"]])
        # Next handle_stop with zero debts unlinks the stale drift marker!
        stop_guard.handle_stop(
            self.repo, harness="antigravity",
            payload={"sessionId": "ag-lead-1", "cwd": str(self.repo), "turnId": "T-clear"},
        )
        self.assertFalse(stale_lead_drift.exists())

        # Cycle 2 C7: unauthorized stage1-planning Stop remedy guides --incident plan-approval & quotes placeholders safely!
        with flow_store.transaction(self.repo, self.scope, "t1", write=True) as f_unauth:
            f_unauth["authorized"] = False
            f_unauth["event"] = "decision.required"
        cur_state["stage"] = "stage1-planning"
        wf_path.write_text(json.dumps(cur_state))
        # Use a fresh commit HEAD so no existing receipt matches
        (self.worker / "plan-c7.md").write_text("# Plan C7\n")
        _run(["git", "add", "plan-c7.md"], self.worker, env=self.env)
        _run(["git", "commit", "-m", "plan c7"], self.worker, env=self.env)
        c7_debts = [d for d in stop_debt.evaluate_role_debt(self.repo, w_bind) if d["debtCode"] == "worker_milestone_unreported"]
        self.assertEqual(len(c7_debts), 1)
        self.assertIn("--incident '<path-to-plan-approval-incident.json>'", c7_debts[0]["remedyCommand"])
        self.assertIn("'--op-key'" if False else "--op-key '<op-key>'", c7_debts[0]["remedyCommand"])

        # Cycle 2 Round 2 C2: structured JSONL attribution for Codex response_item.payload & spoof isolation!
        codex_disp_transcript = self.tmp / "codex-disp-transcript.jsonl"
        codex_disp_transcript.write_text(
            json.dumps({
                "type": "response_item",
                "payload": {
                    "type": "message", "role": "user",
                    "content": [{"type": "input_text", "text": f"{disp_hdr}\n{{\"kind\":\"dispatcher.init\"}}"}],
                },
            }) + "\n",
            encoding="utf-8",
        )
        stop_guard.handle_stop(
            self.repo, harness="codex",
            payload={"session_id": "codex-disp-1", "cwd": str(self.repo), "turn_id": "T-cd",
                     "transcript_path": str(codex_disp_transcript)},
        )
        sp_cd, _ = stop_guard._session_paths(self.repo, "codex", "codex-disp-1")
        self.assertEqual(json.loads(sp_cd.read_text())["role"], "dispatcher")
        # Outbound tool output containing [t3-bind:dispatcher:...] or plain unattributed text MUST NOT bind!
        spoof_transcript = self.tmp / "spoof-outbound.jsonl"
        spoof_transcript.write_text(
            "\n".join([
                json.dumps({"role": "user", "content": f"Here is a copied T3_FLOW_BIND_TOKEN={lead_tok}"}),
                json.dumps({"type": "response_item", "payload": {
                    "type": "function_call_output", "output": f"hostCall {disp_hdr}",
                }}),
                f"raw unattributed line {disp_hdr}",
            ]) + "\n",
            encoding="utf-8",
        )
        stop_guard.handle_stop(
            self.repo, harness="codex",
            payload={"session_id": "codex-spoof-1", "cwd": str(self.repo), "turn_id": "T-sp",
                     "transcript_path": str(spoof_transcript)},
        )
        sp_spoof, _ = stop_guard._session_paths(self.repo, "codex", "codex-spoof-1")
        self.assertFalse(sp_spoof.exists())

        # Cycle 2 Round 2 C3: (a) worker drift marker does NOT stay alive on Dispatcher-side unconsumed_result_receipt;
        # (b) rotated old Dispatcher D1 marker does NOT re-fire when D2 has live outbox debt!
        # Give t1 a fresh unconsumed result-* receipt AND an acked wake so Worker has ZERO live debt while task has unconsumed_result_receipt!
        c3_head = _run(["git", "rev-parse", "HEAD"], self.worker, env=self.env).stdout.strip()
        cur_state["stage"] = "stage1-planning"
        wf_path.write_text(json.dumps(cur_state))
        with flow_store.transaction(self.repo, self.scope, "t1", write=True) as f_c3:
            f_c3["authorized"] = True
            f_c3.pop("event", None)
            f_c3.pop("receipt", None)
            f_c3.pop("sidecarReceiptId", None)
            f_c3["command"] = {"v": 1, "task": "t1", "op": "task.start", "stage": 1,
                               "channel": "message", "request": "req-c3-worker", "head": c3_head, "tier": "standard"}
        c3_ev = {"v": 1, "stage": 1, "task": "t1", "request": "req-c3-worker", "head": c3_head,
                 "event": "stage.completed", "evidenceRef": "plan"}
        c3_dig = continuation.canonical_payload_digest(c3_ev)
        c3_rid = f"result-{self.gid}-t1-req-c3-worker"
        group_store.atomic_write_json(group_store.receipts_dir(self.repo) / f"{c3_rid}.json", {
            "version": 1, "groupId": self.gid, "taskId": "t1", "receiptId": c3_rid,
            "request": "req-c3-worker", "workerThreadId": "W1", "payloadDigest": c3_dig, "event": c3_ev,
        })
        g_c3 = groups.find_group(self.repo, group_id=self.gid, strict=True)
        w_wake_c3 = transport.build_worker_wake(
            g_c3, task_id="t1", receipt_id=c3_rid, receipt_digest=c3_dig,
            wake_kind="result", request_id="req-c3-worker",
        )
        continuation.write_wake_ack(
            self.repo, group_id=self.gid, task_id="t1", receipt_id=c3_rid,
            receipt_digest=c3_dig, target_thread=g_c3["activeDispatcherThreadId"],
            epoch=g_c3["epoch"], client_request_id=w_wake_c3["clientRequestId"], via="host",
        )
        # Worker has ZERO live debt, while compute_task_drift reports unconsumed_result_receipt for Dispatcher!
        self.assertEqual(stop_debt.evaluate_role_debt(self.repo, w_bind), [])
        stale_w_drift = stop_guard._drift_marker_path(self.repo, self.gid, "worker-t1")
        group_store.atomic_write_json(stale_w_drift, {
            "version": 1, "groupId": self.gid, "role": "worker", "taskId": "t1", "threadId": "W1",
            "debts": [{"debtCode": "worker_wake_unacked"}],
        })
        td_c3 = drift.compute_task_drift(self.repo, g_c3, "t1", g_c3["tasks"]["t1"])
        td_c3_codes = [d["code"] for d in td_c3["drifts"]]
        self.assertIn("unconsumed_result_receipt", td_c3_codes)
        self.assertNotIn("stop_breaker_tripped", td_c3_codes)
        stale_w_drift.unlink()
        # Old Dispatcher D1 marker MUST NOT fire after rotation to D2 even when D2 has live outbox debt!
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g_d2:
            g_d2.setdefault("outbox", []).append({
                "outboxId": "ob-d2-live", "kind": "notification.deliver", "businessKey": "n:d2",
                "targetThreadId": "L1", "epoch": g_d2["epoch"], "ownerRole": "dispatcher",
                "deliveryClientRequestId": "cid-d2-live", "frozenPayload": {"kind": "milestone"},
                "acked": False, "createdAt": group_store.now_iso(),
            })
        stale_d1_drift = stop_guard._drift_marker_path(self.repo, self.gid, "dispatcher-D1")
        group_store.atomic_write_json(stale_d1_drift, {
            "version": 1, "groupId": self.gid, "role": "dispatcher", "threadId": "D1",
            "debts": [{"debtCode": "dispatcher_outbox_unacked", "debtKeys": ["outbox:ob-d1-old"]}],
        })
        g_d2_now = groups.find_group(self.repo, group_id=self.gid, strict=True)
        self.assertEqual(g_d2_now["activeDispatcherThreadId"], "D2")
        gd_d2 = drift.compute_group_drift(self.repo, g_d2_now)
        self.assertNotIn("stop_breaker_tripped_group", [d["code"] for d in gd_d2["groupDrifts"]])
        stale_d1_drift.unlink()
        # Cycle 2 Step-Back C3: SAME thread/role with a NEW debt instance of the SAME debtCode MUST NOT resurrect
        # an old discharged breaker marker (neither for dispatcher outbox nor for worker wake)!
        stale_d2_old_ob = stop_guard._drift_marker_path(self.repo, self.gid, "dispatcher-D2")
        group_store.atomic_write_json(stale_d2_old_ob, {
            "version": 1, "groupId": self.gid, "role": "dispatcher", "threadId": "D2",
            "debts": [{"debtCode": "dispatcher_outbox_unacked", "debtKeys": ["outbox:ob-d2-discharged"]}],
        })
        gd_d2_new = drift.compute_group_drift(self.repo, g_d2_now)
        self.assertNotIn("stop_breaker_tripped_group", [d["code"] for d in gd_d2_new["groupDrifts"]])
        stale_d2_old_ob.unlink()
        # Worker: old marker for discharged receipt A MUST NOT fire when new unacked receipt B exists!
        with flow_store.transaction(self.repo, self.scope, "t1", write=False) as f_c3_ro:
            cur_c3_run = (f_c3_ro or {}).get("run") or ""
        c3_rid_b = f"cont-{self.gid}-c3-receipt-b"
        c3_ev_b = {"v": 1, "stage": 1, "task": "t1", "request": "req-c3-worker", "head": c3_head,
                   "event": "blocked", "evidenceRef": "incident", "summary": "New receipt B"}
        group_store.atomic_write_json(group_store.receipts_dir(self.repo) / f"{c3_rid_b}.json", {
            "version": 1, "kind": "continuation", "groupId": self.gid, "taskId": "t1",
            "receiptId": c3_rid_b, "request": "req-c3-worker", "priorRequest": "req-c3-worker",
            "priorBoundRun": cur_c3_run, "priorReceipt": "", "workerThreadId": "W1",
            "payloadDigest": continuation.canonical_payload_digest(c3_ev_b), "event": c3_ev_b,
        })
        stale_w_old_rcpt = stop_guard._drift_marker_path(self.repo, self.gid, "worker-t1")
        group_store.atomic_write_json(stale_w_old_rcpt, {
            "version": 1, "groupId": self.gid, "role": "worker", "taskId": "t1", "threadId": "W1",
            "debts": [{"debtCode": "worker_wake_unacked", "debtKeys": [f"wake:{c3_rid}:1:D1:{c3_dig[:12]}"]}],
        })
        td_c3_b = drift.compute_task_drift(self.repo, g_d2_now, "t1", g_d2_now["tasks"]["t1"])
        td_c3_b_codes = [d["code"] for d in td_c3_b["drifts"]]
        self.assertIn("worker_wake_unacked", td_c3_b_codes)
        self.assertNotIn("stop_breaker_tripped", td_c3_b_codes)
        # C3 Step-Back: (1) Same receipt under ROTATED epoch 2 MUST NOT resurrect old epoch 1 wake marker!
        group_store.atomic_write_json(stale_w_old_rcpt, {
            "version": 1, "groupId": self.gid, "role": "worker", "taskId": "t1", "threadId": "W1",
            "debts": [{"debtCode": "worker_wake_unacked", "debtKeys": [f"wake:{c3_rid_b}:1:D1:000000000000"]}],
        })
        self.assertNotIn("stop_breaker_tripped", [d["code"] for d in drift.compute_task_drift(self.repo, g_d2_now, "t1", g_d2_now["tasks"]["t1"])["drifts"]])
        # (2) Legacy debtKey-less marker MUST stay audit-only (never resurrect)!
        group_store.atomic_write_json(stale_w_old_rcpt, {
            "version": 1, "groupId": self.gid, "role": "worker", "taskId": "t1", "threadId": "W1",
            "debts": [{"debtCode": "worker_wake_unacked"}],
        })
        self.assertNotIn("stop_breaker_tripped", [d["code"] for d in drift.compute_task_drift(self.repo, g_d2_now, "t1", g_d2_now["tasks"]["t1"])["drifts"]])
        stale_w_old_rcpt.unlink()

        # C2 + C3 Step-Back: Antigravity worker->cleanup rebind at invocationNum=1, cold transcript newest-first,
        # AND cleanup Stop breaker marker preserving commandId so drift.py surfaces stop_breaker_tripped!
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g_cln2:
            g_cln2["tasks"]["t1"]["cleanupIntent"] = {
                "commandId": "c-cln-rebind", "workerThreadId": "W1",
                "expectedWorktree": str(self.worker), "settled": False,
            }
        w_hdr_ag = stop_guard.format_worker_bind_header(self.repo, group_id=self.gid, task_id="t1", request_id="req-c3-worker")
        cln_hdr_ag = stop_guard.format_cleanup_bind_header(self.repo, group_id=self.gid, task_id="t1", command_id="c-cln-rebind")
        stop_guard.handle_prompt_bind(
            self.repo, harness="antigravity",
            payload={"sessionId": "ag-w-cln", "invocationNum": 0, "cwd": str(self.worker), "prompt": w_hdr_ag},
        )
        stop_guard.handle_prompt_bind(
            self.repo, harness="antigravity",
            payload={"sessionId": "ag-w-cln", "invocationNum": 1, "cwd": str(self.worker), "prompt": cln_hdr_ag},
        )
        sp_ag_cln, _ = stop_guard._session_paths(self.repo, "antigravity", "ag-w-cln")
        self.assertEqual(json.loads(sp_ag_cln.read_text()).get("commandId"), "c-cln-rebind")
        # 1st stop blocks with cleanup-receipt remedy; 2nd stop trips breaker persisting commandId -> drift shows stop_breaker_tripped!
        s1_cln = stop_guard.handle_stop(
            self.repo, harness="antigravity",
            payload={"sessionId": "ag-w-cln", "cwd": str(self.worker), "turnId": "T-cln-1"},
        )
        self.assertEqual(s1_cln.get("decision"), "continue")
        self.assertIn("cleanup-receipt", s1_cln.get("reason", ""))
        s2_cln = stop_guard.handle_stop(
            self.repo, harness="antigravity",
            payload={"sessionId": "ag-w-cln", "cwd": str(self.worker), "turnId": "T-cln-1"},
        )
        self.assertEqual(s2_cln, {})
        g_cln_now = groups.find_group(self.repo, group_id=self.gid, strict=True)
        td_cln = drift.compute_task_drift(self.repo, g_cln_now, "t1", g_cln_now["tasks"]["t1"])
        self.assertIn("stop_breaker_tripped", [d["code"] for d in td_cln["drifts"]])
        # Cold Stop transcript fallback with earlier worker bind + newer cleanup bind picks newest cleanup bind!
        cln_tp = self.tmp / "ag-cln-transcript.jsonl"
        cln_tp.write_text(
            "\n".join([
                json.dumps({"role": "user", "content": w_hdr_ag}),
                json.dumps({"role": "user", "content": cln_hdr_ag}),
            ]) + "\n",
            encoding="utf-8",
        )
        s_cold = stop_guard.handle_stop(
            self.repo, harness="antigravity",
            payload={"sessionId": "ag-w-cln-cold", "cwd": str(self.worker), "turnId": "T-cold",
                     "transcriptPath": str(cln_tp)},
        )
        self.assertEqual(s_cold.get("decision"), "continue")
        self.assertIn("cleanup-receipt", s_cold.get("reason", ""))
        # Cycle 2 R5 C2: unpersisted Stop receiving BOTH trusted threadId AND cleanup transcript enriches binding!
        s_trusted_cln = stop_guard.handle_stop(
            self.repo, harness="antigravity",
            payload={"sessionId": "ag-w-cln-trusted", "threadId": "W1", "cwd": str(self.worker),
                     "turnId": "T-tcln", "transcriptPath": str(cln_tp)},
        )
        self.assertEqual(s_trusted_cln.get("decision"), "continue")
        self.assertIn("cleanup-receipt", s_trusted_cln.get("reason", ""))
        # C6 Step-Back: rejected receipt MUST NOT discharge worker_milestone_unreported in stop_debt!
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g_cln_done:
            g_cln_done["tasks"]["t1"]["cleanupIntent"]["settled"] = True
        with flow_store.transaction(self.repo, self.scope, "t1", write=True) as f_rej_sd:
            f_rej_sd.setdefault("rejectedReceipts", []).append({
                "receiptId": c3_rid, "payloadDigest": c3_dig, "observedRunId": "R-REJ",
                "confirmCommandId": "c-rej-sd", "rejectedAt": group_store.now_iso(),
            })
            f_rej_sd.setdefault("rejectedReceipts", []).append({
                "receiptId": c3_rid_b, "payloadDigest": continuation.canonical_payload_digest(c3_ev_b),
                "observedRunId": "R-REJ", "confirmCommandId": "c-rej-sd2", "rejectedAt": group_store.now_iso(),
            })
        debts_rej = stop_debt.evaluate_role_debt(self.repo, w_bind)
        self.assertIn("worker_milestone_unreported", [d["debtCode"] for d in debts_rej])
        # Every debt returned by stop_debt MUST carry non-empty debtKeys!
        for d in debts_rej:
            self.assertTrue(d.get("debtKeys"), d)


if __name__ == "__main__":
    unittest.main()
