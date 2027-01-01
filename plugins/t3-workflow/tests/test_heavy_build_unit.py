"""Tables of the heavy-build recognition: Xcode arguments, wrappers, configuration names and the policy order."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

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

    # Every wrapper option that is read, in front of the command that it runs.
    WRAPPED = ("xcrun -- ", "xcrun --sdk macosx -- ", "xcrun --log -- ", "command -- ", "command -p ", "command -p -- ",
               "command -pp ", "nohup -- ", "exec -- ", "exec -a x ", "exec -ax ", "exec -cl ", "exec -c -la x -- ",
               "setsid -f -w ", "setsid -cfw -- ", "setsid --ctty --fork --wait ", "command -p nohup -- xcrun -- ",
               "env A=1 command -- ",
               # The value of an option is not the command either.
               "/usr/bin/time -o timings ", "time -ao timings ", "time -f %e -v ", "time --output timings --format=%e ",
               "time -p -- ", "timeout --signal TERM --kill-after 5 9 ", "gtimeout -vk 5 -s TERM 9 ", "timeout -k5 -- 9 ",
               "nice --adjustment 5 ", "nice -n -5 ", "nice -5 ", "caffeinate -dit 5 -w 1 ", "stdbuf --output L -e 0 ",
               "stdbuf --input 0 --error=0 ", "arch -arch arm64 -d A -e B=1 -x86_64 ", "env -P /bin ", "env -iu A ",
               "env --argv0 x -a y ", "env -vC / ")
    LOOKUPS = ("command -v xcodebuild archive", "command -V xcodebuild archive", "command -pv pytest",
               "command -p -v pytest", "command -vp -- pytest", "env A=1 command -v pytest",
               "xcrun --find xcodebuild archive", "xcrun -f xcodebuild archive", "xcrun --sdk macosx --find xcodebuild",
               "xcrun --show-sdk-path", "xcrun --show-sdk-version archive")

    def test_wrapper_options_do_not_hide_the_command(self):
        """C1: an option of a wrapper is not the command."""
        for prefix in self.WRAPPED:
            self.assert_tiers([
                (prefix + "xcodebuild archive", "task-full", "build"),
                (prefix + "xcodebuild test -configuration Release", "repo-wide", "verification"),
            ])
            if "--sdk" in prefix or "--log" in prefix:
                continue  # The suite identity keeps these options, so a plain test behind them is read as before.
            with self.subTest(prefix=prefix):
                plain, wrapped = (test_gate.expand_commands(text, os.getcwd())[-1]
                                  for text in ("pytest", prefix + "pytest"))
                self.assertEqual(wrapped[2], plain[2])
                self.assertEqual(decide(prefix + "pytest")[:2], ("repo-wide", decide("pytest").framework))

    def test_lookups_run_nothing(self):
        """C1: a lookup stays free. It keeps its wrapper, so that nobody takes its operand for the command."""
        for command in self.LOOKUPS:
            with self.subTest(command=command):
                self.assertEqual((decide(command).tier, decide(command).heavy_reason), ("non-test", None))
        for command in self.LOOKUPS[:5]:
            with self.subTest(command=command):
                words = command.split()
                self.assertEqual(invocation_error.peel_command_wrappers(words)[2:], (words, False))

    def test_words_of_a_suite_stay(self):
        """C1: control. The identity of a suite is made of these words, so they are the ones from before."""
        for command, words in (
            ("command pytest -v", "pytest -v"), ("nohup pytest -p x", "pytest -p x"), ("exec pytest -a", "pytest -a"),
            ("setsid pytest -c x", "pytest -c x"), ("xcrun swift test", "swift test"), ("time -p pytest", "pytest"),
            ("xcrun --sdk macosx swift test", "--sdk macosx swift test"), ("xcrun --find swift", "--find swift"),
            ("command nohup A=1 pytest -- -v", "pytest -- -v"), ("nohup --help", "--help"),
            ("exec -z pytest", "-z pytest"), ("time --bogus pytest", "--bogus pytest"), ("nice -x pytest", "-x pytest"),
            ("timeout --bogus 9 pytest", "--bogus 9 pytest"), ("stdbuf -L pytest", "-L pytest"),
        ):
            with self.subTest(command=command):
                self.assertEqual(invocation_error.peel_command_wrappers(command.split())[2], words.split())

    def test_environment_of_arch_belongs_to_the_suite(self):
        read = lambda text: invocation_error.peel_command_wrappers(text.split())[1:3]
        self.assertEqual(read("arch -e A=1 -d B pytest"), read("env A=1 -u B pytest"))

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

    def test_policy_build_behind_xcrun_options_stays_a_test(self):
        """C2: the kind and the scope come from the executable, also when the suite identity keeps the options."""
        test = "swift test --configuration release"
        for lists in ({"releaseBuildPatterns": ["^swift test"]}, {"heavyBuildPatterns": ["^swift test"]}):
            for prefix in ("", "xcrun ", "xcrun --sdk macosx ", "xcrun -sdk macosx --log -- ", "time -o x xcrun --sdk macosx "):
                with self.subTest(lists=lists, prefix=prefix):
                    decision = decide(prefix + test, policy(**lists))
                    self.assertEqual((decision.tier, decision.evidence_kind), ("repo-wide", "verification"))

    def test_name_of_a_log_changes_no_kind(self):
        """C5: the older lists match it as before, but a log makes neither a build nor a test."""
        runner = {"name": "app", "commandPattern": "app", "defaultWithoutFocus": "repo-wide"}
        decision = decide("xcodebuild archive > app.log", policy(customRunners=[runner]))
        self.assertEqual((decision.tier, decision.framework, decision.evidence_kind), ("repo-wide", "custom:app", "build"))
        self.assertIsNone(decide("make x > app.log", policy(releaseBuildPatterns=["app"])).heavy_reason)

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
        for key in test_gate.TIMEOUT_KEYS:
            with self.subTest(key=key):
                self.assertEqual((schema[key]["type"], schema[key]["minimum"], schema[key]["maximum"]), ("integer", 0, 86400))
                for value in (-1, 86401, 1.0, True, "5", None):
                    with self.assertRaises(ValueError):
                        test_gate.validate_policy({"v": 1, key: value})
                for value in (0, 86400):
                    test_gate.validate_policy({"v": 1, key: value})


class RunLimits(unittest.TestCase):
    """Where the timeouts of `run` come from."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.user = Path(folder.name, "repo").resolve(), Path(folder.name, "user.json")
        self.root.mkdir()
        environ = {key: value for key, value in os.environ.items()
                   if not key.startswith("GIT_") and not key.startswith("T3_TEST_GATE_")}
        patched = mock.patch.dict(os.environ, dict(environ, T3_TEST_POLICY_CONFIG=str(self.user)), clear=True)
        patched.start()
        self.addCleanup(patched.stop)
        self.git("init", "-q", "-b", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "start")

    def git(self, *args):
        options = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
        return subprocess.run(["git", *options, *args], cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()

    def project(self, **fields):
        (self.root / ".t3-test-policy.json").write_text(json.dumps({"v": 1, **fields}))

    def test_order_of_the_layers(self):
        limits = lambda **flags: tuple(test_gate.resolve_run_limits(self.root, None, **flags))
        self.assertEqual(limits(), (600, 1800, "default", "default"))
        self.user.write_text(json.dumps({"v": 1, "default": {"quietTimeoutSeconds": 1, "wallTimeoutSeconds": 2}}))
        self.assertEqual(limits(), (1, 2, "user-default", "user-default"))
        self.project(quietTimeoutSeconds=3)
        self.assertEqual(limits(), (3, 2, "repository", "user-default"))
        self.user.write_text(json.dumps({"v": 1, "projects": {"repo": {"wallTimeoutSeconds": 0}}}))
        self.assertEqual(limits(), (3, 0, "repository", "user-project"))
        with mock.patch.dict(os.environ, T3_TEST_GATE_WALL_TIMEOUT="7"):
            self.assertEqual(limits(quiet="5"), (5, 7, "cli", "env"))
        below = self.root / "below"
        below.mkdir()
        self.assertEqual(test_gate.resolve_run_limits(below, None).quiet, 3)

    def test_governed_run_reads_the_pinned_policy(self):
        self.project(quietTimeoutSeconds=3)
        self.git("add", "."), self.git("commit", "-qm", "base")
        base_sha = self.git("rev-parse", "HEAD")
        self.project(quietTimeoutSeconds=99999)
        ctx = dict(info=dict(worktreeRoot=self.root), projectId="repo", state=dict(taskMeta=dict(expectedBaseSha=base_sha)))
        self.assertEqual(test_gate.resolve_run_limits(self.root, ctx).quiet, 3)
        with self.assertRaisesRegex(ValueError, "TIMEOUT_CONFIG_INVALID: quietTimeoutSeconds in "):
            test_gate.resolve_run_limits(self.root, None, quiet="5")

    def test_only_an_invalid_timeout_stops_the_run(self):
        """Another mistake drops its layer as before, with the timeouts of that layer."""
        self.project(quietTimeoutSeconds=3, maxFocusedTargets="many")
        self.assertEqual(test_gate.resolve_run_limits(self.root, None).quiet_source, "default")
        self.project(quietTimeoutSeconds="3", maxFocusedTargets="many")
        with self.assertRaisesRegex(ValueError, "TIMEOUT_CONFIG_INVALID"):
            test_gate.resolve_run_limits(self.root, None)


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

    def test_obligation_that_allows_a_repetition(self):
        """C10: only an obligation that a pass of this kind can settle is a reason to repeat a passed command."""
        build, test = build_evidence.BUILD, build_evidence.VERIFICATION
        wide = lambda revision, kind=None: self.record(revision, kind, tier="repo-wide")
        for failed, kind, is_repeated in ((test, build, False), (None, build, False), (build, build, True),
                                          (test, test, True), (build, test, True)):
            gate = {"failureHistory": [wide(5, failed)], "buildRuns": [wide(3)], "verifiedFullRuns": [wide(3)]}
            for name, keys in (("claim", dict(suite_key="suite")),
                               ("unlock", dict(target_command_suite_key="suite", target_command_tier="repo-wide"))):
                with self.subTest(failed=failed, kind=kind, at=name):
                    found = test_gate._already_verified(gate, self.HEAD, "repo-wide", evidence_kind=kind, **keys)
                    self.assertEqual(found is None, is_repeated)
        self.assertEqual([build_evidence.satisfies(*kinds) for kinds in
                          ((test, test), (test, build), (build, build), (build, test))], [True, True, True, False])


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


class WrappedCommands(support.GateFixture, unittest.TestCase):
    """C1, C2: the hook, `check` and `run` see the command behind its wrappers and in front of a redirection."""

    def setUp(self):
        super().setUp()
        self.xcode()

    def check(self, command):
        return json.loads(self.tg("check", "--json", "--command", command).stdout)

    def assert_deferred(self, command):
        """The message of the hook, which stops the command."""
        request = json.dumps(dict(tool_name="Bash", tool_input={"command": command}, cwd=str(self.host_wt)))
        answer = json.loads(self.ok(self.tg("hook", "--harness", "claude", input_text=request))).get("hookSpecificOutput", {})
        self.assertEqual(answer.get("permissionDecision"), "deny")
        self.assertEqual(self.check(command)["code"], "TASK_FULL_FORBIDDEN_IN_STAGE")
        return answer["permissionDecisionReason"]

    def test_archive_waits_for_the_final_gate(self):
        for prefix in ("xcrun -- ", "command -- ", "command -p ", "nohup -- ", "exec -a x ", "/usr/bin/time -o timings "):
            with self.subTest(prefix=prefix):
                self.assert_deferred(prefix + "xcodebuild archive")

    def test_attached_redirection_hides_nothing(self):
        """C1: the shell takes `>b.log` out of the word."""
        for command in ("xcodebuild archive>b.log", "xcodebuild build -configuration Release>b.log"):
            with self.subTest(command=command):
                self.assert_deferred(command)

    def test_shell_behind_xcrun_options(self):
        """C2: the hook reads the text of that shell, and a managed run starts no shell."""
        command = "xcrun --sdk macosx sh -c 'xcodebuild archive'"
        self.assert_deferred(command)
        self.ok(self.override())
        run = self.tg("run", "--command", command)
        self.assertEqual(run.returncode, 42)
        self.assertIn("UNSAFE_FINAL_GATE_SHELL: invoking shell 'sh'", run.stderr)
        self.assertFalse(self.xcode_log.exists())

    def test_printed_command_runs_the_blocked_one(self):
        """C4: copied into a shell, the line of the refusal starts the same command."""
        (self.host_wt / "app").mkdir()
        path = "out/" + "a" * 190
        command = (f"cd app && if true; then xcodebuild archive \\\n  -scheme 'A  B' \\\n  -archivePath {path} >log 2>&1; fi")
        printed = re.search(r"then (python3 [^;]*? run .*?)\. For one build", self.assert_deferred(command))[1]
        key = self.check(command)["suiteKey"]
        self.ok(self.unlock())
        self.ok(support.existing.run_cmd(["bash", "-c", printed], self.host_wt, env=self.env))
        self.assertEqual(self.xcode_log.read_text().splitlines(), ["archive", "-scheme", "A  B", "-archivePath", path])
        self.assertEqual(support.read_gate(self.host_wt)["buildRuns"][-1]["commandHash"], key)

    def test_run_starts_the_command_behind_the_options(self):
        command = "command -- xcodebuild archive"
        self.ok(self.override())
        self.ok(self.tg("run", "--command", command))
        self.assertEqual(support.read_gate(self.host_wt)["buildRuns"][-1]["commandSummary"], command)
        self.assertEqual(self.xcode_log.read_text().split(), ["archive"])

    def test_run_refuses_the_search_path_of_command_p(self):
        """The shell finds the system program, the launcher finds the first one on PATH, here the fake."""
        self.ok(self.override())
        before = support.read_gate(self.host_wt)
        for command in ("command -p xcodebuild archive", "command -p -- xcodebuild archive",
                        "A=1 command -- command -p xcodebuild archive"):
            with self.subTest(command=command):
                run = self.tg("run", "--command", command)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("'command -p' searches another PATH", run.stdout + run.stderr)
                self.assertFalse(self.xcode_log.exists())
                self.assertEqual(support.read_gate(self.host_wt), before)

    def test_run_refuses_a_redirection_on_the_leading_cd(self):
        """C6: a shell stops at a `cd` whose log it cannot open."""
        (self.host_wt / "app").mkdir()
        self.ok(self.override())
        before = support.read_gate(self.host_wt)
        for redirection in (">missing/cd.log", "2>/dev/null", "> >(tee cd.log)"):
            with self.subTest(redirection=redirection):
                run = self.tg("run", "--command", f"cd app {redirection} && xcodebuild archive")
                self.assertEqual(run.returncode, 42)
                self.assertIn("UNSAFE_FINAL_GATE_SHELL: shell redirections require a shell", run.stderr)
                self.assertFalse(self.xcode_log.exists())
                self.assertEqual(support.read_gate(self.host_wt), before)
        self.ok(self.tg("run", "--command", "cd app && xcodebuild archive"))
        self.assertEqual(self.xcode_log.read_text().split(), ["archive"])

    def test_run_uses_the_matches_of_the_hook(self):
        """C2, C5: a pattern for the arguments of a wrapper, and one for the text as it was written."""
        self.user_policy(repoWidePatterns=["^--sdk macosx xcodebuild archive$"], customRunners=[
            {"name": "app", "commandPattern": "^CI=1  xcodebuild archive$", "defaultWithoutFocus": "task-full"}])
        self.ok(self.override())
        wrapped = "xcrun --sdk macosx xcodebuild archive"
        self.assertEqual(self.check(wrapped)["code"], "REPO_WIDE_FORBIDDEN_EVEN_IN_FINAL_GATE")
        self.assertEqual(self.tg("run", "--command", wrapped).returncode, 42)
        self.ok(self.tg("run", "--command", "CI=1  xcodebuild archive"))
        gate = support.read_gate(self.host_wt)
        self.assertEqual((len(gate["verifiedFullRuns"]), gate.get("buildRuns", [])), (1, []))

    def test_flag_of_a_runner_in_front_of_the_executable_needs_repo_wide(self):
        """C2: the managed run asks for the same tier as the hook."""
        self.user_policy(customRunners=[{"name": "app", "commandPattern": "xcodebuild archive",
                                         "repoWideFlags": ["--toolchain"], "defaultWithoutFocus": "task-full"}])
        self.ok(self.override())
        for options in ("--sdk macosx --toolchain swift", "--toolchain swift"):
            with self.subTest(options=options):
                command = f"xcrun {options} xcodebuild archive"
                self.assertEqual(self.check(command)["code"], "REPO_WIDE_FORBIDDEN_EVEN_IN_FINAL_GATE")
                self.assertEqual((self.tg("run", "--command", command).returncode, self.xcode_log.exists()), (42, False))

    def test_release_test_needs_repo_wide(self):
        command = "command -- xcodebuild test -configuration Release"
        self.ok(self.override())
        checked = self.check(command)
        self.assertEqual((checked["code"], checked["tier"], checked["evidenceKind"]),
                         ("REPO_WIDE_FORBIDDEN_EVEN_IN_FINAL_GATE", "repo-wide", "verification"))
        self.assertEqual(self.tg("run", "--command", command).returncode, 42)
        self.assertFalse(self.xcode_log.exists())
        self.ok(self.override("--allow-repo-wide"))
        self.ok(self.tg("run", "--command", command))
        self.assertEqual(len(support.read_gate(self.host_wt)["verifiedFullRuns"]), 1)


class ReadingKeys(unittest.TestCase):
    """Hook, `check`, a recorded failure and the managed run read the same suite key, tier and kind from a text."""

    COMMANDS = (
        "xcodebuild archive", "pytest", "pytest tests/test_a.py -k 'one or two'", "MODE=a B= xcodebuild archive",
        "env -u SDKROOT xcodebuild archive", "env -i xcodebuild archive", "env -i PATH=/bin pytest",
        "env -S 'MODE=a xcodebuild archive'", "env -C app xcodebuild archive", "env --chdir=app pytest",
        "cd app && xcodebuild archive", "cd app && env -C sub MODE=a pytest", "cd app && make -C sub test",
        "timeout -k 5 600 xcodebuild archive", "nohup xcodebuild archive", "nohup -- pytest", "nice -n 5 pytest",
        "xcrun xcodebuild archive", "xcrun --sdk macosx xcodebuild archive", "xcrun --sdk macosx swift test",
        "command -- xcodebuild archive", "A=1 command env B=2 xcodebuild archive",
        "xcodebuild archive -scheme 'My App' -archivePath \"out/My App\"", "xcodebuild test -scheme 'a && b | c'",
        "cd app && MODE=production cargo build --release", "make bundle", "echo no-test",
        "xcodebuild test", "xcodebuild test -configuration Release", "xcodebuild build",
        "make -C app test", "git -C app status", "pytest -k '>3'", "make test ARGS='{\"a\": 1}'", "pytest done",
        "echo a\\>b",
        # C1: a quoted or escaped bracket is an argument, and digits in a word are no file descriptor.
        "pytest -k 'a>b' tests/test_a.py", "pytest -k \\>3", 'pytest "<x>" 2', "pytest '2>&1'", "xcodebuild archive2",
        "pytest tests/a\xa0b", "xcodebuild archive \\\n  -scheme \"A \\\nB\"",
        # C2: the options of wrappers, and a test behind the xcrun options that is heavy by a pattern.
        "/usr/bin/time -o timings xcodebuild archive", "time --format %e -a pytest", "nice --adjustment 5 pytest",
        "timeout --signal TERM 9 xcodebuild archive", "stdbuf --output L make bundle", "env -iu A pytest",
        "arch -arch arm64 -d A -e B=1 xcodebuild archive", "caffeinate -it 5 xcodebuild archive",
        "xcrun --sdk macosx swift test --configuration release", "swift test --configuration release",
        # C3: the key has the start directory.
        "make -C app bundle", "cd app && make -C app bundle", "env -C app make -C app bundle", "make -C /tmp bundle",
        # C2: the options that choose the program.
        "env -P /opt/a/bin xcodebuild archive", "env -iP /opt/a/bin pytest", "env -P /opt/a/bin -i pytest",
        "arch -arch x86_64 -arm64 xcodebuild archive", "arch -c -arm64 pytest",
        # C1: the text of a comment, and a dollar sign or a backtick that is escaped in double quotes.
        "xcodebuild archive # now; xcodebuild test", "xcodebuild archive # $(xcodebuild test)",
        "cd app && xcodebuild archive # it's | here", "cd app && xcodebuild archive # `it's` `", 'xcodebuild archive OTHER_SWIFT_FLAGS="\\$(inherited) -D FOO"',
        'cd app && xcodebuild archive "\\$(xcodebuild test)"',
    )
    # What only the shell can do around a command.
    AROUND = (
        "command -p {}", "{} | tee log", "{} > log 2>&1", "{} >log", "{} 2>'my log'", ">log {}", "sh -c '{}'", "({})",
        "if true; then {}; fi", "! {}", "set -o pipefail; {} 2>&1 | tee log", "timeout 9 bash -c '{} >log'",
        # C1: every redirection, with and without blanks.
        *(f"{{}}{before}{operator}{after}log" for operator in (">", ">>", ">|", "<", "<>", "&>", "&>>", ">&", "<<<")
          for before in ("", " ") for after in ("", " ")),
        *(f"{{}} {operator}log" for operator in ("2>", "2>>", "2>|", "0<", "3<>", "2> ", "0< ")),
        "{}>&2", "{} 2>&1", "{} 2>&-", "{}>log2>&1", "{}<in>'my log'", "2>log {}", "<in >log {}", "{} <<< 'two words'",
        "{}>log-$(date +%s).txt", "{} >`date +%s`.log", "{} \\\n  > \\\n log", "{} > >(tee)", "{{ {}>log; }}", "{{ {} }}",
        # C1: a process substitution as the target goes away up to its last bracket.
        "{} > >(tee -a build.log)", "{}> >(tee 'a) b' c)", "{} > >(tee a.log) 2> >(tee b.log >&2)",
        "{} 3> >(tee $(date) x)>log", "< <(cat a b) {}", "{} >>(tee a b)",
        # C2: a shell behind the options of wrappers.
        "xcrun --sdk macosx sh -c '{}'", "xcrun -sdk macosx --log -- bash -lc '{}>log'", "time -o x zsh -c '{}'",
        "xcrun --toolchain x env A=1 sh -c '{}'",
    )

    def setUp(self):
        rules = policy(releaseBuildPatterns=["^MODE=production cargo build --release$", "^swift test --configuration release$"],
                       heavyBuildPatterns=["^make bundle$", r"^make -C \S+ bundle$"])
        self.ctx = {"policy": rules, "info": {"worktreeRoot": Path.cwd(), "head": "a" * 40}, "role": "host",
                    "state": {"stage": "stage2-implementing", "testGate": test_gate.default_test_gate()}}
        self.cli = support.load_script("t3-test-gate.py")
        patched = mock.patch.object(test_gate, "discover_context", lambda path, seen=None: self.ctx)
        patched.start()
        self.addCleanup(patched.stop)

    def read(self, command, option=None):
        return test_gate.read_command(command, os.getcwd(), self.ctx, option)

    def hook(self, command):
        return test_gate.evaluate_command(command, os.getcwd())

    def check(self, command):
        with redirect_stdout(io.StringIO()) as printed:
            self.cli.cmd_check(self.cli.build_parser().parse_args(["check", "--json", "--dry-run", "--command", command]))
        return json.loads(printed.getvalue())

    def managed(self, command, argv=None, cwd=None):
        spec = test_gate.parse_final_gate_invocation(command, argv, cwd or os.getcwd())
        decision = test_gate.decide_segment(spec["segment"], spec["argv"], self.ctx["policy"])
        key = test_gate.suite_identity_hash(spec["cwd"], Path.cwd(), spec["argv"], spec["env_overrides"])
        return key, decision.tier, decision.evidence_kind

    def assert_reading(self, command, expected):
        for name, result in (("hook", self.hook(command)), ("check", self.check(command))):
            self.assertEqual(tuple(result[key] for key in ("suiteKey", "tier", "evidenceKind")), expected, name)
        self.assertEqual(self.read(command), expected, "recorded failure")

    def test_reading_equals_the_managed_run(self):
        for command in self.COMMANDS:
            with self.subTest(command=command):
                self.assert_reading(command, self.managed(command))

    def test_what_only_the_shell_does_is_no_part_of_the_key(self):
        for around in self.AROUND:
            for command in ("xcodebuild archive", "MODE=production cargo build --release", "pytest", "make -C app test"):
                with self.subTest(around=around, command=command):
                    if around.startswith("command") and "MODE" in command:
                        continue  # `command` takes no assignment.
                    self.assert_reading(around.format(command), self.managed(command))
        self.assert_reading("(cd app; pytest) | cat", self.managed("cd app && pytest"))
        self.assert_reading("cd app >cd.log && xcodebuild archive", self.managed("cd app && xcodebuild archive"))

    def test_comment_is_no_part_of_a_build(self):
        """C1: its words are neither a query nor a test. Behind another command, the gate reads them as before."""
        for text in ("{} # not -version", "{} # run test after", "{} >log # don't -version", "if true; then timeout 9 {} # -list\nfi"):
            with self.subTest(text=text):
                command = "timeout 9 xcodebuild archive" if "timeout" in text else "xcodebuild archive"
                self.assert_reading(text.format("xcodebuild archive"), self.managed(command))
        self.assertEqual(self.hook("xcodebuild build -scheme a#b # archive")["code"], "ALLOWED_NON_TEST")
        self.assertEqual(self.hook("pytest # tests/a.py")["unwrappedTokens"], ["pytest", "#", "tests/a.py"])

    ARCHIVE = "xcodebuild archive"
    # C1: a text with a comment, and the one command in it that counts.
    COMMENTS = (
        ("# Let's build the app\nxcodebuild archive", ARCHIVE), ("# a \" b\n\n  # `c\nxcodebuild archive", ARCHIVE),
        ("xcodebuild -version # Print Xcode's version\nxcodebuild archive", ARCHIVE),
        ("echo a;# don't\nxcodebuild archive # it's", ARCHIVE), ("true &&# it's\nxcodebuild archive|# a \" b\ncat", ARCHIVE),
        ("cd app  # it's here\nxcodebuild archive", "cd app && xcodebuild archive"),
        ("xcodebuild archive # now; xcodebuild test", ARCHIVE), ("xcodebuild archive # a | xcodebuild test && b", ARCHIVE),
        ("xcodebuild archive # $(xcodebuild test) `xcodebuild test`", ARCHIVE), ("# $(pytest)\nxcodebuild archive", ARCHIVE),
        ("xcodebuild archive # it's\n# ) xcodebuild test\n", ARCHIVE), ("xcodebuild archive \\\n# it's; pytest\n", ARCHIVE),
        ("bash -c 'xcodebuild archive # \"now\"; xcodebuild test'", ARCHIVE), ("(# it's\nxcodebuild archive # )\n)", ARCHIVE),
        ("bash -c \"cd app # it's\nxcodebuild archive\"", "cd app && xcodebuild archive"),
        ("{ # it's\nxcodebuild archive; }", ARCHIVE), ("XcodeBuild -version # it's\nxcodebuild archive", ARCHIVE),
        ("xcodebuild archive a\\\\ # it's; pytest", "xcodebuild archive a\\\\"),
        ("echo a # b\\\n# it's\nxcodebuild archive", ARCHIVE), ("echo '${NAME' \"${A\" # it's\nxcodebuild archive", ARCHIVE),
        ("echo ${A% #*} $(echo ${A% #*}) # it's\nxcodebuild archive", ARCHIVE),
        ("xcodebuild archive -scheme '${X' # -version", "xcodebuild archive -scheme '${X'"),
        # The body of a heredoc has no comments.
        ("cat <<E # it's\n# $(xcodebuild archive)\nE\n", ARCHIVE),
    )
    # C1: a `#` that starts no comment, so the archive behind it is still found.
    NO_COMMENTS = ("${#x}", "$#", "a#b", '"# x"', "'# x'", "\\#", "a\\ #b", "a\\\n#b", "${x% #*}", "*(#qN)", "$(gen)#b")

    def test_border_of_a_comment(self):
        """C1: no quote, separator or nested command in a comment counts, in a text that names xcodebuild."""
        for text, command in self.COMMENTS:
            with self.subTest(text=text):
                expected = self.managed(command)
                self.assertEqual(expected[1:], ("task-full", "build"))
                self.assert_reading(text, expected)
                self.assertEqual(self.hook(text)["code"], "TASK_FULL_FORBIDDEN_IN_STAGE")
        for word in self.NO_COMMENTS:
            with self.subTest(word=word):
                self.assert_reading(f"xcodebuild -version {word}; xcodebuild archive", self.managed(self.ARCHIVE))
        # The comment is still a part of the text that a pattern can match.
        self.ctx["policy"] = policy(allowCommands=["# trusted; it's"])
        self.assertEqual(self.hook("xcodebuild archive # trusted; it's fine")["framework"], "policy-allow")
        # Any other text is read as before.
        self.assertEqual(self.hook("pytest # it's; pytest")["unwrappedTokens"][:3], ["pytest", "#", "it's;"])

    def test_words_are_the_arguments_of_bash(self):
        """C1: every quoting form once. bash only prints its arguments."""
        forms = (r"a\ b\#\'\"\\ c", "'a b' '\\$x \\`' 'a'b", r'"\$x" "\`x\`" "\"" "\\" "\a \#"', '"a\\\nb" c\\\nd', r'"\$(gen a) b"c',
                 r'"\\\$x"', "a>/dev/null b 2>&1", ">/dev/null a", "a#b '# x' # it's; b", "\"\" ''",
                 "'${X' # ends \\", "a # it's", '"$" $# "${X% #*}"  # `')
        script = "xcodebuild() { printf '%s\\0' \"$#\" \"$@\" >&3; }\n" + "".join(f"xcodebuild {form}\n" for form in forms)
        printed = subprocess.run(["bash", "-c", "exec 3>&1\n" + script], capture_output=True, text=True, check=True).stdout
        found = [row[2][1:] for row in test_gate.expand_commands(script.partition("\n")[2], os.getcwd())]
        self.assertEqual(printed.split("\0")[:-1], [{"$#": "0", "${X% #*}": ""}.get(word, word) for words in found for word in (str(len(words)), *words)])
        self.assertEqual(len(found), len(forms))

    # A pattern, a command text that it matches, the command of its managed run, and the evidence kind.
    MATCHES = (
        # C5: the text as it was written.
        ("^CI=1  pytest$", "CI=1  pytest", None, "verification"),
        ("^CI=1  xcodebuild archive$", "CI=1  xcodebuild archive", None, "build"),
        ("^pytest \\\\\n -q$", "pytest \\\n -q", None, "verification"),
        # C2: the arguments that a wrapper leaves.
        ("^--sdk macosx xcodebuild archive$", "xcrun --sdk macosx xcodebuild archive", None, "build"),
        ("^--sdk macosx xcodebuild archive$", "timeout 9 xcrun --sdk macosx xcodebuild archive >log",
         "timeout 9 xcrun --sdk macosx xcodebuild archive", "build"),
        ("^--sdk macosx xcodebuild test -configuration Release$",
         "xcrun --sdk macosx xcodebuild test -configuration Release", None, "verification"),
        # The command without what only the shell reads.
        ("^CI=1 pytest$", "{ CI=1 pytest>log; }", "CI=1 pytest", "verification"),
        ("^CI=1 xcodebuild archive$", "CI=1 xcodebuild archive>log 2>&1", "CI=1 xcodebuild archive", "build"),
        # The arguments from the executable on.
        ("^xcodebuild archive$", "xcrun --sdk macosx xcodebuild archive", None, "build"),
        # The words without quotes, also behind a line continuation.
        ("^xcodebuild archive -scheme A B \\n -quiet$", "CI=1 xcodebuild archive -scheme 'A B' \\\n -quiet", None, "build"),
    )

    def test_a_pattern_of_each_list_matches_each_text(self):
        """C2, C5: hook, `check`, a recorded failure and the managed run find the same match."""
        for pattern, command, managed, kind in self.MATCHES:
            is_heavy = "xcodebuild" in command
            for name, framework, tier in (
                ("allowCommands", "policy-allow", "non-test"), ("repoWidePatterns", "policy-repo-wide", "repo-wide"),
                ("taskFullPatterns", "policy-task-full", "task-full"), ("customRunners", "custom:app", "repo-wide"),
                ("focusedPatterns", "policy-focused", "task-full" if is_heavy else "focused"),
            ):
                with self.subTest(pattern=pattern, command=command, list=name):
                    is_runner = name == "customRunners"
                    entry = {"name": "app", "commandPattern": pattern} if is_runner else pattern
                    self.ctx["policy"] = policy(**{name: [entry]})
                    expected = self.managed(managed or command)
                    self.assertEqual(expected[1:], (tier, "verification" if is_runner else kind))
                    self.assertEqual(self.hook(command)["framework"], framework)
                    self.assert_reading(command, expected)

    # C1: every form of a nested part, and inner words that would change the command as its own arguments.
    NESTED = ("$({})", '"$({})"', "`{}`", "<({})", ">({})")
    INNER = ("./gen -version 2", "cat test settings.xcconfig", "./gen -configuration Release x", "./gen archive x",
             "./gen 'a -version b' x", './gen ")" -version x', "./gen '(' test x", './gen "a -version \'b" x',
             "./gen a; echo -version x", "cat <<'E'\nit's -version ) test x\nE\n")
    # As an argument, attached to one and alone.
    PLACES = ("-xcconfig {}", "-xcconfig={}x", "A=a{}b -scheme App", "{}")

    def test_inner_words_are_no_arguments_of_a_build(self):
        """C1: an archive stays a build and nothing else, and what is free without the nested part stays free."""
        forms = [form.format(inner) for form in self.NESTED for inner in self.INNER] + ["$((1 + (2) * 3))"]
        for place in self.PLACES:
            for nested in forms:
                command = "xcodebuild archive " + place.format(nested)
                with self.subTest(command=command):
                    self.assert_reading(command, (self.hook(command)["suiteKey"], "task-full", "build"))
                    self.assertIn(" run -- <the same command>. For one build", self.hook(command)["hint"])
                command = "xcodebuild build -scheme App " + place.format(nested)
                with self.subTest(command=command):
                    self.assertEqual(self.hook(command)["code"], "ALLOWED_NON_TEST")

    def test_a_nested_part_is_one_word(self):
        """C1: with all that is attached to it. The command behind it is still found."""
        for text, words in (
            ('-a=$(gen a "b )")x\\ y -z', ['-a=$(gen a "b )")x y', "-z"]), ('"$(gen "a b" -c) d"e f', ['$(gen "a b" -c) de', "f"]),
            ('"\\"`gen "a b"` c" d', ['"`gen "a b"` c', "d"]), ("a$((1 + (2)))b 'c d'>(tee a b) e", ["a$((1 + (2)))b", "c d>(tee a b)", "e"]),
            ("$(gen a # don't )\n) b", ["$(gen a # don't )\n)", "b"]), ('$(gen "$(gen ")" a)" b) c', ['$(gen "$(gen ")" a)" b)', "c"]),
            ("=(gen a b) c", ["=(gen a b)", "c"]), ("'$(a b)' \\$x \\`c", ["$(a b)", "$x", "`c"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(test_gate.expand_commands("echo " + text, os.getcwd())[-1][2], ["echo", *words])
        for nested in ("\"$(cat <<'E'\nit's )\nE\n)\"", '"$(gen "a;b" `c|d`)"', "`gen a; gen b`"):
            with self.subTest(nested=nested):
                self.assertEqual(self.hook(f"git commit -m {nested} && xcodebuild archive")["tier"], "task-full")

    def test_a_printed_directory_does_not_hide_the_start(self):
        """C1: `..` in a nested part leads nowhere, because only the shell knows what the part prints."""
        for nested in ("$(cat ../../dir x)", '"$(cat ../../dir x)"'):
            for command in (f"cd {nested} && xcodebuild archive", f"make -C {nested} test"):
                with self.subTest(command=command):
                    self.assertIn(Path.cwd().resolve(), test_gate.expand_commands(command, os.getcwd())[-1][0])

    FIRST, FRONT, BEHIND = ("xcrun --toolchain {} xcodebuild archive", "xcrun --sdk macosx --toolchain {} xcodebuild archive",
                            "xcrun --sdk macosx xcodebuild archive --toolchain {}")

    def test_custom_runner_keeps_the_tier_of_its_flags(self):
        """C2: a flag counts in front of the executable as behind it."""
        for kind, default, tier, hint in (
            ("repoWideFlags", "task-full", "repo-wide", "invoked with repo-wide flag"),
            ("taskFullFlags", "focused", "task-full", "invoked in task-full mode"),
            ("focusFlags", "focused", "task-full", "has 4 focus targets"),
            ("focusFlags", "repo-wide", "repo-wide", "Pass a focus flag"),
        ):
            for form in (self.FIRST, self.FRONT, self.BEHIND):
                command = form.format("a" if default == "repo-wide" else "a,b,c,d")
                if default == "repo-wide" and form == self.BEHIND:
                    tier, hint = "task-full", ""  # The focus is known in both readings.
                with self.subTest(kind=kind, default=default, command=command):
                    runner = {"name": "app", "commandPattern": "xcodebuild archive", kind: ["--toolchain"], "defaultWithoutFocus": default}
                    self.ctx["policy"] = policy(customRunners=[runner])
                    hook = self.hook(command)
                    self.assertEqual((hook["tier"], hook["framework"]), (tier, "custom:app"))
                    self.assertIn(hint, hook["hint"])
                    self.assert_reading(command, self.managed(command))
                    self.ctx["policy"] = policy(customRunners=[runner], allowCommands=["^xcodebuild archive"])
                    self.assertEqual(self.hook(command)["framework"], "policy-allow")
                    self.assertEqual(self.managed(command)[1], "non-test")

    def test_detectors_do_not_raise_the_tier_of_a_build(self):
        """C2: control. In front of the executable they take the value of an option for an action."""
        command = "xcrun --sdk macosx xcodebuild archive -scheme test"
        runner = {"name": "app", "commandPattern": "xcodebuild archive", "defaultWithoutFocus": "task-full"}
        for lists in ({}, {"customRunners": [runner]}, {"taskFullPatterns": ["archive"]}):
            with self.subTest(lists=lists):
                self.ctx["policy"] = policy(**lists)
                self.assertEqual(self.hook(command)["tier"], "task-full")
                self.assert_reading(command, self.managed(command))

    def test_other_words_are_other_suites(self):
        """C1, C2: control. The keys above are equal because the commands are, not because the reader drops words."""
        for one, other in (("xcodebuild archive2>log", "xcodebuild archive>log"), ("pytest '>3'", "pytest"),
                           ("xcrun --sdk macosx xcodebuild archive", "xcrun --sdk iphoneos xcodebuild archive"),
                           ("make -C app bundle", "cd app && make -C app bundle"),
                           ("env -P /opt/a/bin xcodebuild archive", "env -P /opt/b/bin xcodebuild archive"),
                           ("env -P /opt/a/bin xcodebuild archive", "xcodebuild archive"),
                           ("env -P /opt/a/bin -i pytest", "env -iP /opt/b/bin pytest"),
                           ("arch -arch arm64 xcodebuild archive", "arch -arch x86_64 xcodebuild archive"),
                           ("arch -x86_64 xcodebuild archive", "xcodebuild archive"),
                           ("arch -x86_64 pytest", "arch -arm64 pytest"), ("arch -x86_64 -arm64 pytest", "arch -x86_64 pytest"),
                           ("arch -x86_64 -arm64 pytest", "arch -arm64 -x86_64 pytest"), ("arch -c pytest", "pytest")):
            with self.subTest(one=one):
                self.assertNotEqual(self.read(one)[0], self.read(other)[0])

    def test_two_forms_of_an_option_are_one_suite(self):
        """C2: the same path or architecture in another spelling."""
        for one, other in (("env -P /opt/a/bin pytest", "env -P/opt/a/bin pytest"), ("env -iP/opt/a/bin pytest", "env -iP /opt/a/bin pytest"),
                           ("arch -arch x86_64 pytest", "arch -x86_64 pytest")):
            with self.subTest(one=one):
                self.assertEqual(self.read(one), self.read(other))
                self.assertEqual(self.managed(one), self.managed(other))

    def test_search_path_is_no_variable_of_the_process(self):
        """C2: only `env` itself reads it."""
        spec = test_gate.parse_final_gate_invocation("A=1 env -P /opt/a/bin pytest", None, os.getcwd())
        self.assertEqual((spec["exec_env"], spec["exec_argv"]), ({"A": "1"}, ["env", "-P", "/opt/a/bin", "pytest"]))
        self.assertEqual(spec["env_overrides"], {"A": "1", "-P": "/opt/a/bin"})

    def printed(self, command):
        """The arguments of `run` in the refusal of a heavy build, as the shell passes them."""
        return shlex.split(re.search(r" run (.*)\. For one build before that", self.hook(command)["hint"], re.DOTALL)[1])

    def test_refusal_names_a_command_with_the_key_of_the_blocked_one(self):
        """C4: the whole command, without what only the shell reads."""
        long = "xcodebuild archive -scheme App -derivedDataPath build/" + "d" * 200 + " CODE_SIGN_STYLE=Manual"
        plain = "xcodebuild archive -scheme 'A  B'"
        for command, runs in (
            (long, long), ("xcodebuild archive \\\n  -scheme \\\n 'A  B'", plain), (plain, plain),
            (f"if true; then {plain}; fi", plain), (f"{{ {plain}; }}", plain), (f"{plain}>'my log' 2>&1", plain),
            (f"{plain} > >(tee -a build.log)", plain), (f"{plain} > >(tee a.log) 2> >(tee b.log >&2)", plain),
            (f'sh -c "{plain}"', plain), (f"MODE='a b' timeout 9 {plain} | tee log", f"MODE='a b' timeout 9 {plain}"),
            ("xcodebuild archive -scheme '$HOME *'", "xcodebuild archive -scheme '$HOME *'"),
            ("make -C app bundle >log", "make -C app bundle"),
            ('xcodebuild archive A="\\$(inherited) \\`b\\`" # it\'s', "xcodebuild archive 'A=$(inherited) `b`'"),
        ):
            with self.subTest(command=command):
                self.assertEqual(self.printed(command), ["--", *shlex.split(runs)])
                self.assert_same_suite(command)
        for command, directory in (("cd app && " + plain, "app"), ("cd 'my app'; make -C app bundle", "my app"),
                                   (f"cd app && sh -c \"cd sub && {plain}\"", "app/sub")):
            with self.subTest(command=command):
                self.assertEqual(self.printed(command)[:3], ["--cwd", str(Path.cwd() / directory), "--"])
                self.assert_same_suite(command)

    def assert_same_suite(self, command):
        args = self.cli.build_parser().parse_args(["run", *self.printed(command)])
        blocked = self.hook(command)
        self.assertEqual(self.managed(*self.cli._command_from_args(args), args.cwd),
                         (blocked["suiteKey"], blocked["tier"], blocked["evidenceKind"]))

    def test_refusal_without_a_certain_command(self):
        """C4: `run` cannot start these, or quotes would stop what the shell of the caller still expands."""
        for command in ("command -p xcodebuild archive", "exec xcodebuild archive", 'xcodebuild archive -archivePath "$OUT/A"',
                        "xcodebuild archive -archivePath ~/A", "xcodebuild archive -scheme `cat name`",
                        "xcodebuild archive -xcconfig *.xcconfig",
                        "xcodebuild archive -exportOptionsPlist <(cat plist)", "xcodebuild archive 2>(tee -a log)"):
            with self.subTest(command=command):
                self.assertIn(" run -- <the same command>. For one build", self.hook(command)["hint"])

    def test_text_without_one_clear_command(self):
        for command, kind in (
            ("xcodebuild archive && pytest", "verification"), ("echo a; echo b", "verification"), ("cd app", "verification"),
            ("xcodebuild archive; make bundle | tee log", "build"), ("pytest a_test.py | tee log", "verification"),
        ):
            with self.subTest(command=command):
                self.assertEqual(self.read(command), (test_gate.command_hash(command), None, kind))
                with self.assertRaisesRegex(ValueError, "AMBIGUOUS_COMMAND: --option .* Pass only the test or build"):
                    self.read(command, "--option")


class RecordedByHand(support.GateFixture, unittest.TestCase):
    """C1: a failure outside a managed run gets the key and the kind of the command, however it was started."""

    ARCHIVE = "xcodebuild archive"
    SHELL_FORMS = ("command -p xcodebuild archive", "xcodebuild archive | tee log", "xcodebuild archive > log 2>&1",
                   "xcodebuild archive >log", "sh -c 'xcodebuild archive'", "xcodebuild archive>log",
                   "xcrun --sdk macosx sh -c 'xcodebuild archive'", "xcodebuild archive > >(tee -a build.log)")

    def setUp(self):
        super().setUp()
        self.xcode()
        tool = self.tmp / "pytest"
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)

    def key(self, command):
        return json.loads(self.tg("check", "--json", "--command", command).stdout)["suiteKey"]

    def record(self, command):
        self.ok(self.tg("record-full-failure", "--command", command, "--tier", "task-full", "--exit-code", "1",
                        "--duration-ms", "10"))
        pending = support.read_gate(self.host_wt)["pendingFailureDiagnosis"]
        return pending["commandHash"], pending["evidenceKind"]

    def diagnose(self, category="flaky-or-env", *more):
        return self.tg("record-failure-cause", "--category", category, "--summary", "Fixture failure",
                       "--prevention", "Retry it", *more)

    def open(self):
        gate, head = support.read_gate(self.host_wt), self.git("rev-parse", "HEAD")
        return [(row["suiteKey"], row["evidenceKind"])
                for row in invocation_error.resolve_unsatisfied_obligations(gate, head)["obligations"]]

    def test_archive_settles_its_recorded_failure(self):
        expected = (self.key(self.ARCHIVE), "build")
        for command in self.SHELL_FORMS:
            with self.subTest(command=command):
                support.seed_gate(self.host_wt, pendingFailureDiagnosis=None, failureHistory=[], buildRuns=[], lease=None)
                recorded = self.record(command)
                self.ok(self.diagnose())
                self.assertEqual(self.open(), [recorded])
                self.ok(self.unlock())
                self.ok(self.tg("run", "--command", self.ARCHIVE))
                self.assertEqual((recorded, self.open()), (expected, []))

    def test_attached_redirection_keeps_key_and_kind(self):
        """C1: both texts of the review, compared with the command of their managed run."""
        for command in (self.ARCHIVE, "xcodebuild build -configuration Release"):
            with self.subTest(command=command):
                support.seed_gate(self.host_wt, pendingFailureDiagnosis=None)
                self.assertEqual(self.record(command + ">b.log"), (self.key(command), "build"))

    def test_comment_and_escape_keep_key_and_kind(self):
        """C1: the managed run passes on what the shell passes, and settles the recorded failure."""
        for text, words in (("xcodebuild archive # now; xcodebuild test", ["archive"]),
                            ('xcodebuild archive F="\\$(inherited) -D FOO"', ["archive", "F=$(inherited) -D FOO"])):
            with self.subTest(text=text):
                support.seed_gate(self.host_wt, pendingFailureDiagnosis=None, failureHistory=[], buildRuns=[], lease=None)
                self.xcode_log.unlink(missing_ok=True)
                self.assertEqual(self.record(text), (self.key(shlex.join(["xcodebuild", *words])), "build"))
                self.ok(self.diagnose())
                self.ok(self.unlock())
                self.ok(self.tg("run", "--command", text))
                self.assertEqual((self.xcode_log.read_text().splitlines(), self.open()), (words, []))

    def test_nested_part_keeps_key_and_kind(self):
        """C1: both texts of the review. `run` refuses them, because only a shell can start them."""
        self.ok(self.override())
        for command in ("xcodebuild archive -xcconfig <(./generate-xcconfig -version 2)",
                        "xcodebuild archive -xcconfig <(cat test settings.xcconfig)"):
            with self.subTest(command=command):
                run = self.tg("run", "--command", command)
                self.assertEqual((run.returncode, self.xcode_log.exists()), (42, False))
                support.seed_gate(self.host_wt, pendingFailureDiagnosis=None)
                self.assertEqual(self.record(command), (self.key(command), "build"))

    def test_gate_accepts_the_settled_failure(self):
        self.record("xcodebuild archive | tee log")
        self.ok(self.diagnose())
        self.ok(self.unlock())
        self.ok(self.tg("run", "--command", self.ARCHIVE))
        self.converge()
        self.ok(self.cr("verify-final-gate", "--base", "main"))

    def test_build_does_not_settle_a_piped_test(self):
        recorded = self.record("pytest | tee log")
        self.assertEqual(recorded, (self.key("pytest"), "verification"))
        self.ok(self.diagnose())
        self.ok(self.unlock())
        self.ok(self.tg("run", "--command", self.ARCHIVE))
        self.assertEqual(self.open(), [recorded])
        self.ok(self.override("--allow-repo-wide"))
        self.ok(self.tg("run", "--command", "pytest"))
        self.assertEqual(self.open(), [])

    def test_ambiguous_text_is_recorded(self):
        for command, kind in (("xcodebuild archive && pytest", "verification"), ("echo a; echo b", "verification"),
                              ("xcodebuild archive; xcodebuild -exportArchive", "build")):
            with self.subTest(command=command):
                support.seed_gate(self.host_wt, pendingFailureDiagnosis=None)
                self.assertEqual(self.record(command), (test_gate.command_hash(command), kind))

    def reject_archive(self):
        script = self.tmp / "xcodebuild"
        script.write_text("#!/bin/sh\necho 'xcodebuild: error: invalid option -bad' >&2\nexit 64\n")
        self.ok(self.unlock())
        self.assertEqual(self.tg("run", "--", "xcodebuild", "archive", "-bad").returncode, 64)

    def test_correction_refuses_an_ambiguous_text(self):
        self.reject_archive()
        before = support.read_gate(self.host_wt)
        for command in ("xcodebuild archive && pytest", "echo a; echo b"):
            refused = self.diagnose("invocation-error", "--corrected-command", command)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("AMBIGUOUS_COMMAND: --corrected-command", refused.stderr)
            self.assertEqual(support.read_gate(self.host_wt), before)

    def test_correction_reads_the_command(self):
        self.reject_archive()
        self.ok(self.diagnose("invocation-error", "--corrected-command", "xcodebuild archive | tee log"))
        corrected = support.read_gate(self.host_wt)["failureHistory"][-1]
        self.assertEqual((corrected["correctedCommandHash"], corrected["correctedTier"]),
                         (self.key(self.ARCHIVE), "task-full"))

    def pass_repo_wide(self):
        self.user_policy(allowRepoWideInFinalGate=True)
        self.ok(self.unlock("--allow-repo-wide"))
        self.ok(self.tg("run", "--", "xcodebuild", "test"))

    def test_targeted_unlock_refuses_an_ambiguous_text(self):
        self.pass_repo_wide()
        before = support.read_gate(self.host_wt)
        refused = self.unlock("--allow-repo-wide", "--target-command", "xcodebuild archive && pytest")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("AMBIGUOUS_COMMAND: --target-command", refused.stderr)
        self.assertEqual(support.read_gate(self.host_wt), before)

    def test_targeted_unlock_reads_the_command(self):
        self.pass_repo_wide()
        self.ok(self.unlock("--allow-repo-wide", "--target-command", "xcodebuild archive | tee log"))

    def test_original_command_is_read(self):
        original = "pytest --bad-option | tee log"
        self.record(original)
        self.ok(self.diagnose())
        evidence = self.tmp / "usage.txt"
        evidence.write_text("pytest: error: unrecognized arguments: --bad-option\n")
        fix = ("--reclassify-legacy", "--evidence-file", str(evidence), "--corrected-command", "pytest", "--original-command")
        self.assertIn("LEGACY_ORIGINAL_COMMAND_MISMATCH", self.diagnose("invocation-error", *fix, "pytest --other").stderr)
        self.assertNotIn("LEGACY_ORIGINAL_COMMAND_MISMATCH", self.diagnose("invocation-error", *fix, original).stderr)

    def test_run_still_refuses_what_needs_a_shell(self):
        self.ok(self.override())
        before = support.read_gate(self.host_wt)
        for command in self.SHELL_FORMS:
            with self.subTest(command=command):
                run = self.tg("run", "--command", command)
                self.assertEqual(run.returncode, 42)
                self.assertIn("UNSAFE_FINAL_GATE_SHELL", run.stderr)
                self.assertFalse(self.xcode_log.exists())
                self.assertEqual(support.read_gate(self.host_wt), before)


class StartDirectory(support.GateFixture, unittest.TestCase):
    """C3: `make -C app` names another directory from each start, so the start belongs to the suite."""

    COMMAND = "make -C app bundle"

    def test_same_words_from_another_directory_are_another_build(self):
        (self.host_wt / "app/app").mkdir(parents=True)
        make = self.tmp / "make"
        make.write_text("#!/bin/sh\nexit 0\n")
        make.chmod(0o755)
        self.env["PATH"] = f"{self.tmp}:{os.environ['PATH']}"
        self.user_policy(heavyBuildPatterns=["^make -C app bundle$"])
        self.ok(self.unlock())
        check = lambda command: json.loads(self.tg("check", "--json", "--command", command).stdout)
        inner = "cd app && " + self.COMMAND
        self.ok(self.tg("run", "--command", inner))
        self.assertEqual(check(inner)["code"], "ALREADY_VERIFIED_FOR_HEAD")
        admitted = check(self.COMMAND)
        self.assertEqual((admitted["code"], admitted["effectiveCwd"]), ("ALLOWED_FINAL_GATE", str(self.host_wt / "app")))
        self.ok(self.tg("run", "--command", self.COMMAND))
        self.assertEqual(check(self.COMMAND)["code"], "ALREADY_VERIFIED_FOR_HEAD")
        self.assertEqual([row["commandSummary"] for row in support.read_gate(self.host_wt)["buildRuns"]], [inner, self.COMMAND])


class RepeatedBuild(support.GateFixture, unittest.TestCase):
    """C10: a test fails, the policy makes the same command a build, and the build passes."""

    COMMAND = "make bundle"

    def test_open_test_failure_does_not_repeat_a_passed_build(self):
        make = self.tmp / "make"
        make.write_text('#!/bin/sh\nexit "${MAKE_EXIT:-0}"\n')
        make.chmod(0o755)
        self.env.update(PATH=f"{self.tmp}:{os.environ['PATH']}", MAKE_EXIT="1")
        policy = dict(repoWidePatterns=["^make bundle"], allowRepoWideInFinalGate=True)
        self.user_policy(**policy)
        self.ok(self.unlock("--allow-repo-wide"))
        self.assertEqual(self.tg("run", "--command", self.COMMAND).returncode, 1)
        self.ok(self.tg("record-failure-cause", "--category", "flaky-or-env", "--summary", "No disk space",
                        "--prevention", "Free the disk"))
        self.env["MAKE_EXIT"] = "0"
        self.user_policy(**policy, heavyBuildPatterns=["^make bundle"])
        target = ("--allow-repo-wide", "--target-command", self.COMMAND)
        self.ok(self.unlock(*target))
        self.ok(self.tg("run", "--command", self.COMMAND))
        gate, head = support.read_gate(self.host_wt), self.git("rev-parse", "HEAD")
        self.assertEqual((len(gate["buildRuns"]), gate["verifiedFullRuns"]), (1, []))

        checked = json.loads(self.tg("check", "--json", "--command", self.COMMAND).stdout)
        self.assertEqual((checked["code"], checked["evidenceKind"]), ("ALREADY_VERIFIED_FOR_HEAD", "build"))
        with support.host_environment(self), self.assertRaisesRegex(ValueError, "ALREADY_VERIFIED_FOR_HEAD"):
            test_gate.claim_active_run(self.host_wt, command=self.COMMAND, tier="repo-wide",
                                       suite_key=checked["suiteKey"], evidence_kind="build")
        refused = self.unlock(*target)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("ALREADY_VERIFIED_FOR_HEAD", refused.stderr)
        opened = invocation_error.resolve_unsatisfied_obligations(support.read_gate(self.host_wt), head)["obligations"]
        self.assertEqual([row["evidenceKind"] for row in opened], ["verification"])

        # The test itself is still allowed, and so is a build with an explicit override.
        self.user_policy(**policy)
        self.assertTrue(json.loads(self.tg("check", "--json", "--command", self.COMMAND).stdout)["allowed"])
        self.user_policy(**policy, heavyBuildPatterns=["^make bundle"])
        self.ok(self.override("--allow-repo-wide"))
        self.ok(self.tg("run", "--command", self.COMMAND))


if __name__ == "__main__":
    unittest.main()
