"""Real command fixtures for the machine-wide scheduler contract."""
from contextlib import contextmanager
import json
import os
import select
from pathlib import Path
import subprocess
import sys

from cross_repo_support import CrossRepoFixture
from observation_support import ObservationFixture, SCRIPTS
from sidebar_support import DISPATCHER, WORKER, digest


QUEUED = "queued_for_wip_slot"
CLOCK = """
import runpy, sys, time
offset, script, *args = sys.argv[1:]
clock = time.time
time.time = lambda: clock() + int(offset)
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""
CRASH = r"""
import os, runpy, signal, sys
needle, boundary, skip, script, *args = sys.argv[1:]
skip = int(skip)
replace = os.replace
def crash(source, destination, *args, **kwargs):
    global skip
    match = os.path.basename(os.fsdecode(destination)) == needle
    if match and skip:
        skip -= 1
        match = False
    if match and boundary == "pause":
        os.write(1, b"paused\n")
        os.kill(os.getpid(), signal.SIGSTOP)
    if match and boundary == "before":
        os._exit(86)
    result = replace(source, destination, *args, **kwargs)
    if match:
        os._exit(86)
    return result
os.replace = crash
sys.argv = [script, *args]
runpy.run_path(script, run_name="__main__")
"""


class SchedulerAssertions:
    @property
    def registry(self):
        return Path(os.environ["HOME"]) / ".config/t3-workflow/wip"

    def argv(self, script, *args):
        return list(map(str, [sys.executable, "-B", SCRIPTS / script, *args]))

    def raw(self, script, *args, repo=None, env=None):
        return subprocess.run(self.argv(script, *args), cwd=repo or self.repo,
                              env=env, capture_output=True, text=True, timeout=20)

    def wrapped(self, wrapper, parameters, *args, repo=None):
        return subprocess.run(list(map(str, [sys.executable, "-B", "-c", wrapper,
                              *parameters, SCRIPTS / "t3-flow.py", *args])),
                              cwd=repo or self.repo, capture_output=True, text=True, timeout=20)

    def answer(self, result, message):
        self.assertEqual(result.returncode, 0, f"{message}: {result.stderr}")
        return json.loads(result.stdout)

    def failure(self, result, code, *, exit_code=None):
        self.assertNotEqual(result.returncode, 0, f"{code} must refuse without payload")
        if exit_code is not None:
            self.assertEqual(result.returncode, exit_code, code)
        self.assertIn(code, result.stderr, "refusal must identify the scheduler error")
        self.assertEqual(result.stdout, "", "refusal must expose no payload")

    def outcome(self, answer, expected):
        self.assertEqual(answer.get("outcome"), expected, f"expected scheduler outcome {expected}")
        return answer

    def queued(self, answer, position=None, stage=1):
        self.outcome(answer, QUEUED)
        self.assertTrue(answer.get("ticketId"), "queue answer must identify a durable ticket")
        self.assertEqual(answer.get("stage"), stage)
        if position is not None:
            self.assertEqual(answer.get("position"), position)
        self.assertIn(answer.get("reason"), {"global_full", "project_full", "older_ticket"})
        for key in ("message", "hostCall", "modelSelection", "clientRequestId"):
            self.assertNotIn(key, answer, "queueing must not expose an executable payload")
        return answer

    def inspect(self):
        response = self.flow("wip", "inspect", "--json")
        self.assertIn("leases", response, "inspection must expose scheduler leases")
        return response

    def used(self, count):
        self.assertEqual(self.inspect()["ceilings"]["global"]["used"], count,
                         "machine occupancy must include leases and outstanding offers once")

    def preferences_cap(self, scope="global", *flags, repo=None):
        args = ["wip", "--scope", scope]
        if repo:
            args += ["--repo", repo]
        return self.raw("t3-policy.py", *args, *flags)

    def cap(self, limit, *, repo=None):
        scope = "project" if repo else "global"
        current = self.answer(self.preferences_cap(scope, repo=repo), "read cap")
        self.assertIn("revision", current, "cap preferences must return a revision")
        flags = ("--clear",) if limit is None else ("--set", limit)
        return self.answer(self.preferences_cap(scope, *flags, "--revision", current["revision"], repo=repo),
                           "update cap")

    def wake(self, answer, ticket, thread):
        wakes = answer.get("wip", {}).get("wakes", [])
        offers = [wake for wake in wakes if wake["kind"] == "offer"]
        self.assertEqual(len(offers), 1, "release must produce exactly one FIFO offer")
        wake = offers[0]
        self.assertEqual(wake["targetThreadId"], thread)
        self.assertEqual(wake["status"], "fallback_host_call")
        self.assertEqual(wake["hostCall"]["tool"], "t3_thread_send")
        tag, payload = wake["hostCall"]["args"]["message"].split("\n", 1)
        self.assertEqual(tag, "T3_WIP_WAKE_V1")
        body = json.loads(payload)
        self.assertEqual(set(body), {"offerId", "ticketId", "groupId", "coordinator",
                                     "taskId", "stage", "commandId"})
        self.assertEqual(body["ticketId"], ticket["ticketId"])
        self.assertTrue(body["offerId"])
        self.assertTrue(self.flow("wip", "ack-wake", "--wake", wake["wakeId"], "--target", thread)["acked"])
        return wake

    def fake_wake_host(self, *, lose_reply=False):
        script = self.tmp / "acp-mcp-call"
        log = self.tmp / "transport.jsonl"
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "from pathlib import Path\n"
            "assert sys.argv[1:] == ['t3_thread_send', '-']\n"
            f"log = Path({str(log)!r})\n"
            "with log.open('a', encoding='utf-8') as output:\n"
            "    output.write(json.dumps(json.load(sys.stdin)) + '\\n')\n"
            f"raise SystemExit({int(lose_reply)})\n", encoding="utf-8")
        script.chmod(0o700)
        return script, log

    def clock(self, seconds, *args):
        return self.answer(self.wrapped(CLOCK, [seconds], *args), "advance scheduler time")

    def expect_crash(self, needle, boundary, *args, skip=0, repo=None):
        result = self.wrapped(CRASH, [needle, boundary, skip], *args, repo=repo)
        self.assertEqual(result.returncode, 86, f"must interrupt {boundary} replacement of {needle}: "
                                               f"exit {result.returncode}: {result.stderr}")
        self.assertEqual(result.stdout, "", "a crash before response must expose no payload")


    @contextmanager
    def pause_before_replace(self, destination, *args, repo=None):
        argv = list(map(str, [sys.executable, "-B", "-c", CRASH, destination, "pause", 0,
                              SCRIPTS / "t3-flow.py", *args]))
        with subprocess.Popen(argv, cwd=repo or self.repo, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as child:
            try:
                readable, _, _ = select.select([child.stdout], [], [], 15)
                self.assertTrue(readable, "writer must reach the origin publication boundary")
                self.assertEqual(child.stdout.readline().strip(), "paused",
                                 "writer must pause before replacing the origin")
                yield
            finally:
                if child.poll() is None:
                    child.kill()
                child.communicate(timeout=5)


class CodingFixture(ObservationFixture, SchedulerAssertions):
    request_fields = ("repo", "worker", "head", "task", "group_id", "scope", "dispatcher",
                      "batch_id", "launch_id", "brief", "selection", "initial_args", "payload")

    def setUp(self):
        super().setUp()
        os.environ["T3_FLOW_AUTO_DELIVER"] = "0"
        self.source_repo = self.repo
        self.requests = {}
        self.prefs.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def request_context(self, name):
        before = {key: getattr(self, key, None) for key in self.request_fields}
        vars(self).update(self.requests[name])
        try:
            yield
        finally:
            self.requests[name] = {key: getattr(self, key, None) for key in self.request_fields}
            vars(self).update(before)

    def file(self, name, data):
        task = getattr(self, "task", "setup")
        return super().file(f"{task}-{name}", data)

    def request(self, name, *, repo=None, grouped=True, tier="small-direct", cr="ui-light",
                authorized=True):
        root = repo or self.repository(f"repo-{name}")
        self.requests[name] = dict(repo=root, task=name, worker=self.tmp / f"worker-{name}",
                                   scope=f"coordinator-{name}", group_id=None,
                                   dispatcher=f"dispatcher-{name}", batch_id="initial-batch",
                                   launch_id=f"launch-{name}", payload=None)
        with self.request_context(name):
            branch = "feat/observation" if repo is None else f"feat/{name}"
            self.git(root, "worktree", "add", "-qb", branch, self.worker, "main")
            self.head = self.git(root, "rev-parse", "HEAD")
            if grouped:
                self.boot(stream=name, lead=f"lead-{name}")
            if repo is None and authorized:
                self.launch(workflow=tier, cr=cr)
            else:
                self.make_launch(tier, cr, authorized)
        return name

    def make_launch(self, tier, cr, authorized):
        batch = self.batch(self.batch_id)
        self.selection = batch["modelSelection"]
        self.brief = {
            "goal": "Coding request fixture", "dirty": "clean",
            "branch": self.git(self.worker, "branch", "--show-current"),
            "workspace": {"type": "existing_worktree", "worktreePath": str(self.worker)},
            "meta": dict(taskTitle=self.task, targetBranch="main", baseRef="main",
                         expectedBaseSha=self.head, completionEvidence=["focused tests"],
                         workflowTier=tier, tddExemptReason="test fixture", hasTrellis=False,
                         publishAuthorized=False, implementationAuthorized=authorized,
                         coordinatorThreadId=self.dispatcher if self.group_id else self.scope,
                         modelConfig=batch["modelConfig"]),
        }
        self.initial_args = ["prepare", *self.flow_flags(), "--stage", 1, "--batch", self.batch_id,
                             "--launch", self.file("launch", self.brief), "--tier", cr]
        if self.group_id:
            self.submit(self.launch_id, "task.launch", self.brief, transportMode="local-v2")
            self.initial_args += ["--command-id", self.launch_id]

    def start(self, name, *, bind=False):
        with self.request_context(name):
            answer = self.prepare()
            if bind:
                self.assertIn("clientRequestId", answer, "fixture must admit and bind a launch")
                self.bind()
            return answer

    def fill(self, count=3, *, bind_first=False):
        for index in range(count):
            name = f"holder-{index}"
            self.request(name)
            response = self.start(name, bind=bind_first and index == 0)
            self.assertIn("clientRequestId", response, "fixture must fill an available coding slot")

    def finish_run(self, name, kind="failed"):
        with self.request_context(name):
            incident = dict(event=kind, summary="Fixture ended")
            if kind == "failed":
                incident["retryable"] = False
            event = self.worker_result(incident)
            return self.consume(event)

    def origin_bytes(self, name):
        repo = self.requests[name]["repo"]
        return {path: path.read_bytes() for pattern in ("t3-flow-v1/*.json", "t3-project-groups-v1/**/*.json")
                for path in (repo / ".git").glob(pattern)}

    def retry(self, name):
        with self.request_context(name):
            return self.flow(*self.retry_arguments())

    def retry_arguments(self):
        return [*self.initial_args, "--retry", self.payload["clientRequestId"],
                "--selection", self.file("retry-selection", self.selection)]


    @contextmanager
    def marked_fixture(self):
        fixture = MarkedFixture()
        try:
            fixture.setUp()
            yield fixture
        finally:
            fixture.doCleanups()

    def flow_origin(self):
        return digest([self.scope, self.task]) + ".json"

    def workflow(self, operation, **data):
        result = self.run_command(["bash", SCRIPTS / "t3-workflow-state.sh", operation,
                                   "--file", self.file("workflow-input", data)], cwd=self.worker)
        self.assertEqual(result.returncode, 0, f"fixture workflow {operation}: {result.stderr}")

    def calibrate(self):
        self.workflow("patch", stage="stage2-implementing", mergeState={"contractSha": self.head})
        path = "fixture.test"
        (self.worker / path).write_text("Stage 3 fixture input\n", encoding="utf-8")
        self.git(self.worker, "add", path)
        self.git(self.worker, "commit", "-qm", "Add fixture test input")
        result = self.run_command(["bash", SCRIPTS / "t3-workflow-state.sh", "compute-red-tree",
                                   "--paths", path], cwd=self.worker)
        self.assertEqual(result.returncode, 0, result.stderr)
        tree = next(line.split("=", 1)[1] for line in result.stdout.splitlines()
                    if line.startswith("RED_INPUT_TREE="))
        self.workflow("patch", mergeState={"lastRedInputPaths": [path], "lastRedInputTree": tree})
        self.workflow("record-calibration", status="passed", alignmentSummary="Fixture aligned",
                      redToGreenEvidence="Fixture calibration evidence", verifiedTests=["focused tests"],
                      crFocusNotes=["fixture"])

    def next_stage(self, stage, *, commanded=False):
        batch = f"stage-{stage}"
        selection = self.batch(batch)["modelSelection"]
        args = ["prepare", *self.flow_flags(), "--stage", stage, "--batch", batch,
                "--selection", self.file(f"selection-{stage}", selection)]
        if commanded:
            command = f"advance-{stage}"
            head = self.git(self.worker, "rev-parse", "HEAD")
            self.submit(command, "stage.advance", stage=stage, expectedHeadSha=head)
            args += ["--command-id", command]
        return args

    def bind_stage(self, payload, stage, *, commanded=False):
        self.payload = payload
        self.flow("bind", *self.flow_flags(), "--thread", "worker-A", "--run", f"run-{stage}",
                  "--worker", self.worker, "--request", payload["clientRequestId"])
        if commanded:
            self.flow("group", "complete", *self.group_flags(f"advance-{stage}"), "--no-send")

    def consume_stage(self, event, stage):
        return self.flow(*self.consume_arguments(event, f"run-{stage}"))

    def consume_arguments(self, event, run="run-A"):
        return ["consume", *self.flow_flags(), "--thread", "worker-A", "--run", run,
                "--channel", "message", "--result", self.file("stage-event", event),
                "--status", "completed", "--idle"]


    def reconcile_event(self, run="run-user"):
        """The Worker reported after a message of the user, in a later run than the bound one."""
        command = ["group", "reconcile", "--group", self.group_id]
        listed = self.flow(*command)
        matches = [row for row in listed["candidates"] if row.get("taskId") == self.task]
        self.assertEqual(len(matches), 1, "worker result must produce one reconcile candidate")
        return self.flow(*command, "--dispatcher", self.dispatcher, "--epoch", 1,
                         "--task", self.task, "--receipt-id", matches[0]["receiptId"],
                         "--run-observation", self.file("run-observation",
                                                       dict(runId=run, status="completed", idle=True, runOrdinal=2,
                                                            currentRecordRunOrdinal=1, triggerSource="user",
                                                            reportAttestationFound=True)),
                         "--no-send")

    def pause(self, *, approval=False):
        options = ["Approve", "Revise"] if approval else ["Yes", "No"]
        incident = dict(event="decision.required", summary="Continue?", options=options,
                        recommendation=options[0])
        if approval:
            (self.worker / "approved").write_text("# Proposed plan\n", encoding="utf-8")
            incident["decisionKind"] = "plan-approval"
        event = self.worker_result(incident)
        consumed = self.consume(event)
        return consumed

    def continuation(self, consumed, *, approval=False, batch="continue"):
        flags = ["prepare", *self.flow_flags(), "--stage", 1, "--batch", batch]
        selection = self.batch(batch)["modelSelection"]
        flags += ["--selection", self.file(f"selection-{batch}", selection)]
        if approval:
            flags += ["--approve-plan"]
        else:
            path = self.tmp / f"resolution-{self.task}.txt"
            path.write_text("Yes", encoding="utf-8")
            flags += ["--resolution", path]
        if self.group_id:
            command = "continue"
            decision = "decision"
            receipt = consumed["receiptId"]
            notification = dict(version=1, groupId=self.group_id, epoch=1, taskId=self.task,
                                notificationId="pause", kind="decision.required", terminal=False,
                                decisionId=decision, summary="Continue?",
                                options=["Approve", "Revise"] if approval else ["Yes", "No"],
                                recommendation="Approve" if approval else "Yes",
                                originKind="worker-pause", originReceiptId=receipt)
            fields = dict(decisionId=decision, originReceiptId=receipt)
            if approval:
                guard = consumed["planGuard"]
                notification.update(pauseKind="plan-approval", expectedPlanGuard=guard)
                fields.update(expectedPlanGuard=guard, expectedHeadSha=self.head)
            else:
                fields["choice"] = "Yes"
            self.flow("group", "notify", "--dispatcher", self.dispatcher, "--no-send",
                      "--file", self.file("pause-notification", notification))
            self.submit(command, "plan.approve" if approval else "task.resolve",
                        None if approval else {"resolution": "Yes"}, **fields)
            flags += ["--command-id", command]
        return flags

    def approval(self):
        return self.continuation(self.pause(approval=True), approval=True)


class MarkedFixture(CrossRepoFixture, SchedulerAssertions):
    def setUp(self):
        super().setUp()
        os.environ["T3_FLOW_AUTO_DELIVER"] = "0"

    def declared(self, gid, *, dispatcher=DISPATCHER, epoch=1, **options):
        planned = self.outcome(self.dispatch(gid, **options), "ready")
        command = planned["command"]["commandId"]
        self.submit_planned(planned)
        self.claimed(gid, command, dispatcher, epoch)
        return command

    def direct(self, gid, command="direct-launch", *, task="task-b"):
        self.submit_command(gid, "task.launch", command, task=task, transportMode="local-direct-legacy")
        self.claimed(gid, command)
        return command

    def prepare_direct(self, gid, command, *flags, dispatcher=DISPATCHER, epoch=1):
        return self.flow("group", "prepare-direct", *self.owner(gid, command, dispatcher, epoch), *flags)

    def lease(self, command):
        matches = [item for item in self.inspect()["leases"] if command in item["commands"]]
        self.assertEqual(len(matches), 1, "command must have exactly one counted lease")
        return matches[0]

    def observation_arguments(self, lease, *, thread=WORKER, **evidence):
        data = dict(environmentId="local", threadId=thread, **evidence)
        return ["wip", "observe", "--admission", lease["admissionId"], "--file", self.file(data)]

    def observe(self, lease, **evidence):
        return self.flow(*self.observation_arguments(lease, **evidence))

    def deleted_observation(self, lease, code="thread_not_found", *, thread=WORKER):
        return self.observe(lease, thread=thread,
                            error={"_tag": "OrchestratorMcpFailure", "code": code, "message": "Saved host error"})

    def choice(self, gid, launch, op="task.resolve", command="answer"):
        fields = {"choice": "JSON"} if op == "task.resolve" else {"summary": "Keep the API stable"}
        if op == "task.resolve":
            decision = f"xd-1-{launch}"
            self.ask(gid, decision)
            fields["decisionId"] = decision
        self.submit_command(gid, op, command, **fields)
        self.claimed(gid, command)
        return command
