"""Fake host and real command driver for grouped patrol integration tests."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
import select
import shlex
import subprocess
import sys

from observation_support import ProcessBarrier
from retirement_support import SHAPES
from standing_group_support import GroupFixture
from sidebar_support import DISPATCHER, LEAD, LOCAL, PROJECT, ROOT, MemoryHost, SidebarFixture
from communication import group_store

SCRIPTS = ROOT / "scripts"
AUTO = SCRIPTS / "t3-autonomous-state.sh"
REF = "refs/heads/main"
BRANCH = "feat/task"
ORIGIN = "https://github.com/example/patrol"
OTHER = "https://github.com/example/other/pull/7"
AT = "2026-12-29T09:00:00Z"
ZERO = dict.fromkeys(("openTasks", "openDecisions", "openCommands", "pendingDeliveries",
                      "openPullRequests"), 0)
PENDING = dict(category="external-blocker-requires-human", threadId="worker-pending",
               threadLink="[Worker](thread://worker-pending)", blockingPoint="Waiting for access",
               riskReason="Access requires approval", impactAnalysis="One task", options=["Wait", "Grant"],
               recommendedOption="Wait")


def call(tool, **args):
    return {"tool": tool, "args": args}


def error(code):
    return {"_tag": "OrchestratorMcpFailure", "code": code}


class PatrolHost(MemoryHost):
    def __init__(self):
        super().__init__()
        self.schedules = {}
        self.prs = {}
        self.links = {}
        self.calls = []
        self.failures = {}
        self.lost = set()
        self.serial = 0
        self.page_size = 2

    def add_pr(self, url, *, branch="external-branch", state="open", draft=False):
        repository, number = url.split("github.com/", 1)[1].split("/pull/")
        self.prs[url] = {**SHAPES["mcpPr"], "url": url, "repository": repository, "number": int(number),
                         "headBranch": branch, "state": state, "isDraft": draft}
        return self.prs[url]

    def page(self, rows, args, key):
        start = int(args.get("cursor", 0))
        stop = start + self.page_size
        return {key: rows[start:stop], "truncated": False,
                "nextCursor": str(stop) if stop < len(rows) else None}

    def answer(self, request, caller=LEAD):
        tool, args = request["tool"], request["args"]
        self.calls.append((caller, deepcopy(request)))
        faults = self.failures.get(tool)
        if faults:
            result = faults.pop(0)
        else:
            result = self.perform(tool, args, caller)
        if tool in self.lost:
            self.lost.remove(tool)
            return None
        return {**deepcopy(request), "result": deepcopy(result)}

    def perform(self, tool, args, caller):
        if tool == "t3_thread_send":
            thread = args["threadId"]
            if (LOCAL, thread) not in self.threads:
                return error("thread_not_found")
            return {"runId": self.send(thread, queued=args.get("mode") == "queue")}
        sid = args.get("scheduledTaskId")
        if tool == "list_scheduled_tasks":
            tasks = [row for key, row in self.schedules.items() if sid in (None, key)]
            return {"tasks": tasks if sid else
                    [{key: value for key, value in row.items() if key != "prompt"} for row in tasks]}
        if tool == "delete_scheduled_task":
            row = self.schedules.pop(sid, None)
            return {"scheduledTaskId": sid} if row else error("task_not_found")
        if tool == "schedule_task":
            if sid and sid not in self.schedules:
                return error("task_not_found")
            if not sid:
                self.serial += 1
                sid = f"schedule-{self.serial}"
                self.schedules[sid] = dict(scheduledTaskId=sid, boundThreadId=caller,
                                           title=args["title"], enabled=True)
            row = self.schedules[sid]
            row.update({key: args[key] for key in ("enabled", "title", "prompt") if key in args})
            row["nextRunAt"] = AT if row["enabled"] else None
            return {key: value for key, value in row.items() if key != "prompt"}
        if tool == "t3_thread_read":
            thread = args["threadId"]
            return self.read(thread) if (LOCAL, thread) in self.threads else error("thread_not_found")
        if tool == "list_thread_pull_requests":
            thread = args["threadId"]
            if (LOCAL, thread) not in self.threads:
                return error("thread_not_found")
            links = [dict(self.prs[url], source="manual", watching=False, stack=None, title=None)
                     for url in self.links.get(thread, [])]
            page = self.page(links, args, "pullRequests")
            return {"chains": [], "nextCursor": page["nextCursor"], "pullRequests": page["pullRequests"]}
        if tool == "pull_request_list":
            return self.page([row for url, row in self.prs.items()
                              if url.startswith(ORIGIN + "/") and row["state"] == args["state"]],
                             args, "pullRequests")
        if tool == "pull_request_read":
            url = f'https://github.com/{args["repository"]}/pull/{args["number"]}'
            return self.prs.get(url, error("pull_request_not_found"))
        raise AssertionError(f"Unexpected fake host call: {tool}")

    def reads(self, checks, caller):
        answers = []
        for request in checks:
            answer = self.answer(request, caller)
            while answer is not None:
                answers.append(answer)
                next_page = answer["result"].get("nextCursor")
                if next_page is None:
                    break
                answer = self.answer({**request, "args": {**request["args"], "cursor": next_page}},
                                     caller)
        return answers


REPLACE_BARRIER = r"""
import os, runpy, sys
script, name, ordinal, side, ready, release, *args = sys.argv[1:]
sys.path.insert(0, os.path.dirname(os.path.dirname(script)))
replace = os.replace
hits = 0
def pause():
    os.write(int(ready), b"1")
    if os.read(int(release), 1) != b"g":
        os._exit(88)
