"""Isolated on-disk workflow fixtures and a deterministic model of sidebar host calls."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from home_isolation import isolate_home
from communication import delivery, group_commands, group_receipts, group_store, groups, state, store
from communication.contracts import digest

HOST = json.loads((ROOT / "tests/fixtures/sidebar-host.json").read_text())
BACKGROUND = {
    "id": "b7c1e0a4-5d3f-4c92-8e16-2f9a7d60c3b8",
    "name": "Background · Dispatchers & Workers",
    "icon": {"kind": "lucide", "name": "layers", "color": "gray"},
}
MANUAL = {"id": "e9ac9788-2788-4c9a-9832-e87097fc5142", "name": "Manual"}
LOCAL = "local"
REMOTE = "linked-mac"
PROJECT = "project-1"
LEAD = "lead"
DISPATCHER = "dispatcher"
WORKER = "worker"
TASK = "task"
CLEANUP = "cleanup"


def call(action, thread=None, environment=LOCAL):
    tool = "t3_thread_group" if action in ("group", "ungroup") else "t3_thread_organize"
    args = {"action": action}
    if thread is not None:
        args["threadId"] = thread
    if environment != LOCAL:
        args["environmentId"] = environment
    if action == "group":
        args["group"] = BACKGROUND
    return {"tool": tool, "args": args}


def emit(row, fields):
    """The host shape of a stored thread. The time is the one that belongs to `settled`, as the host sends it."""
    shown = {key: deepcopy(row[key]) for key in fields if key in row}
    if "settled" in shown and "settledAt" in shown:
        shown["settledAt"] = (shown["settledAt"] or HOST["listRow"]["settledAt"]) if shown["settled"] else None
    return shown


class HostRefused(Exception):
    pass


class MemoryHost:
    def __init__(self):
        self.threads = {}
        self.last_started = {}
        self.offsets = {}  # how far the run numbers of a thread are ahead of its runCount
        self.attempts = []
        self.launches = []
        self.sends = []

    def thread(self, thread, environment=LOCAL):
        return self.threads[environment, thread]

    def add(self, thread, *, environment=LOCAL, project=PROJECT, **fields):
        row = deepcopy(HOST["show"]["thread"])
        row.update(deepcopy(HOST["listRow"]))
        row.update(threadId=thread, title=thread, projectId=project, group=None, settled=False,
                   archived=False, worktreePath=None, latestRunId=self.run_id(thread, 1), runCount=1)
        offset = fields.pop("ordinalOffset", 0)
        row.update(deepcopy(fields))
        if offset:
            row["latestRunId"] = self.run_id(thread, row["runCount"] + offset)
        self.offsets[environment, thread] = offset
        self.threads[environment, thread] = row
        self.last_started[environment, thread] = row["latestRunId"]
        return row

    @staticmethod
    def run_id(thread, ordinal):
        return f"run:thread:{thread}:ordinal:{ordinal}"

    def launch(self, launcher, thread, *, environment=LOCAL):
        parent = self.thread(launcher, environment)
        if not parent["group"]:
            parent["group"] = {"id": f"host-group-{launcher}", "name": parent["title"]}
        self.launches.append((launcher, thread))
        return self.add(thread, environment=environment, project=parent["projectId"],
                        group=parent["group"], parentThreadId=launcher)

    def send(self, thread, *, queued=False, environment=LOCAL):
        row = self.thread(thread, environment)
        if row["archived"]:
            raise HostRefused("thread_not_sendable")
        self.sends.append((environment, thread))
        row["runCount"] += 1
        run = self.run_id(thread, row["runCount"] + self.offsets[environment, thread])
        row.update(latestRunId=run, settled=False)
        if queued:
            row["pendingRequestCount"] += 1
        else:
            row.update(activeRunId=run, status="running")
            self.last_started[environment, thread] = run
        return run

    def skip_ordinals(self, thread, count, environment=LOCAL):
        """The host used `count` run numbers that `runCount` does not show. The next run is that much ahead."""
        self.offsets[environment, thread] += count

    def finish(self, thread, environment=LOCAL):
        self.thread(thread, environment).update(status="completed", activeRunId=None)

    def read(self, thread, environment=LOCAL):
        row = self.thread(thread, environment)
        return {"thread": emit(row, HOST["show"]["thread"]),
                "messages": [], "error": None}

    def list(self, environment=LOCAL, project=None):
        return [
            emit(row, HOST["listRow"])
            for (env, _), row in self.threads.items()
            if env == environment and not row["archived"] and project in (None, row["projectId"])
        ]

    def execute(self, calls, *, caller=DISPATCHER, stop=None, refuse=()):
        """Apply a prefix and stop at the first selected or host refusal."""
        for index, entry in enumerate(calls[:stop]):
            self.attempts.append(deepcopy(entry))
            if index in refuse:
                return "injected host refusal"
            try:
                self.apply(entry, caller)
            except HostRefused as exc:
                return str(exc)
        return None

    def apply(self, entry, caller):
        args = entry["args"]
        action = args["action"]
        thread = args.get("threadId", caller)
        env = args.get("environmentId", LOCAL)
        row = self.thread(thread, env)
        if action == "group":
            group = {key: args["group"][key] for key in ("id", "name")}
            if row["group"] and group["id"] != row["group"]["id"]:
                raise HostRefused("ungroup required")
            row["group"] = group
        elif action == "ungroup":
            row["group"] = None
        elif action == "pin":
            row["pinned"] = True
        elif action == "settle":
            if (row["status"] == "running" or row["activeRunId"] or row["pendingRequestCount"]
                    or row["waitingForInput"] or row["pendingBackgroundTasks"]):
                raise HostRefused("busy")
            row["settled"] = True
        elif action == "archive":
            if row["archived"]:
                raise HostRefused("already archived")
            row.update(archived=True, pendingRequestCount=0, activeRunId=None, status="completed",
                       latestRunId=self.last_started[env, thread])
        elif action == "unarchive":
            row["archived"] = False
        else:
            raise AssertionError(f"Unexpected action {action}")


def git_snapshot(directory):
    entries = {}
    for path in directory.rglob("*"):
        metadata = path.lstat()
        if path.is_symlink():
            content = os.readlink(path)
        elif path.is_file():
            content = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            content = None
        entries[path.relative_to(directory)] = (metadata.st_mode, metadata.st_mtime_ns, content)
    return entries


LOCK_HOLDER = """
import fcntl
import sys

