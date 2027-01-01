"""Fixtures for real gate, process, and flow integration tests."""
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from unittest.mock import patch

from home_isolation import isolate_home
import test_test_gate as existing
from policy.process_identity import System

ROOT = existing.ROOT
CR = ROOT.parent / "t3-cr-loop/scripts/t3-cr-state.sh"
BASELINE = "288cc153e85bfb8043cdfc6f3af70f65f7cd1226"


class CheckpointClock(System):
    """Only waiting takes time, so neither the arranged race nor a busy machine uses up a time limit."""

    now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        super().sleep(seconds)
        self.now += seconds


def load_script(name):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git_dir(repo):
    return Path(subprocess.check_output(["git", "rev-parse", "--absolute-git-dir"], cwd=repo, text=True).strip())


def workflow_file(repo):
    return git_dir(repo) / "t3-workflow-state.json"


def read_gate(repo):
    return json.loads(workflow_file(repo).read_text())["testGate"]


def seed_gate(repo, **fields):
    path = workflow_file(repo)
    state = json.loads(path.read_text())
    state["testGate"].update(fields)
    path.write_text(json.dumps(state))


def drop_new_keys(repo):
    """Make the state readable for the baseline, which refuses the keys that it does not know."""
    path = workflow_file(repo)
    state = json.loads(path.read_text())
    gate = state["testGate"]
    gate.pop("timedOutRuns", None)
    for record in filter(None, (gate["lease"], gate["activeRun"])):
        for key in ("issuedRevision", "runnerStart", "groupStart", "watch"):
            record.pop(key, None)
    path.write_text(json.dumps(state))


class GateFixture:
    def setUp(self):
        isolate_home(self)
        existing.WorkflowTestGateIntegrationTests.setUp(self)
        self.env["T3_TEST_POLICY_CONFIG"] = str(self.home / ".config/t3-workflow/test-policy.json")
        self.env["T3_CR_LOOP_CONFIG"] = str(self.home / ".config/t3-cr-loop/config.json")

    tg = existing.WorkflowTestGateIntegrationTests.tg

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        return result.stdout

    def status(self):
        return json.loads(self.ok(self.tg("status")))

    def unlock(self, *extra):
        return self.tg("unlock-final", "--purpose", "stage2-final", "--reason", "integration fixture", *extra)

    def override(self, *extra):
        return self.tg("grant-override", "--reason", "integration fixture", *extra)

    def git(self, *args, cwd=None):
        return self.ok(existing.run_cmd(["git", *args], cwd or self.host_wt, env=self.env)).strip()

    def cr(self, *args):
        return existing.run_cmd(["bash", str(CR), *args], self.host_wt, env=self.env)

    def converge(self):
        self.ok(self.cr("init"))
        clean = self.tmp / "clean.json"
        verdict = dict(summary="Clean.", verdict="clean", findings=[], step_back=[], out_of_scope=[])
        clean.write_text(json.dumps(verdict))
        for purpose in ("initial-full", "confirmation-full"):
            owner = "integration"
            output = self.ok(self.cr("prepare", "--purpose", purpose, "--mode", "full",
                                     "--base", "main", "--slots", "s1", "--owner", owner))
            directory = next(line.split("=", 1)[1] for line in output.splitlines() if line.startswith("ROUND_DIR="))
            slot = (directory, "--slot", "s1", "--attempt", "1", "--owner", owner)
            self.ok(self.cr("claim-slot", *slot, "--provider", "codex", "--model", "gpt-6.2-sol",
                            "--options-json", "{}"))
            self.ok(self.cr("record-dispatch", *slot, "--task-id", purpose, "--child-thread-id", "child-" + purpose))
            self.ok(self.cr("record-result", *slot, "--task-id", purpose, "--input", str(clean)))
            self.ok(self.cr("finish", directory, "--merged", str(clean)))
        self.ok(self.cr("mark-converged", "--base", "main"))

    def xcode(self):
        binary = self.tmp / "xcodebuild"
        self.xcode_log = self.tmp / "xcode-args"
        binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$XCODE_LOG"\nexit "${XCODE_EXIT:-0}"\n')
        binary.chmod(0o755)
        self.env.update(PATH=f"{self.tmp}:{os.environ['PATH']}", XCODE_LOG=str(self.xcode_log))

    def user_policy(self, **fields):
        path = self.home / ".config/t3-workflow/test-policy.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"v": 1, **fields}))

    def start(self, args, *, session=False):
        process = subprocess.Popen(
            args, cwd=self.host_wt, env={**os.environ, **self.env}, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=session,
        )
        self.addCleanup(self.reap, process, session)
        return process

    @staticmethod
    def reap(process, session):
        if process.poll() is None:
            if session:
                try:
                    if os.getpgid(process.pid) == process.pid:
                        os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                process.kill()
        process.communicate(timeout=10)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.02)
        self.fail("Timed out waiting for the fixture to become ready")

    def live_run(self, *, resistant=False, wrapper=()):
        ready = self.tmp / f"ready-{time.monotonic_ns()}"
        payload = (
            "import os, pathlib, signal, subprocess, sys; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN if sys.argv[2] == 'True' else signal.SIG_DFL); "
            "child = subprocess.Popen([sys.executable, '-B', '-c', 'import signal; signal.pause()']); "
            "ready = pathlib.Path(sys.argv[1]); tmp = ready.with_suffix('.tmp'); "
            "tmp.write_text(f'{os.getpgrp()} {os.getpid()} {child.pid}'); tmp.rename(ready); signal.pause()"
        )
        command = [*wrapper, sys.executable, "-B", "-c", payload, str(ready), str(resistant)]
        runner = self.start([sys.executable, "-B", str(existing.TG_CLI), "run", "--", *command])

        def stop_group():
            if not ready.exists():
                return
            group, *pids = map(int, ready.read_text().split())
            if group <= 1 or group == os.getpgrp():
                return
            for pid in pids:
                try:
                    if os.getpgid(pid) == group:
                        os.killpg(group, signal.SIGKILL)
                        break
                except ProcessLookupError:
                    continue

        self.addCleanup(stop_group)
        self.wait_for(ready.exists)
        self.wait_for(lambda: (read_gate(self.host_wt).get("activeRun") or {}).get("pgid"))
        group, *pids = map(int, ready.read_text().split())
        active = read_gate(self.host_wt)["activeRun"]
        self.assertEqual(active["pgid"], group)
        self.close_fixture_group = stop_group
        return runner, active, tuple(pids)


def baseline(target):
    target.mkdir()
    archive = subprocess.check_output(["git", "archive", BASELINE, "plugins/t3-workflow", "plugins/t3-cr-loop"],
                                      cwd=existing.REPO_ROOT)
    subprocess.run(["tar", "-xf", "-", "-C", target], input=archive, check=True, timeout=15)
    return target / "plugins/t3-workflow"


def seed_policy(case, **fields):
    policy = case.main / ".t3-test-policy.json"
    policy.write_text(json.dumps({"v": 1, **fields}))
    case.git("add", policy.name, cwd=case.main)
    case.git("commit", "-qm", "Pin fixture policy", cwd=case.main)
    base_sha = case.git("rev-parse", "HEAD", cwd=case.main)
    case.git("merge", "--ff-only", "main")
    path = workflow_file(case.host_wt)
    state = json.loads(path.read_text())
    state["taskMeta"]["expectedBaseSha"] = base_sha
    path.write_text(json.dumps(state))

@contextmanager
def host_environment(case):
    previous = Path.cwd()
    try:
        os.chdir(case.host_wt)
        with patch.dict(os.environ, case.env):
            yield
    finally:
        os.chdir(previous)
