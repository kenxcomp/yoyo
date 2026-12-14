"""End-to-end tests for hard-enforced tiered test gate, cross-worktree inheritance,
pinned policy immutability, atomic state transitions, multi-harness PreToolUse hooks,
final-gate failure diagnosis and observability.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]
sys.path.insert(0, str(ROOT))

from communication.state import project_key
from policy import test_gate

WF_STATE = ROOT / "scripts/t3-workflow-state.sh"
TG_CLI = ROOT / "scripts/t3-test-gate.py"
POLICY_CLI = ROOT / "scripts/t3-policy.py"
INSIGHTS_CLI = ROOT / "scripts/t3-insights.py"
INSTALL_SH = ROOT / "scripts/install-skills.sh"
WF_DISP = ROOT / "scripts/t3-delegate-dispatch.sh"


def run_cmd(cmd, cwd, *, env=None, input_text=None):
    merged_env = dict(os.environ)
    for k in list(merged_env):
        if k.startswith("GIT_"):
            merged_env.pop(k, None)
    if env:
        merged_env.update(env)
    return subprocess.run(
        cmd,
        cwd=cwd,
        input=input_text,
        text=True,
        capture_output=True,
        timeout=30,
        env=merged_env,
    )


class ClassifierTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads(json.dumps(test_gate.DEFAULT_POLICY))

    def classify(self, cmd, policy=None):
        return test_gate.classify_command(cmd, "/tmp", policy or self.policy)["tier"]

    def test_builtin_frameworks_three_tiers(self):
        cases = [
            # Non-test
            ("git status", "non-test"),
            ("xcodebuild build-for-testing -scheme Demo", "non-test"),
            ("swift build", "non-test"),
            ("cargo check --workspace", "non-test"),
            ("mvn test-compile", "non-test"),
            ("mvn package -DskipTests", "non-test"),
            ("mvn test -DskipTests", "non-test"),
            # Focused
            ("xcodebuild test -scheme Demo -only-testing:DemoTests/AuthTests", "focused"),
            ("xcodebuild test-without-building -only-testing:DemoTests/A -only-testing:DemoTests/B", "focused"),
            ("swift test --filter AuthTests", "focused"),
            ("pytest tests/test_auth.py", "focused"),
            ("python3 -B -m pytest -k test_login", "focused"),
            ("python3 -Bm pytest tests/test_auth.py", "focused"),
            ("uv run pytest tests/test_a.py::test_one", "focused"),
            ("python3 -B -m unittest tests.test_auth", "focused"),
            ("python3 -B -m unittest -v -k test_auth", "focused"),
            ("python3 -B -m unittest discover -s tests -p test_auth.py", "focused"),
            ("npx vitest run src/auth.test.ts", "focused"),
            ("npx -y playwright test tests/login.spec.ts", "focused"),
            ("npx mocha test/auth.spec.js", "focused"),
            ("npm test -- src/auth.test.ts", "focused"),
            ("node --test plugins/t3-workflow/model-settings/test_i18n.mjs", "focused"),
            ("node --test --test-name-pattern login", "focused"),
            ("go test", "focused"),
            ("go test -run TestAuth ./...", "focused"),
            ("go test ./pkg/auth", "focused"),
            ("cargo test --test auth_integration", "focused"),
            ("./gradlew test --tests com.example.AuthTest", "focused"),
            ("mvn test -Dtest=AuthTest#testLogin", "focused"),
            ("bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh", "focused"),
            ("./scripts/run-tests.sh --only-testing AppTests/AuthTests", "focused"),
            # Task-full (scoped multi-target / whole test target)
            ("xcodebuild test -scheme Demo -only-testing:DemoTests", "task-full"),
            ("xcodebuild test -scheme Demo -only-testing:DemoTests/", "task-full"),
            (
                "xcodebuild test -only-testing:A/T1 -only-testing:A/T2 -only-testing:A/T3 -only-testing:A/T4",
                "task-full",
            ),
            ("pytest tests/t1.py tests/t2.py tests/t3.py tests/t4.py", "task-full"),
            ("python3 -B -m unittest discover -s plugins/t3-workflow/tests", "task-full"),
            ("go test ./pkg/a ./pkg/b ./pkg/c ./pkg/d", "task-full"),
            ("./scripts/run-tests.sh --only-testing A/1,A/2,A/3,A/4", "task-full"),
            ("npm run test:unit", "task-full"),
            # Repo-wide (unfiltered whole repo & flag edge cases)
            ("xcodebuild test -scheme Demo", "repo-wide"),
            ("swift test", "repo-wide"),
            ("swift test --filter '.*'", "repo-wide"),
            ("pytest", "repo-wide"),
            ("python3 -Bm pytest", "repo-wide"),
            ("python3 -m pytest tests/", "repo-wide"),
            ("python3 -B -m unittest discover", "repo-wide"),
            ("python3 -B -m unittest -v discover", "repo-wide"),
            ("npm test", "repo-wide"),
            ("pnpm test", "repo-wide"),
            ("vitest run", "repo-wide"),
            ("vitest run --bail 1", "repo-wide"),
            ("jest --maxWorkers 2", "repo-wide"),
            ("npx -y playwright test", "repo-wide"),
            ("npx mocha", "repo-wide"),
            ("node --test --test-reporter spec", "repo-wide"),
            ("go test ./...", "repo-wide"),
            ("cargo test", "repo-wide"),
            ("cargo test --workspace", "repo-wide"),
            ("cargo test --workspace -j 4", "repo-wide"),
            ("cargo test --workspace --color always", "repo-wide"),
            ("./gradlew test", "repo-wide"),
            ("./gradlew test --tests '*Test*'", "repo-wide"),
            ("mvn test", "repo-wide"),
            ("mvn package", "repo-wide"),
            ("mvn test -Dtest='*'", "repo-wide"),
            ("make test", "repo-wide"),
            ("./scripts/run-tests.sh", "repo-wide"),
            ("python3 scripts/run_tests.py", "repo-wide"),
            ("node scripts/run-tests.mjs", "repo-wide"),
        ]
        for cmd, expected in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.classify(cmd), expected)

    def test_subshell_compound_keywords_and_wrapper_unwrapping(self):
        bypasses = [
            'bash -c "pytest"',
            'sh -lc "FOO=1 env BAR=2 xcrun xcodebuild test -scheme App"',
            'nohup time timeout 60 make test',
            'eval "cargo test --workspace"',
            'echo $(pytest)',
            'true && ./scripts/run-tests.sh',
            '(true && pytest)',
            '(pytest; echo ok)',
            '{ pytest; }',
            '! pytest',
            'if true; then pytest; fi',
        ]
        for cmd in bypasses:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.classify(cmd), "repo-wide")

    def test_custom_project_policy_and_strict_unknown(self):
        custom = test_gate._merge_policy(
            self.policy,
            {
                "maxFocusedTargets": 2,
                "strictUnknownScripts": True,
                "allowCommands": [r"^./scripts/check-env\.sh$"],
                "customRunners": [
                    {
                        "name": "my-runner",
                        "commandPattern": r"(?:^|/)tools/verify\.sh\b",
                        "focusFlags": ["--case"],
                        "taskFullFlags": ["--affected"],
                        "repoWideFlags": ["--everything"],
                        "defaultWithoutFocus": "repo-wide",
                    }
                ],
            },
        )
        self.assertEqual(self.classify("./scripts/check-env.sh", custom), "non-test")
        self.assertEqual(self.classify("./tools/verify.sh --case c1", custom), "focused")
        self.assertEqual(self.classify("./tools/verify.sh --case c1,c2,c3", custom), "task-full")
        self.assertEqual(self.classify("./tools/verify.sh --affected", custom), "task-full")
        self.assertEqual(self.classify("./tools/verify.sh --everything", custom), "repo-wide")
        self.assertEqual(self.classify("./tools/verify.sh", custom), "repo-wide")
        self.assertEqual(self.classify("bash scripts/custom-test-helper.sh", custom), "repo-wide")


class WorkflowTestGateIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = {"HOME": str(self.home), "T3_WORKFLOW_METRICS": "1"}

        self.main = self.tmp / "repo"
        self.host_wt = self.tmp / "wt-host"
        self.unrelated_wt = self.tmp / "wt-unrelated"
        self.main.mkdir()

        run_cmd(["git", "init", "-q", "-b", "main", "."], self.main)
        run_cmd(["git", "config", "user.email", "test@example.invalid"], self.main)
        run_cmd(["git", "config", "user.name", "Test"], self.main)
        (self.main / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        # Commit base test policy at main so governed policy is pinned cleanly.
        (self.main / ".t3-test-policy.json").write_text(
            json.dumps({
                "v": 1,
                "taskFullPatterns": [
                    r"echo suite-red",
                    r"echo suite-affected",
                    r"false # task-full",
                    r"true # task-full",
                ],
            }),
            encoding="utf-8",
        )
        run_cmd(["git", "add", "."], self.main)
        run_cmd(["git", "commit", "-qm", "init"], self.main)
        self.base_sha = run_cmd(["git", "rev-parse", "HEAD"], self.main).stdout.strip()

        run_cmd(["git", "worktree", "add", "-q", "-b", "feat/demo", str(self.host_wt), "main"], self.main)
        run_cmd(["git", "worktree", "add", "-q", "-b", "feat/other", str(self.unrelated_wt), "main"], self.main)
        self.real_project_key = project_key(self.host_wt)

        init_payload = {
            "stage": "stage2-implementing",
            "taskMeta": {
                "taskTitle": "Demo task",
                "targetBranch": "main",
                "baseRef": "main",
                "expectedBaseSha": self.base_sha,
                "planDocRef": "docs/plan.md",
                "hasTrellis": False,
                "workflowTier": "tdd",
                "implementationAuthorized": True,
                "publishAuthorized": False,
                "coordinatorThreadId": "coord-demo",
                "taskThreadId": "task-demo",
                "modelConfig": {
                    "HOST": {"providerInstanceId": "antigravity", "model": "gemini-4-neon"},
                    "_routing": {"version": 1, "project": self.real_project_key, "thread": "coord-demo", "task": "task-demo"},
                },
            },
        }
        p = run_cmd(["bash", str(WF_STATE), "init"], self.host_wt, env=self.env, input_text=json.dumps(init_payload))
        self.assertEqual(p.returncode, 0, p.stderr)

    def tg(self, *args, cwd=None, input_text=None):
        return run_cmd(
            [sys.executable, "-B", str(TG_CLI), *args],
            cwd or self.host_wt,
            env=self.env,
            input_text=input_text,
        )

    def test_stage2_blocks_task_full_and_repo_wide_subshells_and_tampering(self):
        # Focused allowed
        r = self.tg("check", "--json", "--command", "pytest tests/test_a.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(json.loads(r.stdout)["allowed"])

        # Task-full & repo-wide blocked in stage2
        r = self.tg("check", "--json", "--command", "pytest tests/t1.py tests/t2.py tests/t3.py tests/t4.py")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "TASK_FULL_FORBIDDEN_IN_STAGE")
        r = self.tg("check", "--json", "--command", "pytest")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")

        # Subshell (cd <wt> && pytest) from /tmp blocked! (C7)
        r = self.tg("check", "--json", "--cwd", "/tmp", "--command", f"(cd {self.host_wt} && pytest)")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")

        # Patch cannot tamper with testGate
        p = run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"testGate":{"scope":"final-gate"}}'], self.host_wt, env=self.env)
        self.assertEqual(p.returncode, 2)

        # Direct tampering via shell command blocked
        r = self.tg("check", "--json", "--command", "rm -f .git/t3-workflow-state.json")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "STATE_TAMPERING_FORBIDDEN")

        # Uncommitted dirty .t3-test-policy.json CANNOT weaken governed classification! (C9)
        (self.host_wt / ".t3-test-policy.json").write_text(
            json.dumps({"v": 1, "allowCommands": ["pytest"], "allowRepoWideInFinalGate": True}), encoding="utf-8"
        )
        r = self.tg("check", "--json", "--command", "pytest")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")
        run_cmd(["git", "checkout", "--", ".t3-test-policy.json"], self.host_wt)

        # Unrelated worktree is ungoverned -> allowed!
        r = self.tg("check", "--json", "--cwd", str(self.unrelated_wt), "--command", "pytest")
        self.assertEqual(r.returncode, 0)
        self.assertFalse(json.loads(r.stdout)["governed"])

    def test_multi_suite_final_gate_dedup_drift_and_active_run_lock(self):
        # Dirty tree blocks unlock-final
        (self.host_wt / "dirty.txt").write_text("x\n", encoding="utf-8")
        self.assertNotEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "ready").returncode, 0)
        (self.host_wt / "dirty.txt").unlink()

        # Unlock final-gate (task-full only, NOT repo-wide!)
        r = self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "closing task-full")
        self.assertEqual(r.returncode, 0, r.stderr)

        # Unfiltered repo-wide STILL blocked even in final-gate!
        r = self.tg("check", "--json", "--command", "pytest")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "REPO_WIDE_FORBIDDEN_EVEN_IN_FINAL_GATE")

        # Raw PreToolUse hook on task-full requires managed `run` wrapper! (C5)
        claude_in = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo suite-red"}, "cwd": str(self.host_wt)})
        r = self.tg("hook", "--harness", "claude", input_text=claude_in)
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("FINAL_GATE_REQUIRES_MANAGED_RUN", out["hookSpecificOutput"]["permissionDecisionReason"])

        # Compound exit-masking chain rejected in final-gate! (C1)
        r = self.tg("run", "--command", "false # task-full; echo suite-red")
        self.assertEqual(r.returncode, 42)
        self.assertIn("COMPOUND_COMMAND_FORBIDDEN_IN_FINAL_GATE", r.stderr)

        # Manual record-full-pass without claimed activeRun rejected! (C1)
        r = self.tg("record-full-pass", "--run-id", "fake-run", "--command", "echo suite-red", "--tier", "task-full")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("UNVERIFIED_PASS_REQUIRES_ACTIVE_RUN", r.stderr)

        # Dirtying worktree AFTER unlock-final blocks managed run! (C1)
        (self.host_wt / "after-unlock.txt").write_text("dirty\n", encoding="utf-8")
        r = self.tg("run", "--command", "echo suite-red")
        self.assertEqual(r.returncode, 42)
        (self.host_wt / "after-unlock.txt").unlink()

        # Multi-suite final-gate: suite-red AND suite-affected BOTH succeed ONCE on same HEAD! (C4)
        self.assertEqual(self.tg("run", "--command", "echo suite-red").returncode, 0)
        self.assertEqual(self.tg("run", "--command", "echo suite-affected").returncode, 0)

        # Same-SHA per-suite dedup: re-running suite-red on unchanged HEAD is BLOCKED! (C4)
        r = self.tg("check", "--json", "--command", "echo suite-red")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "ALREADY_VERIFIED_FOR_HEAD")

        # Concurrent overlapping claim rejected (C10), then abort-run recovers!
        c1 = self.tg("claim-run", "--command", "true # task-full", "--tier", "task-full")
        self.assertEqual(c1.returncode, 0, c1.stderr)
        c2 = self.tg("claim-run", "--command", "true # task-full", "--tier", "task-full")
        self.assertNotEqual(c2.returncode, 0)
        self.assertIn("RUN_ALREADY_IN_PROGRESS", c2.stderr)
        self.assertEqual(self.tg("abort-run").returncode, 0)

        # Mid-run dirty drift invalidates pass! (C1)
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "drift test").returncode, 0)
        r = self.tg("run", "--command", "touch midrun-dirty.tmp && true # task-full")
        self.assertEqual(r.returncode, 42)
        self.assertIn("POST_RUN_DRIFT_INVALIDATES_PASS", r.stderr)
        (self.host_wt / "midrun-dirty.tmp").unlink(missing_ok=True)

    def test_unexpected_final_failure_diagnosis_observability_and_cas_safety(self):
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "final").returncode, 0)
        r = self.tg("run", "--command", "false # task-full")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("T3_TEST_GATE_FINAL_FAILURE", r.stderr)

        # Atomic increment-test-blocked via stale ctx MUST NOT wipe pendingFailureDiagnosis! (C2)
        stale_ctx = test_gate.discover_context(self.host_wt)
        self.assertTrue(test_gate.record_blocked_best_effort(stale_ctx))
        st_after = json.loads(self.tg("status").stdout)
        self.assertIsNotNone(st_after["pendingFailureDiagnosis"])
        self.assertEqual(st_after["blockedCount"], 1)

        # Stale CAS update-test-gate rejected with STATE_CONFLICT (C2)
        bad_cas = run_cmd(
            ["bash", str(WF_STATE), "update-test-gate", "--expected-updated-at", "2000-01-01T00:00:00Z", "--json", json.dumps(test_gate.default_test_gate())],
            self.host_wt,
            env=self.env,
        )
        self.assertEqual(bad_cas.returncode, 2)
        self.assertIn("STATE_CONFLICT", bad_cas.stderr)

        # Record code-defect diagnosis -> clears pending, blocks same-HEAD unlock, override, and stage3! (C3, C5)
        r = self.tg(
            "record-failure-cause",
            "--category", "cross-module-regression",
            "--summary", "Change in auth broke session cache tests outside focused set",
            "--prevention", "Include SessionCacheTests in focused targets when touching auth",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(json.loads(r.stdout)["requiresNewHead"])

        # Same-HEAD re-unlock AND override BOTH blocked for code defect!
        self.assertIn("CODE_DEFECT_REQUIRES_NEW_HEAD", self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "same").stderr)
        self.assertIn("CODE_DEFECT_REQUIRES_NEW_HEAD", self.tg("grant-override", "--reason", "bypass").stderr)
        sr = run_cmd(["bash", str(WF_STATE), "check-stage-ready", "--for", "stage3"], self.host_wt, env=self.env)
        self.assertEqual(sr.returncode, 1)
        self.assertIn("diagnosed final test code defect on current HEAD", sr.stdout)

        # Observability MUST NOT double-count diagnosed failure! (C12)
        ins = run_cmd([sys.executable, "-B", str(INSIGHTS_CLI), "quality", "--repo", str(self.host_wt), "--days", "30"], self.host_wt, env=self.env)
        self.assertEqual(ins.returncode, 0, ins.stderr)
        tg_q = json.loads(ins.stdout)["quality"]["test_gate"]
        self.assertEqual(tg_q["full_runs"], 1)
        self.assertEqual(tg_q["full_failed"], 1)
        self.assertEqual(tg_q["failure_causes"].get("cross-module-regression"), 1)

        # Commit a fix -> env/flaky failure allows same-HEAD retry after diagnosis!
        (self.host_wt / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        run_cmd(["git", "add", "app.py"], self.host_wt)
        run_cmd(["git", "commit", "-qm", "fix regression"], self.host_wt)
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "post-fix").returncode, 0)
        # Even a --final-check failing non-test command sets pendingFailureDiagnosis! (C5)
        self.assertNotEqual(self.tg("run", "--final-check", "--command", "false").returncode, 0)
        r = self.tg(
            "record-failure-cause",
            "--category", "flaky-or-env",
            "--summary", "Simulator timed out on cold boot",
            "--prevention", "Pre-boot simulator once before final-gate",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(json.loads(r.stdout)["requiresNewHead"])
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "retry after env fix").returncode, 0)
        self.assertEqual(self.tg("run", "--command", "true # task-full").returncode, 0)

    def test_unlock_stage_preconditions_and_child_isolation_and_marker_scoping(self):
        # Stage 1 blocks ALL unlock-final purposes (C3)
        run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"stage":"stage1-planning"}'], self.host_wt, env=self.env)
        self.assertNotEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "too early").returncode, 0)
        run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"stage":"stage2-implementing"}'], self.host_wt, env=self.env)

        # direct-final rejected on workflowTier=tdd (C3)
        self.assertNotEqual(self.tg("unlock-final", "--purpose", "direct-final", "--reason", "wrong tier").returncode, 0)

        # mark-delegate when HEAD == main MUST NOT hijack pre-existing unrelated_wt! (C6)
        self.assertEqual(self.tg("mark-delegate", "--role", "implementation", "--client-request-id", "c1").returncode, 0)
        self.assertFalse(json.loads(self.tg("status", "--cwd", str(self.unrelated_wt)).stdout)["governed"])

        # Commit distinct contractSha, register active delegate -> stage2-final blocked while active! (C3)
        (self.host_wt / "contract.py").write_text("CONTRACT = 1\n", encoding="utf-8")
        run_cmd(["git", "add", "contract.py"], self.host_wt)
        run_cmd(["git", "commit", "-qm", "contract"], self.host_wt)
        contract_sha = run_cmd(["git", "rev-parse", "HEAD"], self.host_wt).stdout.strip()
        run_cmd(["bash", str(WF_STATE), "patch", "--json", json.dumps({"mergeState": {"contractSha": contract_sha}})], self.host_wt, env=self.env)
        run_cmd(
            ["bash", str(WF_STATE), "upsert-delegate", "--json", '{"role":"blue","step":"step2","generation":1,"clientRequestId":"b1","hasWorktree":true,"terminalState":"active","disposition":"active"}'],
            self.host_wt,
            env=self.env,
        )
        self.assertNotEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "active delegate").returncode, 0)
        # Complete delegate so host can unlock final-gate
        run_cmd(
            ["bash", str(WF_STATE), "upsert-delegate", "--json", '{"clientRequestId":"b1","terminalState":"completed","disposition":"integrated"}'],
            self.host_wt,
            env=self.env,
        )
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "host final").returncode, 0)

        # Spawn child worktree from contractSha -> inherits focused-only even while host is in final-gate!
        blue_wt = self.tmp / "wt-blue"
        run_cmd(["git", "worktree", "add", "-q", "-b", "tmp/blue-1", str(blue_wt), contract_sha], self.host_wt)
        self.assertEqual(json.loads(self.tg("status", "--cwd", str(blue_wt)).stdout)["role"], "child-delegate")

        # Cross-worktree cd from final-gate host into focused-only child MUST be blocked! (C7)
        r = self.tg("check", "--json", "--cwd", str(self.host_wt), "--command", f"cd {blue_wt} && echo suite-red")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "CHILD_DELEGATE_FOCUSED_ONLY")

        # Child process passing `--cwd <host_wt>` CANNOT escalate privileges! (C3)
        r = run_cmd(
            [sys.executable, "-B", str(TG_CLI), "unlock-final", "--cwd", str(self.host_wt), "--purpose", "stage2-final", "--reason", "escalate"],
            blue_wt,
            env=self.env,
        )
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("CHILD_WORKTREE_CANNOT_UNLOCK", r.stderr)

        # 5+ leading flags tampering command still blocked on child worktree! (C3)
        r = self.tg("check", "--json", "--cwd", str(blue_wt), "--command", f"python3 -B -u -s -E -I {TG_CLI} record-full-failure --command x --tier task-full")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "CHILD_WORKTREE_CANNOT_UNLOCK")

        # record-calibration clears active final-gate lease! (C13)
        run_cmd(["bash", str(WF_STATE), "patch", "--json", json.dumps({"mergeState": {"lastRedInputTree": "v1:" + "0" * 64, "lastRedInputPaths": ["app.py"]}})], self.host_wt, env=self.env)
        tree_h = run_cmd(["bash", str(WF_STATE), "compute-red-tree", "--paths", "app.py"], self.host_wt, env=self.env).stdout.splitlines()[0].split("=", 1)[1]
        run_cmd(["bash", str(WF_STATE), "patch", "--json", json.dumps({"mergeState": {"lastRedInputTree": tree_h}})], self.host_wt, env=self.env)
        cal = {
            "status": "passed",
            "verifiedTests": ["test_auth passed"],
            "redToGreenEvidence": "red failed then green passed",
            "alignmentSummary": "aligned",
        }
        rc_cal = run_cmd(["bash", str(WF_STATE), "record-calibration", "--json", json.dumps(cal)], self.host_wt, env=self.env)
        self.assertEqual(rc_cal.returncode, 0, rc_cal.stderr)
        self.assertEqual(json.loads(self.tg("status").stdout)["effectiveScope"], "focused-only")

        # stage3-cr-pr without CR state fails closed on stage3-final! (C3)
        run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"stage":"stage3-cr-pr"}'], self.host_wt, env=self.env)
        r = self.tg("unlock-final", "--purpose", "stage3-final", "--reason", "no cr state")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("CR_CONVERGENCE_REQUIRED", r.stderr)

    def test_three_harness_hooks_pass_through_and_idempotent_installer(self):
        # Deny on all 3 harnesses
        claude_in = json.dumps({"tool_name": "Bash", "tool_input": {"command": "pytest"}, "cwd": str(self.host_wt)})
        r = self.tg("hook", "--harness", "claude", input_text=claude_in)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

        agy_in = json.dumps({"toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": "xcodebuild test -scheme App"}}, "cwd": str(self.host_wt)})
        r = self.tg("hook", "--harness", "antigravity", input_text=agy_in)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)["decision"], "deny")

        codex_in = json.dumps({"tool": "Bash", "tool_input": {"command": "go test ./..."}, "cwd": str(self.host_wt)})
        r = self.tg("hook", "--harness", "codex", input_text=codex_in)
        self.assertEqual(r.returncode, 2)

        # Allowed/pass-through MUST NOT emit auto-approval decision="allow" on Antigravity or Claude! (C11)
        agy_ok = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}}, "cwd": str(self.unrelated_wt)})
        r = self.tg("hook", "--harness", "antigravity", input_text=agy_ok)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout), {})

        claude_ok = json.dumps({"tool_name": "Bash", "tool_input": {"command": "pytest tests/test_a.py"}, "cwd": str(self.host_wt)})
        r = self.tg("hook", "--harness", "claude", input_text=claude_ok)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout), {})

        # Idempotent installer preserves user hooks
        claude_cfg = self.home / ".claude/settings.json"
        claude_cfg.parent.mkdir(parents=True)
        claude_cfg.write_text(json.dumps({
            "theme": "dark",
            "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "echo keep"}]}]},
        }), encoding="utf-8")
        agy_cfg = self.home / ".gemini/config/hooks.json"
        agy_cfg.parent.mkdir(parents=True)
        agy_cfg.write_text(json.dumps({"my-custom-hook": {"enabled": True}}), encoding="utf-8")

        self.assertEqual(self.tg("install-hooks", "--all", "--home", str(self.home)).returncode, 0)
        self.assertEqual(self.tg("install-hooks", "--all", "--home", str(self.home)).returncode, 0)
        self.assertEqual(self.tg("install-hooks", "--all", "--home", str(self.home), "--check").returncode, 0)
        self.assertEqual(self.tg("install-hooks", "--all", "--home", str(self.home), "--uninstall").returncode, 0)
        self.assertEqual(self.tg("install-hooks", "--all", "--home", str(self.home), "--check").returncode, 1)
        self.assertEqual(len(json.loads(claude_cfg.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]), 1)
        self.assertIn("my-custom-hook", json.loads(agy_cfg.read_text(encoding="utf-8")))

    def test_legacy_v1_compat_and_install_skills_with_hooks(self):
        # Validate test-policy via t3-policy.py
        pol_file = self.tmp / "pol.json"
        pol_file.write_text(json.dumps({"v": 1, "maxFocusedTargets": 2}), encoding="utf-8")
        self.assertEqual(run_cmd([sys.executable, "-B", str(POLICY_CLI), "validate", "test-policy", str(pol_file)], self.host_wt, env=self.env).returncode, 0)
        r = run_cmd([sys.executable, "-B", str(POLICY_CLI), "test-gate", "--repo", str(self.host_wt)], self.host_wt, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(json.loads(r.stdout)["governed"])

        # Legacy v1 state without testGate seamlessly defaults to focused-only
        st_path = Path(run_cmd(["bash", str(WF_STATE), "path"], self.host_wt, env=self.env).stdout.splitlines()[0].split("=", 1)[1])
        legacy = json.loads(st_path.read_text(encoding="utf-8"))
        legacy.pop("testGate", None)
        st_path.write_text(json.dumps(legacy), encoding="utf-8")
        self.assertIn("TEST_GATE_SCOPE=focused-only", run_cmd(["bash", str(WF_STATE), "show", "--summary"], self.host_wt, env=self.env).stdout)
        self.assertEqual(self.tg("check", "--command", "pytest").returncode, 42)

        # install-skills.sh --with-hooks round-trip
        ins_home = self.tmp / "ins-home"
        ins_home.mkdir()
        ins_env = dict(self.env, HOME=str(ins_home))
        self.assertEqual(run_cmd(["bash", str(INSTALL_SH), "--with-hooks"], self.tmp, env=ins_env).returncode, 0)
        self.assertEqual(run_cmd(["bash", str(INSTALL_SH), "--check", "--with-hooks"], self.tmp, env=ins_env).returncode, 0)
        self.assertEqual(run_cmd(["bash", str(INSTALL_SH), "--uninstall", "--with-hooks"], self.tmp, env=ins_env).returncode, 0)


if __name__ == "__main__":
    unittest.main()