handles = [open(path, 'rb') for path in sys.argv[1:]]
for handle in handles:
    fcntl.flock(handle, fcntl.LOCK_EX)
print('ready', flush=True)
sys.stdin.read()
"""


class SidebarFixture(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        home = self.tmp / "home"
        home.mkdir()
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("GIT_", "T3_", "XDG_"))}
        env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                   XDG_DATA_HOME=str(home / ".local/share"), GIT_CONFIG_NOSYSTEM="1")
        isolated = patch.dict(os.environ, env, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        self.host = MemoryHost()
        self.repos = []
        self.repo = self.new_repo("repo")
        self.worktree = self.tmp / "cleaned-worktree"

    def new_repo(self, name):
        repo = self.tmp / name
        repo.mkdir()
        self.run_process(["git", "init", "-q", "-b", "main"], repo)
        self.run_process(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                          "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "base"], repo)
        # These locks exist without a task record, as after an interrupted first prepare.
        with group_store.repo_groups_lock(repo), store.transaction(repo, "unbound", "unbound"):
            pass
        self.repos.append(repo)
        return repo

    def run_process(self, argv, repo, *, data=None, timeout=20, expected=0):
        process = subprocess.run(list(map(str, argv)), cwd=repo, text=True, input=data,
                                 capture_output=True, timeout=timeout)
        self.assertEqual(process.returncode, expected, (argv, process.stdout, process.stderr))
        return process.stdout

    @contextmanager
    def hold_locks(self, paths):
        if not paths:
            yield
            return
        with subprocess.Popen(["python3", "-B", "-c", LOCK_HOLDER, *paths], cwd=self.repo,
                              text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as holder:
            try:
                self.assertEqual(holder.stdout.readline().strip(), "ready")
                yield
            finally:
                holder.stdin.close()
                holder.wait(timeout=5)

    def sidebar(self, *args, repo=None, body=None, expected=0):
        git_dirs = [path / ".git" for path in self.repos]
        locks = sorted(lock for directory in git_dirs
                       for pattern in ("t3-project-groups-v1/**/*.lock", "t3-flow-v1/*.lock")
                       for lock in directory.glob(pattern))
        with self.hold_locks(locks):
            before = [git_snapshot(directory) for directory in git_dirs]
            output = self.run_process(["python3", "-B", ROOT / "scripts/t3-sidebar.py", *args],
                                      repo or self.repo, data=None if body is None else json.dumps(body),
                                      expected=expected, timeout=4)
            self.assertEqual([git_snapshot(directory) for directory in git_dirs], before)
        if expected == 0:
            self.assertEqual(len(output.splitlines()), 1, output)
            return json.loads(output)

    def flow(self, *args, repo=None):
        return json.loads(self.run_process(["python3", "-B", ROOT / "scripts/t3-flow.py", *args],
                                           repo or self.repo))

    def file(self, value):
        with tempfile.NamedTemporaryFile(mode="w", dir=self.tmp, delete=False) as handle:
            json.dump(value, handle)
            return Path(handle.name)

    def bootstrap(self, *, repo=None, lead=LEAD, project=PROJECT, dispatcher=DISPATCHER,
                  target="main", extra=()):
        boot = self.flow("group", "bootstrap", "--target", target, "--lead", lead,
                         "--project", project, "--no-inherit-prefs", "--no-send", *extra, repo=repo)
        if dispatcher:
            self.bind(boot["groupId"], dispatcher, repo=repo)
        return boot["groupId"]

    def bind(self, gid, dispatcher=DISPATCHER, *, repo=None, extra=()):
        bound = self.flow("group", "bind-dispatcher", "--group", gid, "--dispatcher", dispatcher,
                          "--no-send", *extra, repo=repo)
        # The Coordinator sends dispatcher.init and acknowledges it. An unacknowledged one is open work.
        record = group_store.find_group(repo or self.repo, group_id=gid)
        for item in record["outbox"]:
            if item["kind"] == "dispatcher.init" and not item["acked"]:
                self.flow("group", "pending-deliveries", "--group", gid, "--ack", item["outboxId"],
                          "--no-send", repo=repo)
        return bound

    def close(self, gid, *, lead=LEAD, repo=None):
        return self.flow("group", "close", "--group", gid, "--lead", lead, "--force",
                         "--reason", "test closure", repo=repo)

    def submit(self, gid, command, op, *, task=TASK, repo=None, payload=None, **fields):
        return group_commands.submit(repo or self.repo, {
            "version": 1, "groupId": gid, "targetRef": "refs/heads/main",
            "commandId": command, "op": op, "authSource": "user-confirmed",
            "evidenceRef": "test", "taskId": task, **fields,
        }, payload=payload)

    def claim(self, gid, command=None, *, repo=None, dispatcher=DISPATCHER):
        args = ["--command", command] if command else []
        return self.flow("group", "claim", "--group", gid, "--dispatcher", dispatcher,
                         "--epoch", 1, *args, repo=repo)

    def complete(self, gid, command, *, repo=None, dispatcher=DISPATCHER):
        return self.flow("group", "complete", "--group", gid, "--command", command,
                         "--dispatcher", dispatcher, "--epoch", 1, "--no-send", repo=repo)

    def bind_worker(self, gid, *, task=TASK, worker=WORKER, repo=None, dispatcher=DISPATCHER,
                    environment=LOCAL, status="running", awaiting=False):
        op = "task-state" if environment == LOCAL else "remote-state"
        return self.flow("group", op, "--group", gid, "--task", task, "--dispatcher", dispatcher,
                         "--epoch", 1, "--environment", environment, "--remote-thread", worker,
                         "--remote-run", self.host.run_id(worker, 1), "--worktree", self.worktree,
                         "--status", status, *(["--awaiting-recheck"] if awaiting else []), repo=repo)

    def launch_record(self, gid, *, task=TASK, worker=WORKER, repo=None, dispatcher=DISPATCHER,
                      environment=LOCAL, status="running", awaiting=False):
        command = f"launch-{task}"
        mode = "local-direct-legacy" if environment == LOCAL else "remote-legacy"
        self.submit(gid, command, "task.launch", task=task, repo=repo, transportMode=mode)
        self.claim(gid, command, repo=repo, dispatcher=dispatcher)
        self.bind_worker(gid, task=task, worker=worker, repo=repo, dispatcher=dispatcher,
                         environment=environment, status=status, awaiting=awaiting)
        self.complete(gid, command, repo=repo, dispatcher=dispatcher)

    def launch_v2_record(self, gid, **fields):
        self.submit(gid, "launch", "task.launch", transportMode="local-v2", payload=self.launch_payload())
        self.claim(gid, "launch")
        path = self.flow_record(f"group-{gid}", gid=gid, **fields)
        self.complete(gid, "launch")
        return path

    def launch_payload(self):
        sha = self.run_process(["git", "rev-parse", "HEAD"], self.repo).strip()
        return {"branch": "feat/task", "goal": "Implement task", "dirty": "clean", "workspace": "worktree",
                "meta": {"taskTitle": "Task", "baseRef": "main", "targetBranch": "main",
                         "expectedBaseSha": sha, "completionEvidence": ["unit tests"], "workflowTier": "tdd",
                         "implementationAuthorized": True, "publishAuthorized": False, "hasTrellis": False}}

    def flow_record(self, coordinator, *, gid=None, task=TASK, worker=WORKER, **fields):
        group = groups.find_group(self.repo, group_id=gid) if gid else None
        launch = self.launch_payload()
        routing = {"version": 1, "task": task, "project": state.project_key(self.repo), "thread": coordinator}
        if gid:
            routing["groupId"] = gid
        launch["meta"].update(
            coordinatorThreadId=group["activeDispatcherThreadId"] if group else coordinator,
            modelConfig={"_routing": routing, "HOST": {"provider": "test", "model": "fixture"}},
        )
        with store.transaction(self.repo, coordinator, task) as record:
            if not record:
                delivery.start(self.repo, coordinator, task, launch, "standard", record, group=group)
            record.update(thread=worker, worker=str(self.worktree), **fields)
        return self.repo / ".git/t3-flow-v1" / (digest([coordinator, task]) + ".json")

    def decision(self, gid):
        return self.flow("group", "notify", "--dispatcher", DISPATCHER, "--no-send", "--file", self.file({
            "version": 1, "groupId": gid, "epoch": 1, "taskId": TASK, "notificationId": "notify",
            "kind": "decision.required", "terminal": False, "decisionId": "pick",
            "summary": "Choose an option", "options": ["First", "Second"], "recommendation": "First",
        }))

    def freeze(self, gid, environment=LOCAL):
        result = self.flow("group", "freeze-cleanup", "--group", gid, "--command", CLEANUP,
                           "--task", TASK, "--worker-thread", WORKER, "--worktree", self.worktree,
                           "--dispatcher", DISPATCHER, "--epoch", 1, "--environment", environment)
        return result["cleanupIntent"]

    def begin_cleanup(self, gid, *, environment=LOCAL, project=PROJECT, group=None, local_v2=False):
        if local_v2:
            self.launch_v2_record(gid, event="task.completed")
        else:
            self.launch_record(gid, environment=environment, status="completed")
        self.host.add(WORKER, environment=environment, project=project,
                      worktreePath=str(self.worktree), group=group)
        self.submit(gid, CLEANUP, "task.settle", workerThreadId=WORKER,
                    payload={"worktreePath": str(self.worktree)})
        self.claim(gid, CLEANUP)
        self.freeze(gid, environment)
        run = self.host.send(WORKER, environment=environment)
        self.host.finish(WORKER, environment)
        self.flow("group", "bind-cleanup", "--group", gid, "--command", CLEANUP, "--task", TASK,
                  "--dispatcher", DISPATCHER, "--epoch", 1, "--run", run)
        group_receipts.write_cleanup_receipt(
            self.repo, group_id=gid, command_id=CLEANUP, worker_thread=WORKER,
            from_dispatcher=True, dispatcher_thread=DISPATCHER, epoch=1,
            receipt_data={"worktreePath": str(self.worktree), "cleanupRunId": run,
                          "gitStatusClean": True, "removedWorktrees": [], "deletedBranches": [],
                          "diskFreeSummary": "80 GiB free"})
        self.assertEqual(self.settle_cleanup(gid, run)["action"], "organize_once")
        self.assertIsNone(self.host.execute([call("settle", WORKER, environment)]))
        return run

    def settle_cleanup(self, gid, run, *, confirm=False):
        return self.flow("group", "settle-cleanup", "--group", gid, "--command", CLEANUP,
                         "--task", TASK, "--dispatcher", DISPATCHER, "--epoch", 1, "--run", run,
                         "--status", "completed", "--idle", *(["--confirm-organized"] if confirm else []))

    def cleaned(self, gid, **kwargs):
        run = self.begin_cleanup(gid, **kwargs)
        self.assertEqual(self.settle_cleanup(gid, run, confirm=True)["action"], "settled")
        return run

    def listed(self, environment=LOCAL):
        return self.file(self.host.list(environment))

    def idle(self, gid, *, dispatcher=DISPATCHER, epoch=1, repo=None):
        return self.sidebar("idle", "--group", gid, "--dispatcher", dispatcher, "--epoch", epoch,
                            repo=repo)

    def archive(self, gid, *, environment=LOCAL, thread=WORKER, read=None, listing=None, extra=()):
        return self.sidebar("archive-worker", "--group", gid, "--task", TASK, "--thread", thread,
                            "--read", self.file(self.host.read(WORKER, environment) if read is None else read),
                            "--listing", listing or self.listed(environment), *extra)

    def archive_check(self, before, *, after=None, environment=LOCAL):
        return self.sidebar("archive-check", "--thread", WORKER, "--environment", environment,
                            "--before", self.file(before), "--after",
                            self.file(self.host.read(WORKER, environment) if after is None else after))

    def assert_calls(self, result, *calls, reason=None):
        self.assertEqual(result.get("calls"), list(calls))
        if reason:
            self.assertIn(reason, result.get("reasons", []))
            note = result.get("note")
            if reason != "already_placed" or note is not None:
                self.assertIsInstance(note, str)
                self.assertTrue(note and len(note.splitlines()) == 1)
                self.assertNotIn(str(self.tmp), note)
        else:
            self.assertEqual(result.get("reasons"), [])
            self.assertIsNone(result.get("note"))


class TidyEvidence:
    def __init__(self, fixture, projects=None, linked=()):
        self.fixture = fixture
        self.projects = projects or {LOCAL: {PROJECT: fixture.repo}}
        self.linked = list(linked)

    def inventory(self):
        return [self.fixture.file({
            "environmentId": env, "complete": True,
            "projects": [{"id": project, "workspaceRoot": str(repo)} for project, repo in projects.items()],
            **({"linkedEnvironments": self.linked} if env == LOCAL else {}),
        }) for env, projects in self.projects.items()]

    @staticmethod
    def options(flag, files):
        return [argument for path in files for argument in (flag, path)]

    def envelopes(self):
        return [{
            "version": 1, "environmentId": env, "projectId": project, "complete": True,
            "threads": self.fixture.host.list(env, project),
        } for env, projects in self.projects.items() for project in projects]

    def plan(self, *, done=(), limit=None, envelopes=None):
        args = [] if limit is None else ["--limit", limit]
        listings = self.envelopes() if envelopes is None else envelopes
        return self.fixture.sidebar("tidy", *self.options("--inventory", self.inventory()),
                                    *self.options("--threads", map(self.fixture.file, listings)),
                                    *self.options("--done", map(self.fixture.file, done)), *args)

    @staticmethod
    def skip_reasons(plan, thread, environment=LOCAL):
        return {code for item in plan.get("skipped", [])
                if item["threadId"] == thread and item["environmentId"] == environment
                for code in item["reasons"]}

    def confirm_args(self, plan):
        return ["--confirm-group", MANUAL["id"], "--plan", self.fixture.file(plan),
                *self.options("--inventory", self.inventory())]

    def evidence_args(self, envelopes=None):
        return self.options("--listing", map(self.fixture.file,
                            self.envelopes() if envelopes is None else envelopes))

    def execute_item(self, item, *, confirm=None, stop=None, refuse=()):
        args = item["args"]
        cwd = item["cwd"]
        fixture = self.fixture
        thread = item["threadId"]
        env = item["environmentId"]
        if item["kind"] == "archive":
            before = fixture.host.read(thread, env)
            result = fixture.sidebar(*args, "--read", fixture.file(before),
                                     "--listing", fixture.file(fixture.host.list(env, item["projectId"])),
                                     repo=cwd)
            if result["calls"]:
                fixture.assert_calls(result, call("archive", thread, env))
        else:
            envelopes = self.envelopes()
            if confirm is None:
                keys = {(entry["environmentId"], entry["projectId"]) for entry in item["listings"]}
                envelopes = [row for row in envelopes if (row["environmentId"], row["projectId"]) in keys]
            result = fixture.sidebar(*args, *self.evidence_args(envelopes),
                                     *(self.confirm_args(confirm) if confirm is not None else []), repo=cwd)
        failure = fixture.host.execute(result["calls"], stop=stop, refuse=refuse)
        if item["kind"] == "archive" and result["calls"] and not failure and stop != 0:
            after = fixture.host.read(thread, env)
            checked = fixture.sidebar("archive-check", "--thread", thread, "--environment", env,
                                      "--before", fixture.file(before), "--after", fixture.file(after), repo=cwd)
            fixture.assert_calls(checked)
        return result, failure
