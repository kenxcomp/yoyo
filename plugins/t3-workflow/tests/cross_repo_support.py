"""Two real repositories, real workflow commands and saved T3 host results for the cross-repo tests.

Frozen with the contract in references/cross-repo.md. The host shapes come from fixtures/cross-repo-host.json.
Repo A owns the source group. Repo B has a local bare remote with `main` as its default branch.
"""
from copy import deepcopy
import json
import os
import subprocess
import time

from sidebar_support import DISPATCHER, LEAD, LOCAL, ROOT, WORKER, SidebarFixture, git_snapshot
from communication import group_store

SHAPES = json.loads((ROOT / "tests/fixtures/cross-repo-host.json").read_text())
CLI = ROOT / "scripts/t3-cross-repo.py"
FLOW = ROOT / "scripts/t3-flow.py"
AUTONOMOUS = ROOT / "scripts/t3-autonomous-state.sh"
PROJECT_A, PROJECT_B = "project-a", "project-b"
LEAD_B, DISPATCHER_B = "mcp:launch:lead-b", "mcp:launch:dispatcher-b"
LINKED = "env-linked"
OWN_ENVIRONMENT = SHAPES["environmentLinks"]["environmentId"]
BRIEF = {
    "goal": "Expose the export endpoint in Repo B.",
    "lockedDecisions": ["The endpoint is read-only."],
    "nonGoals": ["No change of the storage format."],
    "context": "Repo A shows the export in its dashboard.",
    "contracts": ["GET /export returns one JSON object."],
    "acceptanceEvidence": ["A contract test of GET /export."],
    "assumptions": ["Both repositories release together."],
}
CARD = {
    "title": "Add the export endpoint",
    "goal": "Expose the export endpoint in Repo B.",
    "lockedDecisions": ["The endpoint is read-only."],
    "nonGoals": ["No change of the storage format."],
    "authorization": ["Implementation is authorized. Publishing is not."],
    "workspaceRules": ["Work only in your own worktree."],
    "completionEvidence": ["A contract test of GET /export."],
}


def link(thread, title="Sample"):
    return f"[{title}](t3-thread://v2/{OWN_ENVIRONMENT}/{thread})"


def run_id(thread, ordinal):
    return f"run:thread:{thread.replace(':', '%3A')}:ordinal:{ordinal}"


