"""Process and host fixtures for the lead rotation contract."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
import select
import shlex
import subprocess
import sys
from contextlib import contextmanager

from cross_repo_support import PROJECT_A, SHAPES
from kerrigan_support import HUB, OPTIONS, SCRATCH, KerriganFixture
from patrol_support import ORIGIN, PatrolFixture, PatrolHost, REPLACE_BARRIER, SCRIPTS
from retirement_support import RetirementHost, SHAPES as RETIREMENT_SHAPES
from sidebar_support import LEAD, LOCAL, PROJECT, HostRefused

FLOW = SCRIPTS / "t3-flow.py"
ROTATE = ("group", "lead-rotate")
CLOCK = """
import runpy, sys, time
shift, script, *args = sys.argv[1:]
clock = time.time
time.time = lambda: clock() + float(shift)
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""


def call(tool, **args):
    return {"tool": tool, "args": args}


def failure(code):
    return {"_tag": "OrchestratorMcpFailure", "code": code}


class LeadHost(RetirementHost):
    def __init__(self):
        super().__init__()
        self.launch_ids = {}
        self.schedule_ids = {}
        self.schedule_serial = 0
        self.links = {}
        self.watches = set()
        self.ended = set()
        self.lost = set()
        self.failures = {}
        self.page_size = 2
        self.end_tools = {"watch_pull_request"}
        self.waiters = {}

    def add(self, thread, **fields):
        row = super().add(thread, **fields)
        row["link"] = f"[{thread}](t3-thread://v2/{SHAPES['environmentLinks']['environmentId']}/{thread})"
        return row

    @staticmethod
    def run_id(thread, ordinal):
        return f"run:thread:{thread.replace(':', '%3A')}:ordinal:{ordinal}"

    def read(self, thread, environment=LOCAL):
        result = super().read(thread, environment)
        result["thread"]["link"] = self.thread(thread, environment)["link"]
        self.show_watches(result["thread"])
        return result

    def list(self, environment=LOCAL, project=None):
        rows = super().list(environment, project)
        for row in rows:
            self.show_watches(row)
        return rows

    def show_watches(self, row):
        """The host shows an idle thread that watches a pull request as `waiting` for one task per watch.
        A watch lasts until the pull request merges, closes or is unwatched."""
        tasks = [{"taskId": f"pull-request-watch:{url.removeprefix('https://').replace('/pull/', '#')}",
                  "kind": "monitor", "description": "Watching a pull request", "awaited": True}
                 for owner, url in sorted(self.watches)
                 if owner == row["threadId"] and self.links[owner][url]["state"] == "open"]
        if tasks and not self.thread(row["threadId"])["activeRunId"]:
            row.update(status="waiting", pendingBackgroundTasks=[*(row.get("pendingBackgroundTasks") or []), *tasks])

    def start_next(self, thread):
        self.finish(thread)
        row = self.thread(thread)
        queued = next(run for run in self.runs[LOCAL, thread] if run["status"] == "queued")
        queued.update(status="running", startedAt=datetime.now(timezone.utc).isoformat())
        row.update(activeRunId=queued["runId"], status="running")
        row["pendingRequestCount"] -= 1
        self.last_started[LOCAL, thread] = queued["runId"]
        self.ended.discard(thread)
        return queued["runId"]

    def page(self, rows, args, key):
        start = int(args.get("cursor", 0))
        stop = start + self.page_size
        return {key: rows[start:stop], "nextCursor": stop if stop < len(rows) else None}

    def add_pr(self, number, *, owner=LEAD, watching=True, state="open"):
        url = f"https://github.com/example/patrol/pull/{number}"
        self.links.setdefault(owner, {})[url] = {
            **RETIREMENT_SHAPES["mcpPr"], "url": url, "state": state, "watching": watching,
            "host": "github.com", "repository": "example/patrol", "number": number,
            "source": "manual", "stack": None, "title": None,
        }
        if watching:
            self.watches.add((owner, url))
        return url

    def answer(self, request, caller=LEAD):
        tool, args = request["tool"], request["args"]
        self.calls.append((caller, deepcopy(request)))
        try:
            faults = self.failures.get(tool, [])
            result = faults.pop(0) if faults else self.perform(tool, args, caller)
        except HostRefused as exc:
            result = failure(str(exc))
        if tool in self.end_tools and "_tag" not in result:
            self.finish(caller)
            self.ended.add(caller)
        if tool in self.lost:
            self.lost.remove(tool)
            return None
        return {**deepcopy(request), "result": deepcopy(result)}

    def perform(self, tool, args, caller):
        thread = args.get("threadId", caller)
        if tool == "t3_thread_read":
            if (LOCAL, thread) not in self.threads:
                return failure("thread_not_found")
            size = args.get("limit", self.page_size)
            if "afterPosition" in args:
                page = self.pages(thread, size=max(1, len(self.items[LOCAL, thread])))[0]
                page["items"] = [item for item in page["items"] if item["position"] > args["afterPosition"]][:size]
                page.pop("earlierPosition")
                return page
            pages = self.pages(thread, size=size)
            before = args.get("beforePosition")
            return next(page for page in pages if before is None or
                        not page["items"] or page["items"][-1]["position"] < before)
        if tool == "t3_thread_list":
            rows = self.list(project=args.get("projectId"))
            if "clientRequestId" in args:
                rows = [row for row in rows if row["threadId"] == self.launch_ids.get(args["clientRequestId"])]
            return {"currentThreadId": caller, **self.page(rows, args, "threads")}
        if tool == "t3_thread_launch":
            key = args["clientRequestId"]
            if key not in self.launch_ids:
                child = f"mcp:launch:rotation-{len(self.launches) + 1}"
                self.launch(launcher=caller, thread=child)
                self.thread(child).update(parentThreadId=None, runCount=0,
                                          latestRunId=None, activeRunId=None, title=args["title"],
                                          worktreePath=args["workspaceStrategy"].get("worktreePath"))
                self.items[LOCAL, child].clear()
                self.runs[LOCAL, child].clear()
                self.message(child, args["message"], senderThreadId=caller)
                self.launch_ids[key] = child
            return {"threadId": self.launch_ids[key], "link": self.thread(self.launch_ids[key])["link"]}
        if tool == "list_thread_pull_requests":
            rows = []
            for url, row in self.links.get(thread, {}).items():
                data = dict(row)
                if "watching" in row:
                    data["watching"] = (thread, url) in self.watches
                rows.append(data)
            return {"chains": [], **PatrolHost.page(self, rows, args, "pullRequests")}
        if tool in ("link_pull_request", "watch_pull_request", "unwatch_pull_request"):
            url = args["url"]
            if tool == "link_pull_request":
                row = next(rows[url] for rows in self.links.values() if url in rows)
                self.links.setdefault(thread, {})[url] = dict(row, watching=False)
            elif tool == "watch_pull_request":
                self.watches.add((thread, url))
            else:
                self.watches.discard((thread, url))
            return {"url": url}
        if tool == "pull_request_list":
            rows = {url: row for linked in self.links.values() for url, row in linked.items()
                    if row["state"] == args["state"]}
            return PatrolHost.page(self, list(rows.values()), args, "pullRequests")
        if tool == "pull_request_read":
            url = f'https://github.com/{args["repository"]}/pull/{args["number"]}'
            return next((linked[url] for linked in self.links.values() if url in linked),
                        failure("pull_request_not_found"))
        if tool == "list_scheduled_tasks":
            return {"tasks": [row for row in self.schedules
                              if args.get("scheduledTaskId", row["scheduledTaskId"]) == row["scheduledTaskId"]]}
        if tool == "schedule_task":
            request = args.get("clientRequestId")
            sid = args.get("scheduledTaskId") or self.schedule_ids.get(request)
            if sid:
                row = next(row for row in self.schedules if row["scheduledTaskId"] == sid)
                row.update({key: args[key] for key in ("enabled", "title", "prompt") if key in args})
            else:
                self.schedule_serial += 1
                sid = f"rotation-schedule-{self.schedule_serial}"
                if request:
                    self.schedule_ids[request] = sid
                self.schedule(sid, caller, **{key: args[key] for key in ("title", "prompt", "schedule", "enabled")
                                              if key in args})
                row = self.schedules[-1]
                row["nextRunAt"] = row["schedule"].get("runAt", "2099-01-01T00:00:00Z")
            if not row["enabled"]:
                row["nextRunAt"] = None
            elif row["nextRunAt"] is None:
                row["nextRunAt"] = "2099-01-01T00:00:00Z"
            return row
        if tool == "delete_scheduled_task":
            sid = args["scheduledTaskId"]
            row = next((row for row in self.schedules if row["scheduledTaskId"] == sid), None)
            if row is None:
                return failure("task_not_found")
            self.schedules.remove(row)
            return {"scheduledTaskId": sid}
        if tool == "t3_thread_wait":
            if self.thread(thread)["activeRunId"]:
                self.waiters.setdefault(thread, set()).add(caller)
                self.finish(caller)
                self.ended.add(caller)
                return {"next": "wait"}
            return {}
        if tool == "t3_thread_organize":
            self.apply(call(tool, **args), caller)
            return {"ok": True}
        if tool == "t3_thread_send":
            key = args["clientRequestId"]
            if key not in self.accepted:
                self.accepted[key] = self.message(thread, args["message"], senderThreadId=caller,
                                                  pending=bool(self.thread(thread)["activeRunId"]))
            return {"runId": self.accepted[key]}
        raise AssertionError(f"Unexpected fake host call: {tool}")

    def finish_and_wake(self, thread):
        self.finish(thread)
        for waiter in self.waiters.pop(thread, ()):
            self.wake(waiter, "Wait completed")

    def wake(self, caller, text):
        self.ended.discard(caller)
        return self.message(caller, text)

    def fire(self, task, *, forget=True):
        assert task["enabled"] and not task.get("blockedByPolicy")
        self.wake(task["boundThreadId"], task["prompt"])
        if forget:
            self.schedules.remove(task)
        else:
            task["nextRunAt"] = None

    def reads(self, checks, caller):
        answers = []
        for request in checks:
            while True:
                answer = self.answer(request, caller)
                if answer is None:
                    break
                answers.append(answer)
                result = answer["result"]
                if result.get("nextCursor") is not None:
                    request = call(request["tool"], **{**request["args"], "cursor": result["nextCursor"]})
                elif result.get("earlierPosition") is not None:
                    request = call(request["tool"], **{**request["args"], "beforePosition": result["earlierPosition"]})
                else:
                    break
        return answers


