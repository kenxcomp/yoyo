import json
import os
from pathlib import Path
import shlex
import subprocess
from unittest.mock import patch

from build_output_support import BuildFixture, GATE, NOTICE, STATE, row
from test_flow import FlowFixture


class Rows(BuildFixture):
    def setUp(self):
        super().setUp()
        self.path = self.tree("rows")
        self.workflow(self.path)
        self.output = self.tmp / "output"

    def test_optional_keys_and_invalid_values(self):
        value = row(self.output, **{"class": "cache", "platform": "ios", "role": "build"})
        result = self.add(self.path, value)
        self.assertIn("BUILD_OUTPUT_RESULT=added", result)
        self.assertEqual(self.rows(self.path), [value])
        for fields in ({"class": "unknown"}, {"platform": "ios"}, {"role": "build"},
                       {"platform": "IOS", "role": "build"}, {"platform": "ios", "role": "x" * 49},
                       {"source": "hook"}, {"unknown": True}, {"path": "relative"},
                       {"kind": "unknown"}, {"disposition": "deleted"}):
            with self.subTest(fields=fields):
                before = self.workflow_file(self.path).read_bytes()
                self.assertEqual(self.upsert(self.path, row(self.output) | fields).returncode, 2)
                self.assertEqual(self.workflow_file(self.path).read_bytes(), before)

    def test_merge_keeps_omitted_keys_and_matches_aliases(self):
        self.output.mkdir()
        alias = self.tmp / "alias"
        alias.symlink_to(self.output, target_is_directory=True)
        value = row(alias, **{"class": "cache", "platform": "ios", "role": "build"})
        self.add(self.path, value)
        self.assertIn("BUILD_OUTPUT_RESULT=updated", self.add(self.path, row(self.output, "retained")))
        expected = value | {"disposition": "retained"}
        self.assertEqual(self.rows(self.path), [expected])
        before = self.workflow_file(self.path).read_bytes()
        self.assertIn("BUILD_OUTPUT_RESULT=unchanged", self.add(self.path, row(self.output, "retained")))
        self.assertEqual(self.workflow_file(self.path).read_bytes(), before)

    def test_finished_rows_are_preserved_until_reopened(self):
        for disposition in ("cleaned", "retained"):
            with self.subTest(disposition=disposition):
                self.add(self.path, row(self.output, disposition))
                before = self.workflow_file(self.path).read_bytes()
                self.assertIn("BUILD_OUTPUT_RESULT=preserved", self.add(self.path, row(self.output)))
                self.assertEqual(self.workflow_file(self.path).read_bytes(), before)
                self.assertIn("BUILD_OUTPUT_RESULT=reopened", self.add(self.path, row(self.output), "--reopen"))
                self.assertEqual(self.rows(self.path), [row(self.output)])

    def test_evidence_never_becomes_cache(self):
        self.add(self.path, row(self.output, **{"class": "cache"}))
        self.add(self.path, row(self.output, **{"class": "evidence"}))
        before = self.workflow_file(self.path).read_bytes()
        self.assertEqual(self.upsert(self.path, row(self.output, **{"class": "cache"})).returncode, 2)
        self.assertEqual(self.workflow_file(self.path).read_bytes(), before)

    def test_if_absent_only_adds_to_the_expected_state(self):
        flags = ["--if-absent", *self.expectation(self.path)]
        self.assertIn("BUILD_OUTPUT_RESULT=added", self.add(self.path, row(self.output), *flags))
        before = self.workflow_file(self.path).read_bytes()
        self.assertIn("BUILD_OUTPUT_RESULT=unchanged", self.add(self.path, row(self.output, "retained"), *flags))
        self.assertEqual(self.workflow_file(self.path).read_bytes(), before)
        stale_time = ["--if-absent", "--expect-created-at", "2000-01-01T00:00:00Z", *flags[-2:]]
        self.assertEqual(self.upsert(self.path, row(self.tmp / "new"), *stale_time).returncode, 2)
        self.assertEqual(self.workflow_file(self.path).read_bytes(), before)
        self.workflow_state("patch", "--json", '{"stage":"cleaned-up"}', at=self.path)
        before = self.workflow_file(self.path).read_bytes()
        self.assertEqual(self.upsert(self.path, row(self.tmp / "new"), *flags).returncode, 2)
        self.assertEqual(self.workflow_file(self.path).read_bytes(), before)
        self.workflow_state("init", "--force", "--file", self.file({"stage": "completed"}), at=self.path)
        before = self.workflow_file(self.path).read_bytes()
        self.assertEqual(self.upsert(self.path, row(self.tmp / "new"), *flags).returncode, 2)
        self.assertEqual(self.workflow_file(self.path).read_bytes(), before)

    def test_lock_wait_is_limited(self):
        lock = self.workflow_file(self.path).with_name("t3-workflow-state.lock")
        before = self.workflow_file(self.path).read_bytes()
        with self.hold_locks([lock]):
            process = subprocess.Popen(
                ["bash", str(STATE), "upsert-build-output", "--json", json.dumps(row(self.output))],
                cwd=self.path, env={**os.environ, "T3_WF_LOCK_WAIT_MS": "60"},
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            try:
                process.communicate(timeout=1.5)
                status = process.returncode
            except subprocess.TimeoutExpired:
                status = "still waiting for lock"
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
            self.assertEqual(status, 75)
        self.assertEqual(self.workflow_file(self.path).read_bytes(), before)

    def test_every_new_state_has_its_own_root_id(self):
        old = self.state(self.path).get("buildRootId", "")
        self.assertRegex(old, r"^[0-9a-f]{32}$")
        payload = {"stage": "completed", "buildRootId": old}
        self.shim("date", 'case "$*" in *%Y%m%d*) printf "20200101T000000Z\\n";; *) printf "2020-01-01T00:00:00Z\\n";; esac')
        self.workflow_state("init", "--force", "--file", self.file(payload), at=self.path)
        current = self.state(self.path).get("buildRootId", "")
        self.assertRegex(current, r"^[0-9a-f]{32}$")
        self.assertNotEqual(old, current)
        before = self.workflow_file(self.path).read_bytes()
        self.assertEqual(self.process(STATE, "patch", "--json", json.dumps({"buildRootId": old}),
                                      at=self.path).returncode, 2)
        self.assertEqual(self.workflow_file(self.path).read_bytes(), before)
        old_root = self.build_path(self.path)
        created = self.state(self.path)["createdAt"]
        self.workflow_state("reset", "--confirm", "--force", at=self.path)
        self.workflow_state("init", "--file", self.file(payload), at=self.path)
        self.assertEqual(self.state(self.path)["createdAt"], created)
        self.assertNotEqual(self.build_path(self.path).parent, old_root.parent)
        legacy = self.state(self.path)
        del legacy["buildRootId"]
        self.workflow_file(self.path).write_text(json.dumps(legacy))
        flags = self.expectation(self.path)
        result = self.success(self.process(STATE, "ensure-build-root-id", *flags, at=self.path))
        self.assertIn(f"BUILD_ROOT_ID={self.state(self.path)['buildRootId']}", result)
        self.assertNotEqual(current, self.state(self.path)["buildRootId"])

    def test_new_rows_in_foreign_roots_are_refused(self):
        other = self.tree("another")
        self.workflow(other)
        foreign = self.build_path(other)
        alias = self.tmp / "foreign-link"
        alias.symlink_to(foreign)
        before = self.workflow_file(self.path).read_bytes()
        for target in (foreign, alias / "child"):
            for fields in ({}, {"class": "evidence"}, {"class": "cache"}):
                with self.subTest(target=target, fields=fields):
                    self.assertEqual(self.upsert(self.path, row(target, **fields)).returncode, 2)
                    self.assertEqual(self.workflow_file(self.path).read_bytes(), before)


class HookFixture(BuildFixture):
    def host_tree(self):
        path = self.tree("host")
        self.workflow(path, stage="stage2-implementing")
        return path

    def delegate(self, host):
        name = self.tmp / "delegate"
        self.git("worktree", "add", "-q", "-b", "tmp/delegate", name, "HEAD", at=host)
        self.workflow_state("upsert-delegate", "--json", json.dumps({
            "role": "blue", "step": "step2", "generation": 1, "clientRequestId": "delegate-request",
            "hasWorktree": True, "terminalState": "active", "disposition": "active",
            "canonicalWorktreePath": str(name),
        }), at=host)
        return name

    def output_rows(self, path):
        return {value["path"]: value for value in self.rows(path)}


class Root(HookFixture):
    def test_same_key_gives_the_same_registered_path(self):
        host = self.host_tree()
        link = self.tmp / "home-link"
        link.symlink_to(self.home)
        with patch.dict(os.environ, HOME=str(link)):
            output = self.build_path(host)
            before = self.workflow_file(host).read_bytes()
            self.assertEqual(self.build_path(host), output)
        self.assertTrue(output.is_dir())
        self.assertTrue(output.is_relative_to(self.home / ".t3/scratch/build/v1"))
        self.assertEqual(output.parent.name, self.state(host)["buildRootId"])
        self.assertEqual(output.name, "macos__derived-data")
        self.assertEqual((output.parent / ".t3-build-root.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.workflow_file(host).read_bytes(), before)
        self.assertEqual(self.output_rows(host)[str(output)]["class"], "cache")

    def test_delegate_gets_its_own_folder_in_the_host_state(self):
        host = self.host_tree()
        child = self.delegate(host)
        role = "r" * 48
        own = self.build_path(host, role=role)
        delegated = self.build_path(child, role=role)
        self.assertEqual(delegated.parent, own.parent)
        self.assertRegex(delegated.name, rf"^macos__{role[:39]}-[0-9a-f]{{8}}$")
        self.assertEqual(self.build_path(child, role=role), delegated)
        self.assertEqual(set(self.output_rows(host)), {str(own), str(delegated)})
        self.assertFalse(self.workflow_file(child).exists())

    def test_unproven_content_is_refused_and_renewed(self):
        host = self.host_tree()
        output = self.build_path(host)
        content = output / "artifact"
        content.write_text("keep")
        marker = output.parent / ".t3-build-root.json"
        original = marker.read_bytes()
        for foreign in (None, json.loads(original) | {"worktreeRoot": str(self.repo)}):
            with self.subTest(foreign=foreign is not None):
                if foreign is None:
                    marker.unlink()
                else:
                    marker.write_text(json.dumps(foreign))
                before = self.workflow_file(host).read_bytes()
                result = self.build(host)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("--renew", result.stderr)
                self.assertEqual(self.workflow_file(host).read_bytes(), before)
        fresh = self.build_path(host, "--renew")
        self.assertNotEqual(fresh.parent, output.parent)
        self.assertEqual(content.read_text(), "keep")
        old = self.output_rows(host)[str(output.parent)]
        self.assertNotIn("class", old)
        self.add(host, old | {"disposition": "retained"})
        before = self.workflow_file(host).read_bytes()
        self.assertEqual(self.upsert(host, old, "--reopen").returncode, 2)
        self.assertEqual(self.workflow_file(host).read_bytes(), before)

    def test_completed_host_until_a_cleanup_starts(self):
        gid = self.unit()
        host = self.member(gid, state=True)
        self.warning(self.hook("xcodebuild build -sdk macosx", host), "macos__derived-data")
        path = self.build_path(host)
        output = self.tmp / "manual-qa"
        self.success(self.hook(f"xcodebuild build -derivedDataPath {output}", host))
        self.assertIn(str(output), self.output_rows(host))
        self.start_job(gid, host)
        before = self.workflow_file(host).read_bytes()
        self.assertNotEqual(self.build(host, role="new").returncode, 0)
        self.assertNotIn(NOTICE, self.success(self.hook(f"xcodebuild build -derivedDataPath {path}-new", host)))
        self.assertEqual(self.workflow_file(host).read_bytes(), before)


class Hook(HookFixture):
    def setUp(self):
        super().setUp()
        self.path = self.host_tree()
        self.log = self.fake_builders()

    def test_flags_forms_and_directories_are_registered(self):
        sub = self.path / "sub"
        sub.mkdir()
        (self.path / "scripts").mkdir()
        script = self.path / "scripts/build.sh"
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        for harness, command, output, kind, platform in (
            ("claude", "cd sub && xcodebuild build -destination 'generic/platform=iOS' -derivedDataPath ios",
             sub / "ios", "derived-data", "ios"),
            ("codex", "cd sub && swift build --build-path='swift one'",
             sub / "swift one", "other", None),
            ("antigravity", "swift build --scratch-path scratch", self.path / "scratch", "other", None),
            ("claude", "xcodebuild build -sdk iphonesimulator18.2 -derivedDataPath sim",
             self.path / "sim", "derived-data", "ios-simulator"),
            ("claude", "./scripts/build.sh --output-dir products", self.path / "products", "test-output", None),
            ("claude", "xcodebuild build -sdk macosx -derivedDataPath mac",
             self.path / "mac", "derived-data", "macos"),
        ):
            with self.subTest(command=command, harness=harness):
                self.success(self.hook(command, self.path, harness))
                observed = self.output_rows(self.path).get(str(output))
                self.assertIsNotNone(observed, self.rows(self.path))
                self.assertEqual(observed["kind"], kind)
                self.assertEqual(observed["source"], "hook")
                self.assertNotIn("class", observed)
                if platform:
                    self.assertEqual(observed["platform"], platform)
                self.assertFalse(output.exists())

    def test_delegate_build_goes_to_the_host_state(self):
        delegate = self.delegate(self.path)
        for harness in ("claude", "codex", "antigravity"):
            with self.subTest(harness=harness):
                output = self.tmp / harness
                self.success(self.hook(f"xcodebuild build -sdk macosx -derivedDataPath {output}",
                                       delegate, harness))
                observed = self.output_rows(self.path).get(str(output))
                self.assertIsNotNone(observed)
                self.assertRegex(observed["role"], r"^derived-data-[0-9a-f]{8}$")
                self.assertFalse(self.workflow_file(delegate).exists())

    def test_registered_path_is_the_path_the_command_receives(self):
        for index, (value, literal) in enumerate((
            ("'build space'", True), ("build\\ gap", True), ("'build$literal'", True),
            ("""'build"quote'""", True), ("$HOME/build", False), ('"$HOME/build"', False),
            ("~/build", False), ("build-*", False), ("build-{a,b}", False),
            ("$(printf build)", False), ("sh -c 'swift build --build-path nested'", True),
            ('sh -c "swift build --build-path \'$HOME/build\'"', False),
            ('unset HOME; swift build --build-path "$HOME/build"', False),
        )):
            for mode in ("hook", "run"):
                with self.subTest(value=value, mode=mode):
                    directory = self.path / f"case-{index}-{mode}"
                    directory.mkdir()
                    command = value if value.startswith(("sh -c", "unset ")) else f"swift build --build-path {value}"
                    shell = "cd " + shlex.quote(str(directory)) + " && " + command
                    before = self.output_rows(self.path)
                    if mode == "hook":
                        response = self.hook(shell, self.path)
                        if not literal:
                            self.warning(response)
                        self.success(response)
                        self.run_process(["bash", "-c", shell], self.path)
                    else:
                        response = self.process(GATE, "run", "--cwd", directory, "--command", command, at=self.repo)
                        self.success(response)
                        if not literal:
                            self.assertEqual(response.stderr.count(NOTICE), 1)
                    cwd, arguments = json.loads(self.log.read_text().splitlines()[-1])
                    received = str((Path(cwd) / arguments[-1]).resolve())
                    after = self.output_rows(self.path)
                    if literal:
                        self.assertEqual(set(after) - set(before), {received})
                    else:
                        self.assertEqual(after, before)

    def test_missing_derived_data_path_is_warned(self):
        for harness in ("claude", "codex"):
            self.warning(self.hook("xcodebuild build -destination 'platform=macOS'", self.path, harness),
                         "macos__derived-data")
            self.warning(self.hook("xcodebuild build", self.path, harness), "build-root")
        self.assertEqual(json.loads(self.success(self.hook("xcodebuild build", self.path, "antigravity"))), {})
        for flag in ("-version", "-list", "-showBuildSettings"):
            self.assertNotIn(NOTICE, self.success(self.hook(f"xcodebuild {flag}", self.path)))

    def test_second_folder_for_one_key_is_warned(self):
        first, second = (self.tmp / name for name in ("first", "second"))
        for output in (first, second):
            output.mkdir()
        command = "xcodebuild build -sdk macosx -derivedDataPath"
        self.success(self.hook(f"{command} {first}", self.path))
        self.warning(self.hook(f"{command} {second}", self.path), first)
        self.assertEqual(set(self.output_rows(self.path)), {str(first), str(second)})
        for value in self.rows(self.path):
            self.assertNotIn("class", value)
        for flags in ("", '-destination "platform=$PLATFORM"',
                      "-destination 'platform=macOS' -destination 'platform=iOS'"):
            output = self.tmp / f"no-key-{len(self.rows(self.path))}"
            self.success(self.hook(f"xcodebuild build {flags} -derivedDataPath {output}", self.path))
            self.assertNotIn("platform", self.output_rows(self.path)[str(output)])

    def test_protected_targets_are_never_registered(self):
        ok = self.tmp / "ordinary-build"
        self.success(self.hook(f"swift build --build-path {ok}", self.path))
        self.assertIn(str(ok), self.output_rows(self.path))
        tracked = self.path / "tracked"
        tracked.mkdir()
        (tracked / "file").write_text("tracked")
        self.git("add", "tracked", at=self.path)
        for output in (Path("/"), Path("/tmp"), self.home, self.repo, self.path,
                       self.workflow_file(self.path).parent, tracked,
                       self.home / "Library/Developer/Xcode/DerivedData", self.home / "Library/Caches",
                       self.home / ".t3/scratch", self.home / ".t3/userdata/out", self.home / ".codex/out",
                       self.home / ".claude/out"):
            with self.subTest(output=output):
                before = self.workflow_file(self.path).read_bytes()
                self.success(self.hook(f"swift build --build-path {shlex.quote(str(output))}", self.path))
                self.assertEqual(self.workflow_file(self.path).read_bytes(), before)

    def test_wrapper_registers_what_it_executes(self):
        for shell in (False, True):
            name = f"wrapper-{shell}"
            options = (["--command", f"swift build --build-path={name}"] if shell else
                       ["--", "swift", "build", "--build-path", name])
            result = self.process(GATE, "run", "--cwd", self.path, *options, env={"BUILD_EXIT": "17"})
            self.assertEqual(result.returncode, 17, result.stderr)
            cwd, arguments = json.loads(self.log.read_text().splitlines()[-1])
            self.assertEqual(Path(cwd), self.path)
            self.assertEqual(arguments[-1].split("=")[-1], name)
            self.assertIn(str(self.path / name), self.output_rows(self.path))
        before = self.workflow_file(self.path).read_bytes()
        log_before = self.log.read_bytes()
        result = self.process(GATE, "run", "--cwd", self.path, "--",
                              "xcodebuild", "test", "-scheme", "App", "-derivedDataPath", "denied")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.log.read_bytes(), log_before)
        self.assertNotIn(str(self.path / "denied"), self.output_rows(self.path))
        result = self.process(GATE, "run", "--cwd", self.path, "--final-check", "--",
                              "swift", "build", "--build-path", "no-lease")
        self.assertIn("FINAL_CHECK_REQUIRES_ACTIVE_LEASE", result.stderr)
        self.assertNotIn(str(self.path / "no-lease"), self.output_rows(self.path))
        self.assertEqual(self.log.read_bytes(), log_before)
        before = self.workflow_file(self.path).read_bytes()
        lock = self.workflow_file(self.path).with_name("t3-workflow-state.lock")
        with self.hold_locks([lock]):
            result = self.process(GATE, "run", "--cwd", self.path, "--", "swift", "build",
                                  "--build-path", "locked", env={"T3_WF_LOCK_HELD": "1"}, timeout=5)
        self.success(result)
        self.assertEqual(json.loads(self.log.read_text().splitlines()[-1])[1][-1], "locked")
        self.assertEqual(self.workflow_file(self.path).read_bytes(), before)
        state = self.workflow_file(self.path)
        state.write_text("{")
        result = self.process(GATE, "run", "--cwd", self.path, "--", "swift", "build",
                              "--build-path", "damaged", env={"BUILD_EXIT": "17"})
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertEqual(state.read_text(), "{")

    def test_build_into_a_cleaned_path_is_warned(self):
        output = self.tmp / "old-output"
        self.add(self.path, row(output, "cleaned"))
        before = self.workflow_file(self.path).read_bytes()
        self.warning(self.hook(f"swift build --build-path {output}", self.path), output, "--reopen")
        self.assertEqual(self.workflow_file(self.path).read_bytes(), before)


class Approval(FlowFixture):
    def test_hook_row_keeps_and_manual_change_voids_an_approval(self):
        self.meta["implementationAuthorized"] = False
        self.first()
        (self.worker / "approved").write_text("plan")
        incident = dict(event="decision.required", summary="Approve the plan",
                        options=["accept", "pause"], recommendation="accept")
        self.consume(self.child("result", "--incident", self.file("incident", incident)))
        card = self.prepare(1, "--approve-plan", batch="approve")
        output = self.worker / "products"
        response = subprocess.run(
            ["python3", "-B", GATE, "hook", "--harness", "claude"], cwd=self.worker,
            input=json.dumps({"tool_name": "Bash", "tool_input": {
                "command": f"swift build --build-path {shlex.quote(str(output))}"}, "cwd": str(self.worker)}),
            capture_output=True, text=True, timeout=8,
        )
        self.assertEqual(response.returncode, 0, response.stderr)
        state_path = Path(subprocess.check_output(
            ["git", "rev-parse", "--absolute-git-dir"], text=True, cwd=self.worker).strip())
        state = json.loads((state_path / "t3-workflow-state.json").read_bytes())
        self.assertIn(str(output), {value["path"] for value in state["ownership"]["buildOutputs"]})
        self.assertEqual(card, self.prepare(1, "--approve-plan", "--retry", self.request, batch="approve"))
        result = subprocess.run(["bash", STATE, "upsert-build-output", "--json",
                                 json.dumps(row(output, **{"class": "evidence"}))],
                                cwd=self.worker, capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.prepare(1, "--approve-plan", "--retry", self.request, batch="approve", ok=False)


class Preserved(HookFixture):
    def test_three_field_rows_and_plain_commands(self):
        path = self.host_tree()
        value = row(self.tmp / "legacy")
        self.assertIn("BUILD_OUTPUT_COUNT=1", self.add(path, value))
        self.assertEqual(self.rows(path), [value])
        self.assertEqual(json.loads(self.success(self.hook("git status", path))), {})

    def test_unmanaged_and_cleaned_up_worktrees_are_ignored(self):
        path = self.tree("unmanaged")
        command = f"swift build --build-path {self.tmp / 'output'}"
        self.assertEqual(json.loads(self.success(self.hook(command, path))), {})
        self.assertFalse(self.workflow_file(path).exists())
        self.workflow(path, stage="cleaned-up")
        before = self.workflow_file(path).read_bytes()
        self.assertEqual(json.loads(self.success(self.hook(command, path))), {})
        self.assertEqual(self.workflow_file(path).read_bytes(), before)

    def test_decisions_do_not_depend_on_registration(self):
        path = self.host_tree()
        command = f"xcodebuild test -scheme App -derivedDataPath {self.tmp / 'output'}"
        result = json.loads(self.success(self.hook(command, path)))
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(self.rows(path), [])
