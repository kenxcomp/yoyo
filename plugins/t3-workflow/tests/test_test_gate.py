"""End-to-end tests for hard-enforced tiered test gate, cross-worktree inheritance,
multi-harness PreToolUse hooks, final-gate failure diagnosis and observability.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]
sys.path.insert(0, str(ROOT))

from policy import test_gate

WF_STATE = ROOT / "scripts/t3-workflow-state.sh"
TG_CLI = ROOT / "scripts/t3-test-gate.py"
POLICY_CLI = ROOT / "scripts/t3-policy.py"
INSIGHTS_CLI = ROOT / "scripts/t3-insights.py"
INSTALL_SH = ROOT / "scripts/install-skills.sh"
CR_STATE = REPO_ROOT / "plugins/t3-cr-loop/scripts/t3-cr-state.sh"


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
            ("mvn test -DskipTests", "non-test"),
            # Focused
            ("xcodebuild test -scheme Demo -only-testing:DemoTests/AuthTests", "focused"),
            ("xcodebuild test-without-building -only-testing:DemoTests/A -only-testing:DemoTests/B", "focused"),
            ("swift test --filter AuthTests", "focused"),
            ("pytest tests/test_auth.py", "focused"),
            ("python3 -B -m pytest -k test_login", "focused"),
            ("uv run pytest tests/test_a.py::test_one", "focused"),
            ("python3 -B -m unittest tests.test_auth", "focused"),
            ("python3 -B -m unittest discover -s tests -p test_auth.py", "focused"),
            ("npx vitest run src/auth.test.ts", "focused"),
            ("npm test -- src/auth.test.ts", "focused"),
            ("node --test plugins/t3-workflow/model-settings/test_i18n.mjs", "focused"),
            ("go test -run TestAuth ./...", "focused"),
            ("go test ./pkg/auth", "focused"),
            ("cargo test --test auth_integration", "focused"),
            ("./gradlew test --tests com.example.AuthTest", "focused"),
            ("mvn test -Dtest=AuthTest#testLogin", "focused"),
            ("bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh", "focused"),
            ("./scripts/run-tests.sh --only-testing AppTests/AuthTests", "focused"),
            # Task-full (scoped multi-target / whole test target)
            ("xcodebuild test -scheme Demo -only-testing:DemoTests", "task-full"),
            (
                "xcodebuild test -only-testing:A/T1 -only-testing:A/T2 -only-testing:A/T3 -only-testing:A/T4",
                "task-full",
            ),
            ("pytest tests/t1.py tests/t2.py tests/t3.py tests/t4.py", "task-full"),
            ("python3 -B -m unittest discover -s plugins/t3-workflow/tests", "task-full"),
            ("go test ./pkg/a ./pkg/b ./pkg/c ./pkg/d", "task-full"),
            ("./scripts/run-tests.sh --only-testing A/1,A/2,A/3,A/4", "task-full"),
            # Repo-wide (unfiltered whole repo)
            ("xcodebuild test -scheme Demo", "repo-wide"),
            ("swift test", "repo-wide"),
            ("swift test --filter '.*'", "repo-wide"),
            ("pytest", "repo-wide"),
            ("python3 -m pytest tests/", "repo-wide"),
            ("python3 -B -m unittest discover", "repo-wide"),
            ("npm test", "repo-wide"),
            ("pnpm test", "repo-wide"),
            ("vitest run", "repo-wide"),
            ("go test ./...", "repo-wide"),
            ("cargo test", "repo-wide"),
            ("cargo test --workspace", "repo-wide"),
            ("./gradlew test", "repo-wide"),
            ("mvn test", "repo-wide"),
            ("make test", "repo-wide"),
            ("./scripts/run-tests.sh", "repo-wide"),
        ]
        for cmd, expected in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.classify(cmd), expected)

    def test_subshell_and_wrapper_unwrapping(self):
        bypasses = [
            'bash -c "pytest"',
            'sh -lc "FOO=1 env BAR=2 xcrun xcodebuild test -scheme App"',
            'nohup time timeout 60 make test',
            'eval "cargo test --workspace"',
            'echo $(pytest)',
            'true && ./scripts/run-tests.sh',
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
        run_cmd(["git", "add", "."], self.main)
        run_cmd(["git", "commit", "-qm", "init"], self.main)
        self.base_sha = run_cmd(["git", "rev-parse", "HEAD"], self.main).stdout.strip()

        run_cmd(["git", "worktree", "add", "-q", "-b", "feat/demo", str(self.host_wt), "main"], self.main)
        run_cmd(["git", "worktree", "add", "-q", "-b", "feat/other", str(self.unrelated_wt), "main"], self.main)

        # Initialize workflow state on host_wt in stage2-implementing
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
                    "_routing": {"version": 1, "project": "p", "thread": "coord-demo", "task": "task-demo"},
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

    def test_stage2_blocks_task_full_and_repo_wide_and_allows_focused(self):
        # Focused allowed
        r = self.tg("check", "--json", "--command", "pytest tests/test_a.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(json.loads(r.stdout)["allowed"])

        # Task-full blocked in stage2
        r = self.tg("check", "--json", "--command", "pytest tests/t1.py tests/t2.py tests/t3.py tests/t4.py")
        self.assertEqual(r.returncode, 42)
        data = json.loads(r.stdout)
        self.assertEqual(data["code"], "TASK_FULL_FORBIDDEN_IN_STAGE")

        # Repo-wide blocked in stage2
        r = self.tg("check", "--json", "--command", "pytest")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")

        # Patch cannot tamper with testGate
        p = run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"testGate":{"scope":"final-gate"}}'], self.host_wt, env=self.env)
        self.assertEqual(p.returncode, 2)

        # Direct tampering via shell command blocked
        r = self.tg("check", "--json", "--command", "rm -f .git/t3-workflow-state.json")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "STATE_TAMPERING_FORBIDDEN")

        # cd from /tmp into governed worktree still blocked!
        r = self.tg("check", "--json", "--cwd", "/tmp", "--command", f"cd {self.host_wt} && pytest")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")

        # Unrelated worktree is ungoverned -> allowed!
        r = self.tg("check", "--json", "--cwd", str(self.unrelated_wt), "--command", "pytest")
        self.assertEqual(r.returncode, 0)
        self.assertFalse(json.loads(r.stdout)["governed"])

    def test_final_gate_task_full_only_and_same_sha_dedup(self):
        # Dirty tree blocks unlock-final
        (self.host_wt / "dirty.txt").write_text("x\n", encoding="utf-8")
        r = self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "ready")
        self.assertNotEqual(r.returncode, 0)
        (self.host_wt / "dirty.txt").unlink()

        # Unlock final-gate (task-full only, NOT repo-wide by default!)
        r = self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "closing task-full")
        self.assertEqual(r.returncode, 0, r.stderr)

        # Unfiltered repo-wide STILL blocked even in final-gate!
        r = self.tg("check", "--json", "--command", "pytest")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "REPO_WIDE_FORBIDDEN_EVEN_IN_FINAL_GATE")

        # Task-full via managed wrapper runs, passes, records verifiedFullRuns & reverts to focused-only
        (self.host_wt / ".t3-test-policy.json").write_text(
            json.dumps({"v": 1, "taskFullPatterns": [r"echo task-full-ok"]}), encoding="utf-8"
        )
        run_cmd(["git", "add", ".t3-test-policy.json"], self.host_wt)
        run_cmd(["git", "commit", "-qm", "add test policy"], self.host_wt)
        # HEAD moved! Prior lease MUST automatically expire!
        r = self.tg("check", "--json", "--command", "echo task-full-ok")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "TASK_FULL_FORBIDDEN_IN_STAGE")

        # Re-unlock on new HEAD and execute via managed `run`
        r = self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "verify on new head")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.tg("run", "--command", "echo task-full-ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("task-full-ok", r.stdout)

        # Same-SHA dedup: second unlock-final AND second check are BOTH blocked!
        r = self.tg("check", "--json", "--command", "echo task-full-ok")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "ALREADY_VERIFIED_FOR_HEAD")
        r = self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "duplicate")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ALREADY_VERIFIED_FOR_HEAD", r.stderr)

        # Audited override can explicitly bypass when justified
        r = self.tg("grant-override", "--reason", "user explicitly asked baseline", "--allow-repo-wide")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.tg("check", "--json", "--command", "pytest")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_unexpected_final_gate_failure_requires_diagnosis_and_enforces_cause_rule(self):
        (self.host_wt / ".t3-test-policy.json").write_text(
            json.dumps({"v": 1, "taskFullPatterns": [r"false # task-full", r"true # task-full"]}), encoding="utf-8"
        )
        run_cmd(["git", "add", ".t3-test-policy.json"], self.host_wt)
        run_cmd(["git", "commit", "-qm", "policy"], self.host_wt)

        # Unlock and run a FAILING task-full command
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "final").returncode, 0)
        r = self.tg("run", "--command", "false # task-full")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("T3_TEST_GATE_FINAL_FAILURE", r.stderr)

        # Cannot re-unlock before diagnosing!
        r = self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "retry without diagnosis")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("PENDING_FAILURE_DIAGNOSIS_REQUIRED", r.stderr)

        # check-stage-ready --for stage3 also fails with unresolved diagnosis reason!
        sr = run_cmd(["bash", str(WF_STATE), "check-stage-ready", "--for", "stage3"], self.host_wt, env=self.env)
        self.assertEqual(sr.returncode, 1)
        self.assertIn("unresolved final test failure diagnosis required", sr.stdout)

        # Record a CODE DEFECT diagnosis -> clears pending, but blocks same-HEAD re-unlock!
        r = self.tg(
            "record-failure-cause",
            "--category", "cross-module-regression",
            "--summary", "Change in auth broke session cache tests outside focused set",
            "--prevention", "Include SessionCacheTests in focused targets when touching auth",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(json.loads(r.stdout)["requiresNewHead"])

        # Same-HEAD re-unlock MUST be rejected for code defect!
        r = self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "try same head")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("CODE_DEFECT_REQUIRES_NEW_HEAD", r.stderr)

        # Commit a fix -> now unlock works; simulate an ENV/flaky failure -> same-HEAD retry allowed after diagnosis!
        (self.host_wt / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        run_cmd(["git", "add", "app.py"], self.host_wt)
        run_cmd(["git", "commit", "-qm", "fix regression"], self.host_wt)
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "post-fix").returncode, 0)
        self.assertNotEqual(self.tg("run", "--command", "false # task-full").returncode, 0)
        r = self.tg(
            "record-failure-cause",
            "--category", "flaky-or-env",
            "--summary", "Simulator timed out on cold boot",
            "--prevention", "Pre-boot simulator once before final-gate",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(json.loads(r.stdout)["requiresNewHead"])
        # Same-HEAD re-unlock succeeds for env cause!
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "retry after env fix").returncode, 0)
        self.assertEqual(self.tg("run", "--command", "true # task-full").returncode, 0)

    def test_cross_worktree_child_delegate_auto_inheritance_without_prompts(self):
        # Record contractSha on host_wt, then spawn a child worktree BEFORE upsert-delegate!
        (self.host_wt / "contract.py").write_text("CONTRACT = 1\n", encoding="utf-8")
        run_cmd(["git", "add", "contract.py"], self.host_wt)
        run_cmd(["git", "commit", "-qm", "contract"], self.host_wt)
        contract_sha = run_cmd(["git", "rev-parse", "HEAD"], self.host_wt).stdout.strip()
        run_cmd(
            ["bash", str(WF_STATE), "patch", "--json", json.dumps({"mergeState": {"contractSha": contract_sha}})],
            self.host_wt,
            env=self.env,
        )

        # Even if host unlocks final-gate, child worktree MUST stay locked to focused-only!
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "host final").returncode, 0)

        blue_wt = self.tmp / "wt-blue"
        run_cmd(["git", "worktree", "add", "-q", "-b", "tmp/blue-1", str(blue_wt), contract_sha], self.host_wt)

        # Blue inherits focused-only via contractSha ancestry BEFORE upsert-delegate!
        st = self.tg("status", "--cwd", str(blue_wt))
        self.assertEqual(st.returncode, 0, st.stderr)
        sdata = json.loads(st.stdout)
        self.assertTrue(sdata["governed"])
        self.assertEqual(sdata["role"], "child-delegate")
        self.assertEqual(sdata["effectiveScope"], "focused-only")

        # Blue focused allowed, task-full & repo-wide hard-blocked!
        self.assertEqual(self.tg("check", "--cwd", str(blue_wt), "--command", "pytest tests/test_one.py").returncode, 0)
        r = self.tg("check", "--json", "--cwd", str(blue_wt), "--command", "pytest")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "CHILD_DELEGATE_FOCUSED_ONLY")

        # Child worktree CANNOT unlock final-gate!
        r = self.tg("unlock-final", "--cwd", str(blue_wt), "--purpose", "stage2-final", "--reason", "bypass")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("CHILD_WORKTREE_CANNOT_UNLOCK", r.stderr)

        # Shell command attempting child unlock also blocked by hook evaluator!
        r = self.tg("check", "--json", "--cwd", str(blue_wt), "--command", f"python3 {TG_CLI} unlock-final --purpose stage2-final --reason x")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "CHILD_WORKTREE_CANNOT_UNLOCK")

    def test_three_harness_hooks_and_idempotent_installer(self):
        # 1. Claude Code PreToolUse
        claude_in = json.dumps({"tool_name": "Bash", "tool_input": {"command": "pytest"}, "cwd": str(self.host_wt)})
        r = self.tg("hook", "--harness", "claude", input_text=claude_in)
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("REPO_WIDE_FORBIDDEN_IN_STAGE", out["hookSpecificOutput"]["permissionDecisionReason"])

        # 2. Antigravity PreToolUse
        agy_in = json.dumps({
            "toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": "xcodebuild test -scheme App"}},
            "cwd": str(self.host_wt),
        })
        r = self.tg("hook", "--harness", "antigravity", input_text=agy_in)
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "deny")
        self.assertIn("REPO_WIDE_FORBIDDEN_IN_STAGE", out["reason"])

        # 3. Codex PreToolUse
        codex_in = json.dumps({"tool": "Bash", "tool_input": {"command": "go test ./..."}, "cwd": str(self.host_wt)})
        r = self.tg("hook", "--harness", "codex", input_text=codex_in)
        self.assertEqual(r.returncode, 2)
        self.assertIn("REPO_WIDE_FORBIDDEN_IN_STAGE", r.stderr)

        # Allowed focused command passes on all 3 harnesses
        for h, payload in (
            ("claude", {"tool_name": "Bash", "tool_input": {"command": "pytest tests/test_a.py"}, "cwd": str(self.host_wt)}),
            ("antigravity", {"toolCall": {"name": "run_command", "args": {"CommandLine": "pytest tests/test_a.py"}}, "cwd": str(self.host_wt)}),
            ("codex", {"tool": "Bash", "tool_input": {"command": "pytest tests/test_a.py"}, "cwd": str(self.host_wt)}),
        ):
            r = self.tg("hook", "--harness", h, input_text=json.dumps(payload))
            self.assertEqual(r.returncode, 0, r.stderr)

        # 4. Idempotent installer preserves pre-existing user hooks!
        claude_cfg = self.home / ".claude/settings.json"
        claude_cfg.parent.mkdir(parents=True)
        claude_cfg.write_text(json.dumps({
            "theme": "dark",
            "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "echo keep"}]}]},
        }), encoding="utf-8")
        agy_cfg = self.home / ".gemini/config/hooks.json"
        agy_cfg.parent.mkdir(parents=True)
        agy_cfg.write_text(json.dumps({"my-custom-hook": {"enabled": True}}), encoding="utf-8")

        r = self.tg("install-hooks", "--all", "--home", str(self.home))
        self.assertEqual(r.returncode, 0, r.stderr)
        # Re-running is idempotent
        self.assertEqual(self.tg("install-hooks", "--all", "--home", str(self.home)).returncode, 0)
        self.assertEqual(self.tg("install-hooks", "--all", "--home", str(self.home), "--check").returncode, 0)

        saved_claude = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertEqual(saved_claude["theme"], "dark")
        self.assertEqual(len(saved_claude["hooks"]["PreToolUse"]), 2)
        saved_agy = json.loads(agy_cfg.read_text(encoding="utf-8"))
        self.assertIn("my-custom-hook", saved_agy)
        self.assertIn("yoyo-t3-test-gate", saved_agy)

        # Uninstall removes ONLY Yoyo hook and preserves user hooks!
        self.assertEqual(self.tg("install-hooks", "--all", "--home", str(self.home), "--uninstall").returncode, 0)
        self.assertEqual(self.tg("install-hooks", "--all", "--home", str(self.home), "--check").returncode, 1)
        saved_claude = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertEqual(len(saved_claude["hooks"]["PreToolUse"]), 1)
        self.assertEqual(saved_claude["hooks"]["PreToolUse"][0]["matcher"], "Edit")
        saved_agy = json.loads(agy_cfg.read_text(encoding="utf-8"))
        self.assertIn("my-custom-hook", saved_agy)
        self.assertNotIn("yoyo-t3-test-gate", saved_agy)

    def test_observability_policy_cli_and_install_skills_with_hooks(self):
        # Validate test-policy via t3-policy.py
        pol_file = self.tmp / "pol.json"
        pol_file.write_text(json.dumps({"v": 1, "maxFocusedTargets": 2}), encoding="utf-8")
        r = run_cmd([sys.executable, "-B", str(POLICY_CLI), "validate", "test-policy", str(pol_file)], self.host_wt, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run_cmd([sys.executable, "-B", str(POLICY_CLI), "test-gate", "--repo", str(self.host_wt)], self.host_wt, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(json.loads(r.stdout)["governed"])

        # Trigger blocked event + override + full pass -> inspect via t3-insights.py quality
        self.assertEqual(self.tg("check", "--command", "pytest").returncode, 42)
        self.assertEqual(self.tg("grant-override", "--reason", "audit test", "--allow-repo-wide").returncode, 0)
        self.assertEqual(self.tg("record-full-pass", "--command", "pytest", "--tier", "repo-wide", "--duration-ms", "1500").returncode, 0)

        # Align routing project key with host_wt so t3-insights finds the observations under this repo
        from communication.state import project_key
        real_proj = project_key(self.host_wt)
        st_path = Path(run_cmd(["bash", str(WF_STATE), "path"], self.host_wt, env=self.env).stdout.splitlines()[0].split("=", 1)[1])
        st_data = json.loads(st_path.read_text(encoding="utf-8"))
        st_data["taskMeta"]["modelConfig"]["_routing"]["project"] = real_proj
        st_path.write_text(json.dumps(st_data), encoding="utf-8")

        self.assertEqual(self.tg("check", "--command", "pytest").returncode, 42)
        ins = run_cmd([sys.executable, "-B", str(INSIGHTS_CLI), "quality", "--repo", str(self.host_wt), "--days", "30"], self.host_wt, env=self.env)
        self.assertEqual(ins.returncode, 0, ins.stderr)
        q = json.loads(ins.stdout)["quality"]
        self.assertGreaterEqual(q["test_gate"]["blocked"], 1)

        # install-skills.sh --with-hooks end-to-end into temp home
        ins_home = self.tmp / "ins-home"
        ins_home.mkdir()
        ins_env = dict(self.env, HOME=str(ins_home))
        self.assertEqual(run_cmd(["bash", str(INSTALL_SH), "--with-hooks"], self.tmp, env=ins_env).returncode, 0)
        self.assertEqual(run_cmd(["bash", str(INSTALL_SH), "--check", "--with-hooks"], self.tmp, env=ins_env).returncode, 0)
        self.assertEqual(run_cmd(["bash", str(INSTALL_SH), "--uninstall", "--with-hooks"], self.tmp, env=ins_env).returncode, 0)

    def test_legacy_v1_compat_and_stage_transition_auto_lock(self):
        # Strip testGate from state file to simulate an in-flight legacy v1 task
        st_path = Path(run_cmd(["bash", str(WF_STATE), "path"], self.host_wt, env=self.env).stdout.splitlines()[0].split("=", 1)[1])
        legacy = json.loads(st_path.read_text(encoding="utf-8"))
        legacy.pop("testGate", None)
        st_path.write_text(json.dumps(legacy), encoding="utf-8")

        # show --summary and check both treat legacy v1 seamlessly as focused-only
        sm = run_cmd(["bash", str(WF_STATE), "show", "--summary"], self.host_wt, env=self.env)
        self.assertEqual(sm.returncode, 0, sm.stderr)
        self.assertIn("TEST_GATE_SCOPE=focused-only", sm.stdout)
        self.assertEqual(self.tg("check", "--command", "pytest").returncode, 42)

        # Unlock final-gate, then transition stage back to stage2-implementing -> lease auto-cleared!
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "closing").returncode, 0)
        self.assertEqual(json.loads(self.tg("status").stdout)["effectiveScope"], "final-gate")
        self.assertEqual(
            run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"stage":"stage2-implementing"}'], self.host_wt, env=self.env).returncode,
            0,
        )
        self.assertEqual(json.loads(self.tg("status").stdout)["effectiveScope"], "focused-only")


if __name__ == "__main__":
    unittest.main()
