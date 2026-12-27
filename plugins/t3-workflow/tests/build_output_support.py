"""Real CLI fixtures with isolated repositories, HOME and system paths."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from retirement_support import ROOT, WORKER, RetirementFixture
from settlement_support import SettlementSupport

FLOW = ROOT / "scripts/t3-flow.py"
STATE = ROOT / "scripts/t3-workflow-state.sh"
GATE = ROOT / "scripts/t3-test-gate.py"
NOTICE = "[T3_BUILD_OUTPUT]"


def row(path, disposition="active", **fields):
    return {"path": str(path), "kind": "other", "disposition": disposition, **fields}


def entry(path, disposition="retained", **fields):
    return {"path": str(path), "disposition": disposition, **fields}


def allocated_file(path, blocks):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = os.urandom(4096 * 256)
    with path.open("wb") as handle:
        while blocks:
            count = min(blocks, 256)
            handle.write(data[:count * 4096])
            blocks -= count
    return path.stat().st_blocks * 512


class BuildFixture(SettlementSupport, RetirementFixture):
    def setUp(self):
        super().setUp()
        self.home = Path(os.environ["HOME"])

    def process(self, script, *args, at=None, data=None, env=None, timeout=18):
        launcher = ["bash"] if script == STATE else ["python3", "-B"]
        return subprocess.run(
            [*launcher, str(script), *map(str, args)], cwd=at or self.repo,
            input=None if data is None else json.dumps(data), capture_output=True,
            text=True, env={**os.environ, **(env or {})}, timeout=timeout,
        )

    def success(self, result):
        self.assertEqual(result.returncode, 0, (result.args, result.stdout, result.stderr))
        return result.stdout

    def state(self, path):
        return json.loads(self.workflow_file(path).read_bytes())

    def edit_state(self, path, **changes):
        file = self.workflow_file(path)
        file.write_text(json.dumps({**self.state(path), **changes}))

    def rows(self, path):
        return self.state(path)["ownership"]["buildOutputs"]

    def upsert(self, path, value, *flags, **kwargs):
        return self.process(STATE, "upsert-build-output", "--json", json.dumps(value),
                            *flags, at=path, **kwargs)

    def add(self, path, value, *flags):
        return self.success(self.upsert(path, value, *flags))

    def expectation(self, path):
        state = self.state(path)
        return ["--expect-created-at", state["createdAt"], "--expect-build-root-id",
                state.get("buildRootId", "none")]

    def build(self, path, *flags, platform="macos", role="derived-data"):
        return self.process(FLOW, "build-root", "--platform", platform, "--role", role, *flags, at=path)

    def build_path(self, path, *flags, **kwargs):
        output = self.success(self.build(path, *flags, **kwargs)).strip()
        self.assertTrue(Path(output).is_absolute(), output)
        return Path(output)

    def report(self, path, receipt=None):
        args = [] if receipt is None else ["--receipt", self.file(self.receipt({"worktreePath": path}, **receipt))]
        result = self.flow("build-outputs", *args, repo=path)
        self.assertEqual(result.get("version"), 1, result)
        return result

    def hook(self, command, path, harness="claude", **kwargs):
        data = {"cwd": str(path), "tool_input": {"command": command}}
        if harness == "antigravity":
            data = {"cwd": str(path), "toolCall": {"name": "run_command", "args": {"CommandLine": command}}}
        else:
            data["tool" if harness == "codex" else "tool_name"] = "Bash"
        return self.process(GATE, "hook", "--harness", harness, at=path, data=data, **kwargs)

    def warning(self, result, *paths):
        output = json.loads(self.success(result) or "{}")
        hook = output.get("hookSpecificOutput", {})
        notice = hook.get("additionalContext", "")
        self.assertEqual(notice.count(NOTICE), 1, output)
        self.assertTrue(notice.startswith(NOTICE), notice)
        self.assertEqual(hook.get("hookEventName"), "PreToolUse")
        for key in ("decision", "permissionDecision"):
            self.assertNotIn(key, output)
            self.assertNotIn(key, hook)
        for path in paths:
            self.assertIn(str(path), notice)
        return notice

    def fake_builders(self):
        for name in ("swift", "xcodebuild"):
            path = self.bin / name
            path.write_text("#!/usr/bin/env python3\nimport json, os, sys\n"
                            "with open(os.environ['BUILD_ARGUMENTS'], 'a') as log:\n"
                            "    print(json.dumps([os.getcwd(), sys.argv[1:]]), file=log)\n"
                            "sys.exit(int(os.environ.get('BUILD_EXIT', '0')))\n")
            path.chmod(0o755)
        log = self.tmp / "arguments.jsonl"
        os.environ["BUILD_ARGUMENTS"] = str(log)
        return log

    def job(self, *, state=True):
        gid = self.unit()
        path = self.member(gid, state=state)
        return path, self.start_job(gid, path)

    def built_job(self):
        """A cleanup of a task that has a managed folder. No folder can be added once the cleanup exists."""
        gid = self.unit()
        path = self.member(gid, state=True)
        output = self.build_path(path)
        return path, self.start_job(gid, path), output

    def start_job(self, gid, path, *, command="settle-build", **payload):
        self.submit_command(gid, command, "task.settle", workerThreadId=WORKER,
                            payload={"worktreePath": str(path), **payload})
        return self.start_settle(gid, command)

    def receipt(self, job, **fields):
        return {"worktreePath": str(job["worktreePath"]), "gitStatusClean": True,
                "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "80 GiB free", **fields}

    def receipt_process(self, job, receipt, *extra, env=None):
        return self.process(FLOW, "group", "cleanup-receipt", "--group", job["gid"],
                            "--command", job["command"], "--thread", job["worker"],
                            "--file", self.file(receipt), "--no-send", *extra, env=env)

    def submit_receipt(self, job, *extra, **fields):
        return json.loads(self.success(self.receipt_process(job, self.receipt(job, **fields), *extra)))

    def receipt_path(self, job, attempt=None):
        name = f"cleanup-{job['gid']}-{job['command']}"
        if attempt is not None:
            name = f"refused-{name}-{attempt}"
        return self.repo / ".git/t3-project-groups-v1/receipts" / f"{name}.json"

    def settle_args(self, job, *extra, status="completed"):
        group = self.record(job["gid"])
        return ["group", "settle-cleanup", "--group", job["gid"], "--command", job["command"],
                "--dispatcher", group["activeDispatcherThreadId"], "--epoch", group["epoch"],
                "--task", job["task"], "--run", job["run"], "--status", status, "--idle", *extra]

    def settle(self, job, *extra, status="completed"):
        return self.flow(*self.settle_args(job, *extra, status=status))

    def intent(self, job):
        return self.record(job["gid"])["tasks"][job["task"]]["cleanupIntent"]

    @contextmanager
    def instrument(self, source):
        directory = self.tmp / "instrumentation"
        directory.mkdir(exist_ok=True)
        (directory / "sitecustomize.py").write_text(source)
        with patch.dict(os.environ, PYTHONPATH=str(directory)):
            yield
