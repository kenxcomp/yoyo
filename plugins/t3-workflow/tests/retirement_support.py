"""Real repositories, real workflow commands and a modelled T3 host for the retirement tests.

Frozen with the contract in references/coordinator-cleanup.md. The host keeps the rules of
fixtures/sidebar-host.json and fixtures/retirement-host.json.
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import subprocess
import time
from unittest.mock import patch

from sidebar_support import (
    DISPATCHER, LEAD, LOCAL, PROJECT, ROOT, TASK, WORKER, HostRefused, MemoryHost, SidebarFixture, git_snapshot,
)
from communication import group_store
from communication.contracts import digest

SHAPES = json.loads((ROOT / "tests/fixtures/retirement-host.json").read_text())
CLI = ROOT / "scripts/t3-coordinator-cleanup.py"
WORKFLOW = ROOT / "scripts/t3-workflow-state.sh"
AUTONOMOUS = ROOT / "scripts/t3-autonomous-state.sh"
LEDGER = "t3-coordinator-cleanup-v1"
ORIGIN = "https://github.com/sample/repo"
READ_ONLY = ("scope", "collect", "preflight", "status", "check-inputs")
REMOVABLE = ("integrated", "ported", "approved-discard", "replay-evidence-saved")


def iso(milliseconds):
    at = datetime.fromtimestamp(milliseconds / 1000, timezone.utc)
    return at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{milliseconds % 1000:03d}Z"


class RetirementHost(MemoryHost):
    """`MemoryHost` with messages, run times, schedules, PRs and calls by tool name."""

    def __init__(self):
        super().__init__()
        self.items, self.runs, self.schedules, self.prs = {}, {}, [], []
        self.calls = []         # every mutation the host was asked for, as (tool, args)
        self.accepted = {}      # clientRequestId -> run
        self.refuse_next = None  # reason of one refusal
        self.before_call = None  # one callable that runs between the last read and the next call
        self.projects = {PROJECT}  # the host refuses a listing of any other project
        self._clock = self._position = 0

    def now(self):
        """Strictly increasing real time, so that no two events are simultaneous."""
        self._clock = max(self._clock + 1, time.time_ns() // 1_000_000)
        return self._clock

    def add(self, thread, *, environment=LOCAL, **fields):
        row = super().add(thread, environment=environment, **fields)
        key = environment, thread
        self.items[key], self.runs[key] = [], []
        self.projects.add(row["projectId"])
        for number in range(1, row["runCount"] + 1):
            ordinal = number + self.offsets[key]
            at = self.now()
            self._run(key, ordinal, at, status="completed", completedAt=iso(at))
            self._item(key, self.run_id(thread, ordinal), at, f"Work {ordinal}", createdBy="agent", creationSource="mcp")
        return row

    def _run(self, key, ordinal, at, **fields):
        self.runs[key].append({**SHAPES["run"], "runId": self.run_id(key[1], ordinal), "ordinal": ordinal,
                               "requestedAt": iso(at), "startedAt": iso(at), "completedAt": None, **fields})

    def _item(self, key, run, at, text, **fields):
        self._position += 1
        item = {**deepcopy(SHAPES["userMessage"]), "position": self._position, "sourceThreadId": key[1],
                "itemId": f"turn-item:{self._position}", "messageId": f"message:{self._position}", "runId": run,
                "text": text, "updatedAt": iso(at), **fields}
        self.items[key].append(item)
        return item

    def message(self, thread, text, *, pending=False, queued=False, environment=LOCAL, **fields):
        """A message that starts a run, or stays `pending`. An active run ends first. `queued` waited before it started.

        Without fields an agent wrote it. `say` writes as the person in the app.
        """
        key = environment, thread
        if self.thread(thread, environment)["activeRunId"] and not pending:
            self.finish(thread, environment)
        run = super().send(thread, queued=pending, environment=environment)
        at = self.now()
        self._run(key, int(run.rpartition(":")[2]), at, status="queued" if pending else "running")
        if pending:
            self.runs[key][-1]["startedAt"] = None
        self._item(key, run, self.now() if queued else at, text,
                   **{"createdBy": "agent", "creationSource": "mcp", "senderThreadId": DISPATCHER, **fields})
        return run

    def say(self, text, thread=LEAD, **fields):
        fields = {"createdBy": "user", "creationSource": "web", **fields}
        run = self.message(thread, text, **fields)
        if "senderThreadId" not in fields:
            self.items[LOCAL, thread][-1].pop("senderThreadId")
        return run

    def send(self, thread, *, queued=False, environment=LOCAL):
        return self.message(thread, "Message", pending=queued, environment=environment)

    def reply(self, thread, text, environment=LOCAL):
        self._item((environment, thread), self.thread(thread, environment)["activeRunId"], self.now(), text,
                   type="assistant_message", createdBy="agent", creationSource="provider")

    def finish(self, thread, environment=LOCAL, status="completed"):
        active = self.thread(thread, environment)["activeRunId"]
        for run in self.runs[environment, thread]:
            if run["runId"] == active:
                run.update(status=status, completedAt=iso(self.now()))
        super().finish(thread, environment)
        self.thread(thread, environment)["status"] = status

    def pages(self, thread, environment=LOCAL, size=20):
        """Every message page, newest page first."""
        rows, pages = deepcopy(self.items[environment, thread]), []
        while rows or not pages:
            part, rows = rows[-size:], rows[:-size]
            pages.append({**self.read(thread, environment), "messages": None, "items": part,
                          "recentRuns": deepcopy(self.runs[environment, thread][::-1][:50]),
                          "hasMore": bool(pages), "nextPosition": part[-1]["position"] if part else 0,
                          "earlierPosition": part[0]["position"] if rows else None})
        return pages

    def call(self, tool, args, caller=LEAD):
        """Execute one mutation. Return its result or raise HostRefused."""
        if self.before_call:
            hook, self.before_call = self.before_call, None
            hook()
        self.calls.append((tool, deepcopy(args)))
        if self.refuse_next:
            reason, self.refuse_next = self.refuse_next, None
            raise HostRefused(reason)
        if tool == "delete_scheduled_task":
            found = [row for row in self.schedules if row["scheduledTaskId"] == args["scheduledTaskId"]]
            if not found:
                raise HostRefused("not found")
            self.schedules.remove(found[0])
            return {"deleted": True}
        if tool == "t3_thread_send":
            request, env = args["clientRequestId"], args.get("environmentId", LOCAL)
            if request not in self.accepted:
                busy = bool(self.thread(args["threadId"], env)["activeRunId"])
                self.accepted[request] = self.message(args["threadId"], args["message"], environment=env,
                                                      pending=busy, senderThreadId=caller)
            return {"runId": self.accepted[request]}
        self.apply({"tool": tool, "args": args}, caller)
        return {"ok": True}

    def apply(self, entry, caller):
        args = entry["args"]
        row = self.thread(args.get("threadId", caller), args.get("environmentId", LOCAL))
        if args["action"] == "unpin":
            row["pinned"] = False
            return
        super().apply(entry, caller)
        if args["action"] == "settle":
            row["pinned"] = False
        elif args["action"] == "archive":
            for run in self.runs[args.get("environmentId", LOCAL), row["threadId"]]:
                if run["status"] in ("queued", "running"):
                    run.update(status="cancelled", completedAt=iso(self.now()))

    def schedule(self, scheduled, thread=LEAD, **fields):
        self.schedules.append({**deepcopy(SHAPES["schedule"]), "scheduledTaskId": scheduled,
                               "boundThreadId": thread, **fields})

    def pr(self, number, branch, head, *, state="MERGED", base="main", origin=ORIGIN):
        row = {"url": f"{origin}/pull/{number}", "state": state, "baseRefName": base, "headRefName": branch,
               "headRefOid": head}
        self.prs.append(row)
        return row


class RetirementFixture(SidebarFixture):
    """One Coordinator `LEAD` in a real repository. Every CLI call checks the output form and the read-only promise."""

    def setUp(self):
        super().setUp()
        # A test never reaches the real host: these commands fail, and `local_calls` shows that they ran.
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.shim_log = self.tmp / "local-calls"
        for name in ("t3", "gh", "acp-mcp-call"):
            self.shim(name, "exit 1")
        path = patch.dict(os.environ, PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}")
        path.start()
        self.addCleanup(path.stop)
        self.host = RetirementHost()
        for name, value in (("user.name", "Test"), ("user.email", "test@example.invalid"),
                            ("commit.gpgsign", "false"), ("remote.origin.url", ORIGIN + ".git")):
            self.git("config", name, value)
        self.host.add(LEAD, worktreePath=str(self.repo), branch="main")
        self.host.say("Retire this Coordinator")
        self.outputs = 0
        self.before_cleanup = None  # one callable that runs in the Worker's turn before `check-inputs`

    def shim(self, name, body):
        path = self.bin / name
        path.write_text(f'#!/bin/sh\nprintf "%s\\n" "{name} $*" >> {shlex.quote(str(self.shim_log))}\n{body}\n')
        path.chmod(0o755)

    def local_calls(self):
        return self.shim_log.read_text().splitlines() if self.shim_log.exists() else []

    @contextmanager
    def traced_git(self):
        """Record the folder and arguments of every Git command of the CLIs."""
        real = self.run_process(["/usr/bin/which", "git"], self.repo).strip()
        log, path = self.tmp / "git-calls", self.bin / "git"
        calls = []
        path.write_text(f'#!/bin/sh\nprintf "%s\\t%s\\n" "$PWD" "$*" >> {shlex.quote(str(log))}\nexec {real} "$@"\n')
        path.chmod(0o755)
        try:
            yield calls
        finally:
            path.unlink()
            if log.exists():
                calls.extend(log.read_text().splitlines())
                log.unlink()

    # Repository and records

    def git(self, *args, at=None, expected=0):
        return self.run_process(["git", *args], at or self.repo, expected=expected).strip()

    def commit(self, at, name, text="text\n", message=None):
        (Path(at) / name).write_text(text)
        self.git("add", "--", name, at=at)
        self.git("commit", "-qm", message or f"Add {name}", at=at)
        return self.git("rev-parse", "HEAD", at=at)

    def tree(self, name, *, merged=True, base="main"):
        """A registered worktree `feat/<name>` with one commit, merged into `base` unless told otherwise."""
        path = self.tmp / "trees" / name
        path.parent.mkdir(exist_ok=True)
        self.git("worktree", "add", "-q", "-b", f"feat/{name}", path, base)
        self.commit(path, f"{name}.txt")
        if merged:
            self.merge(name)
        self.worktree = path
        return path

    def merge(self, name):
        self.git("merge", "-q", "--no-ff", "-m", f"Merge {name}", f"feat/{name}")

    def unit(self, **fields):
        """An active group with an idle, settled Dispatcher. `bootstrap` fields pass through."""
        dispatcher = fields.setdefault("dispatcher", DISPATCHER)
        gid = self.bootstrap(**fields)
        if dispatcher and (LOCAL, dispatcher) not in self.host.threads:
            self.host.add(dispatcher, branch="main", worktreePath=str(self.repo))
        return gid

    def member(self, gid, *, task=TASK, worker=WORKER, merged=True, environment=LOCAL, status="completed",
               dispatcher=DISPATCHER, v2=False, state=False):
        """A bound Worker with its own worktree. By default a finished and merged `local-direct-legacy` task."""
        path = self.tree(task, merged=merged) if environment == LOCAL else Path(f"/remote/{task}")
        self.worktree = path
        if v2:
            self.submit(gid, f"launch-{task}", "task.launch", task=task, transportMode="local-v2",
                        payload=self.launch_payload())
            self.claim(gid, f"launch-{task}", dispatcher=dispatcher)
            self.flow_record(f"group-{gid}", gid=gid, task=task, worker=worker,
                             **({"event": "task.completed"} if status == "completed" else {}))
            self.complete(gid, f"launch-{task}", dispatcher=dispatcher)
        else:
            self.launch_record(gid, task=task, worker=worker, dispatcher=dispatcher, environment=environment,
                               status=status)
        if (environment, worker) not in self.host.threads:
            self.host.add(worker, environment=environment, worktreePath=str(path), branch=f"feat/{task}")
        if state:
            self.workflow(path, task=task, worker=worker)
        return path

    def version1(self, *, task=TASK, worker=WORKER, merged=True, state=False, **fields):
        """A version 1 task of this Coordinator without a group."""
        path = self.tree(task, merged=merged)
        self.flow_record(LEAD, task=task, worker=worker, **{"event": "task.completed", **fields})
        self.host.add(worker, worktreePath=str(path), branch=f"feat/{task}")
        if state:
            self.workflow(path, task=task, worker=worker)
        return path

    def record(self, gid):
        return group_store.find_group(self.repo, group_id=gid)

    # Workflow state of a Worker

    def workflow_state(self, *args, at, expected=0):
        return self.run_process(["bash", WORKFLOW, *args], at, expected=expected)

    def workflow(self, path, *, task=TASK, worker=WORKER, stage="completed"):
        """Create the worktree-private state of a finished task."""
        meta = {**self.launch_payload()["meta"], "coordinatorThreadId": LEAD, "taskThreadId": worker,
                "modelConfig": {"HOST": {"providerInstanceId": "test", "model": "fixture"}}}
        self.workflow_state("init", "--file", self.file({"stage": stage, "taskMeta": meta}), at=path)

    def workflow_file(self, path):
        return Path(self.git("rev-parse", "--absolute-git-dir", at=path)) / "t3-workflow-state.json"

    def child(self, path, name="child", *, disposition="replay-evidence-saved"):
        """A child worktree of the Worker at its HEAD, recorded as a replay slot."""
        child = self.tmp / "trees" / name
        self.git("worktree", "add", "-q", "-b", f"tmp/{name}", child, "HEAD", at=path)
        self.workflow_state("upsert-replay", "--json", json.dumps({
            "owner": "host-helper", "canonicalWorktreePath": str(child), "branch": f"tmp/{name}",
            "headSha": self.git("rev-parse", "HEAD", at=child), "disposition": disposition}), at=path)
        return child

    # Autonomous sessions

    def autonomous(self, *args, expected=0):
        output = self.run_process(["bash", AUTONOMOUS, *args], self.repo, expected=expected)
        return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)

    def session(self, gid=None, *, schedule=None):
        """Enable a session for the group, or for the version 1 Coordinator. Bind and add its schedule."""
        select = ["--group", gid, "--target-ref", self.record(gid)["targetRef"]] if gid else ["--coordinator", LEAD]
        session = self.autonomous("enable", *select, "--target-branch", "main")["SESSION_ID"]
        if schedule:
            self.autonomous("bind-schedule", "--session", session, "--scheduled-task-id", schedule, *select)
            self.host.schedule(schedule)
        return session

    # Command line

    def retire(self, *args, at=None, expected=0):
        """Run the CLI. Only `confirm` and `next` may write, and only in the ledger folder."""
        def state():
            return [{path: value for path, value in git_snapshot(repo / ".git").items()
                     if args[0] in READ_ONLY or path.parts[0] != LEDGER} for repo in self.repos]

        before = state()
        process = subprocess.run(["python3", "-B", str(CLI), *map(str, args)], cwd=at or self.repo, text=True,
                                 capture_output=True, timeout=60)
        self.assertEqual(process.returncode, expected, (args, process.stdout, process.stderr))
        self.assertEqual(state(), before, f"{args[0]} changed files in .git")
        if expected == 0:
            self.assertEqual(len(process.stdout.splitlines()), 1, process.stdout)
            return json.loads(process.stdout)
        return process.stderr

    def answer(self, request):
        """The current host result for one evidence request, or None if the host has none."""
        kind, subject, env = request["kind"], request["subject"], request["environmentId"]
        if kind == "identity":
            rows = self.host.list(env)
            return {"projectId": PROJECT, "currentThreadId": LEAD, "threads": rows, "nextCursor": None,
                    "total": len(rows)}
        if kind == "thread":
            return self.host.read(subject, env) if (env, subject) in self.host.threads else None
        if kind == "listing":
            if subject != "*" and subject not in self.host.projects:
                return None  # the host answers `invalid_request`, which is no result
            return self.host.list(env, None if subject == "*" else subject)
        if kind == "active_children":
            rows = [row for row in self.host.list(env) if row["status"] in request["args"]["statuses"]]
            # The host names no project on a page of all projects.
            return {"projectId": None, "currentThreadId": LEAD, "threads": rows, "nextCursor": None,
                    "total": len(rows)}
        if kind == "schedules":
            return {"tasks": deepcopy(self.host.schedules)}
        if kind == "pr":
            return next((deepcopy(row) for row in self.host.prs if row["url"] == subject), None)
        if kind == "pr_search":
            branch, base = subject.split("...")
            return [deepcopy(row) for row in self.host.prs if (row["headRefName"], row["baseRefName"]) == (branch, base)]
        self.assertEqual(kind, "messages")
        return self.host.pages(subject, env)

    def evidence(self, *, thread=LEAD, drop=(), mutate=None, scope=None):
        """A fresh evidence directory. `drop` omits kinds or request IDs. `mutate(request, envelope)` changes files.

        The hash is computed after `mutate`, unless `mutate` sets `sha256`.
        """
        scope = scope or self.retire("scope", "--thread", thread)
        self.outputs += 1
        directory = self.tmp / f"evidence-{self.outputs}"
        directory.mkdir(mode=0o700)
        if scope["collection"]:
            (directory / "collection.json").write_text(json.dumps(scope["collection"]))
        for request in scope["requests"]:
            if request["kind"] in drop or request["id"] in drop:
                continue
            result = self.answer(request)
            if result is None:
                continue
            envelope = {"version": 1, "collection": scope["collection"]["id"], "request": request["id"],
                        "kind": request["kind"], "environmentId": request["environmentId"],
                        "subject": request["subject"], "observedAt": iso(self.host.now()), "result": result}
            if mutate:
                mutate(request, envelope)
            envelope.setdefault("sha256", digest(envelope["result"]))
            (directory / f"{request['id']}.json").write_text(json.dumps(envelope))
        return directory

    @staticmethod
    def accepts(codes):
        return [argument for code in codes for argument in ("--accept", code)]

    def preflight(self, *accept, evidence=None):
        return self.retire("preflight", "--thread", LEAD, "--evidence", evidence or self.evidence(),
                           *self.accepts(accept))

    def clean(self, *accept):
        """A clean plan that the Coordinator has shown to the user."""
        plan = self.preflight(*accept)
        self.assertEqual(plan["verdict"], "clean", plan["blockers"] or plan["reasons"])
        self.show(plan)
        return plan

    def show(self, plan):
        self.host.reply(LEAD, "Dry-Run\n" + "\n".join(plan["mustInclude"]))

    def blocked(self, *accept):
        """The blockers as {(code, subject)}."""
        plan = self.preflight(*accept)
        self.assertEqual(plan["verdict"], "blocked", plan)
        self.assertIsNone(plan["digest"])
        self.assertIsNone(plan["code"])
        return {(row["code"], row["subject"]) for row in plan["blockers"]}

    def confirm(self, plan, *accept, evidence=None):
        return self.retire("confirm", "--thread", LEAD, "--plan", plan["digest"], "--evidence",
                           evidence or self.evidence(), *self.accepts(accept))

    def approve(self, *accept):
        """Preflight, the user's code in a new run and `confirm`."""
        plan = self.clean(*accept)
        self.host.say(plan["code"])
        answer = self.confirm(plan, *accept)
        self.assertTrue(answer["confirmed"], answer)
        return {**plan, **answer}

    def next(self, result=None, *, evidence=None):
        return self.retire("next", "--thread", LEAD, "--evidence", evidence or self.evidence(),
                           *(["--result", result] if result else []))

    # Execution of returned actions

    def perform(self, action):
        """Execute one action as the skill does. Return `ok`, `refused`, or None for a message."""
        if action["kind"] == "host":
            try:
                self.host.call(action["tool"], action["args"])
            except HostRefused:
                return "refused"
            return "ok"
        if action["kind"] == "message":
            self.host.reply(LEAD, "\n".join(action["mustInclude"]))
            self.host.say(action["code"])
            return None
        self.assertEqual(action["kind"], "command")
        paths = {f"{{{name}}}": str(self.file(value)) for name, value in action["files"].items()}
        process = subprocess.run([paths.get(argument, argument) for argument in action["argv"]], cwd=self.repo,
                                 text=True, capture_output=True, timeout=60)
        if process.returncode:
            return "refused"
        if action["step"] == "settle-task":
            for entry in json.loads(process.stdout)["delivery"]["fallback"]:
                self.host.call(entry["hostCall"]["tool"], entry["hostCall"]["args"])
                self.run_process(shlex.split(entry["ackCommand"]), self.repo)
        return "ok"

    def worker_cleanup(self, path, expected):
        """Task cleanup in the Worker's turn: compare the inputs, then remove the recorded child worktrees."""
        if self.before_cleanup:
            hook, self.before_cleanup = self.before_cleanup, None
            hook()
        check = self.retire("check-inputs", "--expect", expected, at=path)
        trees, branches = [], []
        state = self.workflow_file(path)
        if check["unchanged"] and state.exists():
            for slot in json.loads(state.read_text())["ownership"]["replaySlots"]:
                child = Path(slot["canonicalWorktreePath"])
                if slot["disposition"] not in REMOVABLE or not child.exists():
                    continue
                self.git("worktree", "remove", "--force", child)
                self.git("update-ref", "-d", f"refs/heads/{slot['branch']}", slot["headSha"])
                self.workflow_state("upsert-replay", "--json", json.dumps({**slot, "disposition": "cleaned"}), at=path)
                trees.append(str(child))
                branches.append(slot["branch"])
            self.workflow_state("patch", "--json", json.dumps({"stage": "cleaned-up"}), at=path)
        return {"worktreePath": str(path), "gitStatusClean": check["unchanged"], "removedWorktrees": trees,
                "deletedBranches": branches, "diskFreeSummary": "80 GiB free",
                "summary": "Cleaned" if check["unchanged"] else f"Nothing deleted: {check['reason']}"}

    def group_flow(self, gid, op, command, *args):
        record = self.record(gid)
        return self.flow("group", op, "--group", gid, "--command", command, "--dispatcher",
                         record["activeDispatcherThreadId"], "--epoch", record["epoch"], *args)

    def queued_settles(self, gid):
        record = self.record(gid)
        return [key for key, row in (record.get("commands") or {}).items()
                if row["op"] == "task.settle" and row["status"] == "queued"] if record["status"] == "active" else []

    def start_settle(self, gid, command):
        """The Dispatcher claims the command, freezes it, sends it to the Worker and binds the run."""
        self.group_flow(gid, "claim", command)
        frozen = json.loads((self.repo / ".git/t3-project-groups-v1/commands" / f"{gid}-{command}.json").read_text())
        task, worker = frozen["command"]["taskId"], frozen["command"]["workerThreadId"]
        intent = self.group_flow(gid, "freeze-cleanup", command, "--task", task, "--worker-thread", worker,
                                 "--worktree", frozen["payload"]["worktreePath"], "--environment", LOCAL)
        run = self.host.call("t3_thread_send", {
            "threadId": worker, "mode": "queue", "clientRequestId": intent["cleanupIntent"]["cleanupClientRequestId"],
            "message": intent["authorizedMessage"]}, self.record(gid)["activeDispatcherThreadId"])["runId"]
        self.group_flow(gid, "bind-cleanup", command, "--task", task, "--run", run)
        return {"gid": gid, "command": command, "task": task, "worker": worker, "run": run, **frozen["payload"]}

    def clean_worker(self, job, *, receipt=True):
        """The Worker's cleanup run up to its end, with or without a receipt."""
        data = self.worker_cleanup(Path(job["worktreePath"]), job["inputDigest"])
        if receipt:
            sent = self.flow("group", "cleanup-receipt", "--group", job["gid"], "--command", job["command"],
                             "--thread", job["worker"], "--file", self.file(data), "--no-send")["delivery"]
            self.run_process(shlex.split(sent["ackCommand"]), self.repo)
        self.host.finish(job["worker"])
        return data

    def end_settle(self, job, *, status="completed"):
        """The Dispatcher settles the Worker, ends the command and reports it to the Coordinator."""
        gid, command, dispatcher = job["gid"], job["command"], self.record(job["gid"])["activeDispatcherThreadId"]
        if status == "completed":
            run = ["--task", job["task"], "--run", job["run"], "--status", "completed", "--idle"]
            self.group_flow(gid, "settle-cleanup", command, *run)
            self.host.call("t3_thread_organize", {"action": "settle", "threadId": job["worker"]}, dispatcher)
            self.group_flow(gid, "settle-cleanup", command, *run, "--confirm-organized")
        self.group_flow(gid, "complete", command, "--status", status, "--no-send")
        sent = self.flow("group", "notify", "--dispatcher", dispatcher, "--no-send", "--file", self.file({
            "version": 1, "groupId": gid, "epoch": self.record(gid)["epoch"], "taskId": job["task"],
            "commandId": command, "notificationId": f"settled-{command}", "kind": "milestone", "terminal": True,
            "summary": f"task.settle {status}"}))
        for entry in sent["delivery"]["fallback"]:
            self.run_process(shlex.split(entry["ackCommand"]), self.repo)

    def dispatch(self, gid):
        """Every queued cleanup from claim to milestone. The Dispatcher ends idle."""
        jobs = [self.start_settle(gid, command) for command in self.queued_settles(gid)]
        for job in jobs:
            data = self.clean_worker(job)
            if data["gitStatusClean"]:
                self.end_settle(job)
        dispatcher = self.record(gid)["activeDispatcherThreadId"]
        if dispatcher and self.host.thread(dispatcher)["activeRunId"]:
            self.host.finish(dispatcher)
        return jobs

    def direct_cleanup(self, worker, **changes):
        """A direct Worker runs its marked cleanup and ends with the JSON receipt. `changes` replace fields."""
        text = self.host.items[LOCAL, worker][-1]["text"]
        lines = text.splitlines()
        fields = dict(line.split(": ", 1) for line in lines if ": " in line)
        path = Path(fields["Worktree"])
        data = self.worker_cleanup(path, fields["Input digest"])
        clean = data["gitStatusClean"]
        receipt = {"marker": lines[1], "headSha": self.git("rev-parse", "HEAD", at=path), "retained": [],
                   "inputsUnchanged": clean, **data, **changes}
        self.host.reply(worker, json.dumps(receipt))
        self.host.finish(worker)
        return receipt

    def direct_waiting(self):
        """Direct Workers that still have to answer their cleanup message."""
        return [thread for (env, thread), row in self.host.threads.items()
                if env == LOCAL and row["activeRunId"] and self.host.items[env, thread]
                and "[t3-coordinator-cleanup:" in self.host.items[env, thread][-1]["text"]]

    def work(self):
        """All background work that is due, then the milestone that starts a new Coordinator run."""
        for path in sorted((self.repo / ".git/t3-project-groups-v1/groups").glob("*.json")):
            gid = json.loads(path.read_text())["groupId"]
            if self.queued_settles(gid):
                self.dispatch(gid)
        for worker in self.direct_waiting():
            self.direct_cleanup(worker)
        self.host.message(LEAD, "Milestone")

    def drive(self, *, until=None, limit=60):
        """Call `next` and do what it says. Return the steps and the answer that ended the loop.

        `until` names a step: the loop ends before that action is executed. The loop also ends with the
        self-archive, after which nothing may be called, and with `halt` or `done`.
        """
        steps, result = [], None
        for _ in range(limit):
            answer = self.next(result)
            result = None
            if answer["state"] == "wait":
                self.work()
                continue
            if answer["state"] != "action":
                return steps, answer
            action = answer["action"]
            if action["step"] == until:
                return steps, answer
            steps.append((action["step"], answer["subject"]))
            result = self.perform(action)
            if action["step"] == "archive-self" and result == "ok":
                return steps, answer
        self.fail(f"no end after {limit} calls: {steps}")