def intercepted(src, dst, *args, **kwargs):
    global hits
    hits += os.path.basename(os.fsdecode(dst)) == name
    matches = hits == int(ordinal) and os.path.basename(os.fsdecode(dst)) == name
    if matches and side == "before":
        pause()
    value = replace(src, dst, *args, **kwargs)
    if matches and side == "after":
        pause()
    return value
os.replace = intercepted
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""


TRACE_READS = r"""
import io, os, runpy, sys
script, flow_path, worktree, log, *args = sys.argv[1:]
def trace(original):
    def open_file(file, *args, **kwargs):
        if isinstance(file, (str, bytes, os.PathLike)):
            path = os.path.abspath(os.fsdecode(file))
            if path in (flow_path, flow_path[:-5] + ".lock") or path.startswith(worktree + os.sep):
                with original_log(log, "a") as stream:
                    stream.write(path + "\n")
        return original(file, *args, **kwargs)
    return open_file
original_log = io.open
io.open, os.open = trace(io.open), trace(os.open)
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""


# ProcessBarrier compares descriptors, and the workflow locks through file objects.
LOCK_ADAPTER = r"""
import fcntl, os, runpy, sys
flock = fcntl.flock
fcntl.flock = lambda file, how: flock(file if isinstance(file, int) else file.fileno(), how)
script = {script!r}
sys.path.insert(0, os.path.dirname(script))
sys.argv[0] = script
runpy.run_path(script, run_name="__main__")
"""


def values(output):
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


class PatrolFixture(SidebarFixture):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "bin"
        self.bin.mkdir(exist_ok=True)
        for name in ("t3", "gh", "acp-mcp-call"):
            path = self.bin / name
            path.write_text("#!/bin/sh\nexit 1\n")
            path.chmod(0o700)
        os.environ.update(T3_AUTONOMOUS_STATE_DIR=str(self.tmp / "autonomous"),
                          T3_FLOW_AUTO_DELIVER="0", PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                          GIT_CONFIG_GLOBAL=os.devnull)
        self.transport_log = self.tmp / "host-calls.jsonl"
        transport = self.bin / "acp-mcp-call"
        transport.write_text(f"#!{sys.executable} -B\n"
                             "import json, os, sys\n"
                             "from pathlib import Path\n"
                             "assert sys.argv[1:] == ['t3_thread_send', '-']\n"
                             "with Path(os.environ['PATROL_TRANSPORT_LOG']).open('a') as log:\n"
                             "    log.write(json.dumps(dict(tool=sys.argv[1], args=json.load(sys.stdin))) + '\\n')\n"
                             "print('{\"ok\":true}')\n")
        transport.chmod(0o700)
        os.environ.update(T3_ACP_MCP_CALL=str(transport), PATROL_TRANSPORT_LOG=str(self.transport_log))
        self.start_host()

    def start_host(self):
        self.host = PatrolHost()
        self.lead = LEAD
        self.host.add(LEAD, activeRunId=None, pendingRequestCount=0, status="idle")
        self.host.add(DISPATCHER)
        self.run_process(["git", "config", "remote.origin.url", ORIGIN + ".git"], self.repo)

    def run_cli(self, argv, *, data=None, repo=None, env=None):
        return subprocess.run(list(map(str, argv)), cwd=repo or self.repo, input=data,
                              text=True, capture_output=True, timeout=20, env=env)

    def okay(self, result):
        self.assertEqual(result.returncode, 0, (result.args, result.stderr, result.stdout))
        return result.stdout

    def auto_raw(self, name, *args, data=None, repo=None):
        return self.run_cli(["bash", AUTO, name, *args], data=data, repo=repo)

    def auto(self, name, *args):
        return values(self.okay(self.auto_raw(name, *args)))

    def boot(self, *, bound=True, dispatcher=DISPATCHER, enable=True):
        if hasattr(self, "gid"):
            self.repo = self.new_repo(f"repo-{len(self.repos)}")
            self.worktree = self.tmp / (self.repo.name + "-worker")
            self.start_host()
        self.gid = self.bootstrap(dispatcher=dispatcher)
        self.scope = ["--group", self.gid, "--target-ref", REF]
        self.session_path, self.session_lock = group_store.autonomous_group_paths(self.repo, self.gid, REF)
        self.group_path = group_store.group_path(self.repo, REF)
        self.sid = None
        self.schedule = None
        if enable:
            self.sid = self.auto("enable", *self.scope, "--target-branch", "main")["SESSION_ID"]
            self.assertEqual(self.state()["sessionId"], self.sid)
        if bound:
            self.schedule = self.create()["result"]["scheduledTaskId"]
            self.assertEqual(self.auto("bind-schedule", *self.slot, "--scheduled-task-id",
                                       self.schedule)["SCHEDULED_TASK_ID"], self.schedule)

    @property
    def slot(self):
        return [*self.scope, "--session", self.sid]

    def state(self):
        return json.loads(self.session_path.read_text())

    def mutate(self, path, change):
        data = json.loads(path.read_text())
        change(data)
        path.write_text(json.dumps(data))

    def create(self, caller=None, **options):
        return self.host.answer(call("schedule_task", title=f"Patrol {self.sid}", prompt="Previous prompt",
                                     bindToCurrentThread=True, **options), caller or self.lead)

    def update(self, **args):
        return self.host.answer(call("schedule_task", scheduledTaskId=self.schedule, **args), self.lead)

    def delete(self, sid=None):
        return self.host.answer(call("delete_scheduled_task", scheduledTaskId=sid or self.schedule),
                                self.lead)

    def host_state(self):
        return self.host.answer(call("list_scheduled_tasks", scheduledTaskId=self.schedule), self.lead)

    def action(self, result, action):
        self.assertEqual(result.get("action"), action, f"patrol must answer {action}: {result}")
        return result

    def raw_check(self, body=None, *, lead=None, args=None, repo=None):
        return self.auto_raw("patrol-check", *(args if args is not None else self.slot),
                             "--lead", lead or self.lead, *(["--file", "-"] if body is not None else []),
                             data=json.dumps(body) if body is not None else None, repo=repo)

    def check(self, body=None, **kwargs):
        return self.json_output(self.raw_check(body, **kwargs))

    def json_output(self, proc):
        output = self.okay(proc)
        self.assertEqual(len(output.splitlines()), 1, output)
        return json.loads(output)

    def show_record(self, *args):
        """`show` always printed its record on many lines."""
        return json.loads(self.okay(self.auto_raw("show", *args)))

    def refuse(self, proc):
        self.assertEqual(proc.returncode, 2, (proc.stdout, proc.stderr))
        self.assertEqual(proc.stdout, "")
        self.assertTrue(proc.stderr.startswith("t3-autonomous-patrol: "), proc.stderr)

    def reading(self, answer):
        return dict(request=deepcopy(answer["request"]), answers=self.host.reads(answer["reads"], self.lead))

    def observe(self):
        out = self.action(self.check(), "observe")
        self.assertEqual(out["sessionId"], self.sid)
        self.assertEqual(out["groupId"], self.gid)
        request = out["request"]
        self.assertEqual(request["purpose"], "check")
        self.assertEqual(request["operationId"], out["operationId"])
        self.assertRegex(request["issuedAt"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertRegex(request["snapshot"], r"^[a-fA-F0-9]+$")
        return out

    def scan(self):
        return self.check(self.reading(self.observe()))

    def settle(self, answer, *facts):
        return self.check(dict(request=answer["request"], answers=list(facts)))

    def after_deletion(self, out):
        facts = self.host.reads(out["reads"], self.lead)
        schedule_read = call("list_scheduled_tasks", scheduledTaskId=self.schedule)
        if not any(row["tool"] == schedule_read["tool"] and row["args"] == schedule_read["args"]
                   for row in facts):
            facts.append(self.host_state())
        return self.settle(out, *facts)

    def pause(self, *, settled=True):
        out = self.action(self.scan(), "pause")
        self.assertEqual(out["hostCall"], call("schedule_task", scheduledTaskId=self.schedule, enabled=False))
        if not settled:
            return out
        fact = self.host.answer(out["hostCall"], self.lead)
        return self.action(self.settle(out, fact), "idle_paused")

    def resume(self, out):
        self.action(out, "resume")
        self.assertEqual(out["hostCall"], call("schedule_task", scheduledTaskId=self.schedule, enabled=True))
        fact = self.host.answer(out["hostCall"], self.lead)
        self.running_after(self.settle(out, fact))

    def running_after(self, out):
        self.action(out, "active")
        self.assertNotIn("patrolOperation", self.state())
        self.assert_single_running()

    def assert_single_running(self):
        self.assertEqual(list(self.host.schedules), [self.schedule])
        row = self.host.schedules[self.schedule]
        self.assertTrue(row["enabled"])
        self.assertEqual(row["boundThreadId"], self.lead)
        self.assertEqual(self.auto("status", *self.slot)["SCHEDULED_TASK_ID"], self.schedule)

    def block(self, out, dimension, subject, *, count=None):
        self.action(out, "busy")
        self.assertNotIn("hostCall", out)
        self.assertIn(subject, out["items"][dimension])
        if count is not None:
            self.assertEqual(out["counts"][dimension], count)

    def reason(self, out, *, dimension=None, subject=None, code=None):
        expected = {key: value for key, value in
                    dict(dimension=dimension, id=subject, code=code).items() if value is not None}
        self.assertTrue(any(all(row.get(key) == value for key, value in expected.items())
                            for row in out.get("reasons", [])), (expected, out))

    def submit_cli(self, command="launch", *, op="task.launch", lead=None, stdin=False, trace=None):
        data = dict(version=1, groupId=self.gid, targetRef=REF, commandId=command, op=op,
                    authSource="user-confirmed", evidenceRef="user:approved")
        if op == "task.launch":
            data.update(taskId="task-" + command, transportMode="local-direct-legacy")
        if op == "dispatcher.refresh":
            data["freshContext"] = True
        args = ["group", "submit", "--no-send", "--file", "-" if stdin else self.file(data)]
        if lead:
            args += ["--lead", lead]
        if trace:
            return self.json_output(self.run_cli([sys.executable, "-B", "-c", TRACE_READS,
                                                 SCRIPTS / "t3-flow.py", *trace, *args],
                                                data=json.dumps(data) if stdin else None))
        return self.flow_input(*args, data=data if stdin else None)

    def submit_decision(self, command, *, lead=None, stdin=False):
        data = dict(version=1, groupId=self.gid, targetRef=REF, commandId=command,
                    op="stage.advance", taskId="finished", stage=2,
                    authSource="standing-rule", evidenceRef="verified-review")
        action = dict(kind="group.command", command=data, payload=None)
        dossier = GroupFixture.describe("stage-advance-1-to-2", action)
        args = ["group", "submit", "--no-send", "--decision", "-" if stdin else self.file(dossier)]
        if lead:
            args += ["--lead", lead]
        return self.flow_input(*args, data=dossier if stdin else None)

    def flow_input(self, *args, data=None):
        return self.json_output(self.run_cli([sys.executable, "-B", SCRIPTS / "t3-flow.py", *args],
                                        data=json.dumps(data) if data is not None else None))

    def hint(self, out, action):
        self.assertIn("autonomousPatrol", out, f"{action} instruction is missing")
        return self.action(out["autonomousPatrol"], action)

    def invoke(self, command, *, fact=None, request=None, lead=None):
        argv = shlex.split(command)
        if lead:
            argv += ["--lead", lead]
        body = None
        if request is not None:
            body = json.dumps(dict(request=request, answers=[fact]))
            argv += ["--file", "-"]
        return self.run_cli(argv, data=body)

    def hint_resume(self, hint):
        self.assertEqual(hint["request"]["purpose"], "settle")
        self.assertIsNone(hint["request"]["snapshot"])
        self.assertEqual(hint["request"]["operationId"], hint["operationId"])
        self.assertEqual(hint["hostCall"], call("schedule_task", scheduledTaskId=self.schedule, enabled=True))
        fact = self.host.answer(hint["hostCall"], self.lead)
        self.running_after(self.json_output(self.invoke(hint["checkCommand"], fact=fact, request=hint["request"])))

    def queue(self):
        return self.auto("queue-pending", *self.slot, "--json", json.dumps(PENDING))

    def record_patrol(self):
        patrol = dict(threadsChecked=1, forgottenReportsRecovered=0, autoDecisionsMade=0,
                      pendingAdded=0, summary="Routine patrol", activeThreads=[])
        return self.auto("record-patrol", *self.slot, "--json", json.dumps(patrol))

    def disable(self):
        for row in list(self.host.schedules.values()):
            if self.sid in row["title"]:
                self.delete(row["scheduledTaskId"])
        flags = ["--schedule-cleanup-status", "deleted" if self.schedule else "none"]
        return self.auto("disable", *self.slot, *flags)

    def takeover(self, lead):
        out = self.flow("group", "bootstrap", "--target", "main", "--project", PROJECT,
                        "--lead", lead, "--takeover", "--no-send", "--no-inherit-prefs")
        self.assertEqual(out["groupId"], self.gid)
        self.lead = lead
        return out

    def bind_recovery(self, out, fact=None):
        self.action(out, "rebind")
        self.assertIn(self.sid, out["title"])
        if fact is None:
            candidates = self.host.answer(call("list_scheduled_tasks"), self.lead)["result"]["tasks"]
            owned = []
            for row in candidates:
                if self.sid in row["title"]:
                    if row["boundThreadId"] == self.lead:
                        owned.append(row)
                    else:
                        self.delete(row["scheduledTaskId"])
            if owned:
                self.schedule = owned[0]["scheduledTaskId"]
                for extra in owned[1:]:
                    self.delete(extra["scheduledTaskId"])
                fact = self.update(enabled=True)
            else:
                fact = self.host.answer(call("schedule_task", title=out["title"], prompt="Grouped patrol",
                                             bindToCurrentThread=True), self.lead)
        self.schedule = fact["result"]["scheduledTaskId"]
        self.running_after(self.settle(out, fact))

    def lock_barrier(self, lock, script, *args):
        """A child that stops right before it takes this lock."""
        self.env = os.environ.copy()
        adapter = self.tmp / f"adapter-{script}"
        adapter.write_text(LOCK_ADAPTER.format(script=str(SCRIPTS / script)))
        child = ProcessBarrier(self, adapter, "before-lock", lock.stat().st_ino, args)
        child.ready()
        return child

    @contextmanager
    def barrier(self, body, *, ordinal=1, side="after"):
        r_ready, w_ready = os.pipe()
        r_go, w_go = os.pipe()
        args = [sys.executable, "-B", "-c", REPLACE_BARRIER, SCRIPTS / "t3-autonomous-patrol.py",
                self.session_path.name, ordinal, side, w_ready, r_go,
                "patrol-check", *self.slot, "--lead", self.lead, "--file", self.file(body)]
        with subprocess.Popen(list(map(str, args)), cwd=self.repo, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(w_ready, r_go)) as child:
            os.close(w_ready)
            os.close(r_go)
            try:
                self.assertTrue(select.select([r_ready], [], [], 20)[0], "patrol must reach session write")
                self.assertEqual(os.read(r_ready, 1), b"1", "patrol must publish at the designated write")

                def finish():
                    os.write(w_go, b"g")
                    stdout, stderr = child.communicate(timeout=20)
                    return subprocess.CompletedProcess(args, child.returncode, stdout, stderr)

                yield finish
            finally:
                if child.poll() is None:
                    child.kill()
                os.close(r_ready)
                os.close(w_go)

    def edit_group(self, change):
        self.mutate(self.group_path, change)

    def task_row(self, name, *, mode="local-v2", status="settled", **extra):
        row = dict(taskId=name, transportMode=mode, status=status, workerThreadId=f"worker-{name}",
                   cleanupIntent={"settled": status == "settled"}, **extra)
        self.edit_group(lambda group: group["tasks"].update({name: row}))
        return row

    def finished_flow(self, name="finished", **fields):
        self.task_row(name, branch=BRANCH)
        return self.flow_record(f"group-{self.gid}", gid=self.gid, task=name, worker=f"worker-{name}",
                                event="task.completed", **fields)

    def notice(self, name="milestone", *, epoch=1, dispatcher=DISPATCHER, deliver=False, **fields):
        data = dict(version=1, groupId=self.gid, epoch=epoch, notificationId=name,
                    kind="milestone", terminal=True, summary="Worker milestone", **fields)
        return self.send_notice(data, dispatcher=dispatcher, deliver=deliver)

    def send_notice(self, data, *, dispatcher=DISPATCHER, deliver=False):
        return self.flow("group", "notify", "--dispatcher", dispatcher,
                         "--deliver" if deliver else "--no-send", "--file", self.file(data))

    def acknowledge(self, kind):
        group = json.loads(self.group_path.read_text())
        entries = [row for row in group["outbox"] if row["kind"] == kind and not row["acked"]]
        for row in entries:
            self.flow("group", "pending-deliveries", "--group", self.gid, "--ack", row["outboxId"], "--no-send")
        return entries

    def receipt_path(self, prefix):
        folder = group_store.receipts_dir(self.repo)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = folder / f"{prefix}-{self.gid}-fixture.json"
        path.touch(mode=0o600)
        return path

    def rotate_dispatcher(self, dispatcher):
        self.host.add(dispatcher, activeRunId=None, pendingRequestCount=0, status="idle")
        return self.bind(self.gid, dispatcher, extra=("--rotate", "--dead-evidence", "Prior worker ended"))

    def foreign_lead(self):
        new = "lead-next"
        self.host.add(new, activeRunId=None, pendingRequestCount=0, status="idle")
        return new

    def worker_fixture(self, task="finished"):
        self.task_row(task, branch=BRANCH)
        if not self.worktree.exists():
            self.run_process(["git", "worktree", "add", "-qb", BRANCH, self.worktree, "main"], self.repo)
        command = dict(v=1, stage=1, task=task, request="worker-request")
        path = self.flow_record(f"group-{self.gid}", gid=self.gid, task=task, worker=f"worker-{task}",
                                event=None, run="worker-run", authorized=True, command=command, batch="worker-batch")
        row = json.loads(path.read_text())
        settings = self.launch_payload()["meta"]
        settings.update(coordinatorThreadId=DISPATCHER, taskThreadId=f"worker-{task}", publishAuthorized=True,
                        modelConfig={"_routing": {"version": 1, "task": task, "project": row["project"],
                                                  "thread": f"group-{self.gid}", "groupId": self.gid},
                                     "HOST": {"provider": "test", "model": "fixture"}})
        self.okay(self.run_cli(["bash", SCRIPTS / "t3-workflow-state.sh", "init"],
                              data=json.dumps({"taskMeta": settings}), repo=self.worktree))
        return command["request"]

    def worker_result(self, request, *flags, env=None):
        incident = self.file({"event": "decision.required", "summary": "Review options",
                              "options": ["Proceed", "Wait"], "recommendation": "Wait"})
        proc = self.run_cli([sys.executable, "-B", SCRIPTS / "t3-flow.py", "result",
                             "--request", request, "--thread", "worker-finished", "--incident",
                             incident, *flags], repo=self.worktree, env=env)
        out = self.json_output(proc)
        self.assertNotIn("autonomousPatrol", out)
        return json.loads(values(proc.stderr)["T3_FLOW_DELIVERY_JSON"])

    def reconcile_publication(self, request, url):
        self.publish_url(url)
        out = self.json_output(self.run_cli([sys.executable, "-B", SCRIPTS / "t3-flow.py", "result",
                                        "--request", request, "--thread", "worker-finished",
                                        "--pr-published", "--no-send"], repo=self.worktree))
        self.assertEqual(out["kind"], "pr.published")
        head = out["head"]
        facts = dict(url=url, branch=BRANCH, base="main", head=head, remoteHead=head)
        published = self.reconcile_result(out, publication=facts)
        self.assertEqual(published["action"], "published")
        return published

    def actionable_result(self):
        request = self.worker_fixture()
        meta = self.worker_result(request)
        listing = self.flow("group", "reconcile", "--group", self.gid, "--json")
        self.assertIn(meta["receiptId"], [row["receiptId"] for row in listing["candidates"]])
        return meta["receiptId"]

    def seed_cross_url(self, name, url):
        self.notice("acknowledged", taskId=name, prUrl=url)
        self.acknowledge("notification.deliver")

    def publish_url(self, url):
        patch = self.file({"crState": {"publishStatus": "published", "prUrl": url}})
        self.okay(self.run_cli(["bash", SCRIPTS / "t3-workflow-state.sh", "patch", "--file", patch],
                              repo=self.worktree))

    def seed_pr_source(self, source, url):
        publication = dict(prUrl=url, head=self.run_process(["git", "rev-parse", "HEAD"], self.repo).strip())
        if source == "notification":
            self.task_row("remote", mode="remote-legacy")
            self.seed_cross_url("remote", url)
        elif source in ("completedPublication", "reportedPublication", "settledPublications"):
            fields = {source: [publication] if source == "settledPublications" else publication}
            return self.finished_flow(**fields).unlink
        elif source in ("pub", "cont", "result"):
            flow_path = self.finished_flow(command={"request": "current-request", "stage": 1})
            path = self.receipt_path(source)
            kind = {"pub": "pr.published", "cont": "continuation", "result": "result"}[source]
            event = dict(v=1, stage=1, task="finished", request="previous-request", event="task.completed",
                         evidenceRef="delivery", head=publication["head"])
            path.write_text(json.dumps(dict(kind=kind, taskId="finished", groupId=self.gid,
                                            request="previous-request", event=event, **publication)))
            return lambda: (path.unlink(), flow_path.unlink())
        elif source == "pr.merge":
            self.task_row("merge-task", mode="remote-legacy")
            command = dict(version=1, groupId=self.gid, targetRef=REF, commandId="merge",
                           op="pr.merge", taskId="merge-task", authSource="user-confirmed",
                           evidenceRef="user:approved", expectedHeadSha=publication["head"], prUrl=url)
            self.flow_input("group", "submit", "--file", "-", "--no-send", data=command)
            self.edit_group(lambda group: group["commands"]["merge"].update(status="completed"))
            self.acknowledge("command.wake")
            return group_store.command_file_path(self.repo, self.gid, "merge").unlink
        elif source == "crState":
            self.worker_fixture()
            self.publish_url(url)
        return lambda: None

    def dispatcher_note(self, out):
        note = self.hint(out, "notify")["notification"]
        self.assertTrue(note["notificationId"].startswith("patrol-"))
        self.assertEqual(note["kind"], "milestone")
        self.assertIs(note["terminal"], True)
        self.flow_input("group", "validate", "group-notification", "-", data=note)
        return note

    def flush_transport(self, caller):
        self.assertTrue(self.transport_log.is_file(), "the fake transport must receive a send")
        requests = [json.loads(line) for line in self.transport_log.read_text().splitlines()]
        self.transport_log.unlink()
        for request in requests:
            self.assertNotIn("_tag", self.host.answer(request, caller)["result"])
        return requests

    def deliver_notice(self, note, *, dispatcher=DISPATCHER):
        previous = os.environ.pop("T3_FLOW_AUTO_DELIVER", None)
        try:
            out = self.send_notice(note, dispatcher=dispatcher, deliver=True)
            sends = self.flush_transport(dispatcher)
        finally:
            if previous is not None:
                os.environ["T3_FLOW_AUTO_DELIVER"] = previous
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0]["args"]["threadId"], self.lead)
        self.assertNotIn("autonomousPatrol", out)
        return out

    def reconcile_result(self, meta, *, publication=None):
        observation = {"runId": "worker-run", "status": "completed", "idle": True}
        if publication is None:
            observation.update(runId="worker-continuation", runOrdinal=2, currentRecordRunOrdinal=1,
                               triggerSource="user", assistantMessages=[meta["reportAttestation"]])
        args = ["group", "reconcile", "--group", self.gid, "--task", "finished",
                "--dispatcher", DISPATCHER, "--epoch", "1", "--receipt-id", meta["receiptId"],
                "--run-observation", self.file(observation), "--no-send", "--json"]
        if publication is not None:
            args.extend(["--publication", self.file(publication)])
        return self.flow(*args)

    def assert_worker_wake(self, meta):
        self.assertEqual(meta["receiptState"], "actionable")
        self.assertIn("delivery", meta, "actionable Worker result must wake the Dispatcher")
        wake = meta["delivery"]
        self.assertEqual(wake["status"], "fallback_host_call")
        self.assertEqual(wake["hostCall"]["tool"], "t3_thread_send")
        self.assertEqual(wake["hostCall"]["args"]["threadId"], DISPATCHER)
