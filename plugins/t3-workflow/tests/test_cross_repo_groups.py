"""Direct cross-repo dispatch, using isolated Git repositories and saved host evidence."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess

from cross_repo_support import (
    AUTONOMOUS, CARD, DISPATCHER, FLOW, LEAD, LINKED, LOCAL, OWN_ENVIRONMENT, PROJECT_A,
    PROJECT_B, ROOT, WORKER, CrossRepoFixture, run_id,
)
from communication.group_store import command_file_path, hook_state_dir, scan_groups
from policy import stop_guard
from retirement_support import RetirementFixture
from sidebar_support import CLEANUP


TASK = "task-b"
NEXT = "dispatcher-next"
ALIASES = ("remote-state", "task-state")
CLOSED = ("settled", "completed", "closed", "rejected")
LEGACY_MODES = ("remote-legacy", "local-direct-legacy", "non-shared-legacy")
SEND_OPS = {
    "task.resolve": {"choice": "JSON"},
    "task.steer": {"summary": "Keep the response schema unchanged."},
}
FLOW_OPS = {
    "plan.approve": {"expectedHeadSha": "a" * 40},
    "stage.advance": {"stage": 2},
    "pr.merge": {"prNumber": 12, "expectedHeadSha": "a" * 40,
                 "prUrl": "https://example.invalid/repo/pull/12"},
}


def marker(gid, command):
    return f"[t3-xrepo:{gid}:{command}]"


class CrossRepoGroups(CrossRepoFixture):
    def setUp(self):
        super().setUp()
        # The tables of one HOME leave more launches and force-closed groups behind than the coding cap allows.
        prefs = Path(os.environ["HOME"]) / ".config/t3-workflow/strategy.json"
        prefs.parent.mkdir(parents=True)
        prefs.write_text(json.dumps({"v": 1, "metrics": False, "global_layer": {"wipCap": 0}, "project": {}, "thread": {},
                                     "task": {}}))
        prefs.chmod(0o600)

    def end_runs(self, command):
        """The run before a choice or steer is over in these tests, and the scheduler has to observe that (wip-cap.md)."""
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

    def planned(self, gid, **options):
        result = self.dispatch(gid, **options)
        self.assertEqual(result["outcome"], "ready", result)
        self.assertNotIn("hostCall", result)
        return result

    def next_source(self, **options):
        """A new group for one scenario of a table. The closed group before it would retire the shared test IDs."""
        for group in scan_groups(self.repo):
            self.edit(group["groupId"], lambda record: record.update(
                retiredDispatchers=[], activeDispatcherThreadId=None, tasks={}))
        return self.source(**options)

    def task(self, gid):
        return self.group(gid)["tasks"][TASK]

    def queued(self, gid, **options):
        planned = self.planned(gid, **options)
        self.submit_planned(planned)
        return planned["command"]["commandId"]

    def bind_args(self, gid, path, messages, *, thread=WORKER, project=PROJECT_B,
                  environment=LOCAL, read=None, **page_options):
        evidence = read if read is not None else self.pages(
            messages, path, thread=thread, project=project, **page_options)
        return self.state_args(gid, path, "--worker-read", self.file(evidence),
                               thread=thread, environment=environment)

    def binding(self, gid):
        command, call = self.launched(gid)
        path = self.linked_worktree(self.other, f"worker-{gid}")
        return command, path, [self.message(call["message"])]

    def submit_args_for(self, gid, op, command, *, payload=None, **fields):
        return ["submit", "--file", self.file(self.command(gid, op, command, **fields)),
                "--no-send", *(["--payload", self.file(payload)] if payload is not None else [])]

    def choice(self, gid, launch, *, op="task.resolve", command="answer", claim=True):
        fields = dict(SEND_OPS[op])
        decision = f"xd-1-{launch}"
        if op == "task.resolve":
            self.ask(gid, decision)
            fields["decisionId"] = decision
        self.submit_command(gid, op, command, **fields)
        if claim:
            self.claimed(gid, command)
        return decision

    def send_read(self, gid, path, messages, status, *, command="answer", text=None):
        sent = self.message(text or marker(gid, command), ordinal=2, position=1)
        runs = {2: status}
        if status == "missing_run":
            sent["runId"] = None
            runs = {}
        return ["--worker-read", self.file(self.pages([*messages, sent], path, runs=runs, size=1))]

    def complete_args(self, gid, command, *extra, dispatcher=DISPATCHER, epoch=1):
        return ["complete", *self.owner(gid, command, dispatcher, epoch), "--no-send", *extra]

    def assert_no_open_work(self, gid):
        group = self.group(gid)
        self.assertFalse(self.task(gid).get("awaitingRemoteRecheck"))
        for key in ("commands", "decisions"):
            self.assertFalse([item for item in group.get(key, {}).values()
                              if item.get("taskId") == TASK and item["status"] in
                              ("open", "queued", "claimed", "permit_committed", "dispatched",
                               "held", "reconcile_required")], group[key])

    def close_normally(self, gid):
        return self.flow("group", "close", "--group", gid, "--lead", LEAD, "--reason", "Completed cleanup")

    def test_lifecycle_through_both_state_aliases(self):
        for n, alias in enumerate(ALIASES):
            with self.subTest(alias=alias):
                gid = self.next_source(environment=OWN_ENVIRONMENT)
                launch, call = self.launched(gid, request=f"request-{n}")
                path = self.linked_worktree(self.other, f"worker-{n}")
                state_env, cleanup_env = (OWN_ENVIRONMENT, LOCAL) if n == 0 else (LOCAL, OWN_ENVIRONMENT)
                self.flow("group", alias, *self.bind_args(gid, path, [self.message(call["message"])],
                                                         environment=state_env))
                self.assertEqual(self.task(gid)["environmentId"], LOCAL)
                self.finish(gid, launch)
                self.assertEqual(self.settled(gid, path, environment=cleanup_env)["action"], "settled")
                self.assert_no_open_work(gid)
                self.close_normally(gid)

    def test_submit_before_dispatcher_binding(self):
        gid = self.source(dispatcher=None)
        launch = self.queued(gid)
        self.assertEqual(self.task(gid)["launchCommandId"], launch)
        self.bind(gid, DISPATCHER)
        self.claimed(gid, launch)
        self.intent(gid, launch)
        self.assertEqual(self.worker("worker-launch", gid, launch)["outcome"], "ready")

    def test_exact_dispatch_payload_and_worker_calls(self):
        self.git(self.remote, "branch", "develop", "main")
        self.git(self.other, "fetch", "-q", "origin")
        for linked in (False, True):
            with self.subTest(linked=linked):
                gid = self.next_source()
                project = "project-linked" if linked else PROJECT_B
                env = LINKED if linked else LOCAL
                root = "/srv/sample/repo-b" if linked else str(self.other)
                selection = self.linked_selection() if linked else self.selection()
                model = {"instanceId": "codex", "model": "fixture", "options": {"reasoningEffort": "high"}}
                extra = () if linked else ("--model-selection", self.file(model))
                planned = self.planned(gid, selection=selection, branch="develop", extra=extra)
                self.assertEqual(self.planned(gid, selection=selection, branch="develop", extra=extra), planned)
                self.assertIs(planned["diskChecked"], not linked)
                command = planned["command"]
                launch = command["commandId"]
                self.assertEqual(command, self.command(
                    gid, "task.launch", launch, transportMode="remote-legacy",
                    evidenceRef=command["evidenceRef"]))
                payload = planned["payload"]
                message = payload["launch"]["message"]
                self.assertEqual(payload, {
                    "crossRepo": {"version": 1, "projectId": project, "workspaceRoot": root,
                                  "repository": None if linked else str(self.other / ".git"),
                                  "environmentId": env, "targetBranch": "develop"},
                    "launch": {"title": CARD["title"], "message": message,
                               **({} if linked else {"modelSelection": model})},
                })
                self.assertEqual(message.splitlines()[0], marker(gid, launch))
                for snippet in (project, "origin/develop", "progress", "decision", "result",
                                CARD["goal"], *[line for field in CARD.values()
                                               if isinstance(field, list) for line in field]):
                    self.assertIn(snippet, message)
                for snippet in ("_routing", "<PLACEHOLDER>", PROJECT_A):
                    self.assertNotIn(snippet, message)
                self.submit_planned(planned)
                self.claimed(gid, launch)
                self.intent(gid, launch)
                call = self.worker("worker-launch", gid, launch)["hostCall"]
                request = call["args"]["clientRequestId"]
                self.assertTrue(request.startswith("xrepo-worker-"))
                destination = {"environmentId": env} if linked else {}
                self.assertEqual(call, {"tool": "t3_thread_launch", "args": {
                    "projectId": project, **payload["launch"], **destination,
                    "workspaceStrategy": {"type": "worktree", "baseRef": "origin/develop",
                                          "startFromOrigin": True},
                    "notifyOnCompletion": True, "clientRequestId": request,
                }})
                path = Path("/srv/sample/worker-b") if linked else self.tmp / "exact-worker"
                if not linked:
                    self.git(self.other, "worktree", "add", "-q", "--detach", path, "origin/develop")
                messages = [self.message(message)]
                if linked:
                    self.refused("remote-state", *self.bind_args(
                        gid, path, messages, project=project, environment=LOCAL))
                    self.refused("remote-state", *self.bind_args(
                        gid, path, messages, project=project, environment=env,
                        read=self.pages(messages, path.parent / "wrong-worker", project=project)))
                self.flow("group", "remote-state", *self.bind_args(
                    gid, path, messages, project=project, environment=env))
                self.finish(gid, launch)
                self.choice(gid, launch)
                self.intent(gid, "answer")
                send = self.worker("worker-send", gid, "answer")["hostCall"]
                args = send["args"]
                self.assertTrue(args["clientRequestId"].startswith("xrepo-worker-send-"))
                self.assertEqual(args["message"].splitlines()[0], marker(gid, "answer"))
                self.assertIn("JSON", args["message"])
                self.assertEqual(send, {"tool": "t3_thread_send", "args": {
                    "threadId": WORKER, "mode": "queue", "message": args["message"],
                    "clientRequestId": args["clientRequestId"], **destination,
                }})
                evidence = self.pages([*messages, self.message(args["message"], ordinal=2, position=1)],
                                      path, project=project)
                self.finish(gid, "answer", "--worker-read", self.file(evidence))
                self.settle_command(gid, path)
                frozen = self.flow("group", *self.freeze_args(gid, path, environment=env))
                self.assertEqual(frozen["cleanupIntent"]["environmentId"], env)
                self.close(gid)

    def test_submit_refuses_conflicting_destinations_and_invalid_message(self):
        gid = self.source()
        planned = self.planned(gid)
        message = planned["payload"]["launch"]["message"]
        mutations = [
            ("launch", "projectId", PROJECT_A), ("launch", "environmentId", LINKED),
            ("launch", "workspaceRoot", str(self.repo)), ("launch", "workspaceStrategy", {}),
            ("crossRepo", "extra", True), ("crossRepo", "repository", str(self.repo / ".git")),
            ("launch", "message", "Preamble\n" + message), ("launch", "message", message + "\n_routing"),
            ("launch", "message", message + "\n<PLACEHOLDER>"),
        ]
        for section, key, value in mutations:
            with self.subTest(section=section, key=key, value=value):
                changed = deepcopy(planned)
                changed["payload"][section][key] = value
                self.refused(*self.submit_args(changed))
        changed = deepcopy(planned)
        changed["payload"]["crossRepo"].update(projectId=PROJECT_A, workspaceRoot=str(self.repo),
                                               repository=str(self.repo / ".git"))
        self.refused(*self.submit_args(changed))

    def test_declared_target_requires_remote_legacy_transport(self):
        gid = self.source()
        planned = self.planned(gid)
        for mode in ("local-v2", "local-direct-legacy", "non-shared-legacy"):
            with self.subTest(mode=mode):
                changed = deepcopy(planned)
                changed["command"]["transportMode"] = mode
                self.refused(*self.submit_args(changed))

    def test_local_dispatch_requires_origin(self):
        gid = self.source()
        self.git(self.other, "remote", "remove", "origin")
        error = self.run_failure(
            ["python3", "-B", ROOT / "scripts/t3-cross-repo.py", "dispatch", *self.selection(),
             "--branch", "main", "--task", TASK, "--card", self.file(CARD), "--group", gid,
             "--request-id", "request-1"], self.repo)
        self.assertTrue(error.startswith("t3-cross-repo:"), error)
        self.assertIn("origin", error)

    def test_binding_requires_matching_identity_and_complete_first_message(self):
        gid = self.source()
        _, path, messages = self.binding(gid)
        read = self.pages(messages, path)
        valid = self.bind_args(gid, path, messages)
        index = valid.index("--worktree")
        incomplete = deepcopy(read)
        incomplete[0]["page"]["earlierPosition"] = 1
        incomplete[0]["page"]["hasMore"] = True
        first = messages[0]
        later = [self.message("Other work"), {**first, "position": 1, "itemId": "other-item",
                                              "messageId": "other-message"}]
        cases = {
            "wrong thread": self.bind_args(
                gid, path, messages, read=self.pages([self.message(first["text"], thread=NEXT)], path, thread=NEXT)),
            "wrong project": self.bind_args(gid, path, messages, project=PROJECT_A),
            "different path in read": self.bind_args(gid, path, messages, read=self.pages(messages, self.other)),
            "main checkout": self.bind_args(gid, self.other, messages),
            "Repo A worktree": self.bind_args(gid, self.linked_worktree(self.repo, "wrong-repository"), messages),
            "wrong environment": self.bind_args(gid, path, messages, environment=LINKED),
            "no worktree": valid[:index] + valid[index + 2:],
            "no worker read": valid[:-2],
            "incomplete read": self.bind_args(gid, path, messages, read=incomplete),
            "no marker": self.bind_args(gid, path, [self.message("Other work")]),
            "quoted marker": self.bind_args(gid, path, [self.message("Quoted: " + first["text"])]),
            "later marker": self.bind_args(gid, path, later, size=1),
            "wrong sender": self.bind_args(gid, path, [{**first, "senderThreadId": NEXT}]),
        }
        for case, args in cases.items():
            with self.subTest(case=case):
                self.refused("remote-state", *args)

    def test_attributed_message_binds_and_identity_stays_frozen(self):
        gid = self.source()
        _, path, messages = self.binding(gid)
        messages[0]["text"] = "[T3 Code: the agent in T3 thread sent this message.]\n" + messages[0]["text"]
        self.flow("group", "task-state", *self.bind_args(gid, path, messages))
        self.assertEqual(self.task(gid)["workerThreadId"], WORKER)
        self.assertTrue(self.task(gid)["launchClientRequestId"].startswith("xrepo-worker-"))
        for changed_path, fields, extra in (
            (path, {"thread": NEXT}, ()), (path, {"environment": LINKED}, ()),
            (self.linked_worktree(self.other, "replacement"), {}, ()),
            (path, {}, ("--launch-request-id", "replacement")),
        ):
            with self.subTest(path=changed_path, fields=fields, extra=extra):
                self.refused("remote-state", *self.state_args(gid, changed_path, *extra, **fields))

    def test_runtime_rejects_non_runtime_statuses_and_late_updates(self):
        gid = self.source()
        launch, path, messages = self.binding(gid)
        evidence = self.bind_args(gid, path, messages)
        for alias in ALIASES:
            for status in (*CLOSED, "queued", "unknown"):
                with self.subTest(alias=alias, status=status):
                    self.refused(alias, *evidence, "--status", status)
        self.flow("group", "remote-state", *evidence, "--status", "running")
        self.finish(gid, launch)
        self.flow("group", "task-state", *self.state_args(
            gid, path, "--status", "awaiting_remote_recheck", "--awaiting-recheck"))
        self.assertEqual(self.task(gid)["status"], "awaiting_remote_recheck")
        self.settled(gid, path)
        for alias in ALIASES:
            for extra in ((), ("--status", "running")):
                with self.subTest(alias=alias, extra=extra):
                    self.refused(alias, *self.state_args(gid, path, *extra))

    def test_rejection_after_binding_does_not_close_task(self):
        gid = self.source()
        launch, path, messages = self.binding(gid)
        evidence = self.bind_args(gid, path, messages)
        self.refused("remote-state", *evidence, "--status", "queued")
        self.flow("group", "remote-state", *evidence, "--status", "running")
        self.finish(gid, launch, "--status", "rejected", "--error", "user_confirmed_absent: command effect unconfirmed")
        self.assertEqual(self.task(gid)["status"], "running")
        self.refused("close", "--group", gid, "--lead", LEAD, "--reason", "Premature closure")

    def test_second_launch_is_refused_while_bound(self):
        gid = self.source()
        launch, path, messages = self.binding(gid)
        retry = self.planned(gid, request="replacement")
        self.flow("group", "remote-state", *self.bind_args(gid, path, messages))
        self.refused(*self.submit_args(retry))
        self.finish(gid, launch)
        self.refused(*self.submit_args(retry))
        self.settle_command(gid, path)
        self.flow("group", *self.freeze_args(gid, path))
        self.refused(*self.submit_args(retry))

    def test_started_cleanup_ends_the_registration_of_builds(self):
        gid = self.source()
        launch, path, messages = self.binding(gid)
        self.flow("group", "remote-state", *self.bind_args(gid, path, messages))
        self.finish(gid, launch)
        self.git(path, "switch", "-q", "-c", "feat/export")
        state = "bash", ROOT / "scripts/t3-workflow-state.sh"
        self.run_process([*state, "init"], path, data="")
        self.run_process([*state, "patch", "--json", '{"stage": "completed"}'], path, data="")
        build_root = ["python3", "-B", FLOW, "build-root", "--platform", "macos", "--role", "tests"]
        self.assertTrue(Path(self.run_process(build_root, path).strip()).is_dir())
        self.settle_command(gid, path)
        self.flow("group", *self.freeze_args(gid, path))
        self.run_process(build_root, path, expected=1)

    def test_relaunch_after_rejecting_unbound_launch(self):
        gid = self.source()
        command = self.queued(gid)
        self.claimed(gid, command)
        self.finish(gid, command, "--status", "rejected")
        replacement = self.queued(gid, request="replacement")
        self.assertNotEqual(command, replacement)
        self.assertEqual(self.task(gid)["launchCommandId"], replacement)
        self.assertEqual(self.task(gid)["status"], "queued")

    def test_no_worker_call_before_send_intent(self):
        gid = self.source()
        launch = self.queued(gid)
        self.worker("worker-launch", gid, launch, expected=2)
        self.claimed(gid, launch)
        self.worker("worker-launch", gid, launch, expected=2)
        target = self.worker_after_intent(gid, launch)
        path = self.linked_worktree(self.other, "intent-worker")
        self.flow("group", "remote-state", *self.bind_args(gid, path, [self.message(target["message"])]))
        self.finish(gid, launch)
        self.choice(gid, launch, claim=False)
        self.worker("worker-send", gid, "answer", expected=2)
        self.claimed(gid, "answer")
        self.worker("worker-send", gid, "answer", expected=2)

    def worker_after_intent(self, gid, launch):
        self.intent(gid, launch)
        return self.worker("worker-launch", gid, launch)["hostCall"]["args"]

    def test_worker_calls_survive_host_role_change_and_lost_reply(self):
        gid = self.source()
        launch, _ = self.launched(gid)
        path = self.linked_worktree(self.other, "stable-worker")
        baseline = self.worker("worker-launch", gid, launch)
        self.assertEqual(self.worker("worker-launch", gid, launch), baseline)
        settings = Path.home() / ".config/t3-workflow/model-settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        def save_host_role(provider, model, effort_key):
            settings.write_text(json.dumps({
                "version": 1, "global": {"HOST": {"provider": provider, "model": model, "effort": "high",
                                                  "effortKey": effort_key}},
                "projects": {}, "threads": {}, "tasks": {}, "presets": {},
            }))
            settings.chmod(0o600)

        save_host_role("codex", "gpt-6.2-sol", "reasoningEffort")
        self.assertEqual(self.worker("worker-launch", gid, launch), baseline)
        self.flow("group", "remote-state", *self.bind_args(
            gid, path, [self.message(baseline["hostCall"]["args"]["message"])]))
        self.finish(gid, launch)
        self.choice(gid, launch, op="task.steer")
        self.intent(gid, "answer")
        sent = self.worker("worker-send", gid, "answer")
        self.assertEqual(sent["outcome"], "ready")
        self.assertEqual(self.worker("worker-send", gid, "answer"), sent)
        save_host_role("antigravity", "gemini-4-neon", "thought_level")
        self.assertEqual(self.worker("worker-send", gid, "answer"), sent)

    def test_rotated_dispatcher_gets_no_call_for_prior_intent(self):
        for worker_op in ("worker-launch", "worker-send"):
            with self.subTest(worker_op=worker_op):
                gid = self.next_source()
                if worker_op == "worker-launch":
                    command, _ = self.launched(gid, request=worker_op)
                else:
                    launch, _, _ = self.bound(gid, request=worker_op)
                    command = "answer"
                    self.choice(gid, launch)
                    self.intent(gid, command)
                before = self.group(gid)["commands"][command]
                self.rotate(gid, NEXT)
                self.claimed(gid, command, NEXT, 2)
                self.intent(gid, command, NEXT, 2)
                result = self.worker(worker_op, gid, command, NEXT, 2)
                self.assertEqual(result["outcome"], "reconcile_required")
                self.assertEqual(result["sendIntentBy"], DISPATCHER)
                after = self.group(gid)["commands"][command]
                self.assertEqual(after["sendIntentAt"], before["sendIntentAt"])
                self.assertEqual(after["sendIntentBy"], before["sendIntentBy"])
                self.refused(*self.complete_args(gid, command, "--status", "rejected",
                                                 "--error", "host_refused: retry failed",
                                                 dispatcher=NEXT, epoch=2))
                if worker_op == "worker-launch":
                    self.refused(*self.submit_args(self.planned(gid, request="replacement")))
                self.finish(gid, command, "--status", "rejected",
                            "--error", "user_confirmed_absent: verified absence", dispatcher=NEXT, epoch=2)
                self.flow("group", "close", "--group", gid, "--lead", LEAD,
                          "--force", "--reason", "End isolated rotation scenario")

    def test_binding_recovers_crash_before_launch_completion(self):
        gid = self.source()
        launch, path, messages = self.binding(gid)
        self.flow("group", "remote-state", *self.bind_args(gid, path, messages))
        result = self.worker("worker-launch", gid, launch)
        self.assertEqual(result["outcome"], "already_bound")
        self.assertEqual(result["workerThreadId"], WORKER)
        self.assertEqual(self.finish(gid, launch)["command"]["status"], "completed")

    def test_launch_rejection_after_intent_requires_definitive_reason(self):
        gid = self.source()
        launch, _ = self.launched(gid)
        for error in (None, "transport timeout", "run_ended: launch has no choice run"):
            with self.subTest(error=error):
                args = ("--error", error) if error else ()
                self.refused(*self.complete_args(gid, launch, "--status", "rejected", *args))
        result = self.finish(gid, launch, "--status", "rejected",
                             "--error", "host_refused: first and only call rejected")
        self.assertEqual(result["command"]["status"], "rejected")

    def test_default_completion_needs_binding_or_worker_proof(self):
        gid = self.source()
        launch = self.queued(gid)
        self.claimed(gid, launch)
        self.refused(*self.complete_args(gid, launch))
        call = self.worker_after_intent(gid, launch)
        self.refused(*self.complete_args(gid, launch))
        path = self.linked_worktree(self.other, "proof-worker")
        self.flow("group", "remote-state", *self.bind_args(gid, path, [self.message(call["message"])]))
        self.finish(gid, launch)
        for op in SEND_OPS:
            with self.subTest(op=op):
                command = op.replace(".", "-")
                self.choice(gid, launch, op=op, command=command)
                self.refused(*self.complete_args(gid, command))
                self.intent(gid, command)
                self.refused(*self.complete_args(gid, command))

    def test_completion_and_cleanup_require_completed_marked_run(self):
        for i, status in enumerate(("missing_run", "queued", "running", "cancelled", "failed",
                                    "interrupted", "completed")):
            with self.subTest(status=status):
                gid = self.next_source()
                launch, path, messages = self.bound(gid, name=f"proof-worker-{i}")
                decision = self.choice(gid, launch)
                self.intent(gid, "answer")
                call = self.worker("worker-send", gid, "answer")["hostCall"]
                proof = self.send_read(gid, path, messages, status, text=call["args"]["message"])
                self.settle_command(gid, path)
                freeze = self.freeze_args(gid, path)
                self.refused(*freeze)
                if status == "completed":
                    text = call["args"]["message"]
                    wrong_reads = (
                        [self.message(text, ordinal=2, position=1, sender=NEXT)],
                        [self.message(text, ordinal=2, position=1),
                         self.message(text, ordinal=3, position=2)],
                    )
                    for sent in wrong_reads:
                        with self.subTest(proof=sent):
                            evidence = self.file(self.pages([*messages, *sent], path))
                            self.refused(*self.complete_args(gid, "answer", "--worker-read", evidence))
                    self.assertEqual(self.finish(gid, "answer", *proof)["command"]["status"], "completed")
                    self.assertEqual(self.group(gid)["decisions"][decision]["status"], "resolved")
                else:
                    self.refused(*self.complete_args(gid, "answer", *proof))
                    self.refused(*freeze)
                    if status in ("queued", "running", "missing_run"):
                        self.refused(*self.complete_args(gid, "answer", "--status", "rejected",
                                                         "--error", "run_ended: no completed run", *proof))
                        proof = self.send_read(gid, path, messages, "completed", text=call["args"]["message"])
                        self.finish(gid, "answer", *proof)
                    else:
                        self.finish(gid, "answer", "--status", "rejected",
                                    "--error", "run_ended: Worker run ended", *proof)
                        self.assertEqual(self.group(gid)["decisions"][decision]["status"], "open")
                        self.submit_command(gid, "task.resolve", "answer-again", decisionId=decision, choice="CSV")
                        self.claimed(gid, "answer-again")
                        self.finish(gid, "answer-again", "--status", "rejected")
                self.assertTrue(self.flow("group", *freeze)["frozen"])
                self.flow("group", "close", "--group", gid, "--lead", LEAD,
                          "--force", "--reason", "End isolated run-proof scenario")

    def test_only_one_open_choice_survives_rotation(self):
        gid = self.source()
        launch, _, _ = self.bound(gid)
        decision = self.choice(gid, launch)
        competing = self.submit_args_for(gid, "task.resolve", "another-answer", decisionId=decision, choice="CSV")
        self.refused(*competing)
        self.rotate(gid, NEXT)
        self.refused(*competing)
        self.claimed(gid, "answer", NEXT, 2)
        self.intent(gid, "answer", NEXT, 2)
        self.assertEqual(self.worker("worker-send", gid, "answer", NEXT, 2)["outcome"], "ready")

    def test_cleanup_and_choice_send_intent_in_both_orders(self):
        for first in ("cleanup", "choice", "unsent choice"):
            with self.subTest(first=first):
                gid = self.next_source()
                launch, path, messages = self.bound(gid, name=f"worker-{first.replace(' ', '-')}")
                decision = f"xd-1-{launch}"
                self.ask(gid, decision)
                self.settle_command(gid, path)
                freeze = self.freeze_args(gid, path)
                choice = self.submit_args_for(gid, "task.resolve", "answer", decisionId=decision, choice="JSON")
                if first == "cleanup":
                    self.flow("group", *freeze)
                    self.refused(*choice)
                else:
                    self.flow("group", *choice)
                    self.claimed(gid, "answer")
                    if first == "choice":
                        self.intent(gid, "answer")
                        self.refused(*freeze)
                        self.finish(gid, "answer", *self.send_read(gid, path, messages, "completed"))
                    else:
                        self.refused(*freeze)
                        self.finish(gid, "answer", "--status", "rejected")
                    self.flow("group", *freeze)
                    self.refused(*self.complete_args(gid, "answer", "--status", "dispatched"))
                self.flow("group", "close", "--group", gid, "--lead", LEAD,
                          "--force", "--reason", "End isolated ordering scenario")

    def test_settlement_clears_recheck_and_supersedes_undelivered_question(self):
        gid = self.source()
        launch, path, _ = self.bound(gid, awaiting=True)
        self.assertTrue(self.task(gid)["awaitingRemoteRecheck"])
        decision = f"xd-1-{launch}"
        question = self.ask(gid, decision)
        outbox = question["outbox"]["outboxId"]
        pending = ["group", "pending-deliveries", "--group", gid, "--no-send"]
        self.assertIn(outbox, [x["outboxId"] for x in self.flow(*pending)["pending"]])
        self.settled(gid, path)
        self.assertEqual(self.group(gid)["decisions"][decision]["status"], "superseded")
        self.assert_no_open_work(gid)
        self.assertNotIn(outbox, [x["outboxId"] for x in self.flow(*pending)["pending"]])
        self.assertIsNone(self.flow("group", *self.notify_args(question["notification"]))["outbox"])

    def test_first_question_after_cleanup_is_a_milestone(self):
        gid = self.source()
        launch, path, _ = self.bound(gid)
        self.settle_command(gid, path)
        self.flow("group", *self.freeze_args(gid, path))
        question = self.question(gid, f"xd-2-{launch}")
        self.refused(*self.notify_args(question))
        milestone = {key: value for key, value in question.items()
                     if key not in ("decisionId", "options", "recommendation")}
        milestone.update(kind="milestone", terminal=True)
        self.assertTrue(self.flow("group", *self.notify_args(milestone))["notified"])
        self.assertNotIn(question["decisionId"], self.group(gid).get("decisions", {}))

    def test_reread_question_after_rotation_creates_no_delivery_or_decision(self):
        gid = self.source()
        launch, _, _ = self.bound(gid)
        decision = f"xd-1-{launch}"
        self.ask(gid, decision)
        before = deepcopy(self.group(gid)["decisions"])
        self.rotate(gid, NEXT)
        notification = self.question(gid, decision, epoch=2)
        pending = ("group", "pending-deliveries", "--group", gid, "--no-send")
        before_ids = {item["outboxId"] for item in self.flow(*pending)["pending"]}
        # The contract allows a deduplicated response or a refusal.
        args = ["python3", "-B", FLOW, "group", *self.notify_args(notification, NEXT)]
        result = subprocess.run(list(map(str, args)), cwd=self.repo, text=True, capture_output=True, timeout=20)
        self.assertIn(result.returncode, (0, 1, 2), result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        after = self.group(gid)["decisions"]
        self.assertEqual(set(after), set(before))
        self.assertEqual(after[decision]["status"], before[decision]["status"])
        self.assertEqual({item["outboxId"] for item in self.flow(*pending)["pending"]}, before_ids)

    def test_declared_worker_has_no_flow_operations(self):
        gid = self.source()
        self.bound(gid)
        for op, fields in FLOW_OPS.items():
            with self.subTest(op=op):
                self.refused(*self.submit_args_for(gid, op, "flow-command", **fields))

    def test_unbound_cleanup_cannot_use_settle_payload_as_binding(self):
        gid = self.source()
        self.queued(gid)
        path = self.linked_worktree(self.other, "unbound")
        self.settle_command(gid, path)
        self.refused(*self.freeze_args(gid, path))

    def test_writer_admission_by_declared_task_state(self):
        states = ("queued", "running", "awaiting_remote_recheck", "cleanup frozen", "settled", "rejected")
        for state in states:
            with self.subTest(state=state):
                gid = self.next_source()
                launch, path, messages = self.binding(gid)
                live = state in ("running", "awaiting_remote_recheck")
                bound = state not in ("queued", "rejected")
                if bound:
                    self.flow("group", "remote-state", *self.bind_args(gid, path, messages),
                              *(("--awaiting-recheck",) if state == "awaiting_remote_recheck" else ()))
                    self.finish(gid, launch)
                elif state == "rejected":
                    self.finish(gid, launch, "--status", "rejected",
                                "--error", "host_refused: first call refused")
                decision = f"xd-1-{launch}"
                self.settle_command(gid, path)
                cleanup_run = run_id(WORKER, 9)
                freeze = self.freeze_args(gid, path)
                if state == "settled":
                    self.settled(gid, path)
                elif state == "cleanup frozen":
                    self.flow("group", *freeze)
                    self.flow("group", "bind-cleanup", *self.owner(gid, "settle-b"),
                              "--task", TASK, "--run", cleanup_run)
                runtime = self.state_args(gid, path, "--status", "running")
                if state == "queued":
                    runtime = self.bind_args(gid, path, messages) + ["--status", "running"]
                # An open decision can outlive liveness until settlement. Seed one in
                # each row so a missing decision cannot mask the live-task check.
                self.edit(gid, lambda g: g.setdefault("decisions", {}).update({
                    decision: {"taskId": TASK, "decisionId": decision, "status": "open"}}))
                another_launch = self.planned(gid, request=f"another-{state.replace(' ', '-')}")
                operations = {
                    "submit launch": (self.submit_args(another_launch), state == "rejected"),
                    "submit settle": (self.submit_args_for(
                        gid, "task.settle", "another-settle", workerThreadId=WORKER,
                        payload={"worktreePath": str(path)}), True),
                    "submit choice": (self.submit_args_for(
                        gid, "task.resolve", "matrix-choice", decisionId=decision, choice="JSON"), live),
                    "submit steer": (self.submit_args_for(
                        gid, "task.steer", "matrix-steer", summary="Preserve the format"), live),
                    "notify": (self.notify_args(self.question(gid, f"xd-2-{launch}")), live),
                    "freeze-cleanup": (freeze, live or state == "cleanup frozen"),
                    "settle-cleanup": (["settle-cleanup", *self.owner(gid, "settle-b"),
                                        "--task", TASK, "--run", cleanup_run, "--status", "running"],
                                       state in ("cleanup frozen", "settled")),
                    **{alias: ([alias, *runtime], state in ("queued", "running",
                                                             "awaiting_remote_recheck", "cleanup frozen"))
                       for alias in ALIASES},
                    **{op: (self.submit_args_for(gid, op, "matrix-flow", **fields), False)
                       for op, fields in FLOW_OPS.items()},
                }
                baseline = self.group(gid)

                def restore(record):
                    record.clear()
                    record.update(deepcopy(baseline))

                for writer, (args, accepted) in operations.items():
                    with self.subTest(writer=writer):
                        try:
                            if accepted:
                                self.flow("group", *args)
                            else:
                                self.refused(*args)
                        finally:
                            self.edit(gid, restore)
                # Preserve a valid claimed steer from the live state, then exercise
                # its command transitions when observed alongside each task state.
                task_before = deepcopy(self.task(gid))
                self.edit(gid, lambda g: g["tasks"][TASK].update(
                    status="running", workerThreadId=WORKER, remoteThreadId=WORKER,
                    environmentId=LOCAL, worktreePath=str(path), cleanupIntent=None))
                self.submit_command(gid, "task.steer", "claimed-steer", summary="Keep JSON")
                self.claimed(gid, "claimed-steer")
                self.edit(gid, lambda g: g["tasks"].update({TASK: task_before}))
                baseline = self.group(gid)
                for status in ("dispatched", "completed", "rejected", "held", "reconcile_required"):
                    with self.subTest(writer="complete", status=status):
                        args = ("--status", status)
                        try:
                            if status == "dispatched" and live:
                                self.finish(gid, "claimed-steer", *args)
                                self.assertEqual(self.worker("worker-send", gid, "claimed-steer")["outcome"], "ready")
                            elif status in ("completed", "dispatched"):
                                self.refused(*self.complete_args(gid, "claimed-steer", *args))
                            else:
                                self.finish(gid, "claimed-steer", *args)
                        finally:
                            self.edit(gid, restore)
                with self.subTest(writer="worker-send", intent=False):
                    self.worker("worker-send", gid, "claimed-steer", expected=2)
                self.flow("group", "close", "--group", gid, "--lead", LEAD,
                          "--force", "--reason", "End isolated state scenario")

    def test_autonomous_dispatch_queues_one_confirmation_and_accepts_trigger(self):
        gid = self.source()
        session = self.enable(gid)
        blocked = self.dispatch(gid)
        self.assertEqual(blocked["outcome"], "confirmation_required")
        args = blocked["queuePending"]
        self.assertEqual(args[:3], ["queue-pending", "--session", session["SESSION_ID"]])
        first = self.autonomous(*args, "--file", self.file(blocked["pendingItem"]))
        again = self.autonomous(*args, "--file", self.file(self.dispatch(gid)["pendingItem"]))
        self.assertEqual(first["DEDUPLICATED"], "0")
        self.assertEqual(again["DEDUPLICATED"], "1")
        self.assertEqual(first["PENDING_ID"], again["PENDING_ID"])
        trigger = "Please launch the export task in Repo B now."
        planned = self.planned(gid, trigger=trigger)
        self.assertEqual(planned["payload"]["crossRepo"]["trigger"], {"source": "user", "statement": trigger})
        self.assertTrue(self.submit_planned(planned)["submitted"])

    def test_default_autonomous_sessions_queue_with_empty_lead_link(self):
        for coordinator in ((), ("--coordinator", "default")):
            with self.subTest(coordinator=coordinator):
                gid = self.next_source(lead_link="")
                output = self.run_process(
                    ["bash", "-c", 'umask 022; exec bash "$@"', "fixture", AUTONOMOUS, "enable", *coordinator],
                    self.repo)
                session = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
                blocked = self.dispatch(gid)
                self.assertEqual(blocked["outcome"], "confirmation_required")
                item = blocked["pendingItem"]
                self.assertTrue(item["threadLink"])
                queued = self.autonomous(*blocked["queuePending"], "--file", self.file(item))
                self.assertEqual(queued["DEDUPLICATED"], "0")
                self.autonomous("disable", "--session", session["SESSION_ID"], "--coordinator", "default")
                self.close_normally(gid)

    def test_damaged_autonomous_session_fails_closed(self):
        gid = self.source()
        session = self.enable(gid)
        path = Path(session["STATE_FILE"])
        valid = json.loads(path.read_text())
        for fields in ({"enabled": False}, {"groupId": "another-group"}, {"schemaVersion": True}):
            with self.subTest(fields=fields):
                path.write_text(json.dumps({**valid, **fields}))
                self.dispatch(gid, expected=2)
        path.write_text(json.dumps(valid))
        displaced = path.rename(self.tmp / "displaced-session.json")
        path.symlink_to(displaced)
        self.dispatch(gid, expected=2)

    def test_new_autonomous_session_refuses_untriggered_submit_but_replays_existing(self):
        gid = self.source()
        original = self.planned(gid)
        later = self.planned(gid, task="another-task", request="another-request")
        self.submit_planned(original)
        self.enable(gid)
        self.refused(*self.submit_args(later))
        self.assertTrue(self.submit_planned(original)["idempotent"])

    def test_autonomous_launch_transport_restriction(self):
        gid = self.source()
        session = self.enable(gid)
        auth = {"authSource": "autonomous-policy", "decisionAuditId": "AD-001",
                "autonomousSessionId": session["SESSION_ID"]}
        self.assertTrue(self.submit_command(gid, "task.launch", "auto-v2", task="local-v2",
                                           transportMode="local-v2", payload=self.launch_payload(),
                                           **auth)["submitted"])
        for mode in LEGACY_MODES:
            with self.subTest(mode=mode):
                self.refused(*self.submit_args_for(gid, "task.launch", mode, task=mode,
                                                  transportMode=mode, **auth))

    def test_standing_launch_is_refused_in_every_mode(self):
        gid = self.source()
        for mode in (*LEGACY_MODES, "local-v2"):
            with self.subTest(mode=mode):
                payload = self.launch_payload() if mode == "local-v2" else None
                error = self.refused(*self.submit_args_for(
                    gid, "task.launch", mode, transportMode=mode, authSource="standing-rule", payload=payload))
                self.assertIn("a standing rule never authorizes task.launch", error)

    def test_repo_b_stop_hook_ignores_foreign_cleanup_header(self):
        gid = self.source()
        self.coordinator()
        _, path, _ = self.bound(gid)
        self.settle_command(gid, path)
        frozen = self.flow("group", *self.freeze_args(gid, path))
        message = frozen["authorizedMessage"]
        self.assertIn(f"[t3-bind:cleanup:{gid}:", message)
        hook_dir = hook_state_dir(self.other)
        before = set(hook_dir.glob("session-*"))
        event = {"cwd": str(path), "session_id": "repo-b-worker-session", "thread_id": WORKER}
        self.assertEqual(stop_guard.handle_prompt_bind(path, harness="codex", payload={**event, "prompt": message}), {})
        self.assertEqual(stop_guard.handle_stop(path, harness="codex", payload=event), {})
        self.assertEqual(set(hook_dir.glob("session-*")), before)

    def legacy_launch(self, gid):
        path = self.linked_worktree(self.other, "legacy-worker")
        self.submit_command(gid, "task.launch", "legacy", transportMode="remote-legacy", payload={"note": "Legacy"})
        self.claimed(gid, "legacy")
        return path

    def test_preserves_undeclared_remote_legacy_lifecycle(self):
        gid = self.source()
        path = self.legacy_launch(gid)
        self.flow("group", "remote-state", *self.state_args(gid, path, "--status", "completed"))
        self.finish(gid, "legacy")
        self.assertEqual(self.settled(gid, path)["action"], "settled")
        self.close_normally(gid)

    def test_preserves_task_entry_without_launch_command_id(self):
        gid = self.source()
        path = self.legacy_launch(gid)
        self.edit(gid, lambda group: group["tasks"][TASK].pop("launchCommandId"))
        result = self.flow("group", "task-state", *self.state_args(gid, path, "--status", "running"))
        self.assertEqual(result["task"]["workerThreadId"], WORKER)

    def test_undeclared_remote_legacy_with_damaged_envelope_is_refused(self):
        gid = self.source()
        path = self.legacy_launch(gid)
        envelope = command_file_path(self.repo, gid, "legacy")
        envelope.chmod(0o600)
        envelope.write_text("{")
        self.refused("remote-state", *self.state_args(gid, path, "--status", "running"))

    def test_preserves_local_v2_cleanup(self):
        gid = self.source()
        self.cleaned(gid, local_v2=True)
        self.finish(gid, CLEANUP)
        self.assertTrue(self.close_normally(gid)["closed"])


class CrossRepoRetirement(CrossRepoFixture, RetirementFixture):
    def git(self, *args, at=None, expected=0):
        # The two frozen fixtures use different Git signatures.
        if isinstance(args[0], Path):
            return CrossRepoFixture.git(self, *args)
        return RetirementFixture.git(self, *args, at=at, expected=expected)

    def worker_blockers(self, path, *, settled=False):
        self.host.add(WORKER, project=PROJECT_B, branch="feat/export", worktreePath=str(path))
        self.host.add(DISPATCHER, worktreePath=str(self.repo), branch="main")
        if settled:
            for ordinal in range(2, 10):
                self.assertEqual(self.host.message(WORKER, "Cleanup" if ordinal == 9 else "Work"),
                                 self.host.run_id(WORKER, ordinal))
                self.host.finish(WORKER)
            self.host.thread(WORKER)["settled"] = True
        return {row["code"] for row in self.preflight()["blockers"] if row["subject"] == WORKER}

    def test_declared_retirement_uses_remote_cleanup_and_accepts_verified_settlement(self):
        gid = self.source()
        _, path, _ = self.bound(gid, awaiting=True)
        blockers = self.worker_blockers(path)
        self.assertIn("remote_cleanup_required", blockers)
        self.assertNotIn("worktree_foreign", blockers)
        self.settled(gid, path, ordinal=9)
        self.assertEqual(self.worker_blockers(path, settled=True), set())
        archive = self.sidebar(
            "archive-worker", "--group", gid, "--task", TASK, "--thread", WORKER,
            "--read", self.file(self.host.read(WORKER)),
            "--listing", self.file(self.host.list(LOCAL, PROJECT_B)))
        self.assertEqual(archive["reasons"], [], archive)
        self.assertEqual(archive["calls"], [
            {"tool": "t3_thread_organize", "args": {"action": "archive", "threadId": WORKER}},
        ])

    def test_preserves_undeclared_local_remote_legacy_retirement_classification(self):
        gid = self.source()
        path = self.linked_worktree(self.other, "legacy-retirement")
        self.submit_command(gid, "task.launch", "legacy", transportMode="remote-legacy")
        self.claimed(gid, "legacy")
        self.flow("group", "remote-state", *self.state_args(gid, path, "--status", "completed"))
        self.finish(gid, "legacy")
        blockers = self.worker_blockers(path)
        self.assertIn("worktree_foreign", blockers)
        self.assertNotIn("remote_cleanup_required", blockers)
