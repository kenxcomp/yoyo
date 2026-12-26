"""Synthetic records shared by the settlement and retirement CLI tests."""

from hashlib import sha256
import json
import shlex
import subprocess

from retirement_support import DISPATCHER, ROOT, TASK, WORKER
from sidebar_support import git_snapshot


class SettlementSupport:
    def flow_process(self, *args):
        return subprocess.run(
            ["python3", "-B", str(ROOT / "scripts/t3-flow.py"), *map(str, args)],
            cwd=self.repo, capture_output=True, text=True, timeout=25,
        )

    def snapshot(self):
        return {path: (mode, content) for path, (mode, _, content) in
                git_snapshot(self.repo / ".git").items()}

    def group_file(self, gid):
        directory = self.repo / ".git/t3-project-groups-v1/groups"
        return next(path for path in directory.glob("*.json") if json.loads(path.read_bytes())["groupId"] == gid)

    def flow_file(self, gid, task=TASK):
        key = json.dumps([self.record(gid)["groupScopeId"], task], separators=(",", ":"))
        return self.repo / ".git/t3-flow-v1" / (sha256(key.encode()).hexdigest() + ".json")

    def publication(self, gid, path, *, task=TASK, receipt="publication", head=None, **fields):
        directory = self.repo / ".git/t3-project-groups-v1/receipts"
        directory.mkdir(mode=0o700, exist_ok=True)
        key = sha256(json.dumps(task).encode()).hexdigest()[:16]
        sidecar = directory / f"pub-{gid}-{key}-{receipt}.json"
        # Model the older Worker sidecar format, which can omit payloadDigest.
        sidecar.write_text(json.dumps({
            "version": 2, "kind": "pr.published", "groupId": gid, "taskId": task,
            "receiptId": receipt, "head": head or self.git("rev-parse", "HEAD", at=path),
            "prUrl": "https://github.com/sample/repo/pull/31", **fields,
        }))
        sidecar.chmod(0o600)
        return sidecar

    def question(self, gid, decision, *, task=TASK, **fields):
        return self.flow("group", "notify", "--dispatcher", DISPATCHER, "--no-send",
                         "--file", self.file({
                             "version": 1, "groupId": gid, "epoch": 1, "taskId": task,
                             "notificationId": f"notify-{decision}", "kind": "decision.required",
                             "terminal": False, "decisionId": decision, "summary": "Choose an option",
                             "options": ["First", "Second"], "recommendation": "First", **fields,
                         }))

    def submit_command(self, gid, command, op, *, task=TASK, payload=None, **fields):
        body = self.file({
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": command, "op": op, "authSource": "user-confirmed",
            "evidenceRef": "test", "taskId": task, **fields,
        })
        args = ["--payload", self.file(payload)] if payload else []
        return self.flow("group", "submit", "--file", body, "--no-send", *args)

    def hold(self, gid, command="held-steer", *, task=TASK, worker=WORKER,
             op="task.steer", payload=None, **fields):
        if op == "task.steer":
            fields.setdefault("summary", "Synthetic steering")
        self.submit_command(gid, command, op, task=task, workerThreadId=worker, payload=payload, **fields)
        self.group_flow(gid, "claim", command)
        return self.group_flow(gid, "complete", command, "--status", "held",
                               "--error", "Synthetic hold", "--no-send")["command"]

    def finish_task(self, gid, *, task=TASK, worker=WORKER, path):
        command = f"settle-{task}"
        self.submit_command(gid, command, "task.settle", task=task, workerThreadId=worker,
                            payload={"worktreePath": str(path)})
        job = self.start_settle(gid, command)
        self.assertEqual(self.git("status", "--porcelain", at=path), "")
        data = {"worktreePath": str(path), "gitStatusClean": True, "removedWorktrees": [],
                "deletedBranches": [], "diskFreeSummary": "80 GiB free"}
        receipt = self.flow("group", "cleanup-receipt", "--group", gid, "--command", command,
                            "--thread", worker, "--file", self.file(data), "--no-send")
        self.run_process(shlex.split(receipt["delivery"]["ackCommand"]), self.repo)
        self.host.finish(worker)
        self.end_settle(job)
        return job

    def declared_member(self, gid, *, environment, task=TASK, worker=WORKER):
        project = f"target-{environment}"
        if environment == "local":
            target = self.new_repo("target")
            repository = str(target / ".git")
            path = self.tmp / "target-worker"
            self.git("worktree", "add", "-q", "--detach", path, "main", at=target)
        else:
            target = f"/remote/{project}"
            repository = None
            path = f"{target}/worker"
        command = f"declare-{task}"
        message = f"[t3-xrepo:{gid}:{command}]\nSynthetic cross-repository task"
        self.submit_command(gid, command, "task.launch", task=task, transportMode="remote-legacy",
                            payload={"crossRepo": {"version": 1, "projectId": project, "repository": repository,
                                                  "workspaceRoot": str(target), "environmentId": environment,
                                                  "targetBranch": "main"},
                                     "launch": {"title": "Synthetic target task", "message": message}})
        self.claim(gid, command)
        self.group_flow(gid, "complete", command, "--status", "dispatched", "--no-send")
        self.host.add(worker, project=project, environment=environment, worktreePath=str(path), runCount=0)
        self.host.message(worker, message, environment=environment)
        self.host.finish(worker, environment)
        pages = [{"requestedCursor": None, "page": self.host.pages(worker, environment)[0]}]
        self.flow("group", "remote-state", "--group", gid, "--task", task, "--dispatcher", DISPATCHER,
                  "--epoch", 1, "--environment", environment, "--remote-thread", worker, "--worktree",
                  path, "--status", "running", "--worker-read", self.file(pages))
        self.complete(gid, command)
        return project, path