class CrossRepoFixture(SidebarFixture):
    def setUp(self):
        super().setUp()
        self.other = self.new_repo("repo-b")
        self.remote = self.tmp / "remote-b.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", self.remote)
        self.git(self.other, "remote", "add", "origin", self.remote)
        self.git(self.other, "push", "-q", "origin", "main")
        self.git(self.other, "fetch", "-q", "origin")
        self.git(self.other, "remote", "set-head", "origin", "main")

    def git(self, cwd, *args):
        return self.run_process(["git", *args], cwd).strip()

    def linked_worktree(self, repo, name):
        path = self.tmp / name
        self.git(repo, "worktree", "add", "-q", "--detach", path, "main")
        return path

    # ---- saved host results ----
    def saved(self, value, age=0):
        path = self.file(value)
        if age:
            at = time.time() - age
            os.utime(path, (at, at))
        return path

    def project(self, project, root, title=None, **fields):
        return {**deepcopy(SHAPES["project"]), "id": project, "title": title or project,
                "workspaceRoot": str(root), **fields}

    def rows(self, *more):
        return [self.project(PROJECT_A, self.repo, "Repo A"), self.project(PROJECT_B, self.other, "Repo B"), *more]

    def listing(self, *pages):
        """A saved chain of project pages. Each page is a list of rows."""
        chain, cursor = [], None
        for number, rows in enumerate(pages):
            following = number + 2 if number + 1 < len(pages) else None
            chain.append({"requestedCursor": cursor, "page": {"projects": rows, "nextCursor": following}})
            cursor = following
        return chain

    def selection(self, *how, rows=None):
        """The options that select Repo B, by project ID unless `how` says otherwise."""
        listing = self.listing(self.rows() if rows is None else rows)
        return ["--projects", self.saved(listing), *(how or ("--project", PROJECT_B))]

    def linked_selection(self, project="project-linked", root="/srv/sample/repo-b", *, environment=LINKED):
        listing = self.listing([self.project(project, root, "Linked Repo B")])
        links = {**SHAPES["environmentLinks"], "links": [{"environmentId": environment, "label": "Other Mac"}]}
        return ["--projects", self.saved(self.listing(self.rows()[:1])), "--project", project,
                "--environment", environment, "--environment-links", self.saved(links),
                "--linked-projects", f"{environment}={self.saved(listing)}"]

    def thread(self, thread, project=PROJECT_B, **fields):
        """A `t3_thread_read` result without messages."""
        row = {**deepcopy(SHAPES["thread"]), "threadId": thread, "projectId": project, "link": link(thread),
               "latestRunId": run_id(thread, 1), **fields}
        return {"thread": row, "recentRuns": [], "items": [], "nextPosition": None, "hasMore": False,
                "earlierPosition": None}

    def read(self, thread=LEAD_B, project=PROJECT_B, *, age=0, **fields):
        return ["--read", f"{thread}={self.saved(self.thread(thread, project, **fields), age)}"]

    def deleted(self, thread=LEAD_B):
        return ["--read", f"{thread}={self.saved(SHAPES['deletedThread'])}"]

    # ---- commands ----
    def cross(self, *args, repo=None, expected=0, env=None):
        """Run the CLI while every lock of both repositories is held, and check the rules of every answer."""
        directories = [path / ".git" for path in self.repos]
        locks = sorted(lock for directory in directories
                       for pattern in ("t3-project-groups-v1/**/*.lock", "t3-flow-v1/*.lock")
                       for lock in directory.glob(pattern))
        argv = [*(["env", *(f"{key}={value}" for key, value in env.items())] if env else []),
                "python3", "-B", CLI, *args]
        with self.hold_locks(locks):
            before = [git_snapshot(directory) for directory in directories]
            output = self.run_process(argv, repo or self.repo, expected=expected, timeout=30)
            self.assertEqual([git_snapshot(directory) for directory in directories], before)
        if expected:
            self.assertEqual(output, "")
            return None
        self.assertEqual(len(output.splitlines()), 1, output)
        result = json.loads(output)
        self.assertIsInstance(result.get("outcome"), str)
        if result["outcome"] != "ready":
            self.assertNotIn("hostCall", result)
        if result["outcome"] != "evidence_required":
            self.assertNotIn("calls", result)
        return result

    def refused(self, *args, repo=None):
        """Run a group command that must fail. The group records must not change. Return its message."""
        before = self.records(repo)
        output = self.run_failure(["python3", "-B", FLOW, "group", *args], repo or self.repo)
        self.assertEqual(self.records(repo), before)
        return output

    def run_failure(self, argv, repo):
        process = subprocess.run(list(map(str, argv)), cwd=repo, text=True, capture_output=True, timeout=30)
        self.assertNotEqual(process.returncode, 0, (argv, process.stdout))
        self.assertNotIn("Traceback", process.stderr)
        return process.stderr

    def records(self, repo=None):
        root = group_store.groups_dir(repo or self.repo)
        return {path.name: path.read_bytes() for path in sorted(root.glob("*.json"))}

    def edit(self, gid, change, repo=None):
        """Change a stored group record directly, for damage and for states that no command writes."""
        repo = repo or self.repo
        group = group_store.find_group(repo, group_id=gid)
        with group_store.group_transaction(repo, group["targetRef"], stream=group.get("stream")) as record:
            change(record)

    def group(self, gid, repo=None):
        return group_store.find_group(repo or self.repo, group_id=gid)

    # ---- groups ----
    def source(self, *, dispatcher=DISPATCHER, environment=None, lead_link=None):
        """Repo A's group."""
        extra = ["--lead-link", link(LEAD) if lead_link is None else lead_link]
        extra += ["--environment", environment] if environment else []
        return self.bootstrap(project=PROJECT_A, dispatcher=dispatcher, extra=extra)

    def coordinator(self, lead=LEAD_B, *, target="main", stream=None, dispatcher=None, lead_link=None):
        """An active group in Repo B."""
        extra = ["--lead-link", link(lead) if lead_link is None else lead_link]
        extra += ["--stream", stream] if stream else []
        return self.bootstrap(repo=self.other, lead=lead, project=PROJECT_B, dispatcher=dispatcher, target=target,
                              extra=extra)

    def rotate(self, gid, dispatcher):
        """Replace the Dispatcher. The epoch becomes 2."""
        return self.bind(gid, dispatcher, extra=("--rotate", "--dead-evidence", "test"))

    def autonomous(self, *args, repo=None):
        """Run the real session script and return its KEY=VALUE lines."""
        output = self.run_process(["bash", AUTONOMOUS, *args], repo or self.repo)
        return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)

    def enable(self, gid):
        return self.autonomous("enable", "--group", gid, "--target-ref", "refs/heads/main",
                               "--coordinator", LEAD)

    # ---- routes ----
    def request(self, gid, request="request-1", *, trigger=None, brief=BRIEF):
        return ["--group", gid, "--request-id", request, "--brief", self.file(brief),
                *(["--user-trigger", trigger] if trigger else [])]

    def dispatch(self, gid, *, selection=None, task="task-b", request="request-1", branch="main", card=CARD,
                 trigger=None, extra=(), expected=0):
        return self.cross("dispatch", *(selection or self.selection()), "--branch", branch, "--task", task,
                          "--card", self.file(card), "--group", gid, "--request-id", request,
                          *(["--user-trigger", trigger] if trigger else []), *extra, expected=expected)

    def submit_args(self, planned):
        return ["submit", "--file", self.file(planned["command"]), "--payload", self.file(planned["payload"]),
                "--no-send"]

    def submit_planned(self, planned):
        return self.flow("group", *self.submit_args(planned))

    def command(self, gid, op, command, *, task="task-b", **fields):
        """A group-command object of the user."""
        return {"version": 1, "groupId": gid, "targetRef": "refs/heads/main", "commandId": command, "op": op,
                "authSource": "user-confirmed", "evidenceRef": "test", "taskId": task, **fields}

    def submit_command(self, gid, op, command, *, payload=None, **fields):
        body = self.command(gid, op, command, **fields)
        return self.flow("group", "submit", "--file", self.file(body), "--no-send",
                         *(["--payload", self.file(payload)] if payload is not None else []))

    def owner(self, gid, command, dispatcher=DISPATCHER, epoch=1):
        return ["--group", gid, "--command", command, "--dispatcher", dispatcher, "--epoch", epoch]

    def claimed(self, gid, command, dispatcher=DISPATCHER, epoch=1):
        return self.flow("group", "claim", *self.owner(gid, command, dispatcher, epoch))

    def intent(self, gid, command, dispatcher=DISPATCHER, epoch=1):
        return self.flow("group", "complete", *self.owner(gid, command, dispatcher, epoch),
                         "--status", "dispatched", "--no-send")

    def finish(self, gid, command, *extra, dispatcher=DISPATCHER, epoch=1):
        return self.flow("group", "complete", *self.owner(gid, command, dispatcher, epoch), "--no-send", *extra)

    def worker(self, name, gid, command, dispatcher=DISPATCHER, epoch=1, expected=0):
        """`worker-launch` or `worker-send`."""
        return self.cross(name, *self.owner(gid, command, dispatcher, epoch), expected=expected)

    # ---- the Worker thread ----
    def message(self, text, *, ordinal=1, position=0, thread=WORKER, sender=DISPATCHER, **fields):
        return {**deepcopy(SHAPES["agentMessage"]), "text": text, "position": position, "sourceThreadId": thread,
                "senderThreadId": sender, "runId": run_id(thread, ordinal), "messageId": f"message:mcp:{position}",
                "itemId": f"turn-item:message:{position}", **fields}

    def pages(self, messages, worktree, *, thread=WORKER, project=PROJECT_B, runs=None, size=None, **fields):
        """The saved chain of message pages of a Worker, newest first. `runs` maps run numbers to a status."""
        head = self.thread(thread, project, worktreePath=str(worktree), **fields)["thread"]
        numbers = {int(item["runId"].rsplit(":", 1)[1]) for item in messages if item["runId"]}
        states = {**{number: "completed" for number in numbers}, **(runs or {})}
        recent = [{**deepcopy(SHAPES["run"]), "runId": run_id(thread, n), "ordinal": n, "status": state}
                  for n, state in sorted(states.items(), reverse=True)]
        size = size or max(1, len(messages))
        parts = [messages[max(0, end - size):end] for end in range(len(messages), 0, -size)] or [[]]
        return [{"requestedCursor": parts[number - 1][0]["position"] if number else None, "page": {
                    "thread": deepcopy(head), "recentRuns": recent, "items": part,
                    "nextPosition": part[-1]["position"] if part else None, "hasMore": number > 0,
                    "earlierPosition": part[0]["position"] if number + 1 < len(parts) else None}}
                for number, part in enumerate(parts)]

    def state_args(self, gid, worktree, *extra, task="task-b", thread=WORKER, environment=LOCAL, epoch=1,
                   dispatcher=DISPATCHER):
        return ["--group", gid, "--task", task, "--dispatcher", dispatcher, "--epoch", epoch, "--environment",
                environment, "--remote-thread", thread, "--worktree", worktree, *extra]

    def launched(self, gid, *, task="task-b", request="request-1", selection=None):
        """Submit, claim and record the intent of a declared launch. Return (command ID, hostCall arguments)."""
        planned = self.dispatch(gid, task=task, request=request, selection=selection)
        self.assertEqual(planned["outcome"], "ready")
        command = planned["command"]["commandId"]
        self.submit_planned(planned)
        self.claimed(gid, command)
        self.intent(gid, command)
        result = self.worker("worker-launch", gid, command)
        self.assertEqual(result["outcome"], "ready")
        return command, result["hostCall"]["args"]

    def bound(self, gid, *, task="task-b", request="request-1", thread=WORKER, name="worker-b", awaiting=False):
        """A declared local task with a bound Worker and a completed launch. Return (command ID, worktree, messages)."""
        command, args = self.launched(gid, task=task, request=request)
        worktree = self.linked_worktree(self.other, name)
        messages = [self.message(args["message"], thread=thread)]
        self.flow("group", "remote-state", *self.state_args(
            gid, worktree, "--worker-read", self.file(self.pages(messages, worktree, thread=thread)),
            *(["--awaiting-recheck"] if awaiting else []), task=task, thread=thread))
        self.finish(gid, command)
        return command, worktree, messages

    def question(self, gid, decision="xd-1-launch", *, task="task-b", notification=None, epoch=1):
        return {"version": 1, "groupId": gid, "epoch": epoch, "taskId": task,
                "notificationId": notification or f"n-{decision}-e{epoch}", "kind": "decision.required",
                "terminal": False, "decisionId": decision, "summary": "Choose the format",
                "options": ["JSON", "CSV"], "recommendation": "JSON"}

    def notify_args(self, notification, dispatcher=DISPATCHER):
        return ["notify", "--dispatcher", dispatcher, "--file", self.file(notification), "--no-send"]

    def ask(self, gid, decision="xd-1-launch", **fields):
        return self.flow("group", *self.notify_args(self.question(gid, decision, **fields)))

    # ---- cleanup ----
    def settle_command(self, gid, worktree, *, task="task-b", thread=WORKER, command="settle-b"):
        self.submit_command(gid, "task.settle", command, task=task, workerThreadId=thread,
                            payload={"worktreePath": str(worktree)})
        self.claimed(gid, command)
        return command

    def freeze_args(self, gid, worktree, *, task="task-b", thread=WORKER, command="settle-b", environment=LOCAL):
        return ["freeze-cleanup", *self.owner(gid, command), "--task", task, "--worker-thread", thread,
                "--worktree", worktree, "--environment", environment]

    def settled(self, gid, worktree, *, task="task-b", thread=WORKER, command="settle-b", ordinal=9,
                environment=LOCAL):
        """The complete remote-legacy cleanup of a bound Worker. Return the last answer of settle-cleanup."""
        self.settle_command(gid, worktree, task=task, thread=thread, command=command)
        self.flow("group", *self.freeze_args(gid, worktree, task=task, thread=thread, command=command,
                                             environment=environment))
        run = run_id(thread, ordinal)
        owner = self.owner(gid, command)
        self.flow("group", "bind-cleanup", *owner, "--task", task, "--run", run)
        receipt = {"worktreePath": str(worktree), "cleanupRunId": run, "gitStatusClean": True,
                   "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "80 GiB free"}
        self.flow("group", "cleanup-receipt", "--group", gid, "--command", command, "--thread", thread,
                  "--file", self.file(receipt), "--from-dispatcher", "--dispatcher", DISPATCHER, "--epoch", 1,
                  "--no-send")
        settle = ["settle-cleanup", *owner, "--task", task, "--run", run, "--status", "completed", "--idle"]
        self.assertEqual(self.flow("group", *settle)["action"], "organize_once")
        result = self.flow("group", *settle, "--confirm-organized")
        self.finish(gid, command)
        return result


class ObservedRuns:
    """For tests about the group protocol: the scheduler has observed the end of the last run before each send."""

    def end_runs(self, command):
        """A choice or steer has to wait for the end of the run before it (wip-cap.md)."""
        for lease in self.flow("wip", "inspect")["leases"]:
            if lease["threadId"] and command not in lease["commands"]:
                deleted = {"environmentId": LOCAL, "threadId": lease["threadId"], "error": {
                    "_tag": "OrchestratorMcpFailure", "code": "thread_not_found", "message": "The thread does not exist."}}
                self.flow("wip", "observe", "--admission", lease["admissionId"], "--file", self.file(deleted))

    def intent(self, gid, command, *owner):
        self.end_runs(command)
        return super().intent(gid, command, *owner)

    def finish(self, gid, command, *extra, **owner):
        if "dispatched" in extra:
            self.end_runs(command)
        return super().finish(gid, command, *extra, **owner)
