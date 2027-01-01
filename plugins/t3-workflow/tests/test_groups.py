"""Comprehensive invariant & recurring guard-test suite for Project Groups (I-1..I-17)."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "model-settings"))

from home_isolation import isolate_home
from communication import group_commands, groups, state, store
from communication.contracts import decode, digest, encode, validate
from settings import Settings

FLOW = ROOT / "scripts/t3-flow.py"
PANEL = ROOT / "model-settings/panel.py"
AUTO_STATE = ROOT / "scripts/t3-autonomous-state.sh"
WF_STATE = ROOT / "scripts/t3-workflow-state.sh"

CAPS = {
    "inheritedProviderInstanceId": "antigravity",
    "providers": [
        {
            "providerInstanceId": "antigravity",
            "canRunChildTask": True,
            "canRunCrossProviderChildTask": True,
            "access": "subscribed",
            "models": [
                {"id": "gemini-4-neon", "version": "gemini-4-neon", "access": "subscribed",
                 "options": [{"id": "thought_level", "values": ["low", "medium", "high"], "default": "high"}]},
                {"id": "gemini-4-hydrogen", "version": "gemini-4-hydrogen", "access": "subscribed",
                 "options": [{"id": "thought_level", "values": ["low", "medium", "high"], "default": "high"}]},
            ],
        },
        {
            "providerInstanceId": "codex",
            "canRunChildTask": True,
            "canRunCrossProviderChildTask": True,
            "access": "subscribed",
            "models": [
                {"id": "gpt-6.2-sol", "version": "gpt-6.2-sol", "access": "subscribed",
                 "options": [{"id": "reasoningEffort", "values": ["medium", "high"], "default": "high"}]},
            ],
        },
        {
            "providerInstanceId": "claudeAgent",
            "canRunChildTask": True,
            "canRunCrossProviderChildTask": True,
            "access": "subscribed",
            "models": [
                {"id": "claude-opus-5-5", "version": "claude-opus-5-5", "access": "subscribed",
                 "options": [{"id": "effort", "values": ["medium", "high"], "default": "high"}]},
            ],
        },
    ],
}


def run_cmd(cmd, cwd, env=None, ok=True):
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=30)
    if ok and proc.returncode != 0:
        raise AssertionError(f"cmd failed ({proc.returncode}): {' '.join(map(str, cmd))}\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
    return proc


class ProjectGroupInvariantsTest(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.orig_home = os.environ.get("HOME")
        self.orig_auto = os.environ.get("T3_AUTONOMOUS_STATE_DIR")
        os.environ["HOME"] = str(self.home)
        os.environ["T3_AUTONOMOUS_STATE_DIR"] = str(self.home / ".config/t3-workflow/autonomous")
        self.addCleanup(self._restore_env)

        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self._git(self.repo, "init", "-q", "-b", "main", ".")
        self._git(self.repo, "config", "user.email", "test@example.invalid")
        self._git(self.repo, "config", "user.name", "Test")
        (self.repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        self._git(self.repo, "add", ".")
        self._git(self.repo, "commit", "-qm", "base")
        self.base_sha = self._git(self.repo, "rev-parse", "HEAD")
        self._git(self.repo, "branch", "release/b")
        self.caps_file = self.tmp / "caps.json"
        self.caps_file.write_text(json.dumps(CAPS), encoding="utf-8")

    def _restore_env(self):
        if self.orig_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.orig_home
        if self.orig_auto is None:
            os.environ.pop("T3_AUTONOMOUS_STATE_DIR", None)
        else:
            os.environ["T3_AUTONOMOUS_STATE_DIR"] = self.orig_auto

    def _git(self, cwd, *args):
        return run_cmd(["git", *args], cwd, env=self.env).stdout.strip()

    def _flow(self, cwd, *args, ok=True):
        proc = run_cmd([sys.executable, "-B", str(FLOW), *args], cwd, env=self.env, ok=ok)
        if not ok:
            return proc
        return json.loads(proc.stdout)

    def _panel_batch(self, thread, task, batch_id, roles, *, group=None, workflow=None, extra=()):
        cmd = [sys.executable, "-B", str(PANEL), "batch", "--repo", str(self.repo),
               "--id", batch_id, "--roles", roles, "--capabilities", str(self.caps_file)]
        if workflow:
            cmd += ["--workflow", str(workflow)]
        else:
            cmd += ["--thread", thread, "--task", task]
        if group:
            cmd += ["--group", group]
        cmd += list(extra)
        return json.loads(run_cmd(cmd, self.repo, env=self.env).stdout)

    def _setup_group(self, target="main", lead="lead-1", dispatcher="disp-1"):
        boot = groups.bootstrap(self.repo, target_ref=target, lead_thread=lead,
                                project="proj-1", lead_link=f"https://t3/{lead}")
        bound = groups.bind_dispatcher(self.repo, group_id=boot["groupId"],
                                       dispatcher_thread=dispatcher, dispatcher_link=f"https://t3/{dispatcher}")
        return boot, bound

    # ---- I-1 / I-14 / D16 ----
    def test_i1_i14_bidirectional_uniqueness_lock_order_and_corrupt_fail_closed(self):
        b1, _ = self._setup_group(target="main", lead="W1", dispatcher="D1")
        # No registry.json exists; groups/<refDigest>.json is the sole authoritative file.
        self.assertFalse((groups.groups_root(self.repo) / "registry.json").exists())
        self.assertTrue(groups.group_path(self.repo, "main").is_file())
        # Same lead W1 cannot bind a second active group on release/b
        with self.assertRaises(ValueError):
            groups.bootstrap(self.repo, target_ref="release/b", lead_thread="W1", project="proj-1")
        # Different lead W2 cannot silently overwrite W1 without --takeover
        with self.assertRaises(ValueError):
            groups.bootstrap(self.repo, target_ref="main", lead_thread="W2", project="proj-1")
        # Explicit takeover preserves immutable groupId and groupScopeId
        taken = groups.bootstrap(self.repo, target_ref="main", lead_thread="W2", project="proj-1", takeover=True)
        self.assertEqual(taken["action"], "taken_over")
        self.assertEqual(taken["groupId"], b1["groupId"])
        self.assertEqual(taken["groupScopeId"], b1["groupScopeId"])
        # Now W1 is free to bootstrap release/b with an independent groupScopeId
        b2 = groups.bootstrap(self.repo, target_ref="release/b", lead_thread="W1", project="proj-1")
        self.assertNotEqual(b2["groupScopeId"], b1["groupScopeId"])
        # Board read-only lookups immediately see both groups
        self.assertEqual(groups.board(self.repo, lead_thread="W2")["group"]["groupId"], b1["groupId"])
        self.assertEqual(groups.board(self.repo, lead_thread="W1")["group"]["groupId"], b2["groupId"])
        # Runtime global lock order guard: task -> group inversion MUST fail closed
        with store.transaction(self.repo, "legacy-coord", "t-lock", write=True):
            with self.assertRaisesRegex(ValueError, "lock order violation"):
                with groups.group_transaction(self.repo, "main", write=False):
                    pass
        # Full strict global lock hierarchy including rank-6 leaves -> rank-7 standard_evidence
        chain = [
            "workflow_state", "project_enable", "autonomous_session", "repo_groups",
            "group", "task", "standing_rules", "continuation_receipt", "standard_evidence",
        ]
        from contextlib import ExitStack
        with ExitStack() as stack:
            for kind in chain:
                stack.enter_context(groups.lock_rank_guard(kind))
        # Reverse standard_evidence -> continuation_receipt (or any lower/equal rank) MUST fail closed
        with groups.lock_rank_guard("standard_evidence"):
            for forbidden in list(groups.LOCK_RANKS):
                with self.subTest(held="standard_evidence", inner=forbidden):
                    with self.assertRaisesRegex(ValueError, f"cannot acquire {forbidden} while holding standard_evidence"):
                        with groups.lock_rank_guard(forbidden):
                            pass
        # All sibling rank-6 leaves remain mutually non-nestable
        rank6 = [k for k, r in groups.LOCK_RANKS.items() if r == 6]
        for outer in rank6:
            with groups.lock_rank_guard(outer):
                for inner in rank6:
                    with self.subTest(outer=outer, inner=inner):
                        with self.assertRaisesRegex(ValueError, f"cannot acquire {inner} while holding {outer}"):
                            with groups.lock_rank_guard(inner):
                                pass
        # Corrupt group file fails closed on read-only board scan
        corrupt = groups.groups_dir(self.repo) / "0000corrupt.json"
        corrupt.write_text("{broken json", encoding="utf-8")
        os.chmod(corrupt, 0o600)
        with self.assertRaisesRegex(ValueError, "corrupt project group file"):
            groups.board(self.repo, target_ref="main")

    # ---- I-2 / D8: W1 creates A -> W2 takes over A -> W1 creates B ----
    def test_i2_d8_immutable_group_scope_zero_collision_after_takeover(self):
        # W1 sets unbound thread preference BEFORE creating group A
        s_w1 = Settings(self.repo, "W1")
        with s_w1.locked():
            d = s_w1.load()
            d["threads"][s_w1.keys["thread"]] = {
                "HOST": {"provider": "codex", "model": "gpt-6.2-sol", "effort": "high", "effortKey": "reasoningEffort"}
            }
            s_w1.write(d)
        # W1 creates group A -> inherits W1's unbound thread pref once into groupScopeId A
        a = groups.bootstrap(self.repo, target_ref="main", lead_thread="W1", project="proj-1")
        self.assertTrue(a["inheritedThreadPrefs"])
        # W2 takes over A -> keeps groupScopeId A and A's overrides
        groups.bootstrap(self.repo, target_ref="main", lead_thread="W2", project="proj-1", takeover=True)
        # W1 creates group B -> distinct groupScopeId B
        b = groups.bootstrap(self.repo, target_ref="release/b", lead_thread="W1", project="proj-1")
        self.assertNotEqual(a["groupScopeId"], b["groupScopeId"])
        # Save distinct thread & same-named task preferences in A vs B
        sa_task = Settings(self.repo, a["groupScopeId"], "same-task")
        sb_task = Settings(self.repo, b["groupScopeId"], "same-task")
        self.assertNotEqual(sa_task.keys["thread"], sb_task.keys["thread"])
        self.assertNotEqual(sa_task.keys["task"], sb_task.keys["task"])
        with sa_task.locked():
            d = sa_task.load()
            d["tasks"][sa_task.keys["task"]] = {
                "DISPATCHER": {"provider": "claudeAgent", "model": "claude-opus-5-5", "effort": "high", "effortKey": "effort"}
            }
            d["tasks"][sb_task.keys["task"]] = {
                "DISPATCHER": {"provider": "codex", "model": "gpt-6.2-sol", "effort": "medium", "effortKey": "reasoningEffort"}
            }
            s_w1.write(d)
        self.assertEqual(sa_task.overrides()["HOST"]["model"], "gpt-6.2-sol")
        self.assertEqual(sa_task.overrides()["DISPATCHER"]["model"], "claude-opus-5-5")
        self.assertEqual(sb_task.overrides()["DISPATCHER"]["model"], "gpt-6.2-sol")

    # ---- I-2 / I-3 / I-10 / D2 / D9: Full grouped v2 flow, dual-track fence, rotation & v1 isolation ----
    def test_i2_i3_i10_d2_d9_grouped_v2_dual_track_rotation_and_v1_fail_closed(self):
        boot, _ = self._setup_group(target="main", lead="W1", dispatcher="D1")
        gid, scope = boot["groupId"], boot["groupScopeId"]
        # Worker worktree
        wt = self.tmp / "wt-task-1"
        self._git(self.repo, "worktree", "add", "-q", "-b", "feat/task-1", str(wt), "main")

        # Resolve HOST batch with --group
        b1 = self._panel_batch(scope, "task-1", "batch-1", "HOST", group=gid)
        self.assertEqual(b1["modelConfig"]["_routing"]["groupId"], gid)
        self.assertEqual(b1["modelConfig"]["_routing"]["thread"], scope)

        brief = {
            "goal": "Implement feature 1", "branch": "feat/task-1", "dirty": "clean",
            "workspace": {"type": "existing_worktree", "worktreePath": str(wt)},
            "meta": {
                "taskTitle": "Task 1", "targetBranch": "main", "baseRef": "main",
                "expectedBaseSha": self.base_sha, "hasTrellis": False,
                "workflowTier": "single-track", "tddExemptReason": "focused test fixture",
                "implementationAuthorized": True, "publishAuthorized": False,
                "coordinatorThreadId": "D1", "completionEvidence": ["unit tests pass"],
                "planDocRef": "plan.md",
            },
        }
        brief_file = self.tmp / "brief1.json"
        brief_file.write_text(json.dumps(brief), encoding="utf-8")

        # Submit task.launch command bound to frozen brief payload (C4)
        cmd_launch = {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-launch-1", "op": "task.launch", "authSource": "user-confirmed",
            "evidenceRef": "chat:confirm-1", "taskId": "task-1", "transportMode": "local-v2",
        }
        group_commands.submit(self.repo, cmd_launch, payload=brief)
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-launch-1")

        # Tampered brief (different goal) MUST be rejected by fence (C4)
        tampered_file = self.tmp / "brief1-tampered.json"
        tampered_file.write_text(json.dumps({**brief, "goal": "TAMPERED"}), encoding="utf-8")
        p_tamp = self._flow(self.repo, "prepare", "--coordinator", scope, "--task", "task-1",
                            "--project", "proj-1", "--stage", "1", "--tier", "standard",
                            "--launch", str(tampered_file), "--batch", "batch-1",
                            "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1",
                            "--command-id", "cmd-launch-1", ok=False)
        self.assertNotEqual(p_tamp.returncode, 0)

        # Trying to launch WITHOUT --group on a branch with an active group MUST fail closed (I-10)
        p_fail = self._flow(self.repo, "prepare", "--coordinator", scope, "--task", "task-1",
                            "--project", "proj-1", "--stage", "1", "--tier", "standard",
                            "--launch", str(brief_file), "--batch", "batch-1", ok=False)
        self.assertNotEqual(p_fail.returncode, 0)

        # Command-driven Stage 1 prepare succeeds with --group, --dispatcher-thread, --epoch, --command-id
        payload1 = self._flow(self.repo, "prepare", "--coordinator", scope, "--task", "task-1",
                              "--project", "proj-1", "--stage", "1", "--tier", "standard",
                              "--launch", str(brief_file), "--batch", "batch-1",
                              "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1",
                              "--command-id", "cmd-launch-1")
        req1 = payload1["clientRequestId"]
        # Retry before bind preserves exact payload digest (D2)
        payload1_retry = self._flow(self.repo, "prepare", "--coordinator", scope, "--task", "task-1",
                                    "--project", "proj-1", "--stage", "1", "--tier", "standard",
                                    "--launch", str(brief_file), "--batch", "batch-1",
                                    "--retry", req1,
                                    "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1")
        self.assertEqual(digest(payload1), digest(payload1_retry))

        # Verify stored record is version: 2 (frozen baseline v1 CLI rejects version != 1, I-3)
        flow_dir = state.common(self.repo) / "t3-flow-v1"
        rec_path = flow_dir / (digest([scope, "task-1"]) + ".json")
        before_bytes = rec_path.read_bytes()
        rec_v2 = decode(before_bytes)
        self.assertEqual(rec_v2["version"], 2)
        self.assertEqual(rec_v2["groupId"], gid)
        self.assertEqual(rec_v2["writerRole"], "dispatcher")
        # Simulate frozen v1 reader check -> fails closed without mutating bytes
        self.assertNotEqual(rec_v2["version"], 1)
        self.assertEqual(rec_path.read_bytes(), before_bytes)

        # Stage 1 unbound initial bind (event track, NO --command-id required!)
        sel_file = self.tmp / "sel.json"
        sel_file.write_text(json.dumps(b1["modelSelection"]), encoding="utf-8")
        self._flow(self.repo, "bind", "--coordinator", scope, "--task", "task-1",
                   "--project", "proj-1", "--request", req1, "--thread", "worker-1",
                   "--run", "run-1", "--worker", str(wt), "--selection", str(sel_file),
                   "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1")
        # Idempotent bind replay passes; conflicting run rejected (D9)
        self._flow(self.repo, "bind", "--coordinator", scope, "--task", "task-1",
                   "--project", "proj-1", "--request", req1, "--thread", "worker-1",
                   "--run", "run-1", "--worker", str(wt), "--selection", str(sel_file),
                   "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1")
        p_conf = self._flow(self.repo, "bind", "--coordinator", scope, "--task", "task-1",
                            "--project", "proj-1", "--request", req1, "--thread", "worker-1",
                            "--run", "run-CONFLICT", "--worker", str(wt), "--selection", str(sel_file),
                            "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1", ok=False)
        self.assertNotEqual(p_conf.returncode, 0)

        # Initialize worker state in wt & complete Stage 1
        (wt / "plan.md").write_text("# Plan\n", encoding="utf-8")
        self._git(wt, "add", "plan.md")
        self._git(wt, "commit", "-qm", "chore: plan")
        plan_sha = self._git(wt, "rev-parse", "HEAD")
        init_meta = dict(brief["meta"], taskThreadId="worker-1", modelConfig=b1["modelConfig"],
                         planCommitSha=plan_sha)
        init_file = self.tmp / "wf-init.json"
        init_file.write_text(json.dumps({"stage": "stage1-planning", "taskMeta": init_meta}), encoding="utf-8")
        run_cmd(["bash", str(WF_STATE), "init", "--file", str(init_file)], wt, env=self.env)

        # Rotate Dispatcher D1 -> D2 WHILE worker-1 is still running (D2!)
        rot = groups.bind_dispatcher(self.repo, group_id=gid, dispatcher_thread="D2",
                                     rotate=True, old_dispatcher_dead_evidence="D1 terminated")
        self.assertEqual(rot["epoch"], 2)
        # New Dispatcher D2 completes startup scan while worker-1 still running
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D2", epoch=2)
        # Old retired Dispatcher D1 is now rejected fail-closed!
        p_old = self._flow(self.repo, "consume", "--coordinator", scope, "--task", "task-1",
                           "--project", "proj-1", "--thread", "worker-1", "--run", "run-1",
                           "--channel", "message", "--result", str(init_file), "--status", "completed", "--idle",
                           "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1", ok=False)
        self.assertNotEqual(p_old.returncode, 0)

        # Late-completing worker calls t3-flow.py result -> publishes result sidecar + resolves live D2 via group wake!
        ev1 = self._flow(wt, "result", "--request", req1, "--thread", "worker-1")
        validate("event", ev1)
        sidecar = group_commands.read_result_sidecar(self.repo, group_id=gid, task_id="task-1", request_id=req1)
        self.assertEqual(sidecar["event"], ev1)
        wake_args = groups.wake(self.repo, group_id=gid, task_id="task-1", request_id=req1)
        self.assertEqual(wake_args["threadId"], "D2")
        self.assertEqual(wake_args["epoch"], 2)

        # Active Dispatcher D2 consumes Stage 1 result once (NO Main-Window command needed!)
        ev1_file = self.tmp / "ev1.json"
        ev1_file.write_text(json.dumps(ev1), encoding="utf-8")
        res_c1 = self._flow(self.repo, "consume", "--coordinator", scope, "--task", "task-1",
                            "--project", "proj-1", "--thread", "worker-1", "--run", "run-1",
                            "--channel", "message", "--result", str(ev1_file), "--status", "completed", "--idle",
                            "--group", gid, "--dispatcher-thread", "D2", "--epoch", "2")
        self.assertEqual(res_c1["action"], "ready")

        # Silent authorized Stage 2 prepare via --workflow (propagates groupId automatically, NO --command-id!)
        wf_path_out = run_cmd(["bash", str(WF_STATE), "path"], wt, env=self.env).stdout
        wf_file = [ln.split("=", 1)[1] for ln in wf_path_out.splitlines() if ln.startswith("STATE_FILE=")][0]
        b2 = self._panel_batch(scope, "task-1", "batch-2", "HOST", workflow=wf_file)
        self.assertEqual(b2["modelConfig"]["_routing"]["groupId"], gid)
        payload2 = self._flow(self.repo, "prepare", "--coordinator", scope, "--task", "task-1",
                              "--project", "proj-1", "--stage", "2", "--tier", "standard",
                              "--batch", "batch-2", "--selection", str(sel_file),
                              "--group", gid, "--dispatcher-thread", "D2", "--epoch", "2")
        req2 = payload2["clientRequestId"]
        # Stage 2 initial bind (event track)
        self._flow(self.repo, "bind", "--coordinator", scope, "--task", "task-1",
                   "--project", "proj-1", "--request", req2, "--thread", "worker-1",
                   "--run", "run-2", "--worker", str(wt),
                   "--group", gid, "--dispatcher-thread", "D2", "--epoch", "2")
        # Worker context projects live active Dispatcher D2 without mutating disk taskMeta (I-2)
        # AND propagates persisted dispatchRenderVersion=2 into Stage 2/3 context cards.
        ctx = run_cmd([sys.executable, "-B", str(FLOW), "context", "--request", req2, "--thread", "worker-1"],
                      wt, env=self.env).stdout
        self.assertIn('"coordinatorThreadId":"D2"', ctx)
        self.assertIn("--deliver", ctx)
        self.assertIn("ackCommand", ctx)
        self.assertIn("[t3-report:...]", ctx)
        self.assertNotIn("group wake", ctx)
        self.assertEqual(json.loads(Path(wf_file).read_text())["taskMeta"]["coordinatorThreadId"], "D1")

    # ---- I-4 / I-5: Closed contracts & anti-ping-pong ----
    def test_i4_i5_closed_contracts_and_terminal_notifications(self):
        boot, _ = self._setup_group(target="main", lead="W1", dispatcher="D1")
        gid = boot["groupId"]
        # t3-flow.py validate command MUST reject group ops (I-4)
        bad_cmd = self.tmp / "grp-as-worker.json"
        bad_cmd.write_text(json.dumps({
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "c1", "op": "task.launch", "authSource": "user-confirmed",
            "evidenceRef": "e1", "taskId": "t1", "transportMode": "local-v2",
        }), encoding="utf-8")
        p = self._flow(self.repo, "validate", "command", str(bad_cmd), ok=False)
        self.assertNotEqual(p.returncode, 0)
        # Group validate accepts valid group-command
        self.assertTrue(self._flow(self.repo, "group", "validate", "group-command", str(bad_cmd))["valid"])
        # Idempotent submit same digest; conflict on different digest
        launch_pay = {
            "goal": "Minimal v2 brief", "branch": "feat/t1", "dirty": "clean",
            "workspace": "worktree",
            "meta": {
                "taskTitle": "Minimal v2", "baseRef": "main", "targetBranch": "main",
                "expectedBaseSha": self.base_sha, "completionEvidence": ["unit tests"],
                "workflowTier": "tdd", "publishAuthorized": False,
                "implementationAuthorized": True, "hasTrellis": False,
            },
        }
        s1 = group_commands.submit(self.repo, json.loads(bad_cmd.read_text()), payload=launch_pay)
        s2 = group_commands.submit(self.repo, json.loads(bad_cmd.read_text()), payload=launch_pay)
        self.assertTrue(s2["idempotent"])
        with self.assertRaises(ValueError):
            group_commands.submit(self.repo, dict(json.loads(bad_cmd.read_text()), evidenceRef="e2-diff"),
                                  payload=launch_pay)
        # Terminal notifications must be terminal=True; decision.required terminal=False
        n_ack = {"version": 1, "groupId": gid, "notificationId": "n1", "kind": "ack",
                 "terminal": True, "epoch": 1, "summary": "Command queued"}
        r_ack = group_commands.notify(self.repo, n_ack, dispatcher_thread="D1")
        self.assertFalse(r_ack["idempotent"])
        self.assertTrue(group_commands.notify(self.repo, n_ack, dispatcher_thread="D1")["idempotent"])
        with self.assertRaises(ValueError):
            validate("group-notification", dict(n_ack, terminal=False))
        # Open decision resolved once; second task.resolve rejected (I-5)
        n_dec = {"version": 1, "groupId": gid, "notificationId": "n2", "kind": "decision.required",
                 "terminal": False, "epoch": 1, "summary": "Pick option", "decisionId": "dec-1",
                 "options": ["Option A", "Option B"], "recommendation": "Option A"}
        group_commands.notify(self.repo, n_dec, dispatcher_thread="D1")
        cmd_res = {"version": 1, "groupId": gid, "targetRef": "refs/heads/main", "commandId": "c-res-1",
                   "op": "task.resolve", "authSource": "user-confirmed", "evidenceRef": "user:A",
                   "taskId": "t1", "decisionId": "dec-1", "choice": "Option A"}
        group_commands.submit(self.repo, cmd_res)
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="c-res-1")
        group_commands.complete(self.repo, group_id=gid, command_id="c-res-1", dispatcher_thread="D1", epoch=1)
        with self.assertRaises(ValueError):
            group_commands.submit(self.repo, dict(cmd_res, commandId="c-res-2"))

    # ---- I-9 / D6: Grouped Standard sidecar multi-round progression & 4-consumer parity ----
    def test_i9_d6_grouped_standard_sidecar_multiround_and_four_consumers(self):
        boot, _ = self._setup_group(target="main", lead="W1", dispatcher="D1")
        gid, scope = boot["groupId"], boot["groupScopeId"]
        wt = self.tmp / "wt-std"
        self._git(self.repo, "worktree", "add", "-q", "-b", "feat/std", str(wt), "main")
        b_host = self._panel_batch(scope, "t-std", "b-std-host", "HOST", group=gid)
        brief = {
            "goal": "Standard task", "branch": "feat/std", "dirty": "clean",
            "workspace": {"type": "existing_worktree", "worktreePath": str(wt)},
            "strategy": "standard",
            "plan": ["Short plan step 1", "Verify unit tests"],
            "risk": {"v": 1, "signals": [], "complexity": "low", "impact": "low",
                     "exposure": "low", "recoverability": "high", "uncertainty": "low"},
            "meta": {
                "taskTitle": "Std Task", "targetBranch": "main", "baseRef": "main",
                "expectedBaseSha": self.base_sha, "hasTrellis": False,
                "workflowTier": "single-track", "tddExemptReason": "standard tier",
                "implementationAuthorized": True, "publishAuthorized": False,
                "coordinatorThreadId": "D1", "completionEvidence": ["unit test"],
            },
        }
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "c-std", "op": "task.launch", "authSource": "user-confirmed",
            "evidenceRef": "ok", "taskId": "t-std", "transportMode": "local-v2",
        }, payload=brief)
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="c-std")
        brief_f = self.tmp / "std-brief.json"
        brief_f.write_text(json.dumps(brief), encoding="utf-8")
        p1 = self._flow(self.repo, "prepare", "--coordinator", scope, "--task", "t-std",
                        "--project", "proj-1", "--stage", "1", "--tier", "standard",
                        "--launch", str(brief_f), "--batch", "b-std-host",
                        "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1", "--command-id", "c-std")
        req = p1["clientRequestId"]
        sel_f = self.tmp / "std-sel.json"
        sel_f.write_text(json.dumps(b_host["modelSelection"]), encoding="utf-8")
        self._flow(self.repo, "bind", "--coordinator", scope, "--task", "t-std",
                   "--project", "proj-1", "--request", req, "--thread", "w-std", "--run", "r-std",
                   "--worker", str(wt), "--selection", str(sel_f),
                   "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1")
        # Extract planDigest from status
        st0 = self._flow(self.repo, "status", "--coordinator", scope, "--task", "t-std")
        plan_digest = st0["standard"]["planDigest"]
        # Commit 1 (has P1 blocking finding)
        (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
        self._git(wt, "commit", "-qam", "feat: v1")
        sha1 = self._git(wt, "rev-parse", "HEAD")
        init_meta = dict(brief["meta"], taskThreadId="w-std", modelConfig=b_host["modelConfig"],
                         planDocRef="standard:" + plan_digest)
        wf_init = self.tmp / "wf-std-init.json"
        wf_init.write_text(json.dumps({"stage": "stage2-implementing", "taskMeta": init_meta}), encoding="utf-8")
        run_cmd(["bash", str(WF_STATE), "init", "--file", str(wf_init)], wt, env=self.env)
        wf_file = [ln.split("=", 1)[1] for ln in run_cmd(["bash", str(WF_STATE), "path"], wt, env=self.env).stdout.splitlines() if ln.startswith("STATE_FILE=")][0]
        # Delegate batch 1 (CR_REVIEWER)
        b_rev1 = self._panel_batch(scope, "t-std", "b-rev-1", "CR_REVIEWER", workflow=wf_file,
                                   extra=("--script", str(ROOT.parent / "t3-cr-loop/scripts/t3-cr-state.sh"))) if False else None
        # Directly create valid delegate receipt for CR_REVIEWER in model-batches
        from batches import receipt_path as b_receipt_path
        s_std = Settings(self.repo, scope, "t-std")
        for bid, model in (("b-rev-1", "gpt-6.2-sol"), ("b-rev-2", "gpt-6.2-sol")):
            rp = b_receipt_path(s_std, bid)
            rp.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            rp.write_text(json.dumps({
                "version": 1, "batch": bid, "roles": ["CR_REVIEWER"],
                "targets": [{"role": "CR_REVIEWER", "providerInstanceId": "codex",
                             "driverKind": "codex", "model": model,
                             "effortKey": "reasoningEffort", "effort": "medium",
                             "options": {"reasoningEffort": "medium"}}],
            }), encoding="utf-8")
        run_cmd(["bash", str(WF_STATE), "upsert-delegate", "--json", json.dumps({
            "role": "CR_REVIEWER", "step": "standard", "generation": 1, "clientRequestId": "b-rev-1",
            "taskId": "rev-task-1", "childThreadId": "rev-child-1", "headSha": sha1,
            "hasWorktree": False, "terminalState": "completed", "disposition": "integrated",
        })], wt, env=self.env)
        run_cmd(["bash", str(WF_STATE), "record-calibration", "--json", json.dumps({
            "status": "passed", "implementedSha": sha1, "verifiedTests": ["unit test"],
            "alignmentSummary": "calibrated round 1",
        })], wt, env=self.env)
        flow_rec_path = state.common(self.repo) / "t3-flow-v1" / (digest([scope, "t-std"]) + ".json")
        flow_bytes_before = flow_rec_path.read_bytes()

        # Round 1 checkpoint: P1 blocking finding -> ready=False, written ONLY to receipts/standard-*.json!
        proof1 = {
            "v": 1, "head": sha1, "base": self.base_sha,
            "reviewer": {"taskId": "rev-task-1", "batch": "b-rev-1",
                         "selection": {"providerInstanceId": "codex", "model": "gpt-6.2-sol", "options": {"reasoningEffort": "medium"}}},
            "tester": None,
            "findings": [{"finding": "F1", "severity": "P1"}],
            "dispositions": [{"v": 1, "finding": "F1", "severity": "P1", "disposition": "blocking",
                              "resolution": "open", "reason": "must fix", "evidence": ["app.py:1"], "head": sha1}],
            "checks": [{"item": "unit test", "result": "passed", "evidence": "ok"}],
        }
        p1_file = self.tmp / "proof1.json"
        p1_file.write_text(json.dumps(proof1), encoding="utf-8")
        cp1 = self._flow(wt, "checkpoint", "--request", req, "--thread", "w-std", "--file", str(p1_file))
        self.assertFalse(cp1["ready"])
        # t3-flow-v1 record was NOT mutated by worker checkpoint (I-3, I-9)!
        self.assertEqual(flow_rec_path.read_bytes(), flow_bytes_before)
        sidecar_path, _ = group_commands.standard_evidence_path(self.repo, gid, "t-std")
        self.assertTrue(sidecar_path.is_file())
        # Identical proof replay is idempotent
        cp1_replay = self._flow(wt, "checkpoint", "--request", req, "--thread", "w-std", "--file", str(p1_file))
        self.assertEqual(cp1_replay["proof"], cp1["proof"])

        # Commit 2: fix F1, re-review on new HEAD -> updates EXACT SAME sidecar to ready=True!
        (wt / "app.py").write_text("x = 3\n", encoding="utf-8")
        self._git(wt, "commit", "-qam", "fix: resolve F1")
        sha2 = self._git(wt, "rev-parse", "HEAD")
        run_cmd(["bash", str(WF_STATE), "upsert-delegate", "--json", json.dumps({
            "role": "CR_REVIEWER", "step": "standard", "generation": 2, "clientRequestId": "b-rev-2",
            "taskId": "rev-task-2", "childThreadId": "rev-child-2", "headSha": sha2,
            "hasWorktree": False, "terminalState": "completed", "disposition": "integrated",
        })], wt, env=self.env)
        run_cmd(["bash", str(WF_STATE), "record-calibration", "--json", json.dumps({
            "status": "passed", "implementedSha": sha2, "verifiedTests": ["unit test"],
            "alignmentSummary": "calibrated round 2",
        })], wt, env=self.env)
        proof2 = {
            "v": 1, "head": sha2, "base": self.base_sha,
            "reviewer": {"taskId": "rev-task-2", "batch": "b-rev-2",
                         "selection": {"providerInstanceId": "codex", "model": "gpt-6.2-sol", "options": {"reasoningEffort": "medium"}}},
            "tester": None,
            "findings": [], "dispositions": [],
            "resolved": [{"finding": "F1", "evidence": "fixed and retested on sha2"}],
            "checks": [{"item": "unit test", "result": "passed", "evidence": "ok on sha2"}],
        }
        p2_file = self.tmp / "proof2.json"
        p2_file.write_text(json.dumps(proof2), encoding="utf-8")
        cp2 = self._flow(wt, "checkpoint", "--request", req, "--thread", "w-std", "--file", str(p2_file))
        self.assertTrue(cp2["ready"])
        self.assertEqual(flow_rec_path.read_bytes(), flow_bytes_before)

        # Consumer 3: t3-flow status sees updated review from sidecar
        st_after = self._flow(self.repo, "status", "--coordinator", scope, "--task", "t-std")
        self.assertTrue(st_after["review"]["ready"])
        self.assertEqual(st_after["review"]["head"], sha2)

        # Mark workflow completed & verify Consumer 1 (worker result) + Consumer 4 (Dispatcher consume)
        run_cmd(["bash", str(WF_STATE), "patch", "--json", json.dumps({
            "stage": "completed",
            "crState": {"verifiedSha": sha2, "lastReviewedHead": sha2,
                        "reviewedBaseSha": self.base_sha, "publishStatus": "local-only", "prUrl": ""},
        })], wt, env=self.env)
        ev_final = self._flow(wt, "result", "--request", req, "--thread", "w-std")
        self.assertEqual(ev_final["event"], "task.completed")
        ev_file = self.tmp / "std-ev.json"
        ev_file.write_text(json.dumps(ev_final), encoding="utf-8")
        consumed = self._flow(self.repo, "consume", "--coordinator", scope, "--task", "t-std",
                              "--project", "proj-1", "--thread", "w-std", "--run", "r-std",
                              "--channel", "message", "--result", str(ev_file), "--status", "completed", "--idle",
                              "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1")
        self.assertEqual(consumed["action"], "delivered")

    # ---- I-11 / I-17 / D10 / D15: Outbox matrix & concurrent worker dedup safety ----
    def test_i11_i17_d10_d15_outbox_matrix_and_refresh_claim_before_scan(self):
        boot, bound = self._setup_group(target="main", lead="W1", dispatcher="D1")
        gid = boot["groupId"]
        groups.bootstrap(self.repo, target_ref="main", lead_thread="W1", project="proj-1", refresh_threshold_val=2)
        # Outbox has dispatcher.init unacked; pending-deliveries replays exact deliveryClientRequestId
        p0 = group_commands.pending_deliveries(self.repo, group_id=gid)["pending"]
        self.assertEqual(p0[0]["kind"], "dispatcher.init")
        orig_crid = p0[0]["deliveryClientRequestId"]
        self.assertEqual(group_commands.pending_deliveries(self.repo, group_id=gid)["pending"][0]["deliveryClientRequestId"], orig_crid)
        group_commands.pending_deliveries(self.repo, group_id=gid, ack_outbox_id=p0[0]["outboxId"])

        # Trigger 2 completed commands -> hits threshold=2 and pre-freezes dispatcher.refresh (state="pending")
        for idx in (1, 2):
            cid = f"cmd-op-{idx}"
            group_commands.submit(self.repo, {
                "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
                "commandId": cid, "op": "task.steer", "authSource": "user-confirmed",
                "evidenceRef": "u", "taskId": "t1", "summary": f"steer {idx}",
            })
            group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id=cid)
            res = group_commands.complete(self.repo, group_id=gid, command_id=cid, dispatcher_thread="D1", epoch=1)
        self.assertIsNotNone(res["refreshOutbox"])
        self.assertEqual(res["refreshOutbox"]["state"], "pending")
        refresh_seq = res["refreshOutbox"]["refreshSeq"]
        refresh_crid = res["refreshOutbox"]["deliveryClientRequestId"]

        # v2 dispatcher.refresh (dispatchRenderVersion >= 2) is intentionally skipped by legacy read-only wake() (I-25a/D3)
        w_v2 = groups.wake(self.repo, group_id=gid, task_id="task-A", request_id="req-A")
        self.assertFalse(w_v2["carriedRefresh"])
        self.assertNotEqual(w_v2["clientRequestId"], refresh_crid)
        # Legacy v1 pre-upgrade refresh (dispatchRenderVersion omitted / 1) still carries while state="pending" (I-17)
        with groups.group_transaction(self.repo, "refs/heads/main", write=True) as g_mut:
            for ob in g_mut.get("outbox") or []:
                if ob.get("refreshSeq") == refresh_seq:
                    ob.pop("dispatchRenderVersion", None)
        w_a = groups.wake(self.repo, group_id=gid, task_id="task-A", request_id="req-A")
        self.assertTrue(w_a["carriedRefresh"])
        self.assertTrue(w_a["freshContext"])
        self.assertEqual(w_a["clientRequestId"], refresh_crid)

        # New refreshed context atomically claims refreshSeq (state="claimed", acked STILL False!) BEFORE scan (D15)
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, claim_refresh_seq=refresh_seq)
        # Worker B finishes immediately while refresh item is state="claimed", acked=False
        w_b = groups.wake(self.repo, group_id=gid, task_id="task-B", request_id="req-B")
        self.assertFalse(w_b["carriedRefresh"])
        self.assertFalse(w_b["freshContext"])
        self.assertNotEqual(w_b["clientRequestId"], refresh_crid)

        # Pre-claim old-Dispatcher termination after host queue ack -> rotation recovers queued command via disk-first claim (D10)
        sub_q = group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-survive-rot", "op": "task.steer", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t1", "summary": "survive rotation",
        })
        # Simulate host queue acked command.wake to D1 BEFORE D1 claimed it, then D1 died
        group_commands.pending_deliveries(self.repo, group_id=gid, ack_outbox_id=sub_q["outbox"]["outboxId"])
        groups.bind_dispatcher(self.repo, group_id=gid, dispatcher_thread="D2",
                               rotate=True, old_dispatcher_dead_evidence="D1 crashed before claim")
        recovered = group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D2", epoch=2)
        self.assertIn("cmd-survive-rot", [c["commandId"] for c in recovered["claimed"]])

    # ---- I-12 / D11: Cleanup sidecar read-only on group, correlationMarker recovery, early-receipt race ----
    def test_i12_d11_cleanup_sidecar_correlation_marker_and_early_receipt_race(self):
        boot, _ = self._setup_group(target="main", lead="W1", dispatcher="D1")
        gid = boot["groupId"]
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-clean-1", "op": "task.settle", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-clean", "workerThreadId": "w-clean",
        }, payload={"worktreePath": "/tmp/wt-clean"})
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-clean-1")
        frozen = group_commands.freeze_cleanup_intent(
            self.repo, group_id=gid, command_id="cmd-clean-1", task_id="t-clean",
            worker_thread="w-clean", expected_worktree="/tmp/wt-clean", dispatcher_thread="D1", epoch=1,
        )["cleanupIntent"]
        self.assertEqual(frozen["correlationMarker"], f"[t3-cleanup:{gid}:cmd-clean-1]")
        self.assertTrue(frozen["frozenMessageBody"].startswith(frozen["correlationMarker"]))

        # Worker finishes BEFORE cleanupRunId is bound (reply lost!) & calls cleanup-receipt strictly read-only on group file
        gpath = groups.group_path(self.repo, "main")
        g_bytes_before = gpath.read_bytes()
        g_mtime_before = gpath.stat().st_mtime_ns
        cr = group_commands.write_cleanup_receipt(
            self.repo, group_id=gid, command_id="cmd-clean-1", worker_thread="w-clean",
            receipt_data={
                "worktreePath": "/tmp/wt-clean", "gitStatusClean": True,
                "removedWorktrees": ["/tmp/wt-child"], "deletedBranches": ["tmp/blue"],
                "diskFreeSummary": "120Gi free", "taskId": "t-clean",
            },
        )
        self.assertEqual(cr["receipt"]["status"], "pending_run_verification")
        self.assertEqual(gpath.read_bytes(), g_bytes_before)
        self.assertEqual(gpath.stat().st_mtime_ns, g_mtime_before)
        self.assertEqual(cr["wake"]["threadId"], "D1")

        # Ambiguous correlationMarker (2 matches) -> reconcile_required
        amb = group_commands.bind_cleanup_run(
            self.repo, group_id=gid, command_id="cmd-clean-1", task_id="t-clean",
            dispatcher_thread="D1", epoch=1,
            observed_messages=[
                {"runId": "r-a", "text": frozen["correlationMarker"] + " first"},
                {"runId": "r-b", "text": frozen["correlationMarker"] + " dup"},
            ],
        )
        self.assertFalse(amb["bound"])
        self.assertEqual(amb["status"], "reconcile_required")

        # Unique correlationMarker match binds exact cleanupRunId
        ok_bind = group_commands.bind_cleanup_run(
            self.repo, group_id=gid, command_id="cmd-clean-1", task_id="t-clean",
            dispatcher_thread="D1", epoch=1,
            observed_messages=[{"runId": "run-clean-99", "text": frozen["frozenMessageBody"]}],
        )
        self.assertTrue(ok_bind["bound"])
        self.assertEqual(ok_bind["cleanupRunId"], "run-clean-99")

        # Early cleanup.receipt while run-clean-99 still running -> await_run_completion (D11)
        early = group_commands.settle_cleanup(
            self.repo, group_id=gid, command_id="cmd-clean-1", task_id="t-clean",
            dispatcher_thread="D1", epoch=1, run_id="run-clean-99", run_status="running", run_idle=False,
        )
        self.assertEqual(early["action"], "await_run_completion")
        self.assertFalse(early["organizeRequired"])

        # Once terminal + idle -> organize_once (repeatable until --confirm-organized, C7), then settled -> already_settled!
        settled = group_commands.settle_cleanup(
            self.repo, group_id=gid, command_id="cmd-clean-1", task_id="t-clean",
            dispatcher_thread="D1", epoch=1, run_id="run-clean-99", run_status="completed", run_idle=True,
        )
        self.assertEqual(settled["action"], "organize_once")
        self.assertTrue(settled["organizeRequired"])
        # Retry before host confirmation still returns organize_once with same organizeClientRequestId (C7)
        settled_retry = group_commands.settle_cleanup(
            self.repo, group_id=gid, command_id="cmd-clean-1", task_id="t-clean",
            dispatcher_thread="D1", epoch=1, run_id="run-clean-99", run_status="completed", run_idle=True,
        )
        self.assertEqual(settled_retry["action"], "organize_once")
        self.assertEqual(settled_retry["organizeClientRequestId"], settled["organizeClientRequestId"])
        # Confirm host organize succeeded -> settled; subsequent replay -> already_settled!
        settled_done = group_commands.settle_cleanup(
            self.repo, group_id=gid, command_id="cmd-clean-1", task_id="t-clean",
            dispatcher_thread="D1", epoch=1, run_id="run-clean-99", run_status="completed", run_idle=True,
            confirm_organized=True,
        )
        self.assertEqual(settled_done["action"], "settled")
        self.assertFalse(settled_done["organizeRequired"])
        settled2 = group_commands.settle_cleanup(
            self.repo, group_id=gid, command_id="cmd-clean-1", task_id="t-clean",
            dispatcher_thread="D1", epoch=1, run_id="run-clean-99", run_status="completed", run_idle=True,
        )
        self.assertEqual(settled2["action"], "already_settled")
        self.assertFalse(settled2["organizeRequired"])

    # ---- I-15 / D17: Frozen 4-mode transport & remote-legacy rotation under capable vs degraded hosts ----
    def test_i15_d17_transport_modes_and_remote_legacy_rotation(self):
        boot, _ = self._setup_group(target="main", lead="W1", dispatcher="D1")
        gid = boot["groupId"]
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "c-rem-1", "op": "task.launch", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-rem", "transportMode": "remote-legacy",
        })
        # Attempting to switch frozen transportMode mid-task fails closed
        with self.assertRaisesRegex(ValueError, "cannot change frozen task transportMode"):
            group_commands.submit(self.repo, {
                "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
                "commandId": "c-rem-switch", "op": "task.launch", "authSource": "user-confirmed",
                "evidenceRef": "u", "taskId": "t-rem", "transportMode": "local-v2",
            })
        # Persist active remote Stage 2 run, then rotate D1 -> D2
        group_commands.set_remote_task_state(
            self.repo, group_id=gid, task_id="t-rem", dispatcher_thread="D1", epoch=1,
            environment_id="ssh-mac-2", remote_thread_id="rem-th-1", active_remote_run_id="rem-run-2",
        )
        groups.bind_dispatcher(self.repo, group_id=gid, dispatcher_thread="D2",
                               rotate=True, old_dispatcher_dead_evidence="D1 lost")
        # Degraded host without non-launcher continuation records awaiting_remote_recheck honestly on board
        group_commands.set_remote_task_state(
            self.repo, group_id=gid, task_id="t-rem", dispatcher_thread="D2", epoch=2,
            environment_id="ssh-mac-2", remote_thread_id="rem-th-1", active_remote_run_id="rem-run-2",
            awaiting_remote_recheck=True,
        )
        b = groups.board(self.repo, group_id=gid)["group"]
        self.assertTrue(b["tasks"]["t-rem"]["awaitingRemoteRecheck"])
        self.assertEqual(b["tasks"]["t-rem"]["status"], "awaiting_remote_recheck")
        # Continuation-capable host completes remote cleanup via --from-dispatcher & settles once
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "c-rem-clean", "op": "task.settle", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-rem",
        }, payload={"worktreePath": "/remote/wt"})
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D2", epoch=2, command_id="c-rem-clean")
        group_commands.freeze_cleanup_intent(
            self.repo, group_id=gid, command_id="c-rem-clean", task_id="t-rem",
            worker_thread="rem-th-1", expected_worktree="/remote/wt", dispatcher_thread="D2", epoch=2,
            environment_id="ssh-mac-2",
        )
        # C8: Dispatcher CANNOT write verified receipt BEFORE cleanupRunId is bound!
        with self.assertRaisesRegex(ValueError, "bound cleanupRunId"):
            group_commands.write_cleanup_receipt(
                self.repo, group_id=gid, command_id="c-rem-clean", worker_thread="rem-th-1",
                from_dispatcher=True, dispatcher_thread="D2", epoch=2,
                receipt_data={
                    "worktreePath": "/remote/wt", "gitStatusClean": True,
                    "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "80Gi free",
                },
            )
        group_commands.bind_cleanup_run(
            self.repo, group_id=gid, command_id="c-rem-clean", task_id="t-rem",
            dispatcher_thread="D2", epoch=2, cleanup_run_id="rem-clean-run-1",
        )
        group_commands.write_cleanup_receipt(
            self.repo, group_id=gid, command_id="c-rem-clean", worker_thread="rem-th-1",
            from_dispatcher=True, dispatcher_thread="D2", epoch=2,
            receipt_data={
                "worktreePath": "/remote/wt", "cleanupRunId": "rem-clean-run-1", "gitStatusClean": True,
                "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "80Gi free",
            },
        )
        s = group_commands.settle_cleanup(
            self.repo, group_id=gid, command_id="c-rem-clean", task_id="t-rem",
            dispatcher_thread="D2", epoch=2, run_id="rem-clean-run-1", run_status="completed", run_idle=True,
        )
        self.assertEqual(s["action"], "organize_once")

    # ---- I-6 / I-8 / I-16 / D18: Permit/disable serialization & live pr.merge recovery gate ----
    def test_i6_i16_d18_autonomous_permit_disable_and_live_merge_gate_recovery(self):
        boot, _ = self._setup_group(target="main", lead="W1", dispatcher="D1")
        gid, scope = boot["groupId"], boot["groupScopeId"]
        # Enable grouped Autonomous session via t3-autonomous-state.sh
        en_out = run_cmd([
            "bash", str(AUTO_STATE), "enable", "--group", gid, "--target-ref", "refs/heads/main",
            "--coordinator", scope, "--target-branch", "main", "--allow-merge-targets", "main",
        ], self.repo, env=self.env).stdout
        sid = [ln.split("=", 1)[1] for ln in en_out.splitlines() if ln.startswith("SESSION_ID=")][0]

        # Submit two autonomous commands: cmd-m1 (will get permit before crash) and cmd-m2 (disabled before permit)
        for cid in ("cmd-m1", "cmd-m2"):
            group_commands.submit(self.repo, {
                "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
                "commandId": cid, "op": "pr.merge", "authSource": "autonomous-policy",
                "evidenceRef": "auto:AD-001", "taskId": "t-pr", "expectedHeadSha": self.base_sha,
                "autonomousSessionId": sid, "decisionAuditId": "AD-001",
                "prNumber": 42, "prUrl": "https://github.com/org/repo/pull/42",
            })
            group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id=cid)

        # Commit permit for cmd-m1 while enabled
        perm1 = group_commands.permit(self.repo, group_id=gid, command_id="cmd-m1",
                                      dispatcher_thread="D1", epoch=1, session_id=sid)
        self.assertTrue(perm1["permitted"])
        self.assertEqual(perm1["status"], "permit_committed")

        # Disable autonomous mode BEFORE cmd-m2 gets permit -> cmd-m2 MUST be rejected (zero host call, I-6)
        run_cmd(["bash", str(AUTO_STATE), "disable", "--group", gid, "--target-ref", "refs/heads/main",
                 "--session", sid, "--schedule-cleanup-status", "none"], self.repo, env=self.env)
        perm2 = group_commands.permit(self.repo, group_id=gid, command_id="cmd-m2",
                                      dispatcher_thread="D1", epoch=1, session_id=sid)
        self.assertFalse(perm2["permitted"])
        self.assertEqual(perm2["ACTIVE"], 0)
        self.assertEqual(perm2["status"], "rejected")

        # Crash recovery after permit_committed on cmd-m1: live PR state degraded (CI rerun / blocking comment / closed) -> REFUSE merge (D18)
        base_obs = {
            "prState": "open", "isDraft": False, "hasMergeConflicts": False,
            "baseBranch": "main", "targetBranchAllowed": True, "headSha": self.base_sha,
            "codexReviewClean": True, "unresolvedThreads": 0,
            "blockingCommentsCount": 0, "ciAllRequiredPassed": True,
            "prNumber": 42, "prUrl": "https://github.com/org/repo/pull/42",
        }
        for mutation, expected_reason in (
            ({"ciAllRequiredPassed": False}, "required_ci_not_passed"),
            ({"blockingCommentsCount": 1}, "blocking_comments_present"),
            ({"prState": "closed"}, "prState=closed"),
        ):
            v = group_commands.verify_merge_gate(
                self.repo, group_id=gid, command_id="cmd-m1",
                dispatcher_thread="D1", epoch=1, pr_observation={**base_obs, **mutation}
            )
            self.assertFalse(v["allowed"])
            self.assertEqual(v["action"], "hold")
            self.assertIn(expected_reason, v["reasons"])
            self.assertEqual(v["decisionAuditId"], "AD-001")

        # Clean live PR state allows merge; already-merged lost-reply reconciles cleanly (D18)
        v_ok = group_commands.verify_merge_gate(
            self.repo, group_id=gid, command_id="cmd-m1",
            dispatcher_thread="D1", epoch=1, pr_observation=base_obs,
        )
        self.assertTrue(v_ok["allowed"])
        self.assertEqual(v_ok["action"], "merge")
        # Rejected autonomous command cmd-m2 MUST be held and NEVER allowed to merge (C3)
        v_rej = group_commands.verify_merge_gate(
            self.repo, group_id=gid, command_id="cmd-m2",
            dispatcher_thread="D1", epoch=1, pr_observation=base_obs,
        )
        self.assertFalse(v_rej["allowed"])
        self.assertEqual(v_rej["action"], "hold")
        v_merged = group_commands.verify_merge_gate(
            self.repo, group_id=gid, command_id="cmd-m1",
            dispatcher_thread="D1", epoch=1,
            pr_observation={**base_obs, "prState": "merged", "mergedHeadSha": self.base_sha},
        )
        self.assertEqual(v_merged["action"], "reconciled_merged")

    # ---- CR R1 Regressions: C1, C3, C4, C5, C8, C12, C13, C15, C19 ----
    def test_cr_r1_outbox_takeover_fencing_cards_cleanup_close_and_idempotency(self):
        boot, _ = self._setup_group(target="main", lead="W1", dispatcher="D1")
        gid, scope = boot["groupId"], boot["groupScopeId"]

        # C1: Outbox takeover auto-rebinds lead notifications, read-only queries exclude supersededByLead,
        # repeated --rebind never duplicates, and notify replay returns active new-lead outbox.
        note = {"version": 1, "groupId": gid, "notificationId": "n-takeover", "kind": "milestone",
                "terminal": True, "epoch": 1, "summary": "Ready"}
        group_commands.notify(self.repo, note, dispatcher_thread="D1")
        groups.bootstrap(self.repo, target_ref="main", lead_thread="W2", project="proj-1", takeover=True)
        ro_pend = [o for o in group_commands.pending_deliveries(self.repo, group_id=gid)["pending"]
                   if o["kind"] == "notification.deliver"]
        self.assertEqual(len(ro_pend), 1)
        self.assertEqual(ro_pend[0]["targetThreadId"], "W2")
        bd_pend = [o for o in groups.board(self.repo, group_id=gid)["group"]["pendingOutbox"]
                   if o["kind"] == "notification.deliver"]
        self.assertEqual(len(bd_pend), 1)
        self.assertEqual(bd_pend[0]["targetThreadId"], "W2")
        # Repeated --rebind stays idempotent (still 1 entry for W2)
        rb1 = [o for o in group_commands.pending_deliveries(self.repo, group_id=gid, rebind_for_current=True)["pending"]
               if o["kind"] == "notification.deliver"]
        rb2 = [o for o in group_commands.pending_deliveries(self.repo, group_id=gid, rebind_for_current=True)["pending"]
               if o["kind"] == "notification.deliver"]
        self.assertEqual(len(rb1), 1)
        self.assertEqual(len(rb2), 1)
        self.assertEqual(rb1[0]["outboxId"], rb2[0]["outboxId"])
        # Idempotent notify replay returns the rebound W2 outbox entry
        n_rep = group_commands.notify(self.repo, note, dispatcher_thread="D1")
        self.assertTrue(n_rep["idempotent"])
        self.assertEqual(n_rep["outbox"]["targetThreadId"], "W2")

        # C13: Rejected submit leaves NO file in commands/ and allows retry with same commandId
        cmd_dir = groups.commands_dir(self.repo)
        bad_resolve = {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-retryable", "op": "task.resolve", "authSource": "user-confirmed",
            "evidenceRef": "u", "decisionId": "nonexistent-dec", "choice": "A",
        }
        with self.assertRaises(ValueError):
            group_commands.submit(self.repo, bad_resolve)
        self.assertFalse((cmd_dir / f"{gid}-cmd-retryable.json").exists())
        # Retry same commandId with valid op succeeds!
        ok_steer = {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-retryable", "op": "task.steer", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-ok", "summary": "steer",
        }
        self.assertTrue(group_commands.submit(self.repo, ok_steer)["submitted"])

        # C15: Replaying complete() twice does NOT double-increment completedOpsSinceRefresh or overwrite terminal
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-retryable")
        c1 = group_commands.complete(self.repo, group_id=gid, command_id="cmd-retryable", dispatcher_thread="D1", epoch=1)
        c2 = group_commands.complete(self.repo, group_id=gid, command_id="cmd-retryable", dispatcher_thread="D1", epoch=1)
        self.assertEqual(c1["completedOpsSinceRefresh"], 1)
        self.assertEqual(c2["completedOpsSinceRefresh"], 1)
        self.assertTrue(c2["idempotent"])
        with self.assertRaises(ValueError):
            group_commands.complete(self.repo, group_id=gid, command_id="cmd-retryable",
                                    dispatcher_thread="D1", epoch=1, status="rejected")

        # C3 & C4: Autonomous session borrowing blocked; unpermitted autonomous command blocked;
        # verify_merge_gate rejects wrong prNumber & stale epoch; task.launch checks taskId/targetBranch.
        en1 = run_cmd([
            "bash", str(AUTO_STATE), "enable", "--group", gid, "--target-ref", "refs/heads/main",
            "--coordinator", scope, "--target-branch", "main", "--allow-merge-targets", "main",
        ], self.repo, env=self.env).stdout
        sid1 = [ln.split("=", 1)[1] for ln in en1.splitlines() if ln.startswith("SESSION_ID=")][0]
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-auto-pr", "op": "pr.merge", "authSource": "autonomous-policy",
            "evidenceRef": "auto:AD-002", "taskId": "t-pr", "expectedHeadSha": self.base_sha,
            "autonomousSessionId": sid1, "decisionAuditId": "AD-002",
            "prNumber": 77, "prUrl": "https://github.com/org/repo/pull/77",
        })
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-auto-pr")
        # Unpermitted autonomous pr.merge MUST be held
        obs77 = {"prState": "open", "isDraft": False, "hasMergeConflicts": False,
                 "baseBranch": "main", "targetBranchAllowed": True, "headSha": self.base_sha,
                 "codexReviewClean": True, "unresolvedThreads": 0, "blockingCommentsCount": 0,
                 "ciAllRequiredPassed": True, "prNumber": 77,
                 "prUrl": "https://github.com/org/repo/pull/77"}
        unperm = group_commands.verify_merge_gate(
            self.repo, group_id=gid, command_id="cmd-auto-pr", dispatcher_thread="D1", epoch=1, pr_observation=obs77
        )
        self.assertFalse(unperm["allowed"])
        self.assertIn("autonomous_permit_not_committed", unperm["reasons"])
        # Disable sid1 and re-enable sid2 -> cmd-auto-pr CANNOT borrow sid2!
        run_cmd(["bash", str(AUTO_STATE), "disable", "--session", sid1, "--schedule-cleanup-status", "none"],
                self.repo, env=self.env)
        en2 = run_cmd([
            "bash", str(AUTO_STATE), "enable", "--group", gid, "--target-ref", "refs/heads/main",
            "--coordinator", scope, "--target-branch", "main", "--allow-merge-targets", "main",
        ], self.repo, env=self.env).stdout
        sid2 = [ln.split("=", 1)[1] for ln in en2.splitlines() if ln.startswith("SESSION_ID=")][0]
        with self.assertRaisesRegex(ValueError, "autonomousSessionId"):
            group_commands.permit(self.repo, group_id=gid, command_id="cmd-auto-pr",
                                  dispatcher_thread="D1", epoch=1, session_id=sid2)
        # Wrong prNumber or cross-repo same prNumber MUST hold (C4)
        sub_pr = group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-pr-num", "op": "pr.merge", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-pr", "expectedHeadSha": self.base_sha,
            "prNumber": 77, "prUrl": "https://github.com/org/repo/pull/77",
        })
        # C9: submit outbox includes JSON-string serializedMessage; after ack, idempotent submit returns outbox=None!
        self.assertIsInstance(sub_pr["outbox"]["serializedMessage"], str)
        group_commands.pending_deliveries(self.repo, group_id=gid, ack_outbox_id=sub_pr["outbox"]["outboxId"])
        sub_pr_idem = group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-pr-num", "op": "pr.merge", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-pr", "expectedHeadSha": self.base_sha,
            "prNumber": 77, "prUrl": "https://github.com/org/repo/pull/77",
        })
        self.assertTrue(sub_pr_idem["idempotent"])
        self.assertIsNone(sub_pr_idem["outbox"])
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-pr-num")
        wrong_pr = group_commands.verify_merge_gate(
            self.repo, group_id=gid, command_id="cmd-pr-num", dispatcher_thread="D1", epoch=1,
            pr_observation={**obs77, "prNumber": 88, "prUrl": "https://github.com/org/repo/pull/88"},
        )
        self.assertFalse(wrong_pr["allowed"])
        self.assertIn("pr_number_mismatch", wrong_pr["reasons"])
        wrong_repo_pr = group_commands.verify_merge_gate(
            self.repo, group_id=gid, command_id="cmd-pr-num", dispatcher_thread="D1", epoch=1,
            pr_observation={**obs77, "prUrl": "https://github.com/OTHER/repo/pull/77"},
        )
        self.assertFalse(wrong_repo_pr["allowed"])
        self.assertIn("pr_url_mismatch", wrong_repo_pr["reasons"])
        # C19: held command MUST be visible in board.pendingCommands and block non-forced close_group!
        group_commands.verify_merge_gate(
            self.repo, group_id=gid, command_id="cmd-pr-num", dispatcher_thread="D1", epoch=1,
            pr_observation={**obs77, "ciAllRequiredPassed": False},
        )
        self.assertIn("cmd-pr-num", [c["commandId"] for c in groups.board(self.repo, group_id=gid)["group"]["pendingCommands"]])
        # Stale epoch on verify_merge_gate fails closed
        with self.assertRaises(ValueError):
            group_commands.verify_merge_gate(
                self.repo, group_id=gid, command_id="cmd-pr-num", dispatcher_thread="D1", epoch=99,
                pr_observation=obs77,
            )

        # C5: Grouped cards direct worker to sidecar + group wake + freshContext
        from communication import cards
        sample_cmd = {"v": 1, "task": "t-card", "op": "task.start", "stage": 1, "channel": "message",
                      "request": "req-card-1", "head": self.base_sha, "tier": "standard"}
        rcpt_txt = cards.receipt(sample_cmd, group_id=gid)
        self.assertIn(f"group wake --group {gid}", rcpt_txt)
        self.assertIn("freshContext=wake.freshContext", rcpt_txt)

        # C8: Same-run duplicate correlationMarker counts as 1 unique run; mismatched worktreePath & wrong runId rejected
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-cl-c8", "op": "task.settle", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-c8", "workerThreadId": "w-c8",
        }, payload={"worktreePath": "/tmp/wt-c8"})
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-cl-c8")
        fr8 = group_commands.freeze_cleanup_intent(
            self.repo, group_id=gid, command_id="cmd-cl-c8", task_id="t-c8",
            worker_thread="w-c8", expected_worktree="/tmp/wt-c8", dispatcher_thread="D1", epoch=1,
        )["cleanupIntent"]
        b8 = group_commands.bind_cleanup_run(
            self.repo, group_id=gid, command_id="cmd-cl-c8", task_id="t-c8",
            dispatcher_thread="D1", epoch=1,
            observed_messages=[
                {"runId": "same-run-1", "text": fr8["correlationMarker"] + " request"},
                {"runId": "same-run-1", "text": fr8["correlationMarker"] + " receipt"},
            ],
        )
        self.assertTrue(b8["bound"])
        self.assertEqual(b8["cleanupRunId"], "same-run-1")
        with self.assertRaisesRegex(ValueError, "worktreePath"):
            group_commands.write_cleanup_receipt(
                self.repo, group_id=gid, command_id="cmd-cl-c8", worker_thread="w-c8",
                receipt_data={"worktreePath": "/tmp/OTHER-WT", "gitStatusClean": True,
                              "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "ok"},
            )
        # C8: Wrong cleanupRunId or mismatched dispatcher intent MUST fail BEFORE writing sidecar
        with self.assertRaisesRegex(ValueError, "cleanupRunId"):
            group_commands.write_cleanup_receipt(
                self.repo, group_id=gid, command_id="cmd-cl-c8", worker_thread="w-c8",
                receipt_data={"worktreePath": "/tmp/wt-c8", "cleanupRunId": "wrong-run", "gitStatusClean": True,
                              "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "ok"},
            )
        with self.assertRaisesRegex(ValueError, "cleanupIntent"):
            group_commands.write_cleanup_receipt(
                self.repo, group_id=gid, command_id="cmd-cl-c8", worker_thread="wrong-worker",
                from_dispatcher=True, dispatcher_thread="D1", epoch=1,
                receipt_data={"worktreePath": "/tmp/wt-c8", "cleanupRunId": "same-run-1", "gitStatusClean": True,
                              "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "ok"},
            )
        # C7: Premature --confirm-organized before organizePending MUST fail closed!
        group_commands.write_cleanup_receipt(
            self.repo, group_id=gid, command_id="cmd-cl-c8", worker_thread="w-c8",
            receipt_data={"worktreePath": "/tmp/wt-c8", "cleanupRunId": "same-run-1", "gitStatusClean": True,
                          "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "ok"},
        )
        with self.assertRaisesRegex(ValueError, "organizePending"):
            group_commands.settle_cleanup(
                self.repo, group_id=gid, command_id="cmd-cl-c8", task_id="t-c8",
                dispatcher_thread="D1", epoch=1, run_id="same-run-1", run_status="completed",
                run_idle=True, confirm_organized=True,
            )

        # C4: prNumber-only pr.merge (without prUrl) MUST be rejected at admission with zero file written!
        with self.assertRaisesRegex(ValueError, "prUrl"):
            group_commands.submit(self.repo, {
                "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
                "commandId": "cmd-pr-noid", "op": "pr.merge", "authSource": "user-confirmed",
                "evidenceRef": "u", "taskId": "t-pr", "expectedHeadSha": self.base_sha, "prNumber": 77,
            })
        self.assertFalse((cmd_dir / f"{gid}-cmd-pr-noid.json").exists())

        # C3 + C15: Already-permitted command entering reconcile_required survives Dispatcher rotation D1 -> D2,
        # gets taken over by bulk claim, and reconciles cleanly counting ONCE toward completedOpsSinceRefresh!
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-rot-perm", "op": "pr.merge", "authSource": "autonomous-policy",
            "evidenceRef": "auto:AD-003", "taskId": "t-pr", "expectedHeadSha": self.base_sha,
            "autonomousSessionId": sid2, "decisionAuditId": "AD-003",
            "prNumber": 77, "prUrl": "https://github.com/org/repo/pull/77",
        })
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-rot-perm")
        self.assertTrue(group_commands.permit(
            self.repo, group_id=gid, command_id="cmd-rot-perm", dispatcher_thread="D1", epoch=1, session_id=sid2
        )["permitted"])
        # Mark reconcile_required after lost host reply, then rotate D1 -> D2!
        group_commands.complete(
            self.repo, group_id=gid, command_id="cmd-rot-perm", dispatcher_thread="D1", epoch=1,
            status="reconcile_required",
        )
        groups.bind_dispatcher(self.repo, group_id=gid, dispatcher_thread="D2",
                               rotate=True, old_dispatcher_dead_evidence="D1 crashed after lost reply")
        # Bulk claim on D2 takes over reconcile_required & transfers permitEpoch!
        bulk = group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D2", epoch=2)
        self.assertIn("cmd-rot-perm", [c["commandId"] for c in bulk["claimed"]])
        # D2 reconciles already-merged PR cleanly (counts ONCE) and follow-up complete() is idempotent (C15)
        v_rec = group_commands.verify_merge_gate(
            self.repo, group_id=gid, command_id="cmd-rot-perm", dispatcher_thread="D2", epoch=2,
            pr_observation={**obs77, "prState": "merged", "mergedHeadSha": self.base_sha},
        )
        self.assertEqual(v_rec["action"], "reconciled_merged")
        self.assertEqual(v_rec["completedOpsSinceRefresh"], 1)
        c_rec = group_commands.complete(
            self.repo, group_id=gid, command_id="cmd-rot-perm", dispatcher_thread="D2", epoch=2, result_ref="pr:77"
        )
        self.assertTrue(c_rec["idempotent"])
        self.assertEqual(c_rec["completedOpsSinceRefresh"], 1)

        # C12: local-direct-legacy persists worker/run/worktree binding & appears in excludedWorkerThreadIds
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-ld-1", "op": "task.launch", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-ld", "transportMode": "local-direct-legacy",
        })
        group_commands.set_remote_task_state(
            self.repo, group_id=gid, task_id="t-ld", dispatcher_thread="D2", epoch=2,
            environment_id="local", remote_thread_id="w-direct-1", active_remote_run_id="run-ld-1",
            worktree_path="/tmp/wt-ld", launch_client_request_id="crid-ld-1",
        )
        bd_ld = groups.board(self.repo, group_id=gid)["group"]
        self.assertEqual(bd_ld["tasks"]["t-ld"]["workerThreadId"], "w-direct-1")
        self.assertIn("w-direct-1", bd_ld["excludedWorkerThreadIds"])

        # C19: group close refuses with open tasks unless --force --reason, blocks old Dispatcher on all live gates,
        # frees lead for another branch, AND re-bootstrapping same branch preserves historical exclusions!
        with self.assertRaisesRegex(ValueError, "open commands"):
            groups.close_group(self.repo, group_id=gid, lead_thread="W2")
        closed = groups.close_group(self.repo, group_id=gid, lead_thread="W2", force=True, reason="retiring branch")
        self.assertTrue(closed["closed"])
        self.assertEqual(closed["status"], "closed")
        # Closed group rejects wake, claim, and verify-merge from old Dispatcher D2!
        with self.assertRaisesRegex(ValueError, "closed"):
            groups.wake(self.repo, group_id=gid, task_id="t-ld", request_id="r1")
        with self.assertRaisesRegex(ValueError, "closed"):
            group_commands.verify_merge_gate(
                self.repo, group_id=gid, command_id="cmd-pr-num", dispatcher_thread="D2", epoch=2, pr_observation=obs77
            )
        # Re-bootstrap main with a new lead W3 -> retains retired Dispatchers (D1, D2) & historical workers (w-direct-1)!
        reboot = groups.bootstrap(self.repo, target_ref="main", lead_thread="W3", project="proj-1")
        self.assertEqual(reboot["action"], "created")
        bd_re = groups.board(self.repo, group_id=reboot["groupId"])["group"]
        self.assertIn("D1", bd_re["retiredDispatchers"])
        self.assertIn("D2", bd_re["retiredDispatchers"])
        self.assertIn("w-direct-1", bd_re["excludedWorkerThreadIds"])
        # Lead W2 can now bootstrap a brand new group on release/next!
        self._git(self.repo, "branch", "release/next")
        b_next = groups.bootstrap(self.repo, target_ref="release/next", lead_thread="W2", project="proj-1")
        self.assertEqual(b_next["action"], "created")

    # ---- CR R4 Step-Back Structural Invariants: C3, C4, C5, C8, C9, C19 ----
    def test_cr_r4_step_back_structural_invariants(self):
        # 1. C9: Pre-bind submit persists queued command with outbox=None (never targetThreadId=None);
        # initial bind_dispatcher materializes live command.wake with serializedMessage + hostCall!
        boot = groups.bootstrap(self.repo, target_ref="main", lead_thread="W1", project="proj-1")
        gid, scope = boot["groupId"], boot["groupScopeId"]
        pre_sub = group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-prebind", "op": "task.steer", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-pre", "summary": "pre-bind steer",
        })
        self.assertTrue(pre_sub["awaitingDispatcherBind"])
        self.assertIsNone(pre_sub["outbox"])
        self.assertEqual(group_commands.pending_deliveries(self.repo, group_id=gid)["pending"], [])

        bound = groups.bind_dispatcher(self.repo, group_id=gid, dispatcher_thread="D1")
        self.assertIsInstance(bound["initOutbox"]["serializedMessage"], str)
        self.assertEqual(bound["initOutbox"]["hostCall"]["args"]["threadId"], "D1")
        pend = group_commands.pending_deliveries(self.repo, group_id=gid)["pending"]
        wakes = [o for o in pend if o["kind"] == "command.wake" and o["commandId"] == "cmd-prebind"]
        self.assertEqual(len(wakes), 1)
        self.assertEqual(wakes[0]["targetThreadId"], "D1")
        self.assertEqual(wakes[0]["hostCall"]["args"]["message"], wakes[0]["serializedMessage"])

        # Drain cmd-prebind
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-prebind")
        group_commands.complete(self.repo, group_id=gid, command_id="cmd-prebind", dispatcher_thread="D1", epoch=1)

        # 2. C9: notify() idempotent replay returns outbox=None once acked; format_delivery when pending.
        note = {"version": 1, "groupId": gid, "notificationId": "n-r4", "kind": "ack",
                "terminal": True, "epoch": 1, "summary": "Acked"}
        n1 = group_commands.notify(self.repo, note, dispatcher_thread="D1")
        self.assertIsInstance(n1["outbox"]["serializedMessage"], str)
        self.assertEqual(n1["outbox"]["hostCall"]["args"]["threadId"], "W1")
        group_commands.pending_deliveries(self.repo, group_id=gid, ack_outbox_id=n1["outbox"]["outboxId"])
        n2 = group_commands.notify(self.repo, note, dispatcher_thread="D1")
        self.assertTrue(n2["idempotent"])
        self.assertIsNone(n2["outbox"])

        # 3. C5: output-channel grouped receipt card ALSO wakes live active Dispatcher with freshContext!
        from communication import cards
        out_cmd = {"v": 1, "task": "t-out", "op": "task.start", "stage": 1, "channel": "output",
                   "request": "req-out-1", "head": self.base_sha, "tier": "standard"}
        out_card = cards.receipt(out_cmd, group_id=gid)
        self.assertIn("t3_submit_output(json)", out_card)
        self.assertIn(f"group wake --group {gid} --kind result --task t-out --request req-out-1", out_card)
        self.assertIn("freshContext=wake.freshContext", out_card)

        # 4. C4: Admission validation rejects local-v2 launch without payload & mismatched targetBranch without burning file;
        # verify_merge_gate rejects retargeted baseBranch even when targetBranchAllowed=True (two whitelisted branches)!
        cmd_dir = groups.commands_dir(self.repo)
        with self.assertRaisesRegex(ValueError, "launch payload"):
            group_commands.submit(self.repo, {
                "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
                "commandId": "cmd-nopay", "op": "task.launch", "authSource": "user-confirmed",
                "evidenceRef": "u", "taskId": "t-nopay", "transportMode": "local-v2",
            })
        self.assertFalse((cmd_dir / f"{gid}-cmd-nopay.json").exists())
        with self.assertRaisesRegex(ValueError, "targetBranch"):
            group_commands.submit(self.repo, {
                "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
                "commandId": "cmd-badbr", "op": "task.launch", "authSource": "user-confirmed",
                "evidenceRef": "u", "taskId": "t-badbr", "transportMode": "local-v2",
            }, payload={
                "goal": "x", "branch": "feat/badbr", "dirty": "clean",
                "workspace": "worktree",
                "meta": {
                    "taskTitle": "Bad branch", "baseRef": "main", "targetBranch": "release/other",
                    "expectedBaseSha": self.base_sha, "completionEvidence": ["unit tests"],
                    "workflowTier": "tdd", "publishAuthorized": False,
                    "implementationAuthorized": True, "hasTrellis": False,
                },
            })
        self.assertFalse((cmd_dir / f"{gid}-cmd-badbr.json").exists())

        en_out = run_cmd([
            "bash", str(AUTO_STATE), "enable", "--group", gid, "--target-ref", "refs/heads/main",
            "--coordinator", scope, "--target-branch", "main", "--allow-merge-targets", "main,release/b",
        ], self.repo, env=self.env).stdout
        sid = [ln.split("=", 1)[1] for ln in en_out.splitlines() if ln.startswith("SESSION_ID=")][0]
        run_cmd(["bash", str(AUTO_STATE), "bind-schedule", "--session", sid, "--scheduled-task-id", "sched-r4"],
                self.repo, env=self.env)

        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-pr-base", "op": "pr.merge", "authSource": "autonomous-policy",
            "evidenceRef": "auto:AD-101", "taskId": "t-pr-b", "expectedHeadSha": self.base_sha,
            "autonomousSessionId": sid, "decisionAuditId": "AD-101",
            "prNumber": 99, "prUrl": "https://github.com/org/repo/pull/99",
        })
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-pr-base")
        self.assertTrue(group_commands.permit(
            self.repo, group_id=gid, command_id="cmd-pr-base", dispatcher_thread="D1", epoch=1, session_id=sid
        )["permitted"])
        # Retargeted PR to release/b (even with targetBranchAllowed=True, same PR & HEAD) MUST HOLD!
        obs_retarget = {
            "prState": "open", "isDraft": False, "hasMergeConflicts": False,
            "baseBranch": "release/b", "targetBranchAllowed": True, "headSha": self.base_sha,
            "codexReviewClean": True, "unresolvedThreads": 0, "blockingCommentsCount": 0,
            "ciAllRequiredPassed": True, "prNumber": 99, "prUrl": "https://github.com/org/repo/pull/99",
        }
        v_rt = group_commands.verify_merge_gate(
            self.repo, group_id=gid, command_id="cmd-pr-base", dispatcher_thread="D1", epoch=1,
            pr_observation=obs_retarget,
        )
        self.assertFalse(v_rt["allowed"])
        self.assertIn("base_branch_mismatch", v_rt["reasons"])

        # 5. C3: `dispatched` command (with committed permit) survives rotation D1 -> D2,
        # re-claims cleanly, replays permit, and merges when baseBranch matches main!
        group_commands.complete(
            self.repo, group_id=gid, command_id="cmd-pr-base", dispatcher_thread="D1", epoch=1, status="dispatched"
        )
        groups.bind_dispatcher(self.repo, group_id=gid, dispatcher_thread="D2",
                               rotate=True, old_dispatcher_dead_evidence="D1 crashed mid-dispatch")
        reclaimed = group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D2", epoch=2)
        self.assertIn("cmd-pr-base", [c["commandId"] for c in reclaimed["claimed"]])
        perm_replay = group_commands.permit(
            self.repo, group_id=gid, command_id="cmd-pr-base", dispatcher_thread="D2", epoch=2, session_id=sid
        )
        self.assertTrue(perm_replay["permitted"] and perm_replay["idempotent"])
        v_ok = group_commands.verify_merge_gate(
            self.repo, group_id=gid, command_id="cmd-pr-base", dispatcher_thread="D2", epoch=2,
            pr_observation={**obs_retarget, "baseBranch": "main"},
        )
        self.assertTrue(v_ok["allowed"])
        group_commands.complete(self.repo, group_id=gid, command_id="cmd-pr-base", dispatcher_thread="D2", epoch=2)

        # 6. C4 + C8 + C19: Remote task preserves registered environmentId when omitted; monotonic cleanup sidecar
        # rejects worker writes on remote-legacy, rejects post-organizePending/settled writes,
        # rejects wrong taskId, AND replaying empty bind_cleanup_run after completion NEVER reverts command status!
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-rem-launch", "op": "task.launch", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-rem-r4", "transportMode": "remote-legacy",
        })
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D2", epoch=2, command_id="cmd-rem-launch")
        group_commands.set_remote_task_state(
            self.repo, group_id=gid, task_id="t-rem-r4", dispatcher_thread="D2", epoch=2,
            environment_id="ssh-mac-9", remote_thread_id="w-rem-9", worktree_path="/remote/wt-9",
        )
        group_commands.complete(self.repo, group_id=gid, command_id="cmd-rem-launch", dispatcher_thread="D2", epoch=2)

        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-rem-settle", "op": "task.settle", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-rem-r4",
        })
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D2", epoch=2, command_id="cmd-rem-settle")
        with self.assertRaisesRegex(ValueError, "environmentId"):
            group_commands.freeze_cleanup_intent(
                self.repo, group_id=gid, command_id="cmd-rem-settle", task_id="t-rem-r4",
                worker_thread="w-rem-9", expected_worktree="/remote/wt-9",
                dispatcher_thread="D2", epoch=2, environment_id="local",
            )
        fr_rem = group_commands.freeze_cleanup_intent(
            self.repo, group_id=gid, command_id="cmd-rem-settle", task_id="t-rem-r4",
            worker_thread="w-rem-9", expected_worktree="/remote/wt-9",
            dispatcher_thread="D2", epoch=2,
        )["cleanupIntent"]
        self.assertEqual(fr_rem["environmentId"], "ssh-mac-9")
        group_commands.bind_cleanup_run(
            self.repo, group_id=gid, command_id="cmd-rem-settle", task_id="t-rem-r4",
            dispatcher_thread="D2", epoch=2, cleanup_run_id="run-rem-9",
        )
        with self.assertRaisesRegex(ValueError, "remote-legacy"):
            group_commands.write_cleanup_receipt(
                self.repo, group_id=gid, command_id="cmd-rem-settle", worker_thread="w-rem-9",
                receipt_data={"worktreePath": "/remote/wt-9", "cleanupRunId": "run-rem-9",
                              "gitStatusClean": True, "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "ok"},
            )
        with self.assertRaisesRegex(ValueError, "taskId"):
            group_commands.write_cleanup_receipt(
                self.repo, group_id=gid, command_id="cmd-rem-settle", worker_thread="w-rem-9",
                from_dispatcher=True, dispatcher_thread="D2", epoch=2,
                receipt_data={"taskId": "other-task", "worktreePath": "/remote/wt-9", "cleanupRunId": "run-rem-9",
                              "gitStatusClean": True, "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "ok"},
            )
        group_commands.write_cleanup_receipt(
            self.repo, group_id=gid, command_id="cmd-rem-settle", worker_thread="w-rem-9",
            from_dispatcher=True, dispatcher_thread="D2", epoch=2,
            receipt_data={"worktreePath": "/remote/wt-9", "cleanupRunId": "run-rem-9",
                          "gitStatusClean": True, "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "ok"},
        )
        s1 = group_commands.settle_cleanup(
            self.repo, group_id=gid, command_id="cmd-rem-settle", task_id="t-rem-r4",
            dispatcher_thread="D2", epoch=2, run_id="run-rem-9", run_status="completed", run_idle=True,
        )
        self.assertEqual(s1["action"], "organize_once")
        with self.assertRaisesRegex(ValueError, "settlement has started"):
            group_commands.write_cleanup_receipt(
                self.repo, group_id=gid, command_id="cmd-rem-settle", worker_thread="w-rem-9",
                from_dispatcher=True, dispatcher_thread="D2", epoch=2,
                receipt_data={"worktreePath": "/remote/wt-9", "cleanupRunId": "run-rem-9",
                              "gitStatusClean": True, "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "ok"},
            )
        s2 = group_commands.settle_cleanup(
            self.repo, group_id=gid, command_id="cmd-rem-settle", task_id="t-rem-r4",
            dispatcher_thread="D2", epoch=2, run_id="run-rem-9", run_status="completed",
            run_idle=True, confirm_organized=True,
        )
        self.assertEqual(s2["action"], "settled")
        group_commands.complete(self.repo, group_id=gid, command_id="cmd-rem-settle", dispatcher_thread="D2", epoch=2)
        replay_b = group_commands.bind_cleanup_run(
            self.repo, group_id=gid, command_id="cmd-rem-settle", task_id="t-rem-r4",
            dispatcher_thread="D2", epoch=2, observed_messages=[],
        )
        self.assertTrue(replay_b["terminal"])
        self.assertEqual(groups.board(self.repo, group_id=gid)["group"]["pendingCommands"], [])

        # 7. C19: Rejecting a never-started task.launch marks placeholder task rejected so normal close_group succeeds!
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-rej-launch", "op": "task.launch", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-rej-never-started", "transportMode": "local-direct-legacy",
        })
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D2", epoch=2, command_id="cmd-rej-launch")
        group_commands.complete(
            self.repo, group_id=gid, command_id="cmd-rej-launch", dispatcher_thread="D2", epoch=2, status="rejected"
        )
        closed_ok = groups.close_group(self.repo, group_id=gid, lead_thread="W1")
        self.assertTrue(closed_ok["closed"])

        # 8. C19: Closing group makes autonomous patrol see ACTIVE=0 + GROUP_CLOSED=1 + SCHEDULED_TASK_ID,
        # blocks new enable on closed group, while still allowing disable!
        st_closed = run_cmd(["bash", str(AUTO_STATE), "status", "--session", sid], self.repo, env=self.env).stdout
        kv = dict(ln.split("=", 1) for ln in st_closed.splitlines() if "=" in ln)
        self.assertEqual(kv["ACTIVE"], "0")
        self.assertEqual(kv.get("GROUP_CLOSED"), "1")
        self.assertEqual(kv["SCHEDULED_TASK_ID"], "sched-r4")
        en_closed = run_cmd([
            "bash", str(AUTO_STATE), "enable", "--group", gid, "--target-ref", "refs/heads/main",
        ], self.repo, env=self.env, ok=False)
        self.assertNotEqual(en_closed.returncode, 0)
        run_cmd(["bash", str(AUTO_STATE), "disable", "--session", sid, "--schedule-cleanup-status", "deleted"],
                self.repo, env=self.env)

        # 9. C19: Re-bootstrapping main rejects initial bind_dispatcher using retired D1 or D2!
        re2 = groups.bootstrap(self.repo, target_ref="main", lead_thread="W9", project="proj-1")
        with self.assertRaisesRegex(ValueError, "retired"):
            groups.bind_dispatcher(self.repo, group_id=re2["groupId"], dispatcher_thread="D1")
        with self.assertRaisesRegex(ValueError, "retired"):
            groups.bind_dispatcher(self.repo, group_id=re2["groupId"], dispatcher_thread="D2")
        self.assertTrue(groups.bind_dispatcher(self.repo, group_id=re2["groupId"], dispatcher_thread="D3")["bound"])

    # ---- CR R5 Regressions: C4, C9, C19 ----
    def test_cr_r5_launch_reconcile_outbox_relaunch_and_recreated_group_patrol(self):
        # 1. C9: Pre-bind dispatcher.refresh gets a live freshContext=True outbox on initial bind_dispatcher;
        # acked pre-claim command.wake is NOT duplicated by same-epoch --rebind!
        boot = groups.bootstrap(self.repo, target_ref="main", lead_thread="W1", project="proj-1")
        gid, scope = boot["groupId"], boot["groupScopeId"]
        pre_ref = group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-pre-ref", "op": "dispatcher.refresh", "authSource": "system-refresh",
            "evidenceRef": "sys:pre", "freshContext": True,
        })
        self.assertTrue(pre_ref["awaitingDispatcherBind"])
        groups.bind_dispatcher(self.repo, group_id=gid, dispatcher_thread="D1")
        pend_after_bind = group_commands.pending_deliveries(self.repo, group_id=gid)["pending"]
        ref_items = [o for o in pend_after_bind if o["kind"] == "dispatcher.refresh"]
        self.assertEqual(len(ref_items), 1)
        self.assertTrue(ref_items[0]["freshContext"])
        self.assertTrue(ref_items[0]["hostCall"]["args"]["freshContext"])

        # Submit normal command, ACK wake BEFORE claim, then call --rebind -> MUST NOT mint a duplicate wake!
        sub_ack = group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-acked-preclaim", "op": "task.steer", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-ack", "summary": "steer",
        })
        group_commands.pending_deliveries(self.repo, group_id=gid, ack_outbox_id=sub_ack["outbox"]["outboxId"])
        rebound = group_commands.pending_deliveries(self.repo, group_id=gid, rebind_for_current=True)["pending"]
        self.assertEqual([o for o in rebound if o.get("commandId") == "cmd-acked-preclaim"], [])

        # Drain pre-bind refresh + steer
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1,
                             claim_refresh_seq=ref_items[0]["refreshSeq"])
        group_commands.complete(self.repo, group_id=gid, command_id="cmd-pre-ref", dispatcher_thread="D1", epoch=1)
        group_commands.complete(self.repo, group_id=gid, command_id="cmd-acked-preclaim", dispatcher_thread="D1", epoch=1)

        # 2. C4: Empty {} local-v2 launch payload rejected at admission without creating command file;
        # already-merged PR on DIFFERENT baseBranch MUST HOLD (never reconcile main's pr.merge as completed)!
        cmd_dir = groups.commands_dir(self.repo)
        with self.assertRaises(ValueError):
            group_commands.submit(self.repo, {
                "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
                "commandId": "cmd-empty-pay", "op": "task.launch", "authSource": "user-confirmed",
                "evidenceRef": "u", "taskId": "t-empty", "transportMode": "local-v2",
            }, payload={})
        self.assertFalse((cmd_dir / f"{gid}-cmd-empty-pay.json").exists())

        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-pr-wrongbase-merged", "op": "pr.merge", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-pr-m", "expectedHeadSha": self.base_sha,
            "prNumber": 105, "prUrl": "https://github.com/org/repo/pull/105",
        })
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1,
                             command_id="cmd-pr-wrongbase-merged")
        v_wrong_merged = group_commands.verify_merge_gate(
            self.repo, group_id=gid, command_id="cmd-pr-wrongbase-merged",
            dispatcher_thread="D1", epoch=1,
            pr_observation={
                "prState": "merged", "mergedHeadSha": self.base_sha, "baseBranch": "release/b",
                "prNumber": 105, "prUrl": "https://github.com/org/repo/pull/105",
                "isDraft": False, "hasMergeConflicts": False, "targetBranchAllowed": True,
                "headSha": self.base_sha, "codexReviewClean": True, "unresolvedThreads": 0,
                "blockingCommentsCount": 0, "ciAllRequiredPassed": True,
            },
        )
        self.assertEqual(v_wrong_merged["action"], "hold")
        self.assertIn("base_branch_mismatch", v_wrong_merged["reasons"])
        group_commands.complete(self.repo, group_id=gid, command_id="cmd-pr-wrongbase-merged",
                                dispatcher_thread="D1", epoch=1, status="rejected")

        # 3. C19: Re-launching a previously rejected taskId updates launchCommandId + status and blocks close_group while running!
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-rel-1", "op": "task.launch", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-relaunch", "transportMode": "local-direct-legacy",
        })
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-rel-1")
        group_commands.complete(self.repo, group_id=gid, command_id="cmd-rel-1",
                                dispatcher_thread="D1", epoch=1, status="rejected")
        # Re-submit launch with same taskId -> re-opens task ownership
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-rel-2", "op": "task.launch", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-relaunch", "transportMode": "local-direct-legacy",
        })
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-rel-2")
        group_commands.complete(self.repo, group_id=gid, command_id="cmd-rel-2", dispatcher_thread="D1", epoch=1)
        # Even with 0 open commands, relaunched task is still queued/running -> normal close_group MUST fail!
        with self.assertRaisesRegex(ValueError, "open commands"):
            groups.close_group(self.repo, group_id=gid, lead_thread="W1")
        group_commands.set_remote_task_state(
            self.repo, group_id=gid, task_id="t-relaunch", dispatcher_thread="D1", epoch=1,
            environment_id="local", remote_thread_id="w-rel", status="running",
        )
        with self.assertRaisesRegex(ValueError, "open commands"):
            groups.close_group(self.repo, group_id=gid, lead_thread="W1")
        # Mark task completed so normal close succeeds
        group_commands.set_remote_task_state(
            self.repo, group_id=gid, task_id="t-relaunch", dispatcher_thread="D1", epoch=1,
            environment_id="local", remote_thread_id="w-rel", status="completed",
        )

        # 4. C19: Closing group + recreating a NEW group on the same branch BEFORE old patrol runs MUST NOT reactivate old patrol!
        en_old = run_cmd([
            "bash", str(AUTO_STATE), "enable", "--group", gid, "--target-ref", "refs/heads/main",
            "--coordinator", scope, "--target-branch", "main",
        ], self.repo, env=self.env).stdout
        sid_old = [ln.split("=", 1)[1] for ln in en_old.splitlines() if ln.startswith("SESSION_ID=")][0]
        run_cmd(["bash", str(AUTO_STATE), "bind-schedule", "--session", sid_old, "--scheduled-task-id", "sched-old"],
                self.repo, env=self.env)
        groups.close_group(self.repo, group_id=gid, lead_thread="W1")
        # Recreate a brand new active group on main BEFORE old patrol checks status!
        new_boot = groups.bootstrap(self.repo, target_ref="main", lead_thread="W2", project="proj-1")
        self.assertNotEqual(new_boot["groupId"], gid)
        st_old_after_recreate = run_cmd(
            ["bash", str(AUTO_STATE), "status", "--session", sid_old], self.repo, env=self.env
        ).stdout
        kv_old = dict(ln.split("=", 1) for ln in st_old_after_recreate.splitlines() if "=" in ln)
        self.assertEqual(kv_old["ACTIVE"], "0")
        self.assertEqual(kv_old.get("GROUP_CLOSED"), "1")
        self.assertEqual(kv_old["SCHEDULED_TASK_ID"], "sched-old")
        sh_old = json.loads(run_cmd(
            ["bash", str(AUTO_STATE), "show", "--group", gid, "--target-ref", "refs/heads/main", "--session", sid_old],
            self.repo, env=self.env,
        ).stdout)
        self.assertEqual(sh_old["ACTIVE"], 0)
        # New group enables cleanly on main!
        en_new = run_cmd([
            "bash", str(AUTO_STATE), "enable", "--group", new_boot["groupId"], "--target-ref", "refs/heads/main",
            "--coordinator", new_boot["groupScopeId"], "--target-branch", "main",
        ], self.repo, env=self.env).stdout
        kv_new = dict(ln.split("=", 1) for ln in en_new.splitlines() if "=" in ln)
        self.assertEqual(kv_new["ACTIVE"], "1")

    # ---- CR R7 Regressions: C3 (complete auth gate) & C9 (cleanup wake contract) ----
    def test_cr_r7_complete_auth_gate_and_cleanup_wake_contract(self):
        boot, _ = self._setup_group(target="main", lead="W1", dispatcher="D1")
        gid, scope = boot["groupId"], boot["groupScopeId"]
        en_out = run_cmd([
            "bash", str(AUTO_STATE), "enable", "--group", gid, "--target-ref", "refs/heads/main",
            "--coordinator", scope, "--target-branch", "main",
        ], self.repo, env=self.env).stdout
        sid = [ln.split("=", 1)[1] for ln in en_out.splitlines() if ln.startswith("SESSION_ID=")][0]

        # Submit autonomous command: unclaimed complete/dispatched MUST fail with zero state/counter mutation!
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-r7-auto", "op": "task.steer", "authSource": "autonomous-policy",
            "evidenceRef": "auto:AD-701", "taskId": "t-r7", "summary": "steer",
            "autonomousSessionId": sid, "decisionAuditId": "AD-701",
        })
        for bad_st in ("completed", "dispatched", "held"):
            with self.assertRaises(ValueError):
                group_commands.complete(self.repo, group_id=gid, command_id="cmd-r7-auto",
                                        dispatcher_thread="D1", epoch=1, status=bad_st)
        bd0 = groups.board(self.repo, group_id=gid)["group"]
        self.assertEqual(bd0["completedOpsSinceRefresh"], 0)
        self.assertEqual(bd0["pendingCommands"][0]["status"], "queued")

        # Claimed WITHOUT permit -> complete/dispatched MUST still fail with zero counter increment!
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id="cmd-r7-auto")
        for bad_st in ("completed", "dispatched"):
            with self.assertRaisesRegex(ValueError, "permit"):
                group_commands.complete(self.repo, group_id=gid, command_id="cmd-r7-auto",
                                        dispatcher_thread="D1", epoch=1, status=bad_st)
        self.assertEqual(groups.board(self.repo, group_id=gid)["group"]["completedOpsSinceRefresh"], 0)

        # Commit permit, then rotate D1 -> D2: BEFORE D2 re-claims, complete/dispatched MUST fail!
        self.assertTrue(group_commands.permit(
            self.repo, group_id=gid, command_id="cmd-r7-auto", dispatcher_thread="D1", epoch=1, session_id=sid
        )["permitted"])
        groups.bind_dispatcher(self.repo, group_id=gid, dispatcher_thread="D2",
                               rotate=True, old_dispatcher_dead_evidence="D1 crashed")
        for bad_st in ("completed", "dispatched"):
            with self.assertRaises(ValueError):
                group_commands.complete(self.repo, group_id=gid, command_id="cmd-r7-auto",
                                        dispatcher_thread="D2", epoch=2, status=bad_st)
        self.assertEqual(groups.board(self.repo, group_id=gid)["group"]["completedOpsSinceRefresh"], 0)

        # After D2 re-claims -> dispatched & completed succeed, count ONCE, and terminal replay stays idempotent!
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D2", epoch=2, command_id="cmd-r7-auto")
        group_commands.complete(self.repo, group_id=gid, command_id="cmd-r7-auto",
                                dispatcher_thread="D2", epoch=2, status="dispatched")
        c_ok = group_commands.complete(self.repo, group_id=gid, command_id="cmd-r7-auto",
                                       dispatcher_thread="D2", epoch=2, status="completed")
        self.assertFalse(c_ok["idempotent"])
        self.assertEqual(c_ok["completedOpsSinceRefresh"], 1)
        c_rep = group_commands.complete(self.repo, group_id=gid, command_id="cmd-r7-auto",
                                        dispatcher_thread="D2", epoch=2, status="completed")
        self.assertTrue(c_rep["idempotent"])
        self.assertEqual(c_rep["completedOpsSinceRefresh"], 1)

        # C9: Cleanup receipt wake object fields match t3-task-cleanup/SKILL.md contract (threadId/mode/clientRequestId/message/freshContext)
        group_commands.submit(self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": "cmd-r7-clean", "op": "task.settle", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "t-r7-cl", "workerThreadId": "w-r7",
        }, payload={"worktreePath": "/tmp/wt-r7"})
        group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D2", epoch=2, command_id="cmd-r7-clean")
        group_commands.freeze_cleanup_intent(
            self.repo, group_id=gid, command_id="cmd-r7-clean", task_id="t-r7-cl",
            worker_thread="w-r7", expected_worktree="/tmp/wt-r7", dispatcher_thread="D2", epoch=2,
        )
        rcpt = group_commands.write_cleanup_receipt(
            self.repo, group_id=gid, command_id="cmd-r7-clean", worker_thread="w-r7",
            receipt_data={"worktreePath": "/tmp/wt-r7", "gitStatusClean": True,
                          "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "ok"},
        )
        w = rcpt["wake"]
        self.assertEqual(w["threadId"], "D2")
        self.assertEqual(w["mode"], "queue")
        self.assertIsInstance(w["clientRequestId"], str)
        self.assertIsInstance(w["message"], str)
        self.assertIsInstance(w["freshContext"], bool)
        self.assertNotIn("activeDispatcherThreadId", w)
        skill_txt = (ROOT / "skills/t3-task-cleanup/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("threadId=wake.threadId", skill_txt)
        self.assertIn("message=wake.message", skill_txt)
        self.assertNotIn("activeDispatcherThreadId", skill_txt)

    def test_multi_stream_same_target_branch_and_pr_prefix(self):
        # Concurrent independent Project Groups on the SAME targetRef (refs/heads/main) using --stream + --pr-prefix
        b160 = groups.bootstrap(
            self.repo, target_ref="main", stream="v1.6.0", pr_prefix="[v1.6.0]",
            lead_thread="W160", project="p1", lead_link="[1.6.0 Main](t3://w160)",
        )
        b161 = groups.bootstrap(
            self.repo, target_ref="main", stream="v1.6.1", pr_prefix="[v1.6.1]",
            lead_thread="W161", project="p1", lead_link="[1.6.1 Main](t3://w161)",
        )
        bdef = groups.bootstrap(
            self.repo, target_ref="main", lead_thread="WDEF", project="p1",
        )
        self.assertEqual(b160["action"], "created")
        self.assertEqual(b161["action"], "created")
        self.assertEqual(bdef["action"], "created")
        self.assertEqual(b160["stream"], "v1.6.0")
        self.assertEqual(b160["prPrefix"], "[v1.6.0]")
        self.assertEqual(b161["stream"], "v1.6.1")
        self.assertEqual(b161["prPrefix"], "[v1.6.1]")
        self.assertEqual(bdef["stream"], "")
        self.assertEqual(len({b160["groupId"], b161["groupId"], bdef["groupId"]}), 3)

        # Distinct slot files; unnamed default preserves legacy ref_digest(targetRef).json filename!
        p160 = groups.group_path(self.repo, "main", stream="v1.6.0")
        p161 = groups.group_path(self.repo, "main", stream="v1.6.1")
        pdef = groups.group_path(self.repo, "main")
        self.assertTrue(p160.is_file() and p161.is_file() and pdef.is_file())
        self.assertEqual(pdef.name, groups.ref_digest("main") + ".json")
        self.assertEqual(len({p160.name, p161.name, pdef.name}), 3)

        # Same lead window cannot simultaneously bind another stream on the same branch
        with self.assertRaises(ValueError):
            groups.bootstrap(self.repo, target_ref="main", stream="v1.6.2", lead_thread="W160", project="p1")

        # Case-insensitive stream collision targets the same slot and requires --takeover
        with self.assertRaises(ValueError):
            groups.bootstrap(self.repo, target_ref="main", stream="V1.6.0", lead_thread="W999", project="p1")

        # Invalid stream / prPrefix rejected fail-closed
        with self.assertRaises(ValueError):
            groups.bootstrap(self.repo, target_ref="main", stream="../bad", lead_thread="W998", project="p1")
        with self.assertRaises(ValueError):
            groups.bootstrap(self.repo, target_ref="main", stream="v1.6.9", pr_prefix="bad\nline",
                             lead_thread="W998", project="p1")

        # Lookup & board disambiguation (C3: default-group contract preserved + explicit --all-streams + selector intersection)
        with self.assertRaises(ValueError):
            groups.find_group(self.repo, target_ref="main")
        self.assertEqual(groups.find_group(self.repo, target_ref="main", stream="v1.6.1")["groupId"], b161["groupId"])
        self.assertEqual(groups.find_group(self.repo, target_ref="main", stream="")["groupId"], bdef["groupId"])

        # Conflicting combined selectors MUST intersect (never silently drop --group / --lead!)
        self.assertIsNone(groups.find_group(self.repo, target_ref="main", stream="v1.6.1", group_id=bdef["groupId"]))
        self.assertIsNone(groups.find_group(self.repo, target_ref="main", stream="v1.6.0", lead_thread="W161"))
        conflict_bd = groups.board(self.repo, target_ref="main", stream="v1.6.1", group_id=bdef["groupId"])
        self.assertFalse(conflict_bd["found"])
        self.assertIsNone(conflict_bd["group"])
        with self.assertRaises(ValueError):
            groups.board(self.repo, target_ref="main", all_streams=True, group_id=b160["groupId"])

        # Backward-compatible default-group contract: board(target_ref="main") ALWAYS returns default unnamed slot!
        def_bd = groups.board(self.repo, target_ref="main")
        self.assertTrue(def_bd["found"])
        self.assertEqual(def_bd["group"]["groupId"], bdef["groupId"])
        self.assertEqual(def_bd["group"]["stream"], "")

        # Explicit --all-streams lists every stream on main
        multi_bd = groups.board(self.repo, target_ref="main", all_streams=True)
        self.assertEqual(multi_bd["count"], 3)
        self.assertEqual(multi_bd["targetRef"], "refs/heads/main")
        self.assertEqual({g["stream"] for g in multi_bd["groups"]}, {"", "v1.6.0", "v1.6.1"})

        single_bd = groups.board(self.repo, target_ref="main", stream="v1.6.0")
        self.assertTrue(single_bd["found"])
        self.assertEqual(single_bd["group"]["groupId"], b160["groupId"])
        self.assertEqual(single_bd["group"]["prPrefix"], "[v1.6.0]")

        # Branch with ONLY a named stream (no default slot): board(target_ref=...) returns found=False (never misroutes named stream as default!)
        bonly = groups.bootstrap(
            self.repo, target_ref="release/b", stream="v2.0.0", pr_prefix="[v2.0.0]",
            lead_thread="W200", project="p1",
        )
        self.assertFalse(groups.board(self.repo, target_ref="release/b")["found"])
        self.assertEqual(groups.board(self.repo, target_ref="release/b", stream="v2.0.0")["group"]["groupId"], bonly["groupId"])
        self.assertEqual(groups.board(self.repo, target_ref="release/b", all_streams=True)["count"], 1)

        # Bind independent Dispatchers; dispatcher.init carries stream & prPrefix
        bd160 = groups.bind_dispatcher(self.repo, group_id=b160["groupId"], dispatcher_thread="D160")
        bd161 = groups.bind_dispatcher(self.repo, group_id=b161["groupId"], dispatcher_thread="D161")
        self.assertEqual(bd160["initOutbox"]["frozenPayload"]["stream"], "v1.6.0")
        self.assertEqual(bd160["initOutbox"]["frozenPayload"]["prPrefix"], "[v1.6.0]")
        self.assertEqual(bd161["initOutbox"]["frozenPayload"]["stream"], "v1.6.1")

        # Submit, claim, complete & flow prepare propagate prPrefix into launch card and Stage 3 context card
        wt = self.tmp / "wt-ms-160"
        self._git(self.repo, "worktree", "add", "-q", "-b", "feat/ms-160-demo", str(wt), "main")
        meta_launch = {
            "branch": "feat/ms-160-demo",
            "goal": "Implement multi-stream test feature",
            "dirty": "clean only",
            "workspace": {"type": "existing_worktree", "worktreePath": str(wt)},
            "meta": {
                "taskTitle": "Demo task",
                "baseRef": "main",
                "targetBranch": "main",
                "expectedBaseSha": self.base_sha,
                "completionEvidence": ["unit tests"],
                "workflowTier": "single-track",
                "tddExemptReason": "focused multi-stream test",
                "coordinatorThreadId": "D160",
                "publishAuthorized": True,
                "implementationAuthorized": True,
                "hasTrellis": False,
                "planDocRef": "plan.md",
            },
        }
        sub = group_commands.submit(self.repo, {
            "version": 1, "groupId": b160["groupId"], "targetRef": "refs/heads/main",
            "commandId": "cmd-ms-1", "op": "task.launch", "authSource": "user-confirmed",
            "evidenceRef": "u", "taskId": "ms-task-1", "transportMode": "local-v2",
        }, payload=meta_launch)
        self.assertTrue(sub["submitted"])
        group_commands.claim(self.repo, group_id=b160["groupId"], dispatcher_thread="D160", epoch=1, command_id="cmd-ms-1")

        # Legacy ungrouped v1 prepare on main fails closed cleanly when multiple active streams exist!
        launch_file = self.tmp / "ms-launch.json"
        launch_file.write_text(json.dumps(meta_launch), encoding="utf-8")
        b_host = self._panel_batch(b160["groupScopeId"], "ms-task-1", "ms-b1", "HOST", group=b160["groupId"])
        ungrouped = self._flow(
            self.repo, "prepare", "--coordinator", "W_OLD", "--task", "ms-task-1", "--project", "p1",
            "--launch", str(launch_file), "--batch", "ms-b1", "--stage", "1", "--tier", "standard",
            ok=False,
        )
        self.assertNotEqual(ungrouped.returncode, 0)
        self.assertIn("active project group(s)", ungrouped.stderr)

        # Grouped v2 prepare succeeds for v1.6.0 and injects PR title prefix into launch card & Stage 3 context!
        prep = self._flow(
            self.repo, "prepare", "--coordinator", b160["groupScopeId"], "--task", "ms-task-1", "--project", "p1",
            "--group", b160["groupId"], "--dispatcher-thread", "D160", "--epoch", "1", "--command-id", "cmd-ms-1",
            "--launch", str(launch_file), "--batch", "ms-b1", "--stage", "1", "--tier", "standard",
        )
        self.assertIn("PR title prefix required: [v1.6.0]", prep["message"])

        # Launch retry stays deterministic even after group prPrefix changes (snapshot preserved in record)
        groups.bootstrap(
            self.repo, target_ref="main", stream="v1.6.0", pr_prefix="[v1.6.0-beta]",
            lead_thread="W160", project="p1",
        )
        prep_retry = self._flow(
            self.repo, "prepare", "--coordinator", b160["groupScopeId"], "--task", "ms-task-1", "--project", "p1",
            "--group", b160["groupId"], "--dispatcher-thread", "D160", "--epoch", "1", "--command-id", "cmd-ms-1",
            "--launch", str(launch_file), "--batch", "ms-b1", "--stage", "1", "--tier", "standard",
            "--retry", prep["clientRequestId"],
        )
        self.assertEqual(prep_retry["message"], prep["message"])

        # C5: Verify worker `t3-flow.py context` for Stage 3 picks up BOTH updated prPrefix AND cleared prPrefix=""!
        (wt / "plan.md").write_text("# Plan\n", encoding="utf-8")
        self._git(wt, "add", "plan.md")
        self._git(wt, "commit", "-qm", "chore: plan")
        impl_sha = self._git(wt, "rev-parse", "HEAD")
        wt_meta = dict(meta_launch["meta"], taskThreadId="w-ms-1", modelConfig=b_host["modelConfig"],
                       planCommitSha=impl_sha)
        wf_init = self.tmp / "ms-wf-init.json"
        wf_init.write_text(json.dumps({"stage": "stage2-implementing", "taskMeta": wt_meta}), encoding="utf-8")
        run_cmd(["bash", str(WF_STATE), "init", "--file", str(wf_init)], wt, env=self.env)
        cal_file = self.tmp / "ms-cal.json"
        cal_file.write_text(json.dumps({
            "status": "passed", "alignmentSummary": "aligned", "verifiedTests": ["unit tests"],
        }), encoding="utf-8")
        run_cmd(["bash", str(WF_STATE), "record-calibration", "--file", str(cal_file)], wt, env=self.env)
        _, cur_st = state.snapshot(wt, "stage3")
        with store.transaction(self.repo, b160["groupScopeId"], "ms-task-1", write=True) as rec:
            rec["thread"] = "w-ms-1"
            rec["worker"] = str(wt.resolve())
            rec["run"] = "run-stage3"
            rec["readyHead"] = impl_sha
            rec["guard"] = state.fingerprint(cur_st)
            rec["command"] = {
                "v": 1, "task": "ms-task-1", "op": "stage.resume", "stage": 3,
                "channel": "message", "request": "req-ms-3", "head": impl_sha, "tier": "standard",
            }
        ctx_updated = run_cmd(
            [sys.executable, "-B", str(FLOW), "context", "--request", "req-ms-3", "--thread", "w-ms-1"],
            wt, env=self.env,
        ).stdout
        self.assertIn("PR title prefix required: [v1.6.0-beta]", ctx_updated)
        # Active v2 dispatch propagates dispatchRenderVersion=2 into Stage 3 context card.
        self.assertIn("--deliver", ctx_updated)
        self.assertIn("[t3-report:...]", ctx_updated)
        self.assertNotIn("group wake", ctx_updated)
        # Legacy dispatch without dispatchRenderVersion (or version 1) retains v1 receipt instructions.
        with store.transaction(self.repo, b160["groupScopeId"], "ms-task-1", write=True) as rec_leg:
            rec_leg.pop("dispatchRenderVersion", None)
        ctx_legacy = run_cmd(
            [sys.executable, "-B", str(FLOW), "context", "--request", "req-ms-3", "--thread", "w-ms-1"],
            wt, env=self.env,
        ).stdout
        self.assertIn("group wake", ctx_legacy)
        self.assertNotIn("[t3-report:...]", ctx_legacy)

        groups.bootstrap(
            self.repo, target_ref="main", stream="v1.6.0", pr_prefix="",
            lead_thread="W160", project="p1",
        )
        self.assertEqual(groups.board(self.repo, group_id=b160["groupId"])["group"]["prPrefix"], "")
        ctx_cleared = run_cmd(
            [sys.executable, "-B", str(FLOW), "context", "--request", "req-ms-3", "--thread", "w-ms-1"],
            wt, env=self.env,
        ).stdout
        self.assertNotIn("PR title prefix required:", ctx_cleared)

        # Takeover on v1.6.1 preserves groupScopeId and allows updating prPrefix
        tk = groups.bootstrap(
            self.repo, target_ref="main", stream="v1.6.1", pr_prefix="[v1.6.1-rc]",
            lead_thread="W161_NEW", project="p1", takeover=True,
        )
        self.assertEqual(tk["action"], "taken_over")
        self.assertEqual(tk["groupScopeId"], b161["groupScopeId"])
        self.assertEqual(tk["prPrefix"], "[v1.6.1-rc]")

        # Closing v1.6.1 does NOT affect v1.6.0 or default group
        groups.close_group(self.repo, group_id=b161["groupId"], lead_thread="W161_NEW")
        self.assertEqual(groups.board(self.repo, group_id=b161["groupId"])["group"]["status"], "closed")
        self.assertEqual(groups.board(self.repo, group_id=b160["groupId"])["group"]["status"], "active")
        self.assertEqual(groups.board(self.repo, group_id=bdef["groupId"])["group"]["status"], "active")

        # C7/C4: Single-source-of-truth `group canonicalize` CLI & delivery.md live prPrefix contract (C5)
        main_dig12 = groups.ref_digest("main")[:12]
        canon = self._flow(self.repo, "group", "canonicalize", "--target", " main ", "--stream", "\u00a0v1.6.1\u00a0")
        self.assertEqual(canon, {
            "targetRef": "refs/heads/main", "stream": "v1.6.1", "marker": f"[stream:{main_dig12}#v1.6.1]",
        })
        canon_hash = self._flow(self.repo, "group", "canonicalize", "--target", "release/1.6#rc", "--stream", "v1.6.1")
        self.assertEqual(canon_hash["marker"], f"[stream:{groups.ref_digest('release/1.6#rc')[:12]}#v1.6.1]")
        canon_ws = self._flow(self.repo, "group", "canonicalize", "--target", "main", "--stream", "   ")
        self.assertEqual(canon_ws, {"targetRef": "refs/heads/main", "stream": "", "marker": ""})
        self.assertNotEqual(self._flow(self.repo, "group", "canonicalize", "--target", "   ", ok=False).returncode, 0)
        self.assertNotEqual(self._flow(self.repo, "group", "canonicalize", "--stream", "v1.6.1", ok=False).returncode, 0)
        self.assertNotEqual(
            self._flow(self.repo, "group", "canonicalize", "--target", "refs/tags/v1.6.1", "--stream", "v1.6.1", ok=False).returncode,
            0,
        )
        delivery_doc = (ROOT / "references/delivery.md").read_text(encoding="utf-8")
        self.assertIn("group board --group", delivery_doc)
        self.assertIn("live group `prPrefix`", delivery_doc)
        self.assertIn('PR title prefix required: [v1.6.0] (format PR title as "[v1.6.0] <title>").', prep["message"])

    def test_launch_card_render_versions_and_upgrade_retry_stability(self):
        """Historical render_version 1 & 2 stay byte-identical on --retry; new v2 grouped dispatches use v3 BOOT."""
        from communication import cards
        boot, _ = self._setup_group(target="main", lead="W1", dispatcher="D1")
        gid, scope = boot["groupId"], boot["groupScopeId"]
        wt = self.tmp / "wt-rv"
        self._git(self.repo, "worktree", "add", "-q", "-b", "feat/rv", str(wt), "main")

        def _make_launch(task_id, batch_id, branch):
            batch_data = self._panel_batch(scope, task_id, batch_id, "HOST", group=gid)
            brief = {
                "goal": f"Verify render versioning for {task_id}",
                "branch": branch, "dirty": "clean",
                "workspace": {"type": "existing_worktree", "worktreePath": str(wt)},
                "meta": {
                    "taskTitle": task_id, "targetBranch": "main", "baseRef": "main",
                    "expectedBaseSha": self.base_sha, "hasTrellis": False,
                    "workflowTier": "single-track", "tddExemptReason": "render version test",
                    "implementationAuthorized": True, "publishAuthorized": False,
                    "coordinatorThreadId": "D1", "completionEvidence": ["unit tests pass"],
                    "planDocRef": "plan.md",
                },
            }
            cid = f"cmd-{task_id}"
            group_commands.submit(self.repo, {
                "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
                "commandId": cid, "op": "task.launch", "authSource": "user-confirmed",
                "evidenceRef": f"chat:{cid}", "taskId": task_id, "transportMode": "local-v2",
            }, payload=brief)
            group_commands.claim(self.repo, group_id=gid, dispatcher_thread="D1", epoch=1, command_id=cid)
            bf = self.tmp / f"brief-{task_id}.json"
            bf.write_text(json.dumps(brief), encoding="utf-8")
            return cid, brief, bf, batch_data["modelConfig"]

        # Fresh grouped launch records dispatchRenderVersion=3 and includes BOOT_V3 English-only line.
        cid_v3, brief_v3, bf_v3, _ = _make_launch("task-rv3", "b-rv-3", "feat/rv")
        prep_v3 = self._flow(
            self.repo, "prepare", "--coordinator", scope, "--task", "task-rv3",
            "--project", "p1", "--environment", "local", "--stage", "1", "--tier", "standard",
            "--launch", str(bf_v3), "--batch", "b-rv-3", "--channel", "message",
            "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1", "--command-id", cid_v3,
        )
        self.assertIn("Use English for all inter-agent messages", prep_v3["message"])
        self.assertIn("decisionKind", prep_v3["message"])
        with store.transaction(self.repo, scope, "task-rv3", write=False) as rec3:
            self.assertEqual(rec3["dispatchRenderVersion"], 3)

        # Verify cards.message preserves original BOOT (without BOOT_V3 English line) for render_version 1 & 2.
        sample_cmd = {"v": 1, "task": "t1", "op": "task.start", "stage": 1, "channel": "message",
                      "request": "req-pin", "head": self.base_sha, "tier": "standard"}
        m1 = cards.message(sample_cmd, brief_v3, group_id=gid, render_version=1)
        m2 = cards.message(sample_cmd, brief_v3, group_id=gid, render_version=2)
        m3 = cards.message(sample_cmd, brief_v3, group_id=gid, render_version=3)
        self.assertNotIn("Use English for all inter-agent messages", m1)
        self.assertNotIn("Use English for all inter-agent messages", m2)
        self.assertIn("Use English for all inter-agent messages", m3)
        self.assertNotIn("decisionKind", m1)
        self.assertIn("decisionKind", m2)
        self.assertIn("decisionKind", m3)

        # Simulate pre-upgrade prepared launches persisted at dispatchRenderVersion=1 and dispatchRenderVersion=2,
        # then verify `--retry ORIGINAL_REQUEST_ID` reproduces byte-identical payloads without "payload changed on retry".
        for hist_ver in (1, 2):
            task_id = f"task-hist-v{hist_ver}"
            batch_id = f"b-hist-{hist_ver}"
            cid, ldata, bf, mcfg = _make_launch(task_id, batch_id, "feat/rv")
            p_first = self._flow(
                self.repo, "prepare", "--coordinator", scope, "--task", task_id,
                "--project", "p1", "--environment", "local", "--stage", "1", "--tier", "standard",
                "--launch", str(bf), "--batch", batch_id, "--channel", "message",
                "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1", "--command-id", cid,
            )
            req_id = p_first["clientRequestId"]
            # Rewrite stored record to exact pre-upgrade hist_ver + its pre-upgrade rendered payload digest.
            with store.transaction(self.repo, scope, task_id, write=True) as rec:
                rec["dispatchRenderVersion"] = hist_ver
                cmd = rec["command"]
                launch_with_cfg = dict(ldata, meta=dict(ldata["meta"], modelConfig=mcfg))
                hist_msg = cards.message(cmd, launch_with_cfg, group_id=gid, pr_prefix=rec.get("prPrefix", ""),
                                         render_version=hist_ver)
                if hist_ver >= 2:
                    from policy.stop_guard import format_worker_bind_header
                    hist_msg = format_worker_bind_header(
                        self.repo, group_id=gid, task_id=task_id, request_id=cmd["request"]
                    ) + "\n" + hist_msg
                hist_payload = {"clientRequestId": req_id, "message": hist_msg,
                                "modelSelection": p_first["modelSelection"]}
                rec["payload"] = digest(hist_payload)
            # Retry MUST succeed and match hist_payload verbatim!
            p_retry = self._flow(
                self.repo, "prepare", "--coordinator", scope, "--task", task_id,
                "--project", "p1", "--environment", "local", "--stage", "1", "--tier", "standard",
                "--launch", str(bf), "--batch", batch_id, "--channel", "message",
                "--retry", req_id, "--group", gid, "--dispatcher-thread", "D1", "--epoch", "1",
            )
            self.assertEqual(p_retry, hist_payload)
            self.assertNotIn("Use English for all inter-agent messages", p_retry["message"])

    def test_bootstrap_inherits_unbound_thread_ui_design_policy(self):
        from policy.preferences import read_preferences, save_preferences
        unbound = Settings(self.repo, "W_UI_LEAD")
        rev = read_preferences(unbound.keys)["revision"]
        save_preferences(
            unbound.keys, revision=rev, scope="thread",
            ui_design="external-handoff", ui_design_prompt="Use Claude Desktop for visual polish",
        )
        boot = groups.bootstrap(
            self.repo, target_ref="release/b", lead_thread="W_UI_LEAD", project="p1",
        )
        self.assertTrue(boot["inheritedThreadPrefs"])
        group_keys = Settings(self.repo, boot["groupScopeId"], "T_UI_1").keys
        eff = read_preferences(group_keys)["effective"]
        self.assertEqual(eff["uiDesign"], "external-handoff")
        self.assertEqual(eff["uiDesignPrompt"], "Use Claude Desktop for visual polish")


if __name__ == "__main__":
    unittest.main()
