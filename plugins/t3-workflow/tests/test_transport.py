"""Phase C transport tests: D2(I-24), D11, D13(I-22), D15(I-33) & AC-3 full producer coverage."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "model-settings"))

from home_isolation import isolate_home
from communication import continuation, group_commands, group_outbox, group_store, groups, transport

FLOW = ROOT / "scripts" / "t3-flow.py"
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


def _run(cmd, cwd, *, env=None, ok=True):
    p = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)
    if ok and p.returncode != 0:
        raise AssertionError(f"cmd failed ({p.returncode}): {' '.join(map(str, cmd))}\nSTDOUT:{p.stdout}\nSTDERR:{p.stderr}")
    return p


class TransportSuiteTest(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        self.tmp = Path(tempfile.mkdtemp(prefix="yoyo-transport-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.acp_log = self.tmp / "acp_calls.jsonl"
        self.acp_bin = self.tmp / "acp-mcp-call"
        self.acp_bin.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "assert sys.argv[2] == '-', f'expected stdin dash, got {sys.argv}'\n"
            "payload = json.loads(sys.stdin.read())\n"
            f"with open({str(self.acp_log)!r}, 'a', encoding='utf-8') as fh:\n"
            "    fh.write(json.dumps({'tool': sys.argv[1], 'args': payload}) + '\\n')\n"
            "print('{\"ok\": true}')\n"
        )
        self.acp_bin.chmod(0o755)
        self.env = {
            **os.environ, "HOME": str(self.home),
            "T3_ACP_MCP_NODE": "node-test", "T3_ACP_MCP_CALL": str(self.acp_bin),
            "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@e.st",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@e.st",
        }
        self.env.pop("T3_FLOW_AUTO_DELIVER", None)
        _run(["git", "init", "-b", "main"], self.repo, env=self.env)
        (self.repo / "README.md").write_text("hi\n")
        _run(["git", "add", "."], self.repo, env=self.env)
        _run(["git", "commit", "-m", "init"], self.repo, env=self.env)
        self.base_sha = _run(["git", "rev-parse", "HEAD"], self.repo, env=self.env).stdout.strip()
        self.worker = self.tmp / "wt-t1"
        _run(["git", "worktree", "add", "-b", "feat/t1", str(self.worker), "main"], self.repo, env=self.env)
        self.caps_file = self._wjson("caps", CAPS)
        boot = groups.bootstrap(self.repo, target_ref="main", lead_thread="L1", project="proj-1")
        self.gid = boot["groupId"]
        self.scope = boot["groupScopeId"]
        groups.bind_dispatcher(self.repo, group_id=self.gid, dispatcher_thread="D1")

    def tearDown(self):
        transport._CLI_PROBE_CACHE.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _wjson(self, name, obj):
        p = self.tmp / f"{name}.json"
        p.write_text(json.dumps(obj))
        return p

    def _flow(self, cwd, *args, env=None, ok=True):
        return _run([sys.executable, "-B", str(FLOW), *args], cwd, env=env or self.env, ok=ok)

    def _read_acp_calls(self):
        if not self.acp_log.exists():
            return []
        return [json.loads(line) for line in self.acp_log.read_text().splitlines() if line.strip()]

    def test_legacy_pre_upgrade_coalesced_refresh_attributed_to_lead_stop_debt(self):
        """D2 -> I-24: pre-upgrade & post-upgrade coalesced dispatcher.refresh attributed to Lead."""
        # Simulate pre-upgrade threshold refresh (no ownerRole, commandId=None, no coalescedCommandIds)
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g:
            g["outbox"].append({
                "outboxId": "ob-legacy-ref", "kind": "dispatcher.refresh",
                "businessKey": f"dispatcher.refresh:{self.gid}:e1:s1",
                "targetThreadId": "D1", "epoch": 1, "refreshSeq": 1,
                "state": "pending", "freshContext": True,
                "deliveryClientRequestId": "crid-leg-1",
                "frozenPayload": {"kind": "dispatcher.refresh", "groupId": self.gid, "epoch": 1, "refreshSeq": 1, "reason": "threshold"},
                "commandId": None, "acked": False, "createdAt": group_store.now_iso(),
            })
            # Queued explicit Lead dispatcher.refresh command coalesced before upgrade
            g["commands"]["c-ref-leg"] = {
                "commandId": "c-ref-leg", "op": "dispatcher.refresh", "status": "queued",
                "authSource": "user-confirmed", "evidenceRef": "u:1", "digest": "d1",
                "createdAt": group_store.now_iso(),
            }
        g_live = groups.find_group(self.repo, group_id=self.gid, strict=True)
        lead_items = transport.select_deliverable_outbox(g_live, role="lead")
        disp_items = transport.select_deliverable_outbox(g_live, role="dispatcher")
        self.assertIn("ob-legacy-ref", [i["outboxId"] for i in lead_items])
        self.assertNotIn("ob-legacy-ref", [i["outboxId"] for i in disp_items])

        # Post-upgrade coalescing sets coalescedCommandIds & ownerRole="lead"
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g:
            g["outbox"] = []
            g["commands"] = {}
            t_item = group_outbox.enqueue_refresh_outbox(g, reason="threshold")
            self.assertEqual(t_item["ownerRole"], "dispatcher")
            c_item = group_outbox.enqueue_refresh_outbox(g, reason="explicit-command", command_id="c-ref-2")
            self.assertEqual(c_item["outboxId"], t_item["outboxId"])
            self.assertEqual(c_item["ownerRole"], "lead")
            self.assertIn("c-ref-2", c_item["coalescedCommandIds"])

    def test_kill_switch_precedence_and_bare_t3_cli_zero_external_calls(self):
        """D11 & D13 -> I-22: kill-switch precedence + bare t3 CLI without idempotency flags never invoked."""
        # 1. ACP works & acks outbox on --flush --role lead
        res = json.loads(self._flow(
            self.repo, "group", "pending-deliveries", "--group", self.gid, "--flush", "--role", "lead",
        ).stdout)
        self.assertEqual(res["delivery"]["deliveredCount"], 1)
        self.assertEqual(len(self._read_acp_calls()), 1)
        # Dispatched v2 dispatcher.init MUST include HMAC bind header!
        sent_msg = self._read_acp_calls()[0]["args"]["message"]
        self.assertIn(f"[t3-bind:dispatcher:{self.gid}:e1:", sent_msg)

        # 2. Submit a notification with --no-send -> ZERO new ACP calls, fallback_host_call returned!
        n_f = self._wjson("notif1", {
            "version": 1, "groupId": self.gid, "notificationId": "n-ks-1",
            "kind": "ack", "terminal": True, "epoch": 1, "summary": "Ack test",
        })
        out_ns = json.loads(self._flow(
            self.repo, "group", "notify", "--file", str(n_f), "--dispatcher", "D1", "--deliver", "--no-send",
        ).stdout)
        self.assertEqual(out_ns["delivery"]["fallbackCount"], 1)
        self.assertEqual(out_ns["delivery"]["fallback"][0]["reason"], "disabled_by_cli_no_send")
        self.assertEqual(len(self._read_acp_calls()), 1)

        # 3. T3_FLOW_AUTO_DELIVER=0 disables auto-deliver
        env_off = {**self.env, "T3_FLOW_AUTO_DELIVER": "0"}
        out_env = json.loads(self._flow(
            self.repo, "group", "pending-deliveries", "--group", self.gid, "--flush", "--role", "dispatcher",
            env=env_off,
        ).stdout)
        self.assertEqual(out_env["delivery"]["fallback"][0]["reason"], "disabled_by_env")
        self.assertEqual(len(self._read_acp_calls()), 1)

        # 4. User reporting.json autoDeliver=false disables auto-deliver
        cfg_dir = self.home / ".config" / "t3-workflow"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "reporting.json").write_text(json.dumps({"autoDeliver": False}))
        out_cfg = json.loads(self._flow(
            self.repo, "group", "pending-deliveries", "--group", self.gid, "--flush", "--role", "dispatcher",
        ).stdout)
        self.assertEqual(out_cfg["delivery"]["fallback"][0]["reason"], "disabled_by_user_config")
        (cfg_dir / "reporting.json").unlink()

        # 5. Bare t3 CLI lacking --client-request-id fails safe with ZERO send calls!
        bare_log = self.tmp / "bare_t3.log"
        bare_t3 = self.tmp / "t3"
        bare_t3.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "if '--help' in sys.argv:\n"
            "    print('usage: t3 thread send --thread-id ID --message MSG')\n"
            "    sys.exit(0)\n"
            f"open({str(bare_log)!r}, 'a').write('CALLED\\n')\n"
        )
        bare_t3.chmod(0o755)
        env_bare = {**self.env, "T3_FLOW_T3_CLI": str(bare_t3)}
        env_bare.pop("T3_ACP_MCP_NODE", None)
        env_bare.pop("T3_ACP_MCP_CALL", None)
        out_bare = json.loads(self._flow(
            self.repo, "group", "pending-deliveries", "--group", self.gid, "--flush", "--role", "dispatcher",
            env=env_bare,
        ).stdout)
        self.assertEqual(out_bare["delivery"]["fallback"][0]["reason"], "t3_cli_lacks_idempotent_flags")
        self.assertFalse(bare_log.exists())

    def test_stage1_lost_response_replay_after_silent_stage2_prepare_and_independent_wake_ack(self):
        """D15 -> I-33: Stage 1 replay after silent Stage 2 prepare & independent receipt wake key + ack-wake."""
        b1 = json.loads(_run([
            sys.executable, "-B", str(PANEL), "batch", "--repo", str(self.repo),
            "--thread", self.scope, "--task", "t1", "--id", "b1",
            "--roles", "HOST", "--group", self.gid, "--capabilities", str(self.caps_file),
        ], self.repo, env=self.env).stdout)
        launch = {
            "goal": "Feature", "dirty": "clean", "branch": "feat/t1",
            "workspace": {"type": "existing_worktree", "worktreePath": str(self.worker)},
            "meta": {
                "taskTitle": "T1", "baseRef": "main", "targetBranch": "main",
                "expectedBaseSha": self.base_sha, "completionEvidence": ["tests"],
                "workflowTier": "single-track", "tddExemptReason": "small",
                "publishAuthorized": False, "implementationAuthorized": True,
                "hasTrellis": False, "coordinatorThreadId": "D1", "modelConfig": b1["modelConfig"],
            },
        }
        cmd = {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-l1", "op": "task.launch", "taskId": "t1",
            "transportMode": "local-v2", "authSource": "user-confirmed", "evidenceRef": "u:1",
        }
        group_commands.submit(self.repo, cmd, payload=launch)
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D1", epoch=1, command_id="c-l1")
        p1 = json.loads(self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", "t1",
            "--project", "proj-1", "--stage", "1", "--tier", "ui-light",
            "--launch", str(self._wjson("l1", launch)), "--batch", "b1",
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1", "--command-id", "c-l1",
        ).stdout)
        req1 = p1["clientRequestId"]
        self._flow(
            self.repo, "bind", "--coordinator", self.scope, "--task", "t1",
            "--project", "proj-1", "--thread", "W1", "--run", "R1", "--worker", str(self.worker),
            "--request", req1, "--selection", str(self._wjson("sel1", b1["modelSelection"])),
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
        )
        init_meta = dict(launch["meta"], taskThreadId="W1")
        subprocess.run(["bash", str(WORKFLOW_SH), "init"], cwd=self.worker, env=self.env,
                       input=json.dumps({"taskMeta": init_meta}), text=True, check=True)
        # Commit planDocRef while in stage1-planning so Stage 1 passes check-stage-ready --for stage2
        (self.worker / "plan.md").write_text("# Plan\n")
        _run(["git", "add", "plan.md"], self.worker, env=self.env)
        _run(["git", "commit", "-m", "add plan"], self.worker, env=self.env)
        subprocess.run(["bash", str(WORKFLOW_SH), "patch", "--file",
                        str(self._wjson("p-s1", {"taskMeta": {"planDocRef": "plan.md"}}))],
                       cwd=self.worker, env=self.env, check=True)
        # Enqueue a pending v2 dispatcher.refresh to prove Worker wake is independent of refresh!
        with group_store.group_transaction(self.repo, "refs/heads/main", write=True) as g:
            group_outbox.enqueue_refresh_outbox(g, reason="threshold")

        r1_proc = self._flow(self.worker, "result", "--request", req1, "--thread", "W1", "--deliver")
        ev1 = json.loads(r1_proc.stdout)
        meta1 = json.loads([l for l in r1_proc.stderr.splitlines() if l.startswith("T3_FLOW_DELIVERY_JSON=")][0].split("=", 1)[1])
        self.assertEqual(meta1["delivery"]["status"], "delivered")
        self.assertTrue(meta1["delivery"]["clientRequestId"].startswith(f"wake-result-{self.gid}-"))
        self.assertTrue(continuation.has_valid_wake_ack(
            self.repo, self.gid, meta1["receiptId"], active_epoch=1, active_dispatcher="D1"
        ))

        # Dispatcher consumes Stage 1 AND immediately runs silent Stage 2 prepare (changing active command.request)
        self._flow(self.repo, "consume", "--coordinator", self.scope, "--task", "t1",
                   "--project", "proj-1", "--thread", "W1", "--run", "R1", "--channel", "message",
                   "--result", str(self._wjson("ev1", ev1)), "--status", "completed", "--idle",
                   "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1")
        b2 = json.loads(_run([
            sys.executable, "-B", str(PANEL), "batch", "--repo", str(self.repo),
            "--thread", self.scope, "--task", "t1", "--id", "b2",
            "--roles", "HOST", "--group", self.gid, "--capabilities", str(self.caps_file),
        ], self.repo, env=self.env).stdout)
        p2 = json.loads(self._flow(
            self.repo, "prepare", "--coordinator", self.scope, "--task", "t1",
            "--project", "proj-1", "--stage", "2", "--batch", "b2",
            "--selection", str(self._wjson("sel2", b2["modelSelection"])),
            "--group", self.gid, "--dispatcher-thread", "D1", "--epoch", "1",
        ).stdout)
        self.assertNotEqual(p2["clientRequestId"], req1)

        # Worker replays OLD Stage 1 request after lost response -> read-only frozen replay from history[]!
        r1_replay = self._flow(self.worker, "result", "--request", req1, "--thread", "W1", "--deliver")
        self.assertEqual(json.loads(r1_replay.stdout), ev1)
        meta_rep = json.loads([l for l in r1_replay.stderr.splitlines() if l.startswith("T3_FLOW_DELIVERY_JSON=")][0].split("=", 1)[1])
        self.assertTrue(meta_rep["replayed"])
        self.assertTrue(meta_rep["alreadyConsumed"])
        self.assertEqual(meta_rep["delivery"]["status"], "already_acked")

        # Test manual `group ack-wake` CLI for rotated epoch 2 (canonical tuple validated against live group!)
        groups.bind_dispatcher(
            self.repo, group_id=self.gid, dispatcher_thread="D2",
            rotate=True, old_dispatcher_dead_evidence="D1 closed",
        )
        g_e2 = groups.find_group(self.repo, group_id=self.gid, strict=True)
        w_e2 = transport.build_worker_wake(
            g_e2, task_id="t1", receipt_id=meta1["receiptId"], receipt_digest=meta1["payloadDigest"],
            wake_kind="result", request_id=req1,
        )
        ack_out = json.loads(self._flow(
            self.repo, "group", "ack-wake", "--group", self.gid, "--task", "t1",
            "--receipt-id", meta1["receiptId"], "--receipt-digest", meta1["payloadDigest"],
            "--target-thread", "D2", "--epoch", "2",
            "--client-request-id", w_e2["clientRequestId"], "--via", "host",
        ).stdout)
        self.assertTrue(ack_out["acked"])
        self.assertFalse(ack_out["idempotent"])

    def test_c2_c7_c16_c17_c21_transport_regressions(self):
        """C2 (acp-node runtime), C7 (submit stdin --no-send), C16 (wakeAck digest/task), C17 (abs ackCommand), C21 (Timeout/OSError fallback)."""
        # C2: real macOS/Linux T3_ACP_MCP_NODE + T3_ACP_MCP_ENTRYPOINT with ELECTRON_RUN_AS_NODE=1 and NO T3_ACP_MCP_CALL!
        node_log = self.tmp / "acp_node.jsonl"
        fake_node = self.tmp / "fake-node"
        fake_node.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            f"with open({str(node_log)!r}, 'a', encoding='utf-8') as fh:\n"
            "    fh.write(json.dumps({'argv': sys.argv[1:], 'electron': os.environ.get('ELECTRON_RUN_AS_NODE')}) + '\\n')\n"
            "print('{\"ok\": true}')\n"
        )
        fake_node.chmod(0o755)
        env_node = {**self.env, "T3_ACP_MCP_NODE": str(fake_node), "T3_ACP_MCP_ENTRYPOINT": "/fake/cli.mjs"}
        env_node.pop("T3_ACP_MCP_CALL", None)
        res_node = json.loads(self._flow(
            self.repo, "group", "pending-deliveries", "--group", self.gid, "--flush", "--role", "lead",
            env=env_node,
        ).stdout)
        self.assertEqual(res_node["delivery"]["deliveredCount"], 1)
        node_calls = [json.loads(l) for l in node_log.read_text().splitlines() if l.strip()]
        self.assertEqual(len(node_calls), 1)
        self.assertEqual(node_calls[0]["electron"], "1")
        self.assertEqual(node_calls[0]["argv"][:3], ["/fake/cli.mjs", "acp-mcp-call", "t3_thread_send"])

        # C7 & C17: `group submit --file - --no-send` reads stdin ONCE and emits absolute t3-flow.py ackCommand!
        cmd_stdin = {
            "version": 1, "groupId": self.gid, "targetRef": "refs/heads/main",
            "commandId": "c-stdin-1", "op": "dispatcher.refresh", "freshContext": True,
            "authSource": "user-confirmed", "evidenceRef": "u:stdin",
        }
        p_stdin = subprocess.run(
            [sys.executable, "-B", str(FLOW), "group", "submit", "--file", "-", "--lead", "L1", "--no-send"],
            cwd=self.repo, env=self.env, input=json.dumps(cmd_stdin), text=True, capture_output=True,
        )
        self.assertEqual(p_stdin.returncode, 0, p_stdin.stderr)
        sub_out = json.loads(p_stdin.stdout)
        self.assertEqual(sub_out["delivery"]["fallbackCount"], 1)
        self.assertIn(str(FLOW.resolve()), sub_out["delivery"]["fallback"][0]["ackCommand"])

        # C21: OSError/TimeoutExpired in send_via_transport degrades cleanly to fallback_host_call instead of raising!
        ok_os, reason_os = transport.send_via_transport(
            {"available": True, "kind": "acp-node", "node": str(self.tmp / "missing-node"), "entrypoint": ""},
            {"threadId": "D1", "mode": "queue", "clientRequestId": "c1", "message": "hi"},
        )
        self.assertFalse(ok_os)
        self.assertIn("transport_error:", reason_os)

        # C16: manual `group ack-wake` rejects wrong digest, wrong clientRequestId, wrong targetThread, wrong epoch;
        # canonical ack succeeds, and verified auto-delivery repairs any stale/mismatched same-epoch ack!
        rdir = group_store.ensure_private_dir(group_store.receipts_dir(self.repo), create=True)
        cln_rid = f"cleanup-{self.gid}-c-cln-1"
        cln_path = rdir / f"{cln_rid}.json"
        cln_v1 = {"version": 1, "groupId": self.gid, "commandId": "c-cln-1", "taskId": "t1", "status": "ok"}
        group_store.atomic_write_json(cln_path, cln_v1)
        dig1 = continuation.canonical_payload_digest(cln_v1)
        g_cur = groups.find_group(self.repo, group_id=self.gid, strict=True)
        canon1 = transport.canonical_wake_tuple(
            g_cur, task_id="t1", receipt_id=cln_rid, receipt_data=cln_v1, is_cleanup=True,
        )
        # Wrong digest rejected
        self.assertNotEqual(self._flow(
            self.repo, "group", "ack-wake", "--group", self.gid, "--task", "t1",
            "--receipt-id", cln_rid, "--receipt-digest", "0" * 64,
            "--target-thread", "D1", "--epoch", "1", "--client-request-id", canon1["clientRequestId"], "--via", "host",
            ok=False,
        ).returncode, 0)
        # Wrong clientRequestId rejected
        self.assertNotEqual(self._flow(
            self.repo, "group", "ack-wake", "--group", self.gid, "--task", "t1",
            "--receipt-id", cln_rid, "--receipt-digest", dig1,
            "--target-thread", "D1", "--epoch", "1", "--client-request-id", "wrong-crid", "--via", "host",
            ok=False,
        ).returncode, 0)
        # Wrong target-thread rejected
        self.assertNotEqual(self._flow(
            self.repo, "group", "ack-wake", "--group", self.gid, "--task", "t1",
            "--receipt-id", cln_rid, "--receipt-digest", dig1,
            "--target-thread", "D-WRONG", "--epoch", "1", "--client-request-id", canon1["clientRequestId"], "--via", "host",
            ok=False,
        ).returncode, 0)
        # Wrong epoch rejected
        self.assertNotEqual(self._flow(
            self.repo, "group", "ack-wake", "--group", self.gid, "--task", "t1",
            "--receipt-id", cln_rid, "--receipt-digest", dig1,
            "--target-thread", "D1", "--epoch", "99", "--client-request-id", canon1["clientRequestId"], "--via", "host",
            ok=False,
        ).returncode, 0)
        # Valid canonical tuple accepted!
        self._flow(
            self.repo, "group", "ack-wake", "--group", self.gid, "--task", "t1",
            "--receipt-id", cln_rid, "--receipt-digest", dig1,
            "--target-thread", "D1", "--epoch", "1", "--client-request-id", canon1["clientRequestId"], "--via", "host",
        )
        self.assertTrue(continuation.has_valid_wake_ack(
            self.repo, self.gid, cln_rid, active_epoch=1, active_dispatcher="D1",
            receipt_digest=dig1, task_id="t1", client_request_id=canon1["clientRequestId"],
        ))
        self.assertFalse(continuation.has_valid_wake_ack(
            self.repo, self.gid, cln_rid, active_epoch=1, active_dispatcher="D1",
            receipt_digest="f" * 64, task_id="t1",
        ))
        self.assertFalse(continuation.has_valid_wake_ack(
            self.repo, self.gid, cln_rid, active_epoch=1, active_dispatcher="D1",
            receipt_digest=dig1, task_id="other-task",
        ))
        # Updated cleanup receipt in SAME epoch gets fresh clientRequestId and updates wakeAck cleanly!
        cln_v2 = {"version": 1, "groupId": self.gid, "commandId": "c-cln-1", "taskId": "t1", "status": "ok", "cleaned": True}
        group_store.atomic_write_json(cln_path, cln_v2)
        dig2 = continuation.canonical_payload_digest(cln_v2)
        deliv2 = transport.deliver_worker_wake(
            self.repo, group_id=self.gid, task_id="t1", receipt_id=cln_rid,
            receipt_digest=dig2, wake_kind="cleanup", command_id="c-cln-1",
            sender=lambda _args: (True, "mock"),
        )
        self.assertEqual(deliv2["status"], "delivered")
        self.assertIn(dig2[:12], deliv2["clientRequestId"])
        self.assertTrue(continuation.has_valid_wake_ack(
            self.repo, self.gid, cln_rid, active_epoch=1, active_dispatcher="D1",
            receipt_digest=dig2, task_id="t1", client_request_id=deliv2["clientRequestId"],
        ))
        # C16 (Round 3): `groups.wake(kind="cleanup")` returns the EXACT canonical clientRequestId/receiptDigest
        # that passes `group ack-wake` and satisfies Stop debt!
        w_cln = groups.wake(self.repo, group_id=self.gid, kind="cleanup", command_id="c-cln-1")
        self.assertEqual(w_cln["clientRequestId"], deliv2["clientRequestId"])
        self.assertEqual(w_cln["receiptDigest"], dig2)
        self.assertEqual(w_cln["receiptId"], cln_rid)
        ack_from_wake = json.loads(self._flow(
            self.repo, "group", "ack-wake", "--group", self.gid, "--task", "t1",
            "--receipt-id", w_cln["receiptId"], "--receipt-digest", w_cln["receiptDigest"],
            "--target-thread", w_cln["threadId"], "--epoch", str(w_cln["epoch"]),
            "--client-request-id", w_cln["clientRequestId"], "--via", "host",
        ).stdout)
        self.assertTrue(ack_from_wake["acked"])

        # C16 (Step-Back): late stale cleanup ack (v1 digest) MUST NOT overwrite current v2 ack!
        continuation.write_wake_ack(
            self.repo, group_id=self.gid, task_id="t1", receipt_id=cln_rid,
            receipt_digest=dig1, target_thread="D1", epoch=1,
            client_request_id=canon1["clientRequestId"], via="auto",
            allow_digest_update=True, allow_same_epoch_repair=True,
        )
        self.assertTrue(continuation.has_valid_wake_ack(
            self.repo, self.gid, cln_rid, active_epoch=1, active_dispatcher="D1",
            receipt_digest=dig2, task_id="t1", client_request_id=deliv2["clientRequestId"],
        ))

        # C16 (Step-Back): pre-sidecar vs post-sidecar groups.wake produce DISTINCT clientRequestIds (zero collision)!
        w_pre_res = groups.wake(self.repo, group_id=self.gid, kind="result", task_id="t-pre", request_id="req-pre")
        self.assertTrue(w_pre_res["clientRequestId"].startswith("wake-legacy-result-"))
        w_pre_cln = groups.wake(self.repo, group_id=self.gid, kind="cleanup", command_id="c-pre-none")
        self.assertTrue(w_pre_cln["clientRequestId"].startswith("wake-legacy-cleanup-"))

        # C16 (Step-Back): `t3-flow.py result --receipt-id` dispatches strictly by DISK receipt kind
        # (even if caller omits `--pr-published` or passes mismatched `--human-direct`)!
        pub_rid = f"pub-{self.gid}-demo-replay"
        pub_rec = {
            "version": 1, "kind": "pr.published", "groupId": self.gid, "taskId": "t1",
            "request": "req-pub-replay", "stage": 3, "head": "a" * 40,
            "prUrl": "https://github.com/example/repo/pull/999",
            "branch": "feat/t1", "targetBranch": "main",
            "receiptId": pub_rid,
            "payloadDigest": continuation.canonical_payload_digest({"prUrl": "https://github.com/example/repo/pull/999", "head": "a" * 40}),
            "stdoutPayload": {
                "kind": "pr.published", "groupId": self.gid, "taskId": "t1",
                "prUrl": "https://github.com/example/repo/pull/999", "head": "a" * 40, "receiptId": pub_rid,
            },
        }
        group_store.atomic_write_json(rdir / f"{pub_rid}.json", pub_rec)
        resolved_pub = transport.resolve_receipt_wake(
            self.repo, groups.find_group(self.repo, group_id=self.gid, strict=True), pub_rid, expected_task_id="t1",
        )
        self.assertEqual(resolved_pub["wakeKind"], "publication")
        self.assertTrue(resolved_pub["wakeObj"]["clientRequestId"].startswith("wake-pub-"))
        # deliver_worker_wake called with WRONG wake_kind="result" still derives "publication" from disk!
        deliv_pub = transport.deliver_worker_wake(
            self.repo, group_id=self.gid, task_id="t1", receipt_id=pub_rid,
            receipt_digest="0" * 64, wake_kind="result", sender=lambda _a: (True, "mock"),
        )
        self.assertEqual(deliv_pub["status"], "delivered")
        self.assertTrue(deliv_pub["clientRequestId"].startswith("wake-pub-"))


if __name__ == "__main__":
    unittest.main()
