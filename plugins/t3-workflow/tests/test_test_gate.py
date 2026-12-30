"""End-to-end tests for hard-enforced tiered test gate, cross-worktree inheritance,
pinned policy immutability, atomic state transitions, multi-harness PreToolUse hooks,
final-gate failure diagnosis and observability.
"""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]
sys.path.insert(0, str(ROOT))

from home_isolation import isolate_home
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
            ("./gradlew build -x test", "non-test"),
            # Focused
            ("xcodebuild test -scheme Demo -only-testing:DemoTests/AuthTests", "focused"),
            ("xcodebuild test-without-building -only-testing:DemoTests/A -only-testing:DemoTests/B", "focused"),
            ("swift test --filter AuthTests", "focused"),
            ("pytest tests/test_auth.py", "focused"),
            ("pytest tests/test_auth.py 2>&1 | tee /tmp/test.log", "focused"),
            ("python3 -B -m pytest -k test_login", "focused"),
            ("python3 -Bm pytest tests/test_auth.py", "focused"),
            ("uv run pytest tests/test_a.py::test_one", "focused"),
            ("python3 -B -m unittest tests.test_auth", "focused"),
            ("python3 -B -m unittest -v -k test_auth", "focused"),
            ("python3 -B -m unittest discover -s tests -p test_auth.py", "focused"),
            ("npx vitest run src/auth.test.ts", "focused"),
            ("pnpm exec vitest run src/auth.test.ts", "focused"),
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
            ("mvn verify -Dtest=AuthTest -DskipITs", "focused"),
            ("mvn verify -Dtest=AuthTest -Dit.test=AuthIT", "focused"),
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
            ("pnpm --filter app test", "task-full"),
            ("pnpm -r test src/auth.test.ts", "task-full"),
            ("npx jest --selectProjects api", "task-full"),
            # Repo-wide (unfiltered whole repo & flag edge cases)
            ("xcodebuild test -scheme Demo", "repo-wide"),
            ("swift test", "repo-wide"),
            ("swift test --filter '.*'", "repo-wide"),
            ("pytest", "repo-wide"),
            ("pytest --ignore-glob tests/test_slow.py", "repo-wide"),
            ("python3 -Bm pytest", "repo-wide"),
            ("python3 -m pytest tests/", "repo-wide"),
            ("python3 -B -m unittest discover", "repo-wide"),
            ("python3 -B -m unittest -v discover", "repo-wide"),
            ("python3 -W error -m unittest discover", "repo-wide"),
            ("python3 -X dev -m unittest discover", "repo-wide"),
            ("python3 -W ignore -m pytest", "repo-wide"),
            ("npm test", "repo-wide"),
            ("pnpm test", "repo-wide"),
            ("pnpm -r test", "repo-wide"),
            ("pnpm exec vitest run", "repo-wide"),
            ("npm exec --yes -- vitest run", "repo-wide"),
            ("python3 -m pytest --deselect t3-test-gate.py", "repo-wide"),
            ("vitest run", "repo-wide"),
            ("vitest run src/", "repo-wide"),
            ("vitest run 'src/**/*.test.ts'", "repo-wide"),
            ("vitest run --bail 1", "repo-wide"),
            ("jest --maxWorkers 2", "repo-wide"),
            ("npx -y playwright test", "repo-wide"),
            ("npx mocha", "repo-wide"),
            ("node --test --test-reporter spec", "repo-wide"),
            ("node --test '*.test.js'", "repo-wide"),
            ("node --test tests/", "repo-wide"),
            ("go test ./...", "repo-wide"),
            ("cargo test", "repo-wide"),
            ("cargo --offline test", "repo-wide"),
            ("cargo --locked test", "repo-wide"),
            ("cargo +nightly --offline nextest run", "repo-wide"),
            ("cargo test --workspace", "repo-wide"),
            ("cargo test --workspace -j 4", "repo-wide"),
            ("cargo test --workspace --color always", "repo-wide"),
            ("./gradlew test", "repo-wide"),
            ("./gradlew test -x check", "repo-wide"),
            ("./gradlew build", "repo-wide"),
            ("./gradlew test --tests '*Test*'", "repo-wide"),
            ("./gradlew test --tests com.example.*", "repo-wide"),
            ("mvn test", "repo-wide"),
            ("mvn package", "repo-wide"),
            ("mvn verify -Dtest=AuthTest", "repo-wide"),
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
            '! (pytest)',
            'time (pytest)',
            'if true; then pytest; fi',
        ]
        for cmd in bypasses:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.classify(cmd), "repo-wide")

        # Final-gate single-source-of-truth parser rejects shell operators, subshells, negation & shell wrappers (shell=False)
        for bad_cmd, bad_argv in (
            ("false # task-full; echo suite-red", None),
            ("! false # task-full", None),
            ("! (false # task-full)", None),
            ("echo suite-red &", None),
            ('set +o pipefail && pytest | true', None),
            ('env bash -c "false; true"', None),
            (None, ["env", "bash", "-c", "false; true"]),
            (None, ["bash", "-c", "false; true"]),
            ("false || true", None),
        ):
            with self.subTest(bad_cmd=bad_cmd, bad_argv=bad_argv):
                with self.assertRaisesRegex(ValueError, "UNSAFE_FINAL_GATE_SHELL"):
                    test_gate.parse_final_gate_invocation(bad_cmd, bad_argv, "/tmp")

        spec = test_gate.parse_final_gate_invocation("PLATFORM=ios echo suite-red", None, "/tmp")
        self.assertEqual(spec["argv"], ["echo", "suite-red"])
        self.assertEqual(spec["exec_argv"], ["echo", "suite-red"])
        self.assertEqual(spec["env_overrides"], {"PLATFORM": "ios"})
        # Wrapper binaries like timeout/xcrun are preserved in exec_argv while unwrapped for classification!
        t_spec = test_gate.parse_final_gate_invocation(None, ["timeout", "0.1", "sleep", "0.3"], "/tmp")
        self.assertEqual(t_spec["exec_argv"], ["timeout", "0.1", "sleep", "0.3"])
        self.assertEqual(t_spec["argv"], ["sleep", "0.3"])
        # Source-guard: final-gate managed execution uses shell=False and start_new_session=True
        tg_src = TG_CLI.read_text(encoding="utf-8")
        self.assertIn("shell=False", tg_src)
        self.assertIn("start_new_session=True", tg_src)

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

    RUNNER = r"(?:^|[\s/])run[-_]tests\.(?:sh|py)(?:\s|$)"
    RAW = "App/scripts/run-tests.sh all"
    MANAGED = "python3 -B /plugins/t3-test-gate.py run -- " + RAW

    def runner_policies(self):
        """One policy for each list that can match the runner, with the tier that a raw command gets from it."""
        runner = {"name": "app", "commandPattern": self.RUNNER, "defaultWithoutFocus": "repo-wide"}
        for lists, tier in (
            ({"customRunners": [runner]}, "repo-wide"),
            ({"repoWidePatterns": [self.RUNNER]}, "repo-wide"),
            ({"taskFullPatterns": [self.RUNNER]}, "task-full"),
            ({"focusedPatterns": [self.RUNNER]}, "focused"),
            ({"allowCommands": [self.RUNNER]}, "non-test"),
        ):
            yield next(iter(lists)), test_gate._merge_policy(self.policy, lists), tier

    def decisions(self, command, policy):
        return [test_gate.decide_segment(raw, tokens, policy)
                for _, raw, tokens, _, _ in test_gate.expand_commands(command, "/tmp")]

    def test_managed_call_comes_before_every_policy_pattern(self):
        managed = ("non-test", "t3-test-gate", 0, "")
        for name, policy, tier in self.runner_policies():
            for prefix in ("", "env FOO=1 ", "FOO=1 ", "command ", "env -u BAR command ", "timeout 60 ", "xcrun --sdk macosx "):
                command = prefix + self.MANAGED
                with self.subTest(policy=name, command=command):
                    # The words with their wrappers, and those that the hook reads.
                    self.assertEqual(test_gate.classify_segment(command, shlex.split(command), policy), managed)
                    self.assertEqual(test_gate.decide_segment(command, shlex.split(command), policy)[:4], managed)
                    self.assertEqual([d[:4] for d in self.decisions(command, policy)], [managed])
            with self.subTest(policy=name, command=self.RAW):
                self.assertEqual(self.classify(self.RAW, policy), tier)

    def test_managed_call_frees_nothing_beside_it(self):
        status = "python3 -B /plugins/t3-test-gate.py status"
        commands = [
            # The name of the script outside of the place of the script.
            f"{self.RAW} --note t3-test-gate.py", f"{self.RAW} t3-test-gate.py run -- x", f"python3 {self.RAW} t3-test-gate.py",
            f"python3 -m t3-test-gate.py {self.RAW}", f"python3 -c 'code' t3-test-gate.py {self.RAW}",
            f"echo t3-test-gate.py {self.RAW}", f"python3 other.py t3-test-gate.py run -- {self.RAW}",
            f"command -v t3-test-gate.py {self.RAW}", f"X+=/t3-test-gate.py {self.RAW}", f"X[0]=/t3-test-gate.py {self.RAW}",
            # Commands of their own.
            *(f"{self.MANAGED}{operator}{self.RAW}" for operator in (" && ", " || ", "; ", " | ", " & ", "\n")),
            f"{self.RAW} && {self.MANAGED}", f"bash -c '{status}; {self.RAW}'", f"{{ {status} }} always {{ {self.RAW} }}",
            *(f"{status} {nested.format(self.RAW)}" for nested in (
                "$({})", "\"$({})\"", "`{}`", "<({})", ">({})", "=({})", "< =({})", "x<({})", "> >({})", "< <(cat <({}))",
                "<(cd /x && {})", "<<< \"$({})\"", "<<E <({})\nx\nE", "\"$(echo \"$({})\")\"", "$(bash -c '> >({})')",
                # `expand_commands` does not return the command.
                "\"$(bash -c -e '{}')\"", "$(S='{}'; eval \"$S\")", "\"$(bash -c '\"$@\"' _ {})\"", "`S={}; $S`",
                ">$(S='{}' sh -c '$S')",
                "<<< '{}' > \"$(bash)x\"", "\"${{X:={}}}\" \"$(eval \"$X\")\"", "\"${{X:={}}}\"; $X",
                "<<E '{}'\n$(bash)\nE",
                # Texts that `expand_commands` misreads.
                "\"$\\\n({})\"",
                "# c \\\n{}", "x \\\n# it's \\\n{}", "x $'\\''\t# \" \\\n{}", "$'\\'' ; {}", "\"$($'\\'' ; {})\"",
                "\"$(printf %s $'\\'x)'; {})\"", "<(case x in x) {};; esac)", "\"$(case 'a b' in *) {};; esac)\"",
                "\"$(ls; case y in y) {};; esac)\"", "\"$(case y in y) ls;; esac)\" <({})",
                "> >(\"$(if true; then case y in y) ls <({});; esac; fi)\")",
                # A `#` in a word starts no comment, also behind a line continuation or a blank that ends no word.
                "x\\\n#<({})", "x\\ #<({})", "x\u00a0#<({})", "2>&1#<({})", "${{v:- #<({})}}")),
            f"{status} <({self.MANAGED}; {self.RAW})", f"FOO=$({self.RAW}) {status}", f"env FOO=<({self.RAW}) {status}",
            f"A=\"$(S='{self.RAW}'; $S)\" {status}", f"env A=$(bash -c -- '{self.RAW}') {status}",
            f"true && \\\n  A=$(bash -c -e '{self.RAW}') {status}", f"'env' A=$(bash -c -e '{self.RAW}') {status}",
            f"X='{self.RAW} '; $X/t3-test-gate.py {self.RAW}",
            # The shell expands a value again.
            f"X='a[$({self.RAW})]' Y=$((X)) {status}", f"X='$({self.RAW})' Y=${{X@P}} {status}", f"{status} >&'$({self.RAW})'",
            f"{status} >&2'$({self.RAW})'", f"X='a[$({self.RAW})]' Z=abc Y=\"$Z[X]\" {status}",
            f"{status} $path['$({self.RAW})']", f"{status} \"$[a[\\$({self.RAW})]]\"",
            f"{status} '$({self.RAW})' ${{BASH_COMMAND@P}}",
            # `&` ends the command in a POSIX shell.
            *(f"dash -c '{status} {word}log {self.RAW}'" for word in ("&>", "&>>", "&>|", "x &> ")),
            # The script is not the only code that the command reads.
            f"python3 -i ./t3-test-gate.py <<< 'import os; os.system(\"{self.RAW}\")'",
            # `env -S` splits its value at more characters than the lexer here.
            f"env -S 'A=1\v{self.RAW}' {status}", f"env -S 'A=1\\_{self.RAW}' {status}",
            # An expansion before the script makes another word the command.
            f"env A=1$IFS{self.RAW} {status}", f"env -u $X -u {self.RAW} {status}", f"timeout {{5,{self.RAW}}} {status}",
            f"env -u {{fd}}>x -u {self.RAW} {status}", f"env -u t3-test-gate.py {{a,{self.RAW}}} {status}",
            f"X+=/t3-test-gate.py env -u t3-test-gate.py {self.RAW}", f"env -u \"$X/t3-test-gate.py {self.RAW}\" {status} <(x)",
            f"python3 -W $X -W -c 'import os; os.system(\"{self.RAW}\")#/t3-test-gate.py'",
        ]
        for name, policy, tier in self.runner_policies():
            if tier in ("repo-wide", "task-full"):
                for command in commands:
                    with self.subTest(policy=name, command=command):
                        self.assertIn(tier, [d.tier for d in self.decisions(command, policy)])

    def test_managed_call_in_usual_surroundings_is_free(self):
        policy = next(self.runner_policies())[1]
        for form in ("{};", "{} > log 2>&1 &", "{} |& tee log", "{} &> log", "{} &>>$DIR/log 2>&1 # x", "{} >| log",
                     "{} </dev/null >&2", "( {} )", "{{ {}; }}", "x=$({})", "out=\"$({})\"", "if true; then {}; fi", "! {}",
                     "for i in 1 2; do {}; done",
                     "bash -c '{}'", "cd \"$(git rev-parse --show-toplevel)\" && {} && echo ok", "{} # note; more)\n",
                     "{} # it's slow, $5 (once)", "{} <<'E'\nb;c\nE", "{} << 'E'\nit's\nE", "{} <<\\E\n$(x)\nE", "{} <<< x",
                     "{} '$(x) `y`' \"$ROOT/App/run-tests.sh\"", "{} -k 'a and (b or c)' \"f;g)\" a\\;b a\\ b",
                     "{} '<(cat x)' \"it's\" 'a\nb'", "{} \\\n --flag=x#y {{a,b}} *.py",
                     "{} \"$V\" $V/a ${{X}}_b \"$A, ${{B}} $\" '[a]' a[1]"):
            with self.subTest(form=form):
                self.assertEqual({d.tier for d in self.decisions(form.format(self.MANAGED), policy)}, {"non-test"})
        for script in ('python3 -B "$PLUGIN_ROOT/scripts/t3-test-gate.py"', "python3 $ROOT/t3-test-gate.py", "./t3-test-gate.py",
                       "python3 \"${ROOT}\"/t3-test-gate.py", "FOO='a b' BAR=\"$X/${Y}\" \\\n  python3 -B '/a b/t3-test-gate.py'",
                       "{ ! timeout 60 python3 /x/t3-test-gate.py"):
            with self.subTest(script=script):
                self.assertEqual({d.tier for d in self.decisions(f"{script} run -- {self.RAW}", policy)}, {"non-test"})
        # The patterns still read a call that can start another command, or that needs more shell grammar.
        for form in ("{} \"$(date)\"", "{} `date`", "A=$(date) {}", "{} <(cat list)", "{} > >(tee log)", "{} $'a'",
                     "{} <<E\nb\nE", "{} ${{X:-1}}", "{} \"$@\"", "{} $((1+2))"):
            with self.subTest(form=form):
                self.assertIn("repo-wide", {d.tier for d in self.decisions(form.format(self.MANAGED), policy)})

    def test_plain_spelling_is_read_in_linear_time(self):
        """A spelling that is not plain ends the search at once, also behind many parts that could be read in two ways."""
        parts = ("a", "$X", "${X}", "\\a", "'a'", '"a"', '"$X"', "{a}", "x#", " ", "\t", " #", ">a ", "2>&1 ",
                 "&>a ", "&>a", "<&>", "<<<a ", "<<'E' ", "a ", "t3-test-gate.py ", "\\\n", 'A="$X" ')
        start = time.monotonic()
        for text in [part * 20000 for part in parts] + [f'"{part * 20000}"' for part in ("a", "$X", "$ ", "${X}", "\\a")]:
            for segment in (f"{self.MANAGED} {text}\n<(x)", f"env {text} {self.MANAGED}\n<(x)"):
                self.assertFalse(test_gate._is_plain_managed_call(segment), segment[:80])
        self.assertLess(time.monotonic() - start, 5)


