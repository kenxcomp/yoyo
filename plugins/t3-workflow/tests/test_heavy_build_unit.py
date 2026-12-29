"""Tables of the heavy-build recognition: Xcode arguments, wrappers, configuration names and the policy order."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from policy import build_evidence, heavy_build, invocation_error, test_gate
import stale_run_support as support


def policy(**lists):
    return dict(test_gate.DEFAULT_POLICY, **lists)


def decide(command, rules=None):
    """The decision about the last segment of a shell command."""
    _, raw, tokens, _, _ = test_gate.expand_commands(command, os.getcwd())[-1]
    return test_gate.decide_segment(raw, tokens, rules or policy())


class Recognition(unittest.TestCase):
    def assert_tiers(self, table):
        for command, tier, kind in table:
            with self.subTest(command=command):
                decision = decide(command)
                self.assertEqual((decision.tier, decision.evidence_kind), (tier, kind))

    def test_actions_and_options(self):
        self.assert_tiers([(command, "task-full", "build") for command in (
            "xcodebuild archive",
            "xcodebuild ARCHIVE -scheme App",
            "xcodebuild -scheme App -destination 'generic/platform=iOS' -archivePath out/App archive",
            "xcodebuild clean archive",
            "xcodebuild archive -configuration Debug",
            "xcodebuild -exportArchive -archivePath App.xcarchive -exportPath out -exportOptionsPlist e.plist",
            "xcodebuild -ExportArchive -archivePath App.xcarchive",
            "xcodebuild -scheme App -configuration Release",
            "xcodebuild -configuration Release build",
            "xcodebuild -CONFIGURATION release build-for-testing",
            "xcodebuild -configuration=Release analyze",
            "xcodebuild docbuild CONFIGURATION=Release",
            "xcodebuild install -configuration Release",
            "xcodebuild clean build -configuration Release",
            "xcodebuild -configuration Debug -configuration Release build",
            "xcodebuild -configuration Debug CONFIGURATION=Release build",
            "xcodebuild -sdk -configuration Release build",
            "xcodebuild -scheme -list -configuration Release",
            "xcodebuild -resolvePackageDependencies archive",
        )])

    def test_commands_that_stay_free(self):
        self.assert_tiers([(command, "non-test", "verification") for command in (
            "xcodebuild",
            "xcodebuild build",
            "xcodebuild -configuration Debug build-for-testing",
            "xcodebuild analyze", "xcodebuild docbuild", "xcodebuild install",
            "xcodebuild -scheme archive build",
            "xcodebuild -scheme Release -target 'App Release' build",
            "xcodebuild -derivedDataPath archive build",
            "xcodebuild -archivePath build/Release/archive build",
            "xcodebuild -xcconfig Release.xcconfig build",
            "xcodebuild -testPlan archive build-for-testing",
            "xcodebuild clean -configuration Release",
            "xcodebuild installsrc -configuration Release",
            "xcodebuild -configuration Release -showBuildSettings",
            "xcodebuild archive -help",
            "xcodebuild -list -configuration Release",
            "xcodebuild -resolvePackageDependencies -configuration Release",
            "xcodebuild -dry-run -configuration Release build",
            "xcodebuild -create-xcframework -framework Release/App.framework -output archive",
            "xcrun --find xcodebuild",
            "CONFIGURATION=Release xcodebuild build",
            "swift build", "swift build -c release", "cargo build --release", "echo xcodebuild archive",
        )])

    def test_release_tests_keep_test_evidence(self):
        self.assert_tiers([
            ("xcodebuild test -configuration Release -only-testing:App/Case", "task-full", "verification"),
            ("xcodebuild test-without-building -configuration Release -only-testing:A/B", "task-full", "verification"),
            ("xcodebuild test -configuration Release", "repo-wide", "verification"),
            ("xcodebuild TEST -configuration Release", "repo-wide", "verification"),
            ("xcodebuild test archive -only-testing:App/Case", "task-full", "verification"),
            ("xcodebuild test -only-testing:App/Case", "focused", "verification"),
        ])

    def test_option_values_and_wrappers_keep_kind_and_scope(self):
        """C1: one reading of the Xcode words decides about the evidence and about the scope of a test."""
        self.assert_tiers([(command, "task-full", "build") for command in (
            "xcodebuild archive -scheme test",
            "xcodebuild archive -archivePath test",
            "xcodebuild build -configuration Release -scheme test-without-building",
            "xcrun --sdk macosx xcodebuild archive -scheme test",
        )])
        self.assert_tiers([
            ("xcodebuild archive test", "repo-wide", "verification"),
            ("xcrun xcodebuild test -configuration Release", "repo-wide", "verification"),
            ("xcrun --sdk macosx xcodebuild test -configuration Release", "repo-wide", "verification"),
            ("xcrun --sdk macosx xcodebuild test -configuration Release -only-testing App/Case", "task-full",
             "verification"),
            ("xcodebuild test -configuration Release -scheme -only-testing:App/Case", "repo-wide", "verification"),
            # Without a heavy reason, the result is the one from before this feature.
            ("xcodebuild build -scheme test", "repo-wide", "verification"),
            ("xcrun --sdk macosx xcodebuild test", "non-test", "verification"),
        ])
        archive = "xcodebuild archive -scheme test"
        for lists, tier, kind in (
            ({"allowCommands": ["archive"]}, "non-test", "build"),
            ({"repoWidePatterns": ["archive"]}, "repo-wide", "build"),
            ({"focusedPatterns": ["archive"]}, "task-full", "build"),
            ({"heavyBuildPatterns": ["archive"]}, "task-full", "build"),
            ({"customRunners": [{"name": "app", "commandPattern": "^xcodebuild"}]}, "repo-wide", "verification"),
        ):
            with self.subTest(lists=lists):
                decision = decide(archive, policy(**lists))
                self.assertEqual((decision.tier, decision.evidence_kind), (tier, kind))

    ENUMERATION = "xcodebuild -scheme App -configuration Release -destination platform=macOS test -enumerate-tests"
    PACKAGING = "xcodebuild -create-xcframework -archive test -framework Foo.framework -output Foo.xcframework"

    def test_modes_that_run_no_test(self):
        """C1: a test action is no proof of a test when a mode replaces the actions, and a path is no action."""
        rules = policy(heavyBuildPatterns=["^xcodebuild"])
        for command in (
            self.ENUMERATION,
            "xcodebuild test-without-building -configuration Release -Enumerate-Tests -only-testing:App/Case",
            self.PACKAGING,
            "xcodebuild -create-xcframework -output Foo.xcframework test",
            "xcodebuild -exportArchive -archivePath App.xcarchive test",
            *(f"xcodebuild {mode} test" for mode in ("-exportLocalizations", "-resolvePackageDependencies",
                                                     "-runFirstLaunch", "-downloadAllPlatforms")),
        ):
            with self.subTest(command=command):
                decision = decide(command, rules)
                self.assertEqual((decision.tier, decision.evidence_kind), ("task-full", "build"))
        self.assertEqual(decide(self.ENUMERATION)[4:], ("xcode", "build"))
        self.assertEqual(decide("xcodebuild test -scheme -enumerate-tests", rules)[4:],
                         ("heavy-pattern", "verification"))
        # Without a heavy reason, the result is the one from before this feature.
        for command in ("xcodebuild test -enumerate-tests", self.PACKAGING):
            with self.subTest(command=command):
                self.assertEqual(decide(command)[4:], (None, "verification"))

    def test_wrappers_and_compound_forms(self):
        for command in (
            "/usr/bin/xcodebuild archive",
            "env DEVELOPER_DIR=/x xcodebuild archive",
            "env -S 'xcodebuild archive'",
            "xcrun xcodebuild archive",
            "xcrun --sdk iphoneos xcodebuild archive",
            "xcrun -sdk iphoneos --log xcodebuild archive",
            "timeout -k 5 600 xcodebuild archive",
            "gtimeout 600 nice -n 5 xcodebuild archive",
            "caffeinate -i time nohup xcodebuild archive",
            "arch -arm64 xcodebuild archive",
            "cd app && xcodebuild archive",
            "bash -c 'xcodebuild archive'",
            "if true; then xcodebuild archive",
            "xcodebuild archive > build.log 2>&1",
            "echo \"$(xcodebuild archive)\"",
        ):
            with self.subTest(command=command):
                segments = test_gate.expand_commands(command, os.getcwd())
                tiers = [test_gate.decide_segment(raw, tokens, policy()).tier for _, raw, tokens, _, _ in segments]
                self.assertIn("task-full", tiers)

    def test_configuration_names(self):
        table = {name: True for name in (
            "Release", "release", "RELEASE", "Release-Prod", "Release_AdHoc", "App Release", "App.Release",
            "'Release'")}
        table.update({name: False for name in (
            "Debug", "Prerelease", "ReleaseCandidate", "AppStore", "Distribution", "Production", "Profile", "Beta",
            "Staging", "Released", "")})
        for name, expected in table.items():
            with self.subTest(name=name):
                self.assertEqual(heavy_build.is_release(name), expected)


class PolicyOrder(unittest.TestCase):
    def test_reason_order(self):
        both = policy(heavyBuildPatterns=["archive"], releaseBuildPatterns=["archive"])
        self.assertEqual(decide("xcodebuild archive", both).heavy_reason, "release-pattern")
        heavy = policy(heavyBuildPatterns=["archive"])
        self.assertEqual(decide("xcodebuild archive", heavy).heavy_reason, "heavy-pattern")
        self.assertEqual(decide("xcodebuild archive").heavy_reason, "xcode")

    def test_floor_and_kind(self):
        heavy = {"heavyBuildPatterns": ["package"]}
        runner = {"name": "app", "commandPattern": r"package-app", "defaultWithoutFocus": "focused"}
        table = (
            ("make package", {}, "task-full", "build"),
            ("make package", {"focusedPatterns": ["package"]}, "task-full", "build"),
            ("make package", {"repoWidePatterns": ["package"]}, "repo-wide", "build"),
            ("make package", {"allowCommands": ["package"]}, "non-test", "build"),
            ("./package-app", {"customRunners": [runner]}, "task-full", "verification"),
            ("./package-app", {"customRunners": [runner], "allowCommands": ["package"]}, "non-test", "verification"),
            ("bash package-latest.sh", {}, "task-full", "build"),
            ("make package test", {}, "repo-wide", "verification"),
            ("python3 -B x/t3-test-gate.py run -- make package", {}, "non-test", "verification"),
            ("python3 -B other.py t3-test-gate.py package", {}, "task-full", "build"),
        )
        for command, lists, tier, kind in table:
            with self.subTest(command=command, lists=lists):
                decision = decide(command, policy(**heavy, **lists))
                self.assertEqual((decision.tier, decision.evidence_kind), (tier, kind))

    def test_layers_append_in_their_order(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp, "repo")
            root.mkdir()
            layer = lambda name: {"heavyBuildPatterns": [name], "releaseBuildPatterns": [name + "-release"]}
            user = Path(temp, "user.json")
            user.write_text(json.dumps({"v": 1, "default": layer("default"), "projects": {"repo": layer("override")}}))
            (root / ".t3-test-policy.json").write_text(json.dumps({"v": 1, **layer("project")}))
            with mock.patch.dict(os.environ, {"T3_TEST_POLICY_CONFIG": str(user)}):
                merged, _ = test_gate.load_policy(root)
        self.assertEqual(merged["heavyBuildPatterns"], ["default", "project", "override"])
        self.assertEqual(merged["releaseBuildPatterns"], ["default-release", "project-release", "override-release"])

    def test_schema_has_the_keys_and_limits_of_the_loader(self):
        schema = json.loads((ROOT / "references/test-policy.schema.json").read_text())["properties"]
        self.assertEqual(set(schema), set(test_gate.DEFAULT_POLICY))
        for key in test_gate.PATTERN_LISTS:
            with self.subTest(key=key):
                self.assertEqual(schema[key], schema["focusedPatterns"])
                for value in ("x", [""], ["x" * 513], ["("], ["x"] * 65, [1]):
                    with self.assertRaises(ValueError):
                        test_gate.validate_policy({"v": 1, key: value})
                test_gate.validate_policy({"v": 1, key: ["x" * 512] * 64})


class Evidence(unittest.TestCase):
    HEAD = "a" * 40

    def record(self, revision, kind=None, **more):
        extra = {"evidenceKind": kind} if kind else {}
        return {"headSha": self.HEAD, "tier": "task-full", "commandHash": "suite", "gateRevision": revision,
                "recordedAt": "2026-01-01T00:00:00Z", "failedAt": "2026-01-01T00:00:00Z", **extra, **more}

    def open(self, failures, builds=(), verified=()):
        gate = {"failureHistory": failures, "buildRuns": list(builds), "verifiedFullRuns": list(verified)}
        return [row["evidenceKind"] for row in
                invocation_error.resolve_unsatisfied_obligations(gate, self.HEAD)["obligations"]]

    def test_which_pass_satisfies_which_failure(self):
        passed = [self.record(5)]
        self.assertEqual(self.open([self.record(1, "build")], builds=passed), [])
        self.assertEqual(self.open([self.record(1, "build")], verified=passed), [])
        for kind in ("verification", None):
            with self.subTest(kind=kind):
                self.assertEqual(self.open([self.record(1, kind)], builds=passed), ["verification"])
                self.assertEqual(self.open([self.record(1, kind)], verified=passed), [])

    def test_kinds_of_one_suite_are_settled_apart(self):
        failures = [self.record(1, "verification"), self.record(3, "build")]
        self.assertEqual(self.open(failures, builds=[self.record(4)], verified=[self.record(2)]), [])
        self.assertEqual(self.open(failures, verified=[self.record(2)]), ["build"])
        self.assertEqual(self.open(failures, builds=[self.record(4)]), ["verification"])

    def test_deduplication_keeps_the_kinds_apart(self):
        wide = self.record(2, tier="repo-wide")
        gate = {"verifiedFullRuns": [wide], "buildRuns": [self.record(3, commandHash="build", tier="repo-wide")]}
        find = lambda key, kind: test_gate._already_verified(gate, self.HEAD, "repo-wide", key, evidence_kind=kind)
        self.assertEqual(find("other test", build_evidence.VERIFICATION), wide)
        self.assertIsNone(find("other build", build_evidence.BUILD))
        self.assertEqual(find("build", build_evidence.BUILD)["gateRevision"], 3)
        self.assertIsNone(test_gate._already_verified(dict(gate, verifiedFullRuns=[]), self.HEAD, "repo-wide", "test"))


class LeadingDirectory(support.GateFixture, unittest.TestCase):
    """C2: every consumer matches the policy patterns against the text that admission has matched."""

    BUILD = "cd . && MODE=production cargo build --release"

    def setUp(self):
        super().setUp()
        self.xcode()
        cargo = self.tmp / "cargo"
        cargo.write_text("#!/bin/sh\nexit 0\n")
        cargo.chmod(0o755)
        self.user_policy(releaseBuildPatterns=["^MODE=production cargo build --release$"], allowRepoWideInFinalGate=True)

    def test_run_stores_build_evidence(self):
        self.ok(self.override())
        checked = json.loads(self.ok(self.tg("check", "--json", "--command", self.BUILD)))
        self.assertEqual((checked["tier"], checked["evidenceKind"]), ("task-full", "build"))
        self.ok(self.tg("run", "--command", self.BUILD))
        gate = support.read_gate(self.host_wt)
        self.assertEqual(gate["verifiedFullRuns"], [])
        self.assertEqual([(row["commandSummary"], row["commandHash"], row["reason"]) for row in gate["buildRuns"]],
                         [(self.BUILD, checked["suiteKey"], "release-pattern")])

    def test_enumeration_stores_build_evidence(self):
        """C1: a command that only lists the tests cannot satisfy the strict gate."""
        self.ok(self.override("--allow-repo-wide"))
        self.ok(self.tg("run", "--command", Recognition.ENUMERATION))
        self.assertIn("-enumerate-tests", self.xcode_log.read_text())
        gate = support.read_gate(self.host_wt)
        self.assertEqual(gate["verifiedFullRuns"], [])
        self.assertEqual([(row["commandSummary"], row["reason"]) for row in gate["buildRuns"]],
                         [(Recognition.ENUMERATION, "xcode")])

    def test_targeted_unlock_is_for_a_build(self):
        self.ok(self.unlock("--allow-repo-wide"))
        self.ok(self.tg("run", "--", "xcodebuild", "test"))
        self.ok(self.unlock("--allow-repo-wide", "--target-command", self.BUILD))

    def test_recorded_failure_is_a_build(self):
        self.ok(self.tg("record-full-failure", "--command", self.BUILD, "--tier", "task-full", "--exit-code", "1",
                        "--duration-ms", "10"))
        pending = support.read_gate(self.host_wt)["pendingFailureDiagnosis"]
        self.assertEqual((pending["evidenceKind"], pending["commandSummary"]), ("build", self.BUILD))

    def test_correction_of_a_build(self):
        (self.tmp / "xcodebuild").write_text("#!/bin/sh\necho 'xcodebuild: error: invalid option -bad' >&2\nexit 64\n")
        self.ok(self.unlock())
        self.assertEqual(self.tg("run", "--", "xcodebuild", "archive", "-bad").returncode, 64)
        self.ok(self.tg("record-failure-cause", "--category", "invocation-error", "--summary", "Rejected option",
                        "--prevention", "Use known options", "--corrected-command", self.BUILD))


if __name__ == "__main__":
    unittest.main()