class LeadFixture(PatrolFixture):
    def start_host(self):
        self.lead = LEAD
        self.run_process(["git", "config", "remote.origin.url", ORIGIN + ".git"], self.repo)
        self.host = LeadHost()
        self.host.add(LEAD, runCount=0, pinned=True, branch="main")
        self.host.add("dispatcher", activeRunId=None, status="completed")
        self.host.say("Yes, rotate the lead.")

    def setUp(self):
        super().setUp()
        os.environ["T3_KERRIGAN_STATE_DIR"] = str(self.tmp / "kerrigan")

    def bootstrap(self, **options):
        if hasattr(self, "project"):
            options.setdefault("project", self.project)
        return super().bootstrap(**options)

    def start(self, *, project=None, **options):
        self.project = project or PROJECT
        self.boot(**{"bound": False, "enable": False, **options})
        self.host.thread(LEAD)["projectId"] = self.project
        self.host.thread("dispatcher")["projectId"] = self.project

    def hub_fixture(self):
        """Reuse Kerrigan's real CLI on the same repository and fake host."""
        self.start(project=PROJECT_A)
        hub = KerriganFixture()
        hub.tmp, hub.repo, hub.gid = self.tmp, self.repo, self.gid
        hub.state = self.tmp / "kerrigan"
        hub.state_file = hub.state / "state.json"
        hub.scratch = self.tmp / SCRATCH
        hub.scratch.mkdir()
        hub.projects = hub.saved(hub.listing([hub.project(SCRATCH, hub.scratch),
                                               hub.project(PROJECT_A, self.repo)]))
        hub.epoch = None
        hub.start()
        self.host.add(HUB, project=SCRATCH, runCount=0)
        return hub

    def hub_answer(self):
        hub = self.hub_fixture()
        published = hub.publish()
        if published.get("hostCall"):
            self.host.answer(published["hostCall"], LEAD)
        label = hub.turn()["items"][0]["label"]
        displayed = hub.displayed(label)
        transcript = [(1, "human", "Show the question"), (1, "assistant", displayed),
                      (2, "human", OPTIONS[0])]
        reply = hub.invoke("reply", *hub.hub_args(), "--item", label,
                           *hub.proof(transcript, active=2), *hub.read(LEAD, PROJECT_A))
        result = self.json_output(reply)
        self.assertIn("hostCall", result, "the hub must have stored an answer for delivery")
        return hub, label, result

    def command(self, *args, data=None, shift=0):
        argv = [sys.executable, "-B"]
        if shift:
            argv += ["-c", CLOCK, str(shift)]
        return self.run_cli([*argv, FLOW, *args], data=data)

    def rotation_args(self, verb, *args, lead=None, gid=None):
        return (*ROTATE, verb, "--group", gid or self.gid, "--lead", lead or self.lead, *args)

    def rotation(self, verb, *args, lead=None, gid=None, shift=0):
        return self.command(*self.rotation_args(verb, *args, lead=lead, gid=gid), shift=shift)

    def outcome(self, result, *actions):
        answer = self.json_output(result)
        self.assertIn(answer.get("action"), actions, f"CLI must answer with one of {actions}: {answer}")
        return answer

    def refused_rotation(self, result, code=None):
        self.assertNotEqual(result.returncode, 0, f"rotation must refuse ({code}): {result.stdout}")
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.startswith(f"t3-flow: lead-rotate refused: {code or ''}"), result.stderr)

    def record(self):
        return json.loads(self.group_path.read_text())

    def snapshot(self):
        return tuple(path.read_bytes() if path.exists() else None
                     for path in (self.group_path, self.session_path, self.sidecar()))

    def sidecar(self):
        return self.group_path.parent.parent / "lead-turns" / f"{self.gid}.json"

    def prepare_args(self, *, confirmation="message:yes", summary="Continue the work.", lead=None, body=None):
        lead = lead or self.lead
        path = self.file(None)
        path.write_bytes(summary if isinstance(summary, bytes) else summary.encode())
        if body is None:
            body = {"answers": self.host.reads([call("t3_thread_read", threadId=lead),
                                                 call("list_thread_pull_requests", threadId=lead)], lead)}
        return self.rotation_args("prepare", "--confirmed-by", confirmation,
                                  "--summary-file", path, "--file", self.file(body), lead=lead)

    def prepare_rotation(self, *, action="prepared", shift=0, **options):
        return self.outcome(self.command(*self.prepare_args(**options), shift=shift), action)

    def launch_rotation(self, pending):
        entry = pending["hostCall"]
        answer = self.host.answer(entry, self.lead)
        if answer is not None:
            self.assertNotIn("_tag", answer["result"])
        return self.host.launch_ids[entry["args"]["clientRequestId"]]

    def accept_args(self, pending, child, *args, body=None):
        if body is None:
            body = {"answers": self.host.reads([call("t3_thread_list"),
                                                 call("t3_thread_read", threadId=child, afterPosition=-1)], child)}
        return self.rotation_args("accept", "--handoff", pending["handoffId"], "--file", self.file(body),
                                  *args, lead=child)

    def accept_rotation(self, pending, child, *, action="accepted", send=False):
        args = self.accept_args(pending, child, *([] if send else ["--no-send"]))
        answer = self.outcome(self.command(*args), action)
        self.lead = child
        return answer

    def rotate(self, *, end_old=True, **options):
        old = self.lead
        pending = self.prepare_rotation(**options)
        child = self.launch_rotation(pending)
        answer = self.accept_rotation(pending, child)
        if end_old:
            while self.host.thread(old)["pendingRequestCount"]:
                self.host.start_next(old)
            self.host.finish(old)
        return pending, answer

    def turn(self, *, lead=None, evidence=None, reset=False):
        lead = lead or self.lead
        if evidence is None:
            evidence = json.dumps(self.host.read(lead))
        result = self.json_output(self.command("group", "lead-turn", "--group", self.gid, "--lead", lead,
                                               "--file", "-", *(["--reset"] if reset else []), data=evidence))
        self.assertIn("recorded", result, f"lead-turn must report whether it recorded evidence: {result}")
        return result

    def schedule_for(self, rebind):
        """The lookup of the protocol: adopt the schedule that an interrupted step created, or create one."""
        listed = self.host.answer(call("list_scheduled_tasks"), self.lead)["result"]["tasks"]
        mine = [row for row in listed if self.sid in row["title"] and row["boundThreadId"] == self.lead]
        found = {"scheduledTaskId": mine[0]["scheduledTaskId"]} if mine else {
            "title": rebind["title"], "bindToCurrentThread": True}
        return call("schedule_task", **found, prompt="Grouped patrol", enabled=rebind.get("enabled", True))

    def move_patrol(self, *, enabled, interrupt=None, inject=None, resumes=False, legacy=False):
        """Drive the existing patrol protocol using the answer that names the next step.

        With `resumes` or `inject`, a paused schedule is created disabled and work then enables it.
        """
        observed = None
        interrupted = False
        for _ in range(16):
            output = self.check(observed)
            action = output["action"]
            if action in ("active", "idle_paused") and not output.get("hostCall"):
                self.assertEqual(action, "active" if enabled else "idle_paused")
                break
            if action == "rebind":
                if not legacy:
                    self.assertIs(output.get("enabled"), enabled and inject is None and not resumes)
                request = self.schedule_for(output)
            else:
                request = output.get("hostCall")
            observed = self.reading({"reads": [], **output})
            if request:
                tag = request["tool"]
                if interrupt == (tag, "before") and not interrupted:
                    interrupted = True
                    observed = None
                    continue
                result = self.host.answer(request, self.lead)
                if action == "rebind" and inject:
                    inject()
                    inject = None
                if interrupt == (tag, "after") and not interrupted:
                    interrupted = True
                    observed = None
                    continue
                if result is not None:
                    observed["answers"].append(result)
        else:
            self.fail("patrol did not settle")
        if interrupt:
            self.assertTrue(interrupted, interrupt)
        self.assertEqual(len(self.host.schedules), 1)
        schedule = self.host.schedules[0]
        self.assertEqual(schedule["boundThreadId"], self.lead)
        self.assertIs(schedule["enabled"], enabled)
        self.schedule = schedule["scheduledTaskId"]
        self.assertEqual(self.auto("status", *self.slot)["SCHEDULED_TASK_ID"], self.schedule)

    def check_plan(self, *extra, lead=None, shift=0, observations=None):
        lead = lead or self.lead
        initial = self.outcome(self.rotation("status", lead=lead, shift=shift), "observe", "none")
        if observations is None:
            body = {"request": deepcopy(initial["request"]),
                    "answers": self.host.reads(initial["reads"], lead)}
        else:
            body = deepcopy(observations)
        body["answers"].extend(extra)
        result = self.outcome(self.rotation("status", "--file", self.file(body), lead=lead, shift=shift),
                              "remaining", "done", "none", "observe")
        return result, body

    def entry(self, plan, code):
        matches = [entry for entry in plan["remaining"] if entry["code"] == code]
        self.assertTrue(matches, f"plan must contain {code}: {plan}")
        return matches[0]

    def execute(self, command, *, body=None):
        argv = shlex.split(command)
        if body is not None:
            path = str(self.file(body))
            if "--archive-before" in argv:
                index = argv.index("--archive-before") + 1
                argv[index:index + bool(len(argv) > index and not argv[index].startswith("--"))] = [path]
            else:
                argv += ["--file", path]
        if "pin" in argv and any(word.endswith("t3-sidebar.py") for word in argv) and "--listing" not in argv:
            argv += ["--listing", str(self.file(self.host.list()))]
        return self.json_output(self.run_cli(argv))

    def play(self, entry, body=None):
        """Execute the printed command then the host calls, stopping at a host turn boundary."""
        output = self.execute(entry["command"], body=body) if entry["command"] else {}
        calls = entry["hostCalls"] + output.get("hostCalls", output.get("calls", []))
        if "hostCall" in output:
            calls.append(output["hostCall"])
        answers = []
        for call_spec in calls:
            answer = self.host.answer(call_spec, self.lead)
            if answer is not None:
                answers.append(answer)
            if answer is None or self.lead in self.host.ended or "_tag" in answer["result"]:
                break
        return output, answers

    def pin(self):
        plan, _ = self.check_plan()
        if any(entry["code"] == "not_pinned" for entry in plan["remaining"]):
            self.play(self.entry(plan, "not_pinned"))
        self.assertTrue(self.host.thread(self.lead)["pinned"])

    def continuation(self):
        plan, _ = self.check_plan()
        return self.play(self.entry(plan, "continuation_missing"))

    def finish_followup(self, body):
        result = self.outcome(self.rotation("finish", "--file", self.file(body)), "finished", "unchanged")
        for request in result["hostCalls"]:
            self.host.answer(request, self.lead)
        return result

    def advance(self, *, receipts=(), stop=None, limit=30):
        """Read each fresh plan and perform one eligible step until done or explicitly stopped."""
        for _ in range(limit):
            plan, body = self.check_plan(*receipts)
            receipts = []
            if plan["action"] == "done":
                return self.finish_followup(body)
            for entry in plan["remaining"]:
                if entry["code"] == stop:
                    return entry, body
                if entry["ask"]:
                    self.fail(f"follow-up needs user input: {entry['code']}")
                if entry["command"] or entry["hostCalls"]:
                    use_body = body if entry["code"] == "ready" else None
                    _, receipts = self.play(entry, use_body)
                    break
            else:
                self.fail(f"no actionable follow-up step: {plan['remaining']}")
            if self.lead in self.host.ended:
                if self.host.waiters:
                    self.host.finish_and_wake(LEAD)
                else:
                    task = next(task for task in self.host.schedules if task["nextRunAt"])
                    self.host.fire(task)
                receipts = []
        self.fail("follow-up did not settle")

    def archive_permission(self):
        ready, body = self.advance(stop="ready")
        out = self.execute(ready["command"], body=body)
        self.assertEqual(out.get("action"), "recorded", out)
        return out["hostCall"], body


    @contextmanager
    def replace_barrier(self, args, side, path=None):
        reader, ready = os.pipe()
        release, writer = os.pipe()
        argv = [sys.executable, "-B", "-c", REPLACE_BARRIER, FLOW,
                (path or self.group_path).name,
                1, side, ready, release, *args]
        with subprocess.Popen(list(map(str, argv)), cwd=self.repo, text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, pass_fds=(ready, release)) as child:
            os.close(ready)
            os.close(release)
            try:
                self.assertTrue(select.select([reader], [], [], 20)[0], "group write must reach barrier")
                self.assertEqual(os.read(reader, 1), b"1", "command must publish the group write")
                yield child, lambda: os.write(writer, b"g")
            finally:
                if child.poll() is None:
                    child.kill()
                child.communicate(timeout=20)
                os.close(reader)
                os.close(writer)
