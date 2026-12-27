"""Tests for AC-8 invocation-error evidence capture, legacy reclassification, and I-26 unified obligations."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

WORKFLOW_ROOT = Path(__file__).resolve().parents[1]
CR_SCRIPT = WORKFLOW_ROOT.parent / "t3-cr-loop/scripts/t3-cr-state.sh"
TEST_GATE_CLI = WORKFLOW_ROOT / "scripts/t3-test-gate.py"
STATE_SH = WORKFLOW_ROOT / "scripts/t3-workflow-state.sh"
sys.path.insert(0, str(WORKFLOW_ROOT))

from home_isolation import isolate_home
from observability import quality
from policy import invocation_error, test_gate


def _git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=env, check=True)
    return proc.stdout.strip()


def _init_repo(tmp):
    repo = Path(tmp) / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "test_dummy.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertTrue(True)\n", encoding="utf-8")
    (repo / ".t3-test-policy.json").write_text(
        json.dumps({"v": 1, "allowRepoWideInFinalGate": True}), encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    base = _git(repo, "rev-parse", "main")
    _git(repo, "checkout", "-b", "feat/ac8")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "feat")
    head = _git(repo, "rev-parse", "HEAD")

    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    init_payload = {
        "stage": "stage2-implementing",
        "taskMeta": {
            "taskTitle": "AC8 task",
            "targetBranch": "main",
            "baseRef": "main",
            "expectedBaseSha": base,
            "planDocRef": "",
            "hasTrellis": False,
            "workflowTier": "small-direct",
            "implementationAuthorized": True,
            "publishAuthorized": False,
            "coordinatorThreadId": "t-coord",
            "taskThreadId": "t-worker",
        },
    }
    subprocess.run(
        ["bash", str(STATE_SH), "init"],
        cwd=repo, input=json.dumps(init_payload), capture_output=True, text=True, env=env, check=True,
    )
    gdir = Path(_git(repo, "rev-parse", "--git-dir"))
    if not gdir.is_absolute():
        gdir = (repo / gdir).resolve()
    state_path = gdir / "t3-workflow-state.json"
    return repo, state_path, base, head


def _cli(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        [sys.executable, "-B", str(TEST_GATE_CLI), *args],
        cwd=cwd, capture_output=True, text=True, env=env,
    )


class TestInvocationErrorAC8(unittest.TestCase):
    def setUp(self):
        isolate_home(self, metrics=True)
        self.tmp = tempfile.mkdtemp(prefix="yoyo-ac8-")
        self.repo, self.state_path, self.base, self.head = _init_repo(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _load_tg(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))["testGate"]

    def _run_cr_gate(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        cr_dir = self.state_path.parent / "t3-cr-loop" / "feat__ac8"
        if not (cr_dir / "state").is_file():
            subprocess.run(
                ["bash", str(CR_SCRIPT), "init"],
                cwd=self.repo, capture_output=True, text=True, env=env, check=True,
            )
            st_file = cr_dir / "state"
            txt = st_file.read_text(encoding="utf-8")
            lines = [
                ln for ln in txt.splitlines()
                if not ln.startswith(("base_converged_head=", "base_converged_base_sha=", "base_converged_skip_p3="))
            ]
            lines.extend([
                f"base_converged_head={self.head}",
                f"base_converged_base_sha={self.base}",
                "base_converged_skip_p3=1",
            ])
            st_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return subprocess.run(
            ["bash", str(CR_SCRIPT), "verify-final-gate", "--base", "main", "--head", self.head, "--require-verified"],
            cwd=self.repo, capture_output=True, text=True, env=env,
        )

    def test_pre_exec_evidence_analyzer_distinguishes_spawn_and_started_tests(self):
        # 1. ENOENT -> positive preExecUsageRejected
        ev_enoent = invocation_error.analyze_pre_exec_evidence(
            "", "No such file", exit_code=127, duration_ms=5, spawn_failure_kind="exec-not-found"
        )
        self.assertTrue(ev_enoent["preExecUsageRejected"])

        # 2. PermissionError / OSError -> rejected
        ev_perm = invocation_error.analyze_pre_exec_evidence(
            "", "Permission denied", exit_code=126, duration_ms=5, spawn_failure_kind="exec-permission"
        )
        self.assertFalse(ev_perm["preExecUsageRejected"])

        # 3. Started tests + usage text in stderr -> rejected!
        ev_started = invocation_error.analyze_pre_exec_evidence(
            "collected 42 items\ntest_a.py FAILED", "usage: pytest --bad-flag", exit_code=2, duration_ms=500
        )
        self.assertFalse(ev_started["preExecUsageRejected"])

        # 4. Pre-exec unrecognized arguments with zero test start -> accepted for matching runner
        ev_cli = invocation_error.analyze_pre_exec_evidence(
            "", "pytest: error: unrecognized arguments: --bogus-flag", exit_code=2, duration_ms=120,
            runner="pytest",
        )
        self.assertTrue(ev_cli["preExecUsageRejected"])

    def test_record_failure_cause_invocation_error_persists_valid_quality_event(self):
        # Validate quality-event schema accepts invocation-error
        ev = {
            "v": 1,
            "event_id": "tg:diag:test123",
            "stage": 2,
            "kind": "test",
            "outcome": "diagnosed",
            "scope": "task-full",
            "failure_cause": "invocation-error",
        }
        quality.validate(ev)

    def test_policy_classified_corrected_tier_enum_unlocks_and_runs_repo_wide_c_despite_d(self):
        # 1. Unlock final-gate with repo-wide and pass unrelated repo-wide suite D first
        p_unlock = _cli(self.repo, "unlock-final", "--purpose", "direct-final", "--reason", "initial", "--allow-repo-wide")
        self.assertEqual(p_unlock.returncode, 0, p_unlock.stderr)

        cmd_d = "python3 -B -m unittest discover -s ."
        p_d = _cli(self.repo, "run", "--", "python3", "-B", "-m", "unittest", "discover", "-s", ".")
        self.assertEqual(p_d.returncode, 0, p_d.stderr)

        # 2. Re-unlock for task-full and run a failing low-tier (--final-check focused/non-test) typo A
        p_unlock2 = _cli(self.repo, "unlock-final", "--purpose", "direct-final", "--reason", "check-a")
        self.assertEqual(p_unlock2.returncode, 0, p_unlock2.stderr)

        # Focused/non-test typo that fails at spawn (exec-not-found, exit 127)
        p_a = _cli(
            self.repo, "run", "--final-check", "--",
            "nonexistent-lint-tool-xyz-99999", "--check",
        )
        self.assertEqual(p_a.returncode, 127)
        tg = self._load_tg()
        self.assertIsNotNone(tg["pendingFailureDiagnosis"])
        self.assertTrue(tg["pendingFailureDiagnosis"].get("preExecUsageRejected"))
        self.assertEqual(tg["pendingFailureDiagnosis"].get("spawnFailureKind"), "exec-not-found")
        self.assertEqual(tg["pendingFailureDiagnosis"].get("actualTier"), "non-test")

        # 3. Diagnose A as invocation-error pointing to repo-wide suite C (distinct from D via env override)
        cmd_c = "RUN_TARGET=c python3 -B -m unittest discover -s ."
        p_diag = _cli(
            self.repo, "record-failure-cause",
            "--category", "invocation-error",
            "--corrected-command", cmd_c,
            "--summary", "typo flag before test execution",
            "--prevention", "copy command from CLAUDE.md",
        )
        self.assertEqual(p_diag.returncode, 0, p_diag.stderr)
        diag_out = json.loads(p_diag.stdout)
        self.assertEqual(diag_out["record"]["correctedTier"], "repo-wide")

        # 4. Both Python resolver & Perl CR verify-final-gate must block before C runs!
        obl = invocation_error.resolve_unsatisfied_obligations(self._load_tg(), self.head)
        self.assertEqual(len(obl["obligations"]), 1)
        self.assertEqual(obl["obligations"][0]["targetTier"], "repo-wide")
        cr_before = self._run_cr_gate()
        self.assertNotEqual(cr_before.returncode, 0)
        self.assertIn("has not been re-verified after diagnosis", cr_before.stdout + cr_before.stderr)

        # 5. Even though unrelated repo-wide D already passed on HEAD, unlock-final --allow-repo-wide MUST succeed for C!
        p_unlock_c = _cli(self.repo, "unlock-final", "--purpose", "direct-final", "--reason", "recover-c", "--allow-repo-wide")
        self.assertEqual(p_unlock_c.returncode, 0, p_unlock_c.stderr)

        # 6. Running C via managed runner succeeds (bypasses D's repo-wide pass dedupe in evaluate & claim)
        p_c = _cli(self.repo, "run", "--command", cmd_c)
        self.assertEqual(p_c.returncode, 0, p_c.stderr)

        # 7. After C passes, BOTH Python resolver and Perl verify-final-gate pass!
        obl_after = invocation_error.resolve_unsatisfied_obligations(self._load_tg(), self.head)
        self.assertEqual(obl_after["obligations"], [])
        cr_after = self._run_cr_gate()
        self.assertEqual(cr_after.returncode, 0, cr_after.stdout + cr_after.stderr)
        self.assertIn("FINAL_GATE_OK=1", cr_after.stdout)

        # 8. Dedupe automatically restored after obligation cleared!
        p_unlock_again = _cli(self.repo, "unlock-final", "--purpose", "direct-final", "--reason", "dup", "--allow-repo-wide")
        self.assertNotEqual(p_unlock_again.returncode, 0)
        self.assertIn("ALREADY_VERIFIED_FOR_HEAD", p_unlock_again.stderr)

    def test_intermediate_real_failure_and_cycle_in_invocation_chain(self):
        # Stale B pass on HEAD (rev 1) -> A->B (rev 2) -> genuine B failure (rev 3) -> B->C (rev 4) -> C pass (rev 5)
        # B must remain unsatisfied even after C passes!
        tg = {
            "verifiedFullRuns": [
                {"headSha": self.head, "tier": "task-full", "actualTier": "task-full", "gateRevision": 1,
                 "commandHash": "hashB", "commandSummary": "B", "durationMs": 10, "recordedAt": "2026-12-17T01:00:00Z"},
                {"headSha": self.head, "tier": "task-full", "actualTier": "task-full", "gateRevision": 5,
                 "commandHash": "hashC", "commandSummary": "C", "durationMs": 10, "recordedAt": "2026-12-17T01:05:00Z"},
            ],
            "failureHistory": [
                {"headSha": self.head, "tier": "task-full", "actualTier": "task-full", "gateRevision": 2,
                 "commandHash": "hashA", "correctedCommandHash": "hashB", "correctedTier": "task-full",
                 "causeCategory": "invocation-error", "failedAt": "2026-12-17T01:01:00Z", "diagnosedAt": "2026-12-17T01:02:00Z"},
                {"headSha": self.head, "tier": "task-full", "actualTier": "task-full", "gateRevision": 3,
                 "commandHash": "hashB", "causeCategory": "flaky-or-env",
                 "failedAt": "2026-12-17T01:03:00Z", "diagnosedAt": "2026-12-17T01:03:30Z"},
                {"headSha": self.head, "tier": "task-full", "actualTier": "task-full", "gateRevision": 4,
                 "commandHash": "hashB", "correctedCommandHash": "hashC", "correctedTier": "task-full",
                 "causeCategory": "invocation-error", "failedAt": "2026-12-17T01:04:00Z", "diagnosedAt": "2026-12-17T01:04:30Z"},
            ],
        }
        res = invocation_error.resolve_unsatisfied_obligations(tg, self.head)
        self.assertIsNone(res["cycleError"])
        self.assertEqual([o["suiteKey"] for o in res["obligations"]], ["hashB"])
        # _already_verified must allow re-running B despite stale rev 1 pass!
        self.assertIsNone(test_gate._already_verified(tg, self.head, "task-full", "hashB"))

        # Once B passes at rev 6, obligations clear!
        tg["verifiedFullRuns"].append(
            {"headSha": self.head, "tier": "task-full", "actualTier": "task-full", "gateRevision": 6,
             "commandHash": "hashB", "commandSummary": "B", "durationMs": 10, "recordedAt": "2026-12-17T01:06:00Z"}
        )
        res2 = invocation_error.resolve_unsatisfied_obligations(tg, self.head)
        self.assertEqual(res2["obligations"], [])

        # Cycle A -> B -> A fails closed with INVOCATION_CHAIN_CYCLE
        tg_cycle = {
            "verifiedFullRuns": [],
            "failureHistory": [
                {"headSha": self.head, "tier": "task-full", "gateRevision": 1,
                 "commandHash": "hashA", "correctedCommandHash": "hashB", "causeCategory": "invocation-error",
                 "failedAt": "2026-12-17T01:01:00Z", "diagnosedAt": "2026-12-17T01:01:00Z"},
                {"headSha": self.head, "tier": "task-full", "gateRevision": 2,
                 "commandHash": "hashB", "correctedCommandHash": "hashA", "causeCategory": "invocation-error",
                 "failedAt": "2026-12-17T01:02:00Z", "diagnosedAt": "2026-12-17T01:02:00Z"},
            ],
        }
        res_cycle = invocation_error.resolve_unsatisfied_obligations(tg_cycle, self.head)
        self.assertEqual(res_cycle["cycleError"], "INVOCATION_CHAIN_CYCLE")

    def test_reclassify_legacy_requires_verified_evidence_file(self):
        # Record a legacy failure without preExecUsageRejected
        p_fail = _cli(self.repo, "record-full-failure", "--command", "pytest --bad-opt", "--tier", "task-full", "--exit-code", "2")
        self.assertEqual(p_fail.returncode, 0, p_fail.stderr)

        # Direct invocation-error without captured preExecUsageRejected must fail
        p_rej = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "typo", "--prevention", "check flags",
        )
        self.assertNotEqual(p_rej.returncode, 0)
        self.assertIn("INVOCATION_ERROR_EVIDENCE_REQUIRED", p_rej.stderr)

        # --reclassify-legacy with invalid evidence file (shows tests started) must fail
        bad_ev = Path(self.tmp) / "bad.log"
        bad_ev.write_text("collected 10 items\nFAIL test_x\nusage: pytest\n", encoding="utf-8")
        p_bad = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--reclassify-legacy", "--evidence-file", str(bad_ev),
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "typo", "--prevention", "check flags",
        )
        self.assertNotEqual(p_bad.returncode, 0)

        # Valid pre-exec evidence file succeeds and persists reclassificationEvidenceSha256
        good_ev = Path(self.tmp) / "good.log"
        good_ev.write_text("pytest: error: unrecognized arguments: --bad-opt\n", encoding="utf-8")
        p_ok = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--reclassify-legacy", "--evidence-file", str(good_ev),
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "typo", "--prevention", "check flags",
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
        out = json.loads(p_ok.stdout)
        self.assertTrue(out["reclassifiedLegacy"])
        self.assertTrue(out["record"].get("reclassificationEvidenceSha256"))

    def test_c10_c11_c20_tier_downgrade_cycle_scoped_usage_modern_reclassify_and_streaming_memory(self):
        """C10, C11, C20: reject tier downgrade & cycle before write, scope usage patterns, refuse modern legacy reclassify, O(1) streaming."""
        # C11a: compiler / SwiftPM build-stage errors & bare Usage: must NOT pass analyze_pre_exec_evidence or _StreamCollector
        ev_swiftc = invocation_error.analyze_pre_exec_evidence(
            "", "swiftc: error: unknown argument: '-Xbad'\n", exit_code=1, duration_ms=100,
        )
        self.assertFalse(ev_swiftc["preExecUsageRejected"])
        swiftpm_build_out = (
            "Building for debugging...\n"
            "[1/3] Compiling MyPkg Foo.swift\n"
            "error: unknown argument: '-bad-swift-flag'\n"
            "error: fatalError\n"
        )
        self.assertFalse(invocation_error.analyze_pre_exec_evidence(
            swiftpm_build_out, "", exit_code=1, duration_ms=400,
        )["preExecUsageRejected"])
        sc_swift = invocation_error._StreamCollector()
        sc_swift.feed(swiftpm_build_out.encode("utf-8"))
        sc_swift.finish()
        self.assertTrue(sc_swift.saw_compile_or_runtime)
        # C11 (Round 3): Cargo build.rs native C/Clang build failure under `cargo test --quiet` MUST be False,
        # while genuine Cargo top-level CLI error MUST be True!
        cargo_build_rs_fail = (
            "error: failed to run custom build command for `foo v0.1.0`\n\n"
            "Caused by:\n"
            "  process didn't exit successfully: `target/debug/build/foo-123/build-script-build` (exit status: 1)\n"
            "  --- stderr\n"
            "  clang: error: unknown argument: '-fbad-flag'\n"
        )
        self.assertFalse(invocation_error.analyze_pre_exec_evidence(
            "", cargo_build_rs_fail, exit_code=101, duration_ms=300,
        )["preExecUsageRejected"])
        sc_cargo = invocation_error._StreamCollector()
        sc_cargo.feed(cargo_build_rs_fail.encode("utf-8"))
        sc_cargo.finish()
        self.assertTrue(sc_cargo.saw_compile_or_runtime)
        cargo_cli_reject = (
            "error: unexpected argument '--bogus-cargo-flag' found\n\n"
            "Usage: cargo test [OPTIONS] [TESTNAME] [-- [ARGS]...]\n"
        )
        self.assertTrue(invocation_error.analyze_pre_exec_evidence(
            "", cargo_cli_reject, exit_code=2, duration_ms=40, runner="cargo",
        )["preExecUsageRejected"])
        ev_bare_usage = invocation_error.analyze_pre_exec_evidence(
            "Usage: my-app-helper --flag\n", "", exit_code=1, duration_ms=50, runner="cargo",
        )
        self.assertFalse(ev_bare_usage["preExecUsageRejected"])
        ev_py_tb = invocation_error.analyze_pre_exec_evidence(
            "", "Traceback (most recent call last):\nAssertionError: unknown option\n", exit_code=1, duration_ms=50,
            runner="pytest",
        )
        self.assertFalse(ev_py_tb["preExecUsageRejected"])
        ev_real = invocation_error.analyze_pre_exec_evidence(
            "", "pytest: error: unrecognized arguments: --bogus\n", exit_code=2, duration_ms=50,
            runner="pytest",
        )
        self.assertTrue(ev_real["preExecUsageRejected"])

        # C20: >50 MB streaming output stays bounded in memory and skips pre-exec on exit 0
        c = invocation_error._StreamCollector()
        block = b"x" * 65536 + b"\n"
        for _ in range(800):  # ~52 MB
            c.feed(block)
        c.finish()
        self.assertLessEqual(len(c.head), invocation_error.MAX_CAPTURE_CHUNK)
        self.assertLessEqual(len(c.tail), invocation_error.MAX_CAPTURE_CHUNK)
        self.assertIn("...[truncated]...", c.bounded_text())

        # C10 & C11b: modern managed failure with preExecUsageRejected=False cannot be reclassified with --reclassify-legacy;
        # and tier downgrade / indirect cycle are rejected BEFORE clearing pendingFailureDiagnosis!
        p_u = _cli(self.repo, "unlock-final", "--purpose", "direct-final", "--reason", "c10 test", "--allow-repo-wide")
        self.assertEqual(p_u.returncode, 0, p_u.stderr)
        p_real_fail = _cli(
            self.repo, "run", "--final-check", "--",
            sys.executable, "-c", "import sys; sys.stderr.write('Traceback (most recent call last):\\nAssertionError: boom\\n'); sys.exit(1)",
        )
        self.assertNotEqual(p_real_fail.returncode, 0)
        good_ev = Path(self.tmp) / "good2.log"
        good_ev.write_text("pytest: error: unrecognized arguments: --x\n", encoding="utf-8")
        p_modern_reclass = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--reclassify-legacy", "--evidence-file", str(good_ev),
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "attempt bypass", "--prevention", "none",
        )
        self.assertNotEqual(p_modern_reclass.returncode, 0)
        self.assertIn("LEGACY_RECLASSIFY_NOT_ELIGIBLE", p_modern_reclass.stderr)

        # Clear modern failure as flaky-or-env, then test tier downgrade rejection on real invocation-error (repo-wide -> focused)
        self.assertEqual(
            _cli(self.repo, "record-failure-cause", "--category", "flaky-or-env",
                 "--summary", "transient", "--prevention", "retry").returncode,
            0,
        )
        self.assertEqual(
            _cli(self.repo, "unlock-final", "--purpose", "direct-final", "--reason", "inv", "--allow-repo-wide").returncode,
            0,
        )
        p_inv = _cli(
            self.repo, "run", "--",
            "python3", "-B", "-m", "unittest", "discover", "-s", ".", "--bogus-c10-flag",
        )
        self.assertNotEqual(p_inv.returncode, 0)
        # Corrected command downgraded to focused (single test file) -> REJECTED with INVOCATION_ERROR_TIER_DOWNGRADE!
        p_down = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--corrected-command", "python3 -B -m unittest test_sample.py",
            "--summary", "bad flag", "--prevention", "fix flag",
        )
        self.assertNotEqual(p_down.returncode, 0)
        self.assertIn("INVOCATION_ERROR_TIER_DOWNGRADE", p_down.stderr)
        # Pending diagnosis MUST still be intact so user can supply a valid repo-wide corrected command!
        p_ok2 = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "bad flag", "--prevention", "fix flag",
        )
        self.assertEqual(p_ok2.returncode, 0, p_ok2.stderr)

        # Indirect 2-step cycle A -> B -> A rejected BEFORE mutating state!
        self.assertEqual(
            _cli(self.repo, "unlock-final", "--purpose", "direct-final", "--reason", "cyc", "--allow-repo-wide").returncode,
            0,
        )
        p_inv_b = _cli(
            self.repo, "run", "--",
            "python3", "-B", "-m", "unittest", "discover", "-s", ".", "--bogus-b",
        )
        self.assertNotEqual(p_inv_b.returncode, 0)
        # Force commandHash of pending to match correctedCommandHash of first failure (B) and point back to A
        st_path = Path(self.repo) / ".git" / "t3-workflow-state.json"
        st_data = json.loads(st_path.read_text(encoding="utf-8"))
        inv_prev = [f for f in st_data["testGate"]["failureHistory"] if f.get("causeCategory") == "invocation-error"][-1]
        st_data["testGate"]["pendingFailureDiagnosis"]["commandHash"] = inv_prev["correctedCommandHash"]
        st_path.write_text(json.dumps(st_data), encoding="utf-8")
        p_cyc = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--corrected-command", "python3 -B -m unittest discover -s . --bogus-c10-flag",
            "--summary", "cycle", "--prevention", "avoid",
        )
        self.assertNotEqual(p_cyc.returncode, 0)
        self.assertIn("INVOCATION_CHAIN_CYCLE", p_cyc.stderr)
        st_after = json.loads(st_path.read_text(encoding="utf-8"))
        self.assertIsNotNone(st_after["testGate"]["pendingFailureDiagnosis"])

    def test_step_back_c11_runner_scoped_matrix_and_c27_unbuffered_live_streaming(self):
        """Step-Back C11 & C27: runner-scoped pre-exec grammar (zero wrapper text proof) and unbuffered live streaming."""
        # 1. Runner detection SSOT
        self.assertEqual(invocation_error.detect_runner(command="pytest -q --bad"), "pytest")
        self.assertEqual(invocation_error.detect_runner(command="python3 -B -m unittest discover -s ."), "unittest")
        self.assertEqual(invocation_error.detect_runner(command="cargo test --bad"), "cargo")
        self.assertEqual(invocation_error.detect_runner(command="go test -bad"), "go")
        self.assertEqual(invocation_error.detect_runner(command="swift test --bad"), "swift")
        self.assertEqual(invocation_error.detect_runner(command="npx vitest run --bad"), "vitest")
        for wrapper_cmd in ("bash test-cli.sh", "sh -c 'pytest --bad'", "npm test", "make test",
                            "python3 -c 'print(1)'", "python3 scripts/run_smoke.py"):
            self.assertEqual(invocation_error.detect_runner(command=wrapper_cmd), "wrapper", wrapper_cmd)

        # 2. Wrapper / script inner CLI rejections MUST NEVER be treated as pre-exec invocation errors
        self.assertFalse(invocation_error.analyze_pre_exec_evidence(
            "", "pytest: error: unrecognized arguments: --inner-flag\n",
            exit_code=2, duration_ms=30, command="bash test-cli.sh",
        )["preExecUsageRejected"])
        self.assertFalse(invocation_error.analyze_pre_exec_evidence(
            "", "error: unexpected argument '--inner-flag' found\nUsage: tool [OPTIONS]\n",
            exit_code=2, duration_ms=30, command="npm test",
        )["preExecUsageRejected"])
        # 3. Cross-runner mismatch in legacy evidence file MUST fail closed
        ev_cross = Path(self.tmp) / "cross-runner.log"
        ev_cross.write_text("pytest: error: unrecognized arguments: --bad-opt\n", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx_cross:
            invocation_error.verify_legacy_evidence_file(
                ev_cross, exit_code=2, duration_ms=40, command="cargo test --bad-opt",
            )
        self.assertIn("INVOCATION_ERROR_EVIDENCE_REJECTED", str(ctx_cross.exception))
        match_sha = invocation_error.verify_legacy_evidence_file(
            ev_cross, exit_code=2, duration_ms=40, command="pytest --bad-opt",
        )
        self.assertEqual(len(match_sha), 64)

        # 4. C27: Unbuffered live streaming forwards short lines BEFORE subprocess exits
        gate_file = Path(self.tmp) / "c27-live-gate.flag"
        child_script = (
            "import pathlib, sys, time\n"
            "sys.stdout.write('LIVE_TICK_1\\n')\n"
            "sys.stdout.flush()\n"
            "gate = pathlib.Path(sys.argv[1])\n"
            "deadline = time.monotonic() + 4.0\n"
            "while not gate.exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.02)\n"
            "sys.exit(0 if gate.exists() else 99)\n"
        )
        chunks = []

        class _LiveObserver:
            def __init__(self):
                self.buffer = self

            def write(self, data):
                text = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else data
                chunks.append(text)
                if "LIVE_TICK_1" in text:
                    gate_file.write_text("go", encoding="utf-8")
                return len(data)

            def flush(self):
                pass

        old_stdout = sys.stdout
        sys.stdout = _LiveObserver()
        try:
            res = invocation_error.run_managed_with_tee(
                exec_argv=[sys.executable, "-u", "-c", child_script, str(gate_file)],
                cwd=self.repo,
                env=os.environ.copy(),
            )
        finally:
            sys.stdout = old_stdout
        self.assertEqual(res["exitCode"], 0, "short stdout line did not stream live before subprocess exit")
        self.assertIn("LIVE_TICK_1", "".join(chunks))

        # 5. Round 5 C11: real Cargo exit 1 (bad flag) and 101 (bad subcommand), negative build.rs (101),
        # lowercase Swift error, wrapped/cd runner detection, and archived baseline failureHistory[] reclassification!
        self.assertTrue(invocation_error.analyze_pre_exec_evidence(
            "", "error: unexpected argument '--bogus-flag' found\n\nUsage: cargo test [OPTIONS]\n",
            exit_code=1, duration_ms=40, runner="cargo",
        )["preExecUsageRejected"])
        self.assertTrue(invocation_error.analyze_pre_exec_evidence(
            "", "error: no such command: `bogus-cmd`\n",
            exit_code=101, duration_ms=40, runner="cargo",
        )["preExecUsageRejected"])
        self.assertFalse(invocation_error.analyze_pre_exec_evidence(
            "", "error: failed to run custom build command for `pkg v0.1.0`\nclang: error: unknown argument: '-fbad'\n",
            exit_code=101, duration_ms=200, runner="cargo",
        )["preExecUsageRejected"])
        self.assertTrue(invocation_error.analyze_pre_exec_evidence(
            "", "error: Unknown option '--bogus'\nUsage: swift test <options>\n",
            exit_code=64, duration_ms=50, runner="swift",
        )["preExecUsageRejected"])
        self.assertEqual(invocation_error.detect_runner(command="xcrun swift test --bad"), "swift")
        self.assertEqual(invocation_error.detect_runner(command="xcrun --sdk macosx swift test --bad"), "swift")
        self.assertEqual(invocation_error.detect_runner(command="nohup python3 -B -m unittest --bad"), "unittest")
        self.assertEqual(invocation_error.detect_runner(command="env -u PYTHONWARNINGS python3 -B -m unittest --bad"), "unittest")
        self.assertEqual(invocation_error.detect_runner(command="python3 -B -W ignore -m unittest --bad"), "unittest")
        # Cycle 2 C5: live managed execution with value-taking env/Python flags proves preExecUsageRejected=True!
        res_env_u = invocation_error.run_managed_with_tee(
            ["env", "-u", "PYTHONWARNINGS", sys.executable, "-B", "-m", "unittest", "--bogus-c5-flag"],
            cwd=self.repo, env=os.environ.copy(),
        )
        self.assertEqual(res_env_u["exitCode"], 2)
        self.assertTrue(res_env_u["preExecUsageRejected"])
        res_py_w = invocation_error.run_managed_with_tee(
            [sys.executable, "-B", "-W", "ignore", "-m", "unittest", "--bogus-c5-flag"],
            cwd=self.repo, env=os.environ.copy(),
        )
        self.assertEqual(res_py_w["exitCode"], 2)
        self.assertTrue(res_py_w["preExecUsageRejected"])
        # Cycle 2 Step-Back C5: shared SSOT wrapper-peeling & Python/npx parity matrix across test_gate AND invocation_error!
        parity_cases = (
            ("env -- python3 -m unittest discover -s .", "unittest", "repo-wide"),
            ("env -S 'python3 -B -m unittest discover -s .'", "unittest", "repo-wide"),
            ("setsid python3 -m unittest discover -s .", "unittest", "repo-wide"),
            ("python3 -Bm unittest discover -s .", "unittest", "repo-wide"),
            ("python3 -munittest discover -s .", "unittest", "repo-wide"),
            ("python3 --check-hash-based-pycs default -m unittest discover -s .", "unittest", "repo-wide"),
            ("python3 -BW ignore -m unittest discover -s .", "unittest", "repo-wide"),
            ("python3 -W '' -m unittest discover -s .", "unittest", "repo-wide"),
            ("python3.11.2 -m unittest discover -s .", "unittest", "repo-wide"),
            ("gtimeout 30 pytest", "pytest", "repo-wide"),
            ("stdbuf -oL pytest", "pytest", "repo-wide"),
            ("npx -y --no-install vitest run", "vitest", "repo-wide"),
        )
        for cmd_item, exp_runner, exp_tier in parity_cases:
            self.assertEqual(invocation_error.detect_runner(command=cmd_item), exp_runner, cmd_item)
            cls_info = test_gate.classify_command(cmd_item, self.repo, test_gate.DEFAULT_POLICY)
            self.assertEqual(cls_info["tier"], exp_tier, cmd_item)
            self.assertEqual(cls_info["framework"], exp_runner, cmd_item)
        # Negative parity: query flags, case-sensitive module names, ambiguous macOS env -S comments/escapes!
        for neg_cmd in (
            "python3 -Bc 'import unittest'",
            "python3 -B -V -munittest discover -s .",
            "python3 -h -m unittest discover -s .",
            "python3 -m PyTest",
            "env -S 'python3 -m unittest # comment'",
            r"env -S 'python3 \$VAR -m unittest'",
        ):
            self.assertEqual(invocation_error.detect_runner(command=neg_cmd), "wrapper", neg_cmd)
            self.assertEqual(
                test_gate.classify_command(neg_cmd, self.repo, test_gate.DEFAULT_POLICY)["tier"],
                "non-test", neg_cmd,
            )
        for live_argv in (
            [sys.executable, "-B", "-W", "ignore", "-Bm", "unittest", "--bogus-c5b-flag"],
            [sys.executable, "-BW", "ignore", "-m", "unittest", "--bogus-c5-stepback"],
            [sys.executable, "-W", "", "-m", "unittest", "--bogus-empty-arg"],
        ):
            res_py_live = invocation_error.run_managed_with_tee(
                live_argv, cwd=self.repo, env=os.environ.copy(),
            )
            self.assertEqual(res_py_live["exitCode"], 2, live_argv)
            self.assertTrue(res_py_live["preExecUsageRejected"], live_argv)
        # Baseline archive hash compat for pre-expansion `env -S` failure records!
        orig_env_s = "env -S 'python3 -B -m unittest --bogus-arch'"
        orig_spec_s = test_gate.parse_final_gate_invocation(orig_env_s, None, self.repo)
        leg_cwd, leg_env, leg_argv = test_gate._peel_env_and_wrappers(
            orig_spec_s["exec_argv"], orig_spec_s["exec_cwd"], expand_env_split=False,
        )
        leg_hash_s = test_gate.suite_identity_hash(leg_cwd, self.repo, leg_argv, leg_env)
        cur_hash_s = test_gate.suite_identity_hash(orig_spec_s["cwd"], self.repo, orig_spec_s["argv"], orig_spec_s["env_overrides"])
        self.assertNotEqual(leg_hash_s, cur_hash_s)
        self.assertEqual(
            _cli(self.repo, "record-full-failure", "--command", orig_env_s,
                 "--tier", "task-full", "--exit-code", "2").returncode, 0,
        )
        self.assertEqual(
            _cli(self.repo, "record-failure-cause", "--category", "flaky-or-env",
                 "--summary", "archived env-S", "--prevention", "check flags").returncode, 0,
        )
        st_es = Path(self.repo) / ".git" / "t3-workflow-state.json"
        st_es_data = json.loads(st_es.read_text(encoding="utf-8"))
        st_es_data["testGate"]["failureHistory"][-1].pop("commandSummary", None)
        st_es_data["testGate"]["failureHistory"][-1]["commandHash"] = leg_hash_s
        st_es.write_text(json.dumps(st_es_data), encoding="utf-8")
        ev_es = Path(self.tmp) / "env-s-ev.log"
        ev_es.write_text("python3 -m unittest: error: unrecognized arguments: --bogus-arch\n", encoding="utf-8")
        p_re_es = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--reclassify-legacy", "--evidence-file", str(ev_es),
            "--original-command", orig_env_s,
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "env-S legacy", "--prevention", "fix flag",
        )
        self.assertEqual(p_re_es.returncode, 0, p_re_es.stderr)
        self.assertEqual(invocation_error.detect_runner(command="timeout 30 pytest --bad"), "pytest")
        self.assertEqual(invocation_error.detect_runner(command="cd sub && pytest --bad"), "pytest")
        # Round 7 C30: xcrun query modes MUST NOT extract inner runner or classify as test suite;
        # and distinct SDKs / bare swift test MUST preserve distinct suite identities!
        for qcmd in ("xcrun --help swift test", "xcrun --version swift test",
                     "xcrun --find swift", "xcrun --show-sdk-path swift test"):
            self.assertEqual(invocation_error.detect_runner(command=qcmd), "wrapper", qcmd)
        help_spec = test_gate.parse_final_gate_invocation("xcrun --help swift test", None, self.repo)
        help_tier, _, _, _ = test_gate.classify_segment("xcrun --help swift test", help_spec["argv"], test_gate.DEFAULT_POLICY)
        self.assertEqual(help_tier, "non-test")
        xc_mac = test_gate.parse_final_gate_invocation("xcrun --sdk macosx swift test --bad", None, self.repo)
        xc_ios = test_gate.parse_final_gate_invocation("xcrun --sdk iphoneos swift test --bad", None, self.repo)
        xc_bare = test_gate.parse_final_gate_invocation("swift test --bad", None, self.repo)
        h_mac = test_gate.suite_identity_hash(xc_mac["cwd"], self.repo, xc_mac["argv"], xc_mac["env_overrides"])
        h_ios = test_gate.suite_identity_hash(xc_ios["cwd"], self.repo, xc_ios["argv"], xc_ios["env_overrides"])
        h_bare = test_gate.suite_identity_hash(xc_bare["cwd"], self.repo, xc_bare["argv"], xc_bare["env_overrides"])
        self.assertEqual(len({h_mac, h_ios, h_bare}), 3)
        self.assertEqual(invocation_error.detect_runner(exec_argv=xc_mac["exec_argv"]), "swift")
        self.assertEqual(invocation_error.detect_runner(exec_argv=xc_ios["exec_argv"]), "swift")
        # Cycle 2 R5 C5: xcrun --sdk macosx xcodebuild test keeps xcodebuild runner on exec_argv!
        xc_xb = test_gate.parse_final_gate_invocation("xcrun --sdk macosx xcodebuild test --bogus", None, self.repo)
        self.assertEqual(invocation_error.detect_runner(exec_argv=xc_xb["exec_argv"]), "xcodebuild")
        self.assertEqual(invocation_error.detect_runner(command="xcrun --find xcodebuild"), "wrapper")
        # Round 7 C11: baseline-archived xcrun --sdk macosx failure accepts exact --original-command & rejects wrong SDK!
        orig_xc = "xcrun --sdk macosx swift test --bad-opt"
        self.assertEqual(
            _cli(self.repo, "record-full-failure", "--command", orig_xc,
                 "--tier", "task-full", "--exit-code", "64").returncode, 0,
        )
        self.assertEqual(
            _cli(self.repo, "record-failure-cause", "--category", "flaky-or-env",
                 "--summary", "archived xcrun", "--prevention", "check flags").returncode, 0,
        )
        st_xc = Path(self.repo) / ".git" / "t3-workflow-state.json"
        st_xc_d = json.loads(st_xc.read_text(encoding="utf-8"))
        st_xc_d["testGate"]["failureHistory"][-1].pop("commandSummary", None)
        st_xc.write_text(json.dumps(st_xc_d), encoding="utf-8")
        ev_sw = Path(self.tmp) / "swift-legacy-xc.log"
        ev_sw.write_text("error: Unknown option '--bad-opt'\nUsage: swift test <options>\n", encoding="utf-8")
        p_xc_wrong_sdk = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--reclassify-legacy", "--evidence-file", str(ev_sw),
            "--original-command", "xcrun --sdk iphoneos swift test --bad-opt",
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "wrong sdk", "--prevention", "check sdk",
        )
        self.assertNotEqual(p_xc_wrong_sdk.returncode, 0)
        self.assertIn("LEGACY_ORIGINAL_COMMAND_MISMATCH", p_xc_wrong_sdk.stderr)
        p_xc_ok = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--reclassify-legacy", "--evidence-file", str(ev_sw),
            "--original-command", orig_xc,
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "bad swift flag", "--prevention", "check flags",
        )
        self.assertEqual(p_xc_ok.returncode, 0, p_xc_ok.stderr)
        self.assertTrue(json.loads(p_xc_ok.stdout)["reclassifiedLegacy"])

        # Archived baseline failureHistory[] record (schema omits commandSummary):
        # requires --original-command matching recorded commandHash, prevents cross-runner make->unittest bypass!
        orig_u_cmd = "python3 -B -m unittest --bogus-hist"
        p_f = _cli(self.repo, "record-full-failure", "--command", orig_u_cmd,
                   "--tier", "task-full", "--exit-code", "2")
        self.assertEqual(p_f.returncode, 0, p_f.stderr)
        p_arch = _cli(self.repo, "record-failure-cause", "--category", "flaky-or-env",
                      "--summary", "archived legacy", "--prevention", "check flags")
        self.assertEqual(p_arch.returncode, 0, p_arch.stderr)
        st_p = Path(self.repo) / ".git" / "t3-workflow-state.json"
        st_d = json.loads(st_p.read_text(encoding="utf-8"))
        st_d["testGate"]["failureHistory"][-1].pop("commandSummary", None)
        st_p.write_text(json.dumps(st_d), encoding="utf-8")
        ev_u = Path(self.tmp) / "unittest-legacy-hist.log"
        ev_u.write_text("option --bogus-hist not recognized\nusage: python3 -m unittest\n", encoding="utf-8")
        # Missing --original-command -> rejected
        p_no_orig = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--reclassify-legacy", "--evidence-file", str(ev_u),
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "missing orig", "--prevention", "copy cmd",
        )
        self.assertNotEqual(p_no_orig.returncode, 0)
        self.assertIn("LEGACY_ORIGINAL_COMMAND_REQUIRED", p_no_orig.stderr)
        # Wrong --original-command -> rejected
        p_bad_orig = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--reclassify-legacy", "--evidence-file", str(ev_u),
            "--original-command", "make test",
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "wrong orig", "--prevention", "copy cmd",
        )
        self.assertNotEqual(p_bad_orig.returncode, 0)
        self.assertIn("LEGACY_ORIGINAL_COMMAND_MISMATCH", p_bad_orig.stderr)
        # Matching --original-command -> succeeds!
        p_recl = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--reclassify-legacy", "--evidence-file", str(ev_u),
            "--original-command", orig_u_cmd,
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "bad unittest flag", "--prevention", "copy cmd",
        )
        self.assertEqual(p_recl.returncode, 0, p_recl.stderr)
        self.assertTrue(json.loads(p_recl.stdout)["reclassifiedLegacy"])
        # Archived wrapper (`make test`) failure CANNOT be reclassified using a unittest log even with matching --original-command!
        self.assertEqual(
            _cli(self.repo, "record-full-failure", "--command", "make test",
                 "--tier", "task-full", "--exit-code", "2").returncode, 0,
        )
        self.assertEqual(
            _cli(self.repo, "record-failure-cause", "--category", "flaky-or-env",
                 "--summary", "make fail", "--prevention", "fix").returncode, 0,
        )
        st_d2 = json.loads(st_p.read_text(encoding="utf-8"))
        st_d2["testGate"]["failureHistory"][-1].pop("commandSummary", None)
        st_p.write_text(json.dumps(st_d2), encoding="utf-8")
        p_wrap_rej = _cli(
            self.repo, "record-failure-cause", "--category", "invocation-error",
            "--reclassify-legacy", "--evidence-file", str(ev_u),
            "--original-command", "make test",
            "--corrected-command", "python3 -B -m unittest discover -s .",
            "--summary", "attempt wrapper bypass", "--prevention", "none",
        )
        self.assertNotEqual(p_wrap_rej.returncode, 0)
        self.assertIn("INVOCATION_ERROR_EVIDENCE_REJECTED", p_wrap_rej.stderr)


if __name__ == "__main__":
    unittest.main()
