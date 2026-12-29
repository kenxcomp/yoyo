"""Business tests for independent build and verification evidence."""
import json
from pathlib import Path
import unittest

import stale_run_support as support
from policy.invocation_error import resolve_unsatisfied_obligations


class SharedObligations(unittest.TestCase):
    def test_fixtures(self):
        path = Path(__file__).parent / "fixtures/build_obligations.json"
        head = "1" * 40
        for row in json.loads(path.read_text().replace("@HEAD@", head)):
            with self.subTest(name=row["name"]):
                result = resolve_unsatisfied_obligations(row["testGate"], head)
                self.assertIsNone(result["cycleError"])
                self.assertEqual(sorted(obligation["suiteKey"] for obligation in result["obligations"]),
                                 sorted(row["open"]))


class BuildEvidence(support.GateFixture, unittest.TestCase):
    def test_untyped_failure_refuses_build_through_every_writer(self):
        support.seed_policy(self, taskFullPatterns=["^echo candidate"], allowCommands=[r"^pytest --bad-option$"])
        self.user_policy(heavyBuildPatterns=["^echo candidate"])
        self.ok(self.tg("record-full-failure", "--command", "pytest --bad-option", "--tier", "task-full",
                        "--exit-code", "2", "--duration-ms", "10"))
        original_pending = support.read_gate(self.host_wt)["pendingFailureDiagnosis"]
        for archived in (False, True):
            with self.subTest(archived=archived):
                pending = dict(original_pending)
                pending.pop("evidenceKind", None)
                original = pending["commandSummary"]
                evidence = self.tmp / "usage.txt"
                evidence.write_text("pytest: error: unrecognized arguments: --bad-option\n")
                if archived:
                    history = dict(pending, causeCategory="flaky-or-env", summary="Legacy failure",
                                   preventionHint="Retry", diagnosedAt=pending["failedAt"])
                    history.pop("commandSummary")
                    history.pop("diagnosisRequired")
                    support.seed_gate(self.host_wt, pendingFailureDiagnosis=None, failureHistory=[history])
                else:
                    support.seed_gate(self.host_wt, pendingFailureDiagnosis=pending)
                before = support.read_gate(self.host_wt)
                result = self.tg("record-failure-cause", "--category", "invocation-error",
                                 "--summary", "Fix rejected arguments", "--prevention", "Use accepted arguments",
                                 "--reclassify-legacy", "--evidence-file", str(evidence),
                                 "--original-command", original, "--corrected-command", "echo candidate")
                self.assertIn("CORRECTION_KIND_MISMATCH", result.stderr)
                self.assertEqual(support.read_gate(self.host_wt), before)
        self.check_untyped_managed_writer()

    def check_untyped_managed_writer(self):
        executable = self.tmp / "pytest"
        executable.write_text("#!/bin/sh\necho 'pytest: error: unrecognized arguments: --bad-option' >&2\nexit 2\n")
        executable.chmod(0o755)
        self.env["PATH"] = f"{self.tmp}:{support.os.environ['PATH']}"
        self.user_policy(heavyBuildPatterns=["^echo candidate"])
        support.seed_gate(self.host_wt, activeRun=None, pendingFailureDiagnosis=None, failureHistory=[])
        self.ok(self.override())
        result = self.tg("run", "--", "pytest", "--bad-option")
        self.assertEqual(result.returncode, 2, result.stderr)
        pending = support.read_gate(self.host_wt)["pendingFailureDiagnosis"]
        self.assertEqual(pending["actualTier"], "non-test")
        self.assertTrue(pending["preExecUsageRejected"])
        pending.pop("evidenceKind", None)
        support.seed_gate(self.host_wt, pendingFailureDiagnosis=pending)
        before = support.read_gate(self.host_wt)
        wrong = self.diagnose("invocation-error", "--corrected-command", "echo candidate")
        self.assertIn("CORRECTION_KIND_MISMATCH", wrong.stderr)
        self.assertEqual(support.read_gate(self.host_wt), before)
        self.ok(self.diagnose("invocation-error", "--corrected-command", "pytest tests/test_fixture.py"))

    def test_build_pass_is_no_test_evidence(self):
        self.xcode()
        self.git("commit", "--allow-empty", "-m", "Build candidate")
        self.converge()
        self.ok(self.unlock())
        self.ok(self.tg("run", "--", "xcodebuild", "archive"))
        gate = self.status()
        self.assertEqual(len(gate.get("buildRuns", [])), 1, "A passing archive must use build-only evidence")
        self.assertEqual(gate["verifiedFullRuns"], [])
        strict = self.cr("verify-final-gate", "--base", "main", "--require-verified")
        self.assertNotEqual(strict.returncode, 0)
        self.assertIn("no verified final-gate run", strict.stdout)
        self.ok(self.tg("run", "--", "xcodebuild", "test", "-only-testing:AppTests/testSmoke"))
        self.ok(self.cr("verify-final-gate", "--base", "main", "--require-verified"))

    def test_failed_archive_is_satisfied_by_its_own_later_pass(self):
        with self.subTest(case="archive retry"):
            self.check_archive_retry()
        with self.subTest(case="live reclassification"):
            fixture = BuildEvidence("test_failed_archive_is_satisfied_by_its_own_later_pass")
            fixture.setUp()
            try:
                fixture.check_live_reclassification()
            finally:
                fixture.doCleanups()

    def check_archive_retry(self):
        self.xcode()
        self.ok(self.unlock())
        self.env["XCODE_EXIT"] = "1"
        self.assertNotEqual(self.tg("run", "--", "xcodebuild", "archive").returncode, 0)
        self.assertEqual(self.status()["pendingFailureDiagnosis"].get("evidenceKind"), "build")
        self.ok(self.diagnose("flaky-or-env"))
        self.env.pop("XCODE_EXIT")
        self.ok(self.unlock())
        self.ok(self.tg("run", "--", "xcodebuild", "archive"))
        state = support.read_gate(self.host_wt)
        self.assertEqual(state["verifiedFullRuns"], [])
        self.assertEqual(resolve_unsatisfied_obligations(state, self.base_sha)["obligations"], [])

    def check_live_reclassification(self):
        self.xcode()
        runner = self.tmp / "fixture-runner"
        runner.write_text('#!/bin/sh\nexit "${RUNNER_EXIT:-0}"\n')
        runner.chmod(0o755)
        self.git("commit", "--allow-empty", "-m", "Configured runner candidate")
        self.user_policy(customRunners=[dict(name="fixture", commandPattern="^fixture-runner$",
                                            defaultWithoutFocus="task-full")])
        self.env["RUNNER_EXIT"] = "1"
        self.ok(self.unlock())
        failure = self.tg("run", "--", "fixture-runner")
        self.assertNotEqual(failure.returncode, 0)
        pending = self.status()["pendingFailureDiagnosis"]
        self.assertEqual(pending.get("evidenceKind"), "verification")
        self.ok(self.diagnose("flaky-or-env"))
        self.user_policy(heavyBuildPatterns=["^fixture-runner$"])
        self.env.pop("RUNNER_EXIT")
        self.ok(self.unlock())
        self.ok(self.tg("run", "--", "fixture-runner"))
        self.ok(self.tg("run", "--", "xcodebuild", "test", "-only-testing:AppTests/testSmoke"))
        gate = support.read_gate(self.host_wt)
        self.assertEqual([row["commandHash"] for row in gate["buildRuns"]], [pending["commandHash"]])
        head = self.git("rev-parse", "HEAD")
        obligations = resolve_unsatisfied_obligations(gate, head)["obligations"]
        self.assertEqual([row["suiteKey"] for row in obligations], [pending["commandHash"]])
        self.converge()
        strict = self.cr("verify-final-gate", "--base", "main", "--require-verified")
        self.assertNotEqual(strict.returncode, 0)
        self.assertIn("not been re-verified after diagnosis", strict.stdout)
        self.git("commit", "--allow-empty", "-m", "Replace the candidate")
        self.assertEqual(resolve_unsatisfied_obligations(gate, self.git("rev-parse", "HEAD"))["obligations"], [])
        self.converge()
        self.ok(self.unlock())
        self.ok(self.tg("run", "--", "xcodebuild", "test", "-only-testing:AppTests/testSmoke"))
        self.ok(self.cr("verify-final-gate", "--base", "main", "--require-verified"))

    def diagnose(self, category, *args):
        return self.tg("record-failure-cause", "--category", category, "--summary", "Fixture failure",
                       "--prevention", "Retry after correcting the fixture", *args)

    def test_correction_needs_the_same_kind(self):
        self.xcode()
        self.user_policy(taskFullPatterns=["^xcodebuild archive"])
        script = self.tmp / "xcodebuild"
        script.write_text("#!/bin/sh\necho 'xcodebuild: error: invalid option -bad' >&2\nexit 64\n")
        self.ok(self.unlock())
        failure = self.tg("run", "--", "xcodebuild", "test", "-only-testing:AppTests/testSmoke", "-bad")
        self.assertNotEqual(failure.returncode, 0)
        before = support.read_gate(self.host_wt)
        self.assertTrue(before["pendingFailureDiagnosis"].get("preExecUsageRejected"), failure.stderr)
        wrong = self.diagnose("invocation-error", "--corrected-command", "xcodebuild archive")
        self.assertIn("CORRECTION_KIND_MISMATCH", wrong.stderr)
        self.assertEqual(support.read_gate(self.host_wt), before)
        self.ok(self.diagnose("invocation-error", "--corrected-command",
                              "xcodebuild test -only-testing:AppTests/testSmoke"))
        self.ok(self.unlock())
        failure = self.tg("run", "--", "xcodebuild", "archive", "-bad")
        self.assertNotEqual(failure.returncode, 0)
        self.ok(self.diagnose("invocation-error", "--corrected-command", "xcodebuild archive"))

    def test_repo_wide_kinds_do_not_block_each_other(self):
        self.xcode()
        self.user_policy(repoWidePatterns=["^xcodebuild"], allowRepoWideInFinalGate=True)
        self.ok(self.unlock("--allow-repo-wide", "--target-command", "xcodebuild test"))
        self.ok(self.tg("run", "--", "xcodebuild", "test"))
        generic = self.unlock("--allow-repo-wide")
        self.assertIn("--target-command", generic.stderr)
        self.ok(self.unlock("--allow-repo-wide", "--target-command", "xcodebuild archive"))
        self.ok(self.tg("run", "--", "xcodebuild", "archive"))
        self.assertIn("ALREADY_VERIFIED_FOR_HEAD",
                      self.unlock("--allow-repo-wide", "--target-command", "xcodebuild archive").stderr)
        self.git("commit", "--allow-empty", "-m", "Reverse build and test order")
        self.ok(self.unlock("--allow-repo-wide", "--target-command", "xcodebuild archive"))
        self.ok(self.tg("run", "--", "xcodebuild", "archive"))
        self.ok(self.unlock("--allow-repo-wide", "--target-command", "xcodebuild test"))
        self.ok(self.tg("run", "--", "xcodebuild", "test"))

    def test_status_and_projection_show_builds(self):
        self.xcode()
        self.ok(self.unlock())
        self.ok(self.tg("run", "--", "xcodebuild", "archive"))
        gate = self.status()
        self.assertEqual(len(gate.get("buildRuns", [])), 1)
        result = support.existing.run_cmd(
            [support.sys.executable, "-B", support.ROOT / "scripts/t3-flow.py", "evidence"],
            self.host_wt, env=self.env,
        )
        projection = json.loads(self.ok(result))["testGate"]
        self.assertEqual(projection["buildRuns"], gate["buildRuns"])
        self.assertEqual(projection["cancelledRuns"], gate["cancelledRuns"])