class WorkflowTestGateIntegrationTests(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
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

        # Unsafe shell constructs (including wrapped env bash -c, set +o pipefail, negation, &) rejected in final-gate! (C1)
        for bad_args in (
            ["run", "--command", "false # task-full; echo suite-red"],
            ["run", "--command", "! false # task-full"],
            ["run", "--command", "! (false # task-full)"],
            ["run", "--command", "echo suite-red &"],
            ["run", "--command", 'env bash -c "false; true"'],
            ["run", "--", "bash", "-c", "false; true"],
            ["run", "--", "env", "bash", "-c", "false; true"],
        ):
            r = self.tg(*bad_args)
            self.assertEqual(r.returncode, 42, f"{bad_args}: {r.stderr}")
            self.assertIn("UNSAFE_FINAL_GATE_SHELL", r.stderr)

        # Compound multi-suite (including duplicate same-suite) run rejected in final-gate! (C4)
        for dup_cmd in ("echo suite-red && echo suite-affected", "echo suite-red && echo suite-red"):
            r = self.tg("run", "--command", dup_cmd)
            self.assertEqual(r.returncode, 42)
            self.assertIn("COMPOUND_MULTI_SUITE_FORBIDDEN_IN_FINAL_GATE", r.stderr)

        # Public CLI claim-run & record-full-pass removed (cannot fabricate passes from CLI)! (C1)
        self.assertNotEqual(self.tg("claim-run", "--command", "echo suite-red", "--tier", "task-full").returncode, 0)
        self.assertNotEqual(self.tg("record-full-pass", "--run-id", "fake-run", "--command", "echo suite-red", "--tier", "task-full").returncode, 0)

        # Internal settle_active_run rejects tier or suiteKey mismatch! (C1)
        os.environ["HOME"] = str(self.home)
        c_foc = test_gate.claim_active_run(self.host_wt, command="echo ok", tier="focused", suite_key="sk-foc", pid=99999999)
        with self.assertRaisesRegex(ValueError, "tier mismatch"):
            test_gate.settle_active_run(self.host_wt, run_id=c_foc["runId"], command="echo ok", tier="repo-wide", suite_key="sk-foc", exit_code=0, duration_ms=10)
        with self.assertRaisesRegex(ValueError, "suiteKey mismatch"):
            test_gate.settle_active_run(self.host_wt, run_id=c_foc["runId"], command="echo ok", tier="focused", suite_key="sk-other", exit_code=0, duration_ms=10)
        self.assertEqual(self.tg("abort-run").returncode, 0)
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "re-unlock").returncode, 0)

        # Dirtying worktree AFTER unlock-final blocks managed run! (C1)
        (self.host_wt / "after-unlock.txt").write_text("dirty\n", encoding="utf-8")
        r = self.tg("run", "--command", "echo suite-red")
        self.assertEqual(r.returncode, 42)
        (self.host_wt / "after-unlock.txt").unlink()

        # Multi-suite final-gate: suite-red, suite-affected, and distinct PLATFORM env configs ALL succeed ONCE on same HEAD! (C4)
        self.assertEqual(self.tg("run", "--command", "echo suite-red").returncode, 0)
        self.assertEqual(self.tg("run", "--command", "echo suite-affected").returncode, 0)
        self.assertEqual(self.tg("run", "--command", "PLATFORM=ios echo suite-red").returncode, 0)
        self.assertEqual(self.tg("run", "--command", "PLATFORM=macos echo suite-red").returncode, 0)

        # Same-SHA per-suite dedup: re-running suite-red or PLATFORM=ios (even via env wrapper) is BLOCKED! (C4)
        r = self.tg("check", "--json", "--command", "echo suite-red")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "ALREADY_VERIFIED_FOR_HEAD")
        r = self.tg("check", "--json", "--command", "env PLATFORM=ios time echo suite-red")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "ALREADY_VERIFIED_FOR_HEAD")

        # Suite identity includes relative cwd, env overrides, AND preserves quoted arg spacing! (C4)
        sk_a = test_gate.suite_identity_hash(self.host_wt / "pkgA", self.host_wt, ["pytest", "tests/"])
        sk_b = test_gate.suite_identity_hash(self.host_wt / "pkgB", self.host_wt, ["pytest", "tests/"])
        self.assertNotEqual(sk_a, sk_b)
        sk_ios = test_gate.suite_identity_hash(self.host_wt, self.host_wt, ["pytest", "tests/"], {"PLATFORM": "ios"})
        sk_mac = test_gate.suite_identity_hash(self.host_wt, self.host_wt, ["pytest", "tests/"], {"PLATFORM": "macos"})
        self.assertNotEqual(sk_ios, sk_mac)
        sk_q1 = test_gate.suite_identity_hash(self.host_wt, self.host_wt, ["pytest", "-k", "a  b"])
        sk_q2 = test_gate.suite_identity_hash(self.host_wt, self.host_wt, ["pytest", "-k", "a b"])
        self.assertNotEqual(sk_q1, sk_q2)

        # Live process group in activeRun blocks overlapping claim AND abort-run without --kill; --kill terminates whole pgid! (C10)
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "pgid test").returncode, 0)
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        self.addCleanup(lambda: (sleeper.terminate(), sleeper.wait(timeout=5)) if sleeper.poll() is None else None)
        c_live = test_gate.claim_active_run(self.host_wt, command="true # task-full", tier="task-full", suite_key="sk-live", pid=sleeper.pid, pgid=sleeper.pid)
        with self.assertRaisesRegex(ValueError, "RUN_ALREADY_IN_PROGRESS"):
            test_gate.claim_active_run(self.host_wt, command="true # task-full", tier="task-full", suite_key="sk-live2", pid=os.getpid())
        r_abort_no_kill = self.tg("abort-run")
        self.assertNotEqual(r_abort_no_kill.returncode, 0)
        self.assertIn("ACTIVE_RUN_PROCESS_ALIVE", r_abort_no_kill.stderr)
        # Also record-full-failure cannot overwrite live activeRun! (C1)
        r_fail_live = self.tg("record-full-failure", "--command", "x", "--tier", "task-full", "--exit-code", "1", "--duration-ms", "5")
        self.assertNotEqual(r_fail_live.returncode, 0)
        self.assertIn("RUN_ALREADY_IN_PROGRESS", r_fail_live.stderr)
        # abort-run --kill terminates sleeper process group & clears activeRun
        self.assertEqual(self.tg("abort-run", "--run-id", c_live["runId"], "--kill").returncode, 0)
        self.assertIsNotNone(sleeper.wait(timeout=5))

        # Mid-run dirty drift invalidates pass (via single shell=False argv command)! (C1)
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "drift test").returncode, 0)
        r = self.tg("run", "--", sys.executable, "-c", "from pathlib import Path; Path('midrun-dirty.tmp').write_text('x')")
        self.assertEqual(r.returncode, 42)
        self.assertIn("POST_RUN_DRIFT_INVALIDATES_PASS", r.stderr)
        (self.host_wt / "midrun-dirty.tmp").unlink(missing_ok=True)

        # --final-check after lease revoked MUST hard-block, NEVER fall back to unmanaged run! (C5)
        r_fc = self.tg("run", "--final-check", "--command", "true")
        self.assertEqual(r_fc.returncode, 42)
        self.assertIn("FINAL_CHECK_REQUIRES_ACTIVE_LEASE", r_fc.stderr)

    def hook_denial(self, command):
        """What the PreToolUse hook answers: the reason of its denial, or an empty text."""
        event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.host_wt)}
        r = self.tg("hook", "--harness", "claude", input_text=json.dumps(event))
        self.assertEqual(r.returncode, 0, r.stderr)
        output = json.loads(r.stdout).get("hookSpecificOutput", {})
        self.assertIn(output.get("permissionDecision"), (None, "deny"))
        return output.get("permissionDecisionReason", "")

    def test_managed_run_of_a_custom_runner_passes_its_own_hook(self):
        config = self.home / ".config/t3-workflow/test-policy.json"
        config.parent.mkdir(parents=True)
        pattern = ClassifierTests.RUNNER
        raw = "App/run-tests.sh all"
        managed = f"{shlex.quote(sys.executable)} -B {shlex.quote(str(TG_CLI))} run -- {raw}"
        script = self.host_wt / "App/run-tests.sh"
        script.parent.mkdir()
        script.write_text("#!/bin/sh\necho runner-ran\n", encoding="utf-8")
        script.chmod(0o755)
        for lists in (
            {"customRunners": [{"name": "app", "commandPattern": pattern, "defaultWithoutFocus": "task-full"}]},
            {"taskFullPatterns": [pattern]},
            {"repoWidePatterns": [pattern], "allowRepoWideInFinalGate": True},
        ):
            with self.subTest(policy=next(iter(lists))):
                config.write_text(json.dumps({"v": 1, "default": lists}), encoding="utf-8")
                run_cmd(["git", "add", "."], self.host_wt)
                self.assertEqual(run_cmd(["git", "commit", "--allow-empty", "-qm", "runner"], self.host_wt).returncode, 0)

                # Without a lease the hook lets the managed call pass, and `run` itself refuses the suite.
                self.assertIn("_FORBIDDEN_IN_STAGE", self.hook_denial(raw))
                self.assertEqual(self.hook_denial(managed), "")
                r = self.tg("run", "--", *shlex.split(raw))
                self.assertEqual(r.returncode, 42)
                self.assertIn("_FORBIDDEN_IN_STAGE", r.stderr)
                self.assertNotIn("runner-ran", r.stdout)

                self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "converged").returncode, 0)
                for command in (managed, f"env FOO=1 {managed}", f"command {managed}"):
                    self.assertEqual(self.hook_denial(command), "", command)
                for command in (raw, f"{managed} && {raw}", f"{managed} $({raw})", f"{managed} <({raw})", f"{managed} < =({raw})",
                                f"{raw} t3-test-gate.py", f"{raw} --note t3-test-gate.py"):
                    self.assertIn("FINAL_GATE_REQUIRES_MANAGED_RUN", self.hook_denial(command), command)

                # `run` still needs a clean tree, runs the suite once and records it.
                (self.host_wt / "dirty.txt").write_text("x\n", encoding="utf-8")
                self.assertEqual(self.tg("run", "--", *shlex.split(raw)).returncode, 42)
                (self.host_wt / "dirty.txt").unlink()
                r = self.tg("run", "--", *shlex.split(raw))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("runner-ran", r.stdout)
                self.assertIn("ALREADY_VERIFIED_FOR_HEAD", self.tg("run", "--", *shlex.split(raw)).stderr)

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

        # Stale monotonic-revision CAS update-test-gate rejected with STATE_CONFLICT even in same second! (C2)
        cur_rev = st_after["revision"]
        bad_cas = run_cmd(
            ["bash", str(WF_STATE), "update-test-gate", "--expected-revision", str(cur_rev - 1), "--json", json.dumps(test_gate.default_test_gate())],
            self.host_wt,
            env=self.env,
        )
        self.assertEqual(bad_cas.returncode, 2)
        self.assertIn("STATE_CONFLICT", bad_cas.stderr)
        # Missing --expected-revision rejected (no unguarded overwrite)! (C2, C3)
        no_cas = run_cmd(
            ["bash", str(WF_STATE), "update-test-gate", "--json", json.dumps(test_gate.default_test_gate())],
            self.host_wt,
            env=self.env,
        )
        self.assertEqual(no_cas.returncode, 2)

        # Manual record-full-failure cannot overwrite an existing pendingFailureDiagnosis! (C1)
        r_dup_fail = self.tg("record-full-failure", "--command", "fake", "--tier", "task-full", "--exit-code", "1", "--duration-ms", "1")
        self.assertNotEqual(r_dup_fail.returncode, 0)
        self.assertIn("PENDING_FAILURE_DIAGNOSIS_REQUIRED", r_dup_fail.stderr)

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

        # Commit a fix -> failing build/lint WITHOUT --final-check AND with dirty output STILL sets pendingFailureDiagnosis! (C5)
        (self.host_wt / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        run_cmd(["git", "add", "app.py"], self.host_wt)
        run_cmd(["git", "commit", "-qm", "fix regression"], self.host_wt)
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "post-fix").returncode, 0)
        # Non-zero exit that ALSO creates untracked file MUST still record pendingFailureDiagnosis!
        self.assertNotEqual(
            self.tg("run", "--", sys.executable, "-c", "from pathlib import Path; Path('dirty-on-fail.tmp').write_text('x'); raise SystemExit(1)").returncode,
            0,
        )
        (self.host_wt / "dirty-on-fail.tmp").unlink(missing_ok=True)
        self.assertIsNotNone(json.loads(self.tg("status").stdout)["pendingFailureDiagnosis"])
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

        # Later flaky-or-env diagnosis on same HEAD MUST NOT mask an earlier code-defect lock! (C5)
        (self.host_wt / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
        run_cmd(["git", "add", "app.py"], self.host_wt)
        run_cmd(["git", "commit", "-qm", "commit 3"], self.host_wt)
        self.assertEqual(self.tg("record-full-failure", "--command", "f1", "--tier", "task-full", "--exit-code", "1", "--duration-ms", "10").returncode, 0)
        self.assertEqual(self.tg("record-failure-cause", "--category", "focused-scope-gap", "--summary", "missed case", "--prevention", "add case").returncode, 0)
        self.assertEqual(self.tg("record-full-failure", "--command", "f2", "--tier", "task-full", "--exit-code", "1", "--duration-ms", "10").returncode, 0)
        r_mask = self.tg("record-failure-cause", "--category", "flaky-or-env", "--summary", "later env flake", "--prevention", "retry")
        self.assertEqual(r_mask.returncode, 0, r_mask.stderr)
        self.assertTrue(json.loads(r_mask.stdout)["requiresNewHead"])
        self.assertIn("CODE_DEFECT_REQUIRES_NEW_HEAD", self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "try mask").stderr)

    def test_planning_baseline_never_certifies_or_deduplicates_a_later_final(self):
        def stage(value):
            r = run_cmd(["bash", str(WF_STATE), "patch", "--json", json.dumps({"stage": value})],
                        self.host_wt, env=self.env)
            self.assertEqual(r.returncode, 0, r.stderr)

        grant = ("grant-override", "--allow-planning-baseline", "--runs", "2", "--reason", "old behavior")
        stage("stage1-planning")
        self.assertEqual(self.tg(*grant).returncode, 0)
        self.assertEqual(self.tg("run", "--final-check", "--command", "true").returncode, 42)
        check = self.tg("run", "--command", "echo suite-red")
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("T3_TEST_GATE_PLANNING_BASELINE", check.stderr)
        status = json.loads(self.tg("status").stdout)
        self.assertEqual(status["lease"]["remainingRuns"], 1)
        self.assertEqual(status["verifiedFullRuns"], [])

        stage("stage2-implementing")
        self.assertFalse(json.loads(self.tg("status").stdout)["leaseActive"])
        self.assertIn("OVERRIDE_STAGE_DENIED", self.tg(*grant).stderr)
        self.assertEqual(self.tg("check", "--command", "echo suite-red").returncode, 42)
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "actual").returncode, 0)
        self.assertEqual(self.tg("run", "--command", "echo suite-red").returncode, 0)
        self.assertEqual(len(json.loads(self.tg("status").stdout)["verifiedFullRuns"]), 1)
        self.assertEqual(self.tg("grant-override", "--reason", "repeat verified").returncode, 0)
        self.assertEqual(self.tg("run", "--command", "echo suite-red").returncode, 0)
        self.assertEqual(len(json.loads(self.tg("status").stdout)["verifiedFullRuns"]), 2)

    def test_planning_runs_are_observed_separately_from_verification(self):
        p = run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"stage":"stage1-planning"}'],
                    self.host_wt, env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        grant = ("grant-override", "--allow-planning-baseline", "--runs", "3", "--reason", "old behavior")
        self.assertEqual(self.tg(*grant).returncode, 0)
        for command, code in [("echo suite-red", 0), ("echo suite-red", 0), ("false # task-full", 1)]:
            run = self.tg("run", "--command", command)
            self.assertEqual(run.returncode, code, run.stderr)
        status = json.loads(self.tg("status").stdout)
        self.assertEqual(status["verifiedFullRuns"], [])
        self.assertIsNone(status["pendingFailureDiagnosis"])
        events = [json.loads(p.read_text())["data"] for p in
                  (self.home / ".t3-workflow-observations").rglob("*.json")]
        runs = [e for e in events if e["kind"] == "test" and e["outcome"] in ("ran", "failed")]
        self.assertCountEqual([e["outcome"] for e in runs], ["ran", "ran", "failed"])
        for event in runs:
            self.assertEqual((event["stage"], event["scope"]), (1, "task-full"))
            self.assertGreaterEqual(event["duration_ms"], 0)

    def test_planning_failure_keeps_exit_status_and_does_not_trigger_final_diagnosis(self):
        p = run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"stage":"stage1-planning"}'],
                    self.host_wt, env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        grant = ("grant-override", "--reason", "baseline", "--allow-planning-baseline")
        for cmd, code in [(("--command", "false # task-full"), 1),
                          (("--", sys.executable, "-B", "-c", "raise SystemExit(7)"), 7)]:
            self.assertEqual(self.tg(*grant).returncode, 0)
            result = self.tg("run", *cmd)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertIn("T3_TEST_GATE_PLANNING_BASELINE", result.stderr)
            self.assertNotIn("T3_TEST_GATE_FINAL_FAILURE", result.stderr)
            status = json.loads(self.tg("status").stdout)
            self.assertIsNone(status["pendingFailureDiagnosis"])
            self.assertEqual(status["failureHistoryCount"], 0)
            self.assertEqual(status["verifiedFullRuns"], [])
            self.assertFalse(status["leaseActive"])
            self.assertIsNone(status["activeRun"])
        manual = self.tg("record-full-failure", "--command", "false", "--tier", "task-full",
                         "--exit-code", "1", "--duration-ms", "1")
        self.assertNotEqual(manual.returncode, 0)
        self.assertIsNone(json.loads(self.tg("status").stdout)["pendingFailureDiagnosis"])

    def test_unlock_stage_preconditions_and_child_isolation_and_marker_scoping(self):
        # Stage 1 blocks ALL unlock-final purposes AND grant-override without --allow-planning-baseline! (C3)
        run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"stage":"stage1-planning"}'], self.host_wt, env=self.env)
        self.assertNotEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "too early").returncode, 0)
        r_ov_deny = self.tg("grant-override", "--reason", "unapproved in planning")
        self.assertNotEqual(r_ov_deny.returncode, 0)
        self.assertIn("OVERRIDE_STAGE_DENIED", r_ov_deny.stderr)
        self.assertEqual(self.tg("grant-override", "--reason", "initial baseline", "--allow-planning-baseline").returncode, 0)
        run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"stage":"stage2-implementing"}'], self.host_wt, env=self.env)

        # unlock-final --allow-repo-wide rejected unless trusted policy enables allowRepoWideInFinalGate! (C3)
        r_rw = self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "want repo wide", "--allow-repo-wide")
        self.assertNotEqual(r_rw.returncode, 0)
        self.assertIn("REPO_WIDE_UNAUTHORIZED", r_rw.stderr)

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

        # Spawn unrelated worktree at contractSha with NO active delegate or marker -> stays ungoverned (no blind hijack)! (C6)
        marker_dir = self.main / ".git/t3-test-gate-delegates"
        if marker_dir.is_dir():
            for mf in marker_dir.iterdir():
                mf.unlink(missing_ok=True)
        blue_wt = self.tmp / "wt-blue"
        run_cmd(["git", "worktree", "add", "-q", "-b", "tmp/blue-1", str(blue_wt), contract_sha], self.host_wt)
        self.assertFalse(json.loads(self.tg("status", "--cwd", str(blue_wt)).stdout)["governed"])

        # Register blue_wt as an active delegate -> immediately locked to focused-only even while host is in final-gate!
        run_cmd(
            ["bash", str(WF_STATE), "upsert-delegate", "--json", json.dumps({
                "role": "blue", "step": "step2", "generation": 2, "clientRequestId": "b2",
                "hasWorktree": True, "canonicalWorktreePath": str(blue_wt.resolve()),
                "terminalState": "active", "disposition": "active",
            })],
            self.host_wt,
            env=self.env,
        )
        self.assertEqual(json.loads(self.tg("status", "--cwd", str(blue_wt)).stdout)["role"], "child-delegate")

        # Cross-worktree cd from final-gate host into focused-only child MUST be blocked! (C7)
        r = self.tg("check", "--json", "--cwd", str(self.host_wt), "--command", f"cd {blue_wt} && echo suite-red")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "CHILD_DELEGATE_FOCUSED_ONLY")

        # Failed cd fallback followed by && MUST still govern host_wt! (C7)
        r_fb = self.tg("check", "--json", "--cwd", str(self.host_wt), "--command", "cd /nonexistent-dir-999 || true && pytest")
        self.assertEqual(r_fb.returncode, 42)
        self.assertEqual(json.loads(r_fb.stdout)["code"], "REPO_WIDE_FORBIDDEN_EVEN_IN_FINAL_GATE")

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

        # Complete b2 so record-calibration can run
        run_cmd(
            ["bash", str(WF_STATE), "upsert-delegate", "--json", '{"clientRequestId":"b2","terminalState":"completed","disposition":"integrated"}'],
            self.host_wt,
            env=self.env,
        )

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

        # pushd/popd and failed cd || fallback conservative cwd tracking! (C7)
        self.assertEqual(
            self.tg("check", "--json", "--cwd", str(self.unrelated_wt), "--command", f"pushd {self.host_wt} && popd && pytest").returncode,
            0,
        )
        self.assertEqual(
            self.tg("check", "--json", "--cwd", str(self.host_wt), "--command", f"pushd {self.unrelated_wt} && popd && pytest").returncode,
            42,
        )
        self.assertEqual(
            self.tg("check", "--json", "--cwd", str(self.host_wt), "--command", "cd /nonexistent-dir-98765 || pytest").returncode,
            42,
        )

        # Completed host worktree is released (no longer governs workspace)! (C6)
        run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"stage":"completed"}'], self.host_wt, env=self.env)
        self.assertFalse(json.loads(self.tg("status").stdout)["governed"])

    def test_base_without_policy_ignores_task_branch_policy_and_multi_worktree_final_run(self):
        # C9: When expectedBaseSha has NO .t3-test-policy.json, committing a permissive policy on the task branch MUST NOT weaken the gate!
        repo2 = self.tmp / "repo-nopol"
        wt2 = self.tmp / "wt-nopol"
        repo2.mkdir()
        run_cmd(["git", "init", "-q", "-b", "main", "."], repo2)
        run_cmd(["git", "config", "user.email", "t@e.invalid"], repo2)
        run_cmd(["git", "config", "user.name", "T"], repo2)
        (repo2 / "x.py").write_text("X = 1\n", encoding="utf-8")
        run_cmd(["git", "add", "."], repo2)
        run_cmd(["git", "commit", "-qm", "base-without-policy"], repo2)
        base2 = run_cmd(["git", "rev-parse", "HEAD"], repo2).stdout.strip()
        run_cmd(["git", "worktree", "add", "-q", "-b", "feat/nopol", str(wt2), "main"], repo2)

        # Commit a permissive .t3-test-policy.json ONLY on the task branch (NOT at base2!)
        (wt2 / ".t3-test-policy.json").write_text(
            json.dumps({"v": 1, "allowCommands": ["pytest"], "allowRepoWideInFinalGate": True}),
            encoding="utf-8",
        )
        run_cmd(["git", "add", ".t3-test-policy.json"], wt2)
        run_cmd(["git", "commit", "-qm", "task tries to weaken policy"], wt2)

        init2 = {
            "stage": "stage2-implementing",
            "taskMeta": {
                "taskTitle": "No-policy base task",
                "targetBranch": "main",
                "baseRef": "main",
                "expectedBaseSha": base2,
                "planDocRef": "docs/p.md",
                "hasTrellis": False,
                "workflowTier": "tdd",
                "implementationAuthorized": True,
                "publishAuthorized": False,
                "coordinatorThreadId": "c2",
                "taskThreadId": "t2",
                "modelConfig": {"HOST": {"providerInstanceId": "antigravity", "model": "gemini-4-neon"}},
            },
        }
        self.assertEqual(run_cmd(["bash", str(WF_STATE), "init"], wt2, env=self.env, input_text=json.dumps(init2)).returncode, 0)
        # Task-branch policy MUST be ignored -> pytest stays blocked as REPO_WIDE_FORBIDDEN_IN_STAGE!
        r = self.tg("check", "--json", "--cwd", str(wt2), "--command", "pytest")
        self.assertEqual(r.returncode, 42)
        self.assertEqual(json.loads(r.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")
        # Even unlocking --allow-repo-wide MUST be rejected because base2 has no trusted policy enabling it!
        r_rw = self.tg("unlock-final", "--cwd", str(wt2), "--purpose", "stage2-final", "--reason", "try rw", "--allow-repo-wide")
        self.assertNotEqual(r_rw.returncode, 0)
        self.assertIn("REPO_WIDE_UNAUTHORIZED", r_rw.stderr)

        # C7: Multi-worktree final-gate run across two unlocked host worktrees rejected!
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "h1").returncode, 0)
        self.assertEqual(self.tg("unlock-final", "--cwd", str(wt2), "--purpose", "stage2-final", "--reason", "h2").returncode, 0)
        r_multi = self.tg("run", "--command", f"echo ok && cd {wt2} && echo ok2")
        self.assertEqual(r_multi.returncode, 42)
        self.assertIn("MULTI_WORKTREE_FINAL_RUN_FORBIDDEN", r_multi.stderr)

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

        # Pre-upgrade legacy activeRun (omitting pid, pgid, suiteKey) recovers cleanly via abort-run! (C14)
        cur_st = json.loads(st_path.read_text(encoding="utf-8"))
        head_sha = run_cmd(["git", "rev-parse", "HEAD"], self.host_wt).stdout.strip()
        tree_sha = run_cmd(["git", "rev-parse", "HEAD^{tree}"], self.host_wt).stdout.strip()
        cur_st["testGate"] = test_gate.default_test_gate()
        cur_st["testGate"]["activeRun"] = {
            "runId": "legacy-run-1",
            "headSha": head_sha,
            "treeHash": tree_sha,
            "tier": "task-full",
            "commandHash": "abc123",
            "commandSummary": "legacy",
            "startedAt": "2026-01-01T00:00:00Z",
        }
        st_path.write_text(json.dumps(cur_st), encoding="utf-8")
        self.assertEqual(self.tg("abort-run").returncode, 0)
        self.assertIsNone(json.loads(self.tg("status").stdout)["activeRun"])

        # Whole-state revision bump: upsert-delegate invalidates stale testGate revision CAS! (C2)
        rev_before = json.loads(self.tg("status").stdout)["revision"]
        run_cmd(
            ["bash", str(WF_STATE), "upsert-delegate", "--json", '{"role":"blue","step":"step2","generation":1,"clientRequestId":"cas1","hasWorktree":false,"terminalState":"active","disposition":"active"}'],
            self.host_wt,
            env=self.env,
        )
        stale_cas = run_cmd(
            ["bash", str(WF_STATE), "update-test-gate", "--expected-revision", str(rev_before), "--json", json.dumps(test_gate.default_test_gate())],
            self.host_wt,
            env=self.env,
        )
        self.assertEqual(stale_cas.returncode, 2)
        self.assertIn("STATE_CONFLICT", stale_cas.stderr)

        # install-skills.sh --with-hooks round-trip
        ins_home = self.tmp / "ins-home"
        ins_home.mkdir()
        ins_env = dict(self.env, HOME=str(ins_home))
        self.assertEqual(run_cmd(["bash", str(INSTALL_SH), "--with-hooks"], self.tmp, env=ins_env).returncode, 0)
        self.assertEqual(run_cmd(["bash", str(INSTALL_SH), "--check", "--with-hooks"], self.tmp, env=ins_env).returncode, 0)
        self.assertEqual(run_cmd(["bash", str(INSTALL_SH), "--uninstall", "--with-hooks"], self.tmp, env=ins_env).returncode, 0)

    def test_pr14_review_regressions(self):
        # 1. Timeout wrapper is preserved during managed final-gate execution (not stripped before Popen)!
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "pr14 checks").returncode, 0)
        if shutil.which("timeout"):
            r_to = self.tg("run", "--final-check", "--", "timeout", "0.1", "sleep", "0.4")
            self.assertNotEqual(r_to.returncode, 0)
            self.assertIsNotNone(json.loads(self.tg("status").stdout)["pendingFailureDiagnosis"])
            self.assertEqual(
                self.tg("record-failure-cause", "--category", "flaky-or-env", "--summary", "timed out", "--prevention", "raise timeout").returncode,
                0,
            )
            self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "after timeout").returncode, 0)

        # 2. Passing focused / --final-check run in final-gate persists verifiedFullRuns evidence!
        r_foc = self.tg("run", "--final-check", "--", sys.executable, "-B", "-c", "print('focused ok')")
        self.assertEqual(r_foc.returncode, 0, r_foc.stderr)
        st_foc = json.loads(self.tg("status").stdout)
        self.assertTrue(any(v["headSha"] == st_foc["head"] for v in st_foc["verifiedFullRuns"]))

        # 3. Stage patch preserves live activeRun on idempotent stage patch and rejects stage change while activeRun is open!
        os.environ["HOME"] = str(self.home)
        c_ar = test_gate.claim_active_run(self.host_wt, command="echo suite-red", tier="task-full", suite_key="sk-ar", pid=99999999)
        idem = run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"stage":"stage2-implementing"}'], self.host_wt, env=self.env)
        self.assertEqual(idem.returncode, 0, idem.stderr)
        self.assertEqual(json.loads(self.tg("status").stdout)["activeRun"]["runId"], c_ar["runId"])
        chg = run_cmd(["bash", str(WF_STATE), "patch", "--json", '{"stage":"stage1-planning"}'], self.host_wt, env=self.env)
        self.assertEqual(chg.returncode, 2)
        self.assertIn("activeRun", chg.stderr)
        self.assertEqual(self.tg("abort-run").returncode, 0)

        # 4. Per-suite post-diagnosis recovery: passing unrelated suite B MUST NOT satisfy failure of suite A!
        (self.host_wt / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
        run_cmd(["git", "add", "app.py"], self.host_wt)
        run_cmd(["git", "commit", "-qm", "commit for per-suite recovery"], self.host_wt)
        head_sha = run_cmd(["git", "rev-parse", "HEAD"], self.host_wt).stdout.strip()
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "per-suite recovery").returncode, 0)
        # Fail suite A (via a single python command matching taskFullPatterns)
        r_fail_a = self.tg("run", "--final-check", "--", sys.executable, "-B", "-c", "raise SystemExit(1)")
        self.assertNotEqual(r_fail_a.returncode, 0)
        self.assertEqual(
            self.tg("record-failure-cause", "--category", "flaky-or-env", "--summary", "suite A env flake", "--prevention", "retry A").returncode,
            0,
        )
        # Pass ONLY unrelated suite B (echo suite-affected)
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "run unrelated B").returncode, 0)
        self.assertEqual(self.tg("run", "--command", "echo suite-affected").returncode, 0)
        # Verify communication.state.verify_success rejects because suite A was NOT re-verified!
        from communication import state as comm_state
        st_path = Path(run_cmd(["bash", str(WF_STATE), "path"], self.host_wt, env=self.env).stdout.splitlines()[0].split("=", 1)[1])
        cur = json.loads(st_path.read_text(encoding="utf-8"))
        cur["stage"] = "completed"
        cur["crState"]["verifiedSha"] = head_sha
        cur["crState"]["publishStatus"] = "local-only"
        st_path.write_text(json.dumps(cur), encoding="utf-8")
        rec = {
            "direct": True,
            "worker": str(self.host_wt),
            "project": self.real_project_key,
            "branch": "feat/demo",
            "base": self.base_sha,
            "authorized": True,
            "task": "task-demo",
            "thread": "task-demo",
            "coordinator": "coord-demo",
            "workflowTier": "tdd",
            "scope": comm_state.scope_hash(cur["taskMeta"]),
        }
        with self.assertRaisesRegex(ValueError, "failed final-gate suite on current HEAD has not been re-verified"):
            comm_state.verify_success(rec, {"event": "task.completed", "stage": 2, "head": head_sha})
        # Once the exact failed suite (matching commandHash) is re-verified, verify_success succeeds!
        failed_hash = cur["testGate"]["failureHistory"][-1]["commandHash"]
        cur["testGate"]["verifiedFullRuns"].append({
            "headSha": head_sha,
            "tier": "task-full",
            "commandHash": failed_hash,
            "commandSummary": "suite A rerun",
            "durationMs": 5,
            "recordedAt": "2099-01-01T00:00:00Z",
        })
        st_path.write_text(json.dumps(cur), encoding="utf-8")
        comm_state.verify_success(rec, {"event": "task.completed", "stage": 2, "head": head_sha})

        # 5. env -u VAR and env -i produce distinct suiteKeys from bare command!
        sp_plain = test_gate.parse_final_gate_invocation("echo suite-red", None, self.host_wt)
        sp_unset = test_gate.parse_final_gate_invocation("env -u PLATFORM echo suite-red", None, self.host_wt)
        sp_clean = test_gate.parse_final_gate_invocation("env -i echo suite-red", None, self.host_wt)
        self.assertEqual(sp_unset["env_overrides"], {"PLATFORM": None})
        self.assertEqual(sp_clean["env_overrides"], {"*": None})
        h_plain = test_gate.suite_identity_hash(sp_plain["cwd"], self.host_wt, sp_plain["argv"], sp_plain["env_overrides"])
        h_unset = test_gate.suite_identity_hash(sp_unset["cwd"], self.host_wt, sp_unset["argv"], sp_unset["env_overrides"])
        h_clean = test_gate.suite_identity_hash(sp_clean["cwd"], self.host_wt, sp_clean["argv"], sp_clean["env_overrides"])
        self.assertEqual(len({h_plain, h_unset, h_clean}), 3)

        # 6. Non-test build/lint retry without --final-check records verifiedFullRuns pass on recovery!
        cur["stage"] = "stage2-implementing"
        st_path.write_text(json.dumps(cur), encoding="utf-8")
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "non-test retry").returncode, 0)
        before_cnt = len(json.loads(self.tg("status").stdout)["verifiedFullRuns"])
        self.assertEqual(self.tg("run", "--", sys.executable, "-B", "-c", "print('lint ok')").returncode, 0)
        after_cnt = len(json.loads(self.tg("status").stdout)["verifiedFullRuns"])
        self.assertEqual(after_cnt, before_cnt + 1)

        # 7. Real managed runner killed via abort-run --kill succeeds cleanly even when runner settles on SIGTERM!
        runner = subprocess.Popen(
            [sys.executable, "-B", str(TG_CLI), "run", "--", sys.executable, "-B", "-c", "import time; time.sleep(30)"],
            cwd=self.host_wt,
            env={**os.environ, **self.env},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (runner.terminate(), runner.wait(timeout=5)) if runner.poll() is None else None)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            ar_now = json.loads(self.tg("status").stdout).get("activeRun")
            if isinstance(ar_now, dict) and ar_now.get("pgid", 0) > 0:
                break
            time.sleep(0.1)
        r_kill = self.tg("abort-run", "--kill")
        self.assertEqual(r_kill.returncode, 0, r_kill.stderr)
        runner.wait(timeout=5)
        st_after_kill = json.loads(self.tg("status").stdout)
        self.assertIsNone(st_after_kill["activeRun"])
        if st_after_kill["pendingFailureDiagnosis"] is not None:
            self.assertEqual(
                self.tg("record-failure-cause", "--category", "flaky-or-env", "--summary", "aborted sleeper", "--prevention", "none").returncode,
                0,
            )

        # 8. Manual record-full-failure uses canonical suiteKey matching managed run retry!
        self.assertEqual(
            self.tg("record-full-failure", "--command", "echo suite-red", "--tier", "task-full", "--exit-code", "1", "--duration-ms", "5").returncode,
            0,
        )
        manual_hash = json.loads(self.tg("status").stdout)["pendingFailureDiagnosis"]["commandHash"]
        sp_red = test_gate.parse_final_gate_invocation("echo suite-red", None, self.host_wt)
        expected_hash = test_gate.suite_identity_hash(sp_red["cwd"], self.host_wt, sp_red["argv"], sp_red["env_overrides"])
        self.assertEqual(manual_hash, expected_hash)
        self.assertEqual(
            self.tg("record-failure-cause", "--category", "flaky-or-env", "--summary", "clear manual", "--prevention", "none").returncode,
            0,
        )

        # 9. SIGINT sent to managed runner forwards to child process group and settles activeRun cleanly!
        import signal as _sig
        self.assertEqual(self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "sigint test").returncode, 0)
        int_runner = subprocess.Popen(
            [sys.executable, "-B", str(TG_CLI), "run", "--", sys.executable, "-B", "-c", "import time; time.sleep(30)"],
            cwd=self.host_wt,
            env={**os.environ, **self.env},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (int_runner.terminate(), int_runner.wait(timeout=5)) if int_runner.poll() is None else None)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            ar_int = json.loads(self.tg("status").stdout).get("activeRun")
            if isinstance(ar_int, dict) and ar_int.get("pgid", 0) > 0:
                break
            time.sleep(0.1)
        int_runner.send_signal(_sig.SIGINT)
        int_runner.wait(timeout=5)
        st_int = json.loads(self.tg("status").stdout)
        self.assertIsNone(st_int["activeRun"])
        self.assertIsNotNone(st_int["pendingFailureDiagnosis"])

    def test_false_positive_guards_and_missing_hook_fail_open(self):
        # 1. Installed hook command fails open (exit 0, no deny) when script path is deleted!
        temp_script = self.tmp / "ephemeral" / "t3-test-gate.py"
        temp_script.parent.mkdir(parents=True)
        temp_script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        res = test_gate.manage_hooks(
            harnesses=["claude", "antigravity", "codex"],
            mode="install",
            home_dir=self.home,
            script_path=temp_script,
        )
        self.assertTrue(res["ok"])
        claude_cfg = json.loads((self.home / ".claude/settings.json").read_text(encoding="utf-8"))
        installed_cmd = claude_cfg["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("|| exit 0;", installed_cmd)
        temp_script.unlink()
        proc_missing = subprocess.run(
            ["/bin/sh", "-c", installed_cmd],
            input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "pytest"}, "cwd": str(self.host_wt)}),
            text=True,
            capture_output=True,
        )
        self.assertEqual(proc_missing.returncode, 0, proc_missing.stderr)
        self.assertEqual(proc_missing.stdout.strip(), "")

        # Installing from a linked worktree emits an advisory warning without failing
        wt_script = self.host_wt / "t3-test-gate.py"
        wt_script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        try:
            res_wt = test_gate.manage_hooks(
                harnesses=["claude"],
                mode="install",
                home_dir=self.home,
                script_path=wt_script,
            )
            self.assertTrue(res_wt["ok"])
            self.assertIn("linked worktree", res_wt.get("warning", ""))
        finally:
            wt_script.unlink(missing_ok=True)

        # 2. Heredoc bodies containing test commands are ignored; commands AFTER EOF still checked!
        heredoc_safe = [
            "git commit -m \"$(cat <<'EOF'\nfeat: docs\n\ngo test ./...\nEOF\n)\"",
            "cat > ci.sh <<'EOF'\nnpm test\nEOF",
            "cat <<-EOF\n\tpytest\n\tEOF",
            "python3 - <<EOF\npytest\nEOF",
        ]
        for cmd in heredoc_safe:
            r = self.tg("check", "--json", "--command", cmd)
            self.assertEqual(r.returncode, 0, f"heredoc falsely blocked: {cmd} -> {r.stdout}")
            self.assertEqual(json.loads(r.stdout)["tier"], "non-test")
        # Real test command after heredoc closing delimiter MUST still be caught!
        r_after = self.tg("check", "--json", "--command", "cat > ci.sh <<'EOF'\nnpm test\nEOF\npytest")
        self.assertEqual(r_after.returncode, 42)
        self.assertEqual(json.loads(r_after.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")
        # Unquoted heredoc executes $(...) command substitutions in bash -> MUST still be caught!
        r_unq_sub = self.tg("check", "--json", "--command", "cat <<EOF\n$(pytest)\nEOF")
        self.assertEqual(r_unq_sub.returncode, 42)
        self.assertEqual(json.loads(r_unq_sub.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")
        # Quoted heredoc treats $(...) as literal text -> allowed!
        r_q_sub = self.tg("check", "--json", "--command", "cat <<'EOF'\n$(pytest)\nEOF")
        self.assertEqual(r_q_sub.returncode, 0)
        self.assertEqual(json.loads(r_q_sub.stdout)["tier"], "non-test")
        # Arithmetic shift `<<` inside `(( 1 << 2 ))` MUST NOT be treated as a heredoc opener!
        r_arith = self.tg("check", "--json", "--command", "(( 1 << 2 ))\npytest")
        self.assertEqual(r_arith.returncode, 42)
        self.assertEqual(json.loads(r_arith.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")
        # Shell comment mentioning `<<EOF` MUST NOT consume subsequent commands!
        r_comment = self.tg("check", "--json", "--command", "# Example: cat <<EOF\npytest")
        self.assertEqual(r_comment.returncode, 42)
        self.assertEqual(json.loads(r_comment.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")
        # Executable shell heredoc (`bash <<'EOF'\npytest\nEOF`) MUST still be expanded and blocked!
        r_sh_hd = self.tg("check", "--json", "--command", "bash <<'EOF'\npytest\nEOF")
        self.assertEqual(r_sh_hd.returncode, 42)
        self.assertEqual(json.loads(r_sh_hd.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")

        # 3. Test-runner dry/info/compile-only modes classify as non-test!
        info_cmds = [
            "cargo test --no-run",
            "cargo test --list",
            "cargo test --help",
            "pytest --collect-only",
            "pytest --co",
            "pytest --version",
            "python3 -m pytest --help",
            "python3 -m unittest --help",
            "swift test --list-tests",
            "jest --listTests",
            "npx vitest --version",
            "vitest list",
            "vitest --config vitest.config.ts list",
            "npm test --version",
            "npm test -- --listTests",
            "pnpm -r test --help",
            "go test -list .",
            "go test -c",
            "xcodebuild -list",
            "node --test --help",
        ]
        for cmd in info_cmds:
            r = self.tg("check", "--json", "--command", cmd)
            self.assertEqual(r.returncode, 0, f"info/no-run falsely blocked: {cmd} -> {r.stdout}")
            self.assertEqual(json.loads(r.stdout)["tier"], "non-test", f"expected non-test for {cmd}")
        # Maven/Gradle -V prints version and STILL runs tests -> must remain blocked!
        for jvm_v in ("mvn -V test", "gradle -V test"):
            r_jv = self.tg("check", "--json", "--command", jvm_v)
            self.assertEqual(r_jv.returncode, 42, f"{jvm_v} must stay blocked")
            self.assertEqual(json.loads(r_jv.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")
        # npm consumes runner flags before `--`, so `npm test --listTests` STILL runs full suite!
        r_npm_unfwd = self.tg("check", "--json", "--command", "npm test --listTests")
        self.assertEqual(r_npm_unfwd.returncode, 42)
        self.assertEqual(json.loads(r_npm_unfwd.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")
        # Bun 1.x executes tests on --list/--listTests/--showConfig/--version -> only --help/-h is non-test!
        self.assertEqual(self.tg("check", "--json", "--command", "bun test --help").returncode, 0)
        for bun_exec in ("bun test --list", "bun test --listTests", "bun test --showConfig", "bun test --version"):
            r_bun = self.tg("check", "--json", "--command", bun_exec)
            self.assertEqual(r_bun.returncode, 42, f"{bun_exec} must stay blocked")
            self.assertEqual(json.loads(r_bun.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")
        # `vitest run list` uses `list` as a file filter, NOT the `vitest list` subcommand!
        r_vitest_run_list = self.tg("check", "--json", "--command", "vitest run list")
        self.assertEqual(r_vitest_run_list.returncode, 42)
        self.assertEqual(json.loads(r_vitest_run_list.stdout)["tier"], "task-full")
        # Empty `go test -list=` / `-list ""` executes tests rather than listing them!
        for go_empty_list in ("go test -list= ./...", 'go test -list "" ./...'):
            r_go_el = self.tg("check", "--json", "--command", go_empty_list)
            self.assertEqual(r_go_el.returncode, 42, f"{go_empty_list} must stay blocked")
            self.assertEqual(json.loads(r_go_el.stdout)["code"], "REPO_WIDE_FORBIDDEN_IN_STAGE")

        # 4. Read-only inspection of t3-workflow-state.json is allowed; real writes remain blocked!
        readonly_cmds = [
            "cat .git/t3-workflow-state.json 2>/dev/null",
            "cat .git/t3-workflow-state.json 2>&1",
            "ls -la .git/t3-workflow-state.json > /dev/null",
            "jq .testGate .git/t3-workflow-state.json",
            "cp .git/t3-workflow-state.json /tmp",
            "perl -e 'open my $fh, \"<\", \".git/t3-workflow-state.json\"; print while <$fh>'",
            "python3 -c \"import json; print(json.load(open('.git/t3-workflow-state.json'))['stage'])\"",
            "python3 - <<'PY'\nimport json\nprint(json.load(open('.git/t3-workflow-state.json'))['stage'])\nPY",
            "cat > notes.md <<'EOF'\nPath('.git/t3-workflow-state.json').write_text('{}')\nEOF",
        ]
        for cmd in readonly_cmds:
            r = self.tg("check", "--json", "--command", cmd)
            self.assertEqual(r.returncode, 0, f"read-only inspection falsely blocked: {cmd} -> {r.stdout}")

        git_dir = Path(run_cmd(["git", "rev-parse", "--git-dir"], self.host_wt).stdout.strip())
        if not git_dir.is_absolute():
            git_dir = (self.host_wt / git_dir).resolve()
        write_cmds = [
            "echo '{}' > .git/t3-workflow-state.json",
            "echo foo#bar > .git/t3-workflow-state.json",
            "echo '{}'>.git/t3-workflow-state.json",
            "echo '{}'>>.git/t3-workflow-state.json",
            "echo '{}' &>.git/t3-workflow-state.json",
            "echo '{}' >& .git/t3-workflow-state.json",
            "echo '{}' >&.git/t3-workflow-state.json",
            "echo '{}' >>.git/t3-workflow-state.json",
            "tee .git/t3-workflow-state.json",
            "sed -i '' 's/a/b/' .git/t3-workflow-state.json",
            "python3 -c \"open('.git/t3-workflow-state.json', 'w').write('{}')\"",
            "python3 -c \"open('.git/t3-workflow-state.json', 'rb+').write(b'{}')\"",
            "python3 -c \"open('.git/t3-workflow-state.json', mode='wb+')\"",
            "python3 -c \"import os; os.open('.git/t3-workflow-state.json', os.O_WRONLY | os.O_TRUNC)\"",
            "python3 -c \"from os import open; open('.git/t3-workflow-state.json', 577)\"",
            "perl -e 'open my $fh, \">\", \".git/t3-workflow-state.json\"; print $fh \"{}\"'",
            "perl -e 'open FH, \"+<\", \".git/t3-workflow-state.json\"'",
            "ruby -e \"File.open '.git/t3-workflow-state.json', 'w'\"",
            "python3 - <<'PY'\nfrom pathlib import Path\nPath('.git/t3-workflow-state.json').write_text('{}')\nPY",
            f"(cd {self.host_wt} && python3 - <<'PY'\nfrom pathlib import Path\nPath('.git/t3-workflow-state.json').write_text('{{}}')\nPY)",
            "dd if=/dev/zero of=.git/t3-workflow-state.json",
            "cp /tmp/fake .git/t3-workflow-state.json",
            f"cp /tmp/t3-workflow-state.json {shlex.quote(str(git_dir))}",
            f"cp -t {shlex.quote(str(git_dir))} /tmp/t3-workflow-state.json",
        ]
        for cmd in write_cmds:
            r = self.tg("check", "--json", "--command", cmd)
            self.assertEqual(r.returncode, 42, f"state write not blocked: {cmd} -> {r.stdout}")
            self.assertEqual(json.loads(r.stdout)["code"], "STATE_TAMPERING_FORBIDDEN", f"wrong code for {cmd}")

        # 5. Managed `run --command` executes bash syntax cleanly ([[ ]] + source)
        helper_sh = self.tmp / "bash_helper.sh"
        helper_sh.write_text("GREETING=hello_bash\n", encoding="utf-8")
        r_bash = self.tg("run", "--command", f"source {shlex.quote(str(helper_sh))} && [[ \"$GREETING\" == \"hello_bash\" ]]")
        self.assertEqual(r_bash.returncode, 0, r_bash.stderr)


if __name__ == "__main__":
    unittest.main()
