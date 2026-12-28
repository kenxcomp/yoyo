"""Kerrigan registration, ownership, storage and inbox integration tests."""

import ast
import json
import time
from pathlib import Path
import sys

from kerrigan_support import FLOW, HUB, NEXT, OPTIONS, SCRATCH, SUMMARY, KerriganFixture, envelope, numbered
from cross_repo_support import LEAD, LEAD_B, PROJECT_A, PROJECT_B, ROOT, link, run_id
from sidebar_support import CLEANUP, DISPATCHER, LOCAL, TASK, WORKER, digest, git_snapshot


class Registering(KerriganFixture):
    def test_first_start_reentry_and_retirement(self):
        first = self.start()
        self.assertEqual(first["registration"]["threadId"], HUB)
        pin = first["hostCall"]
        self.assertEqual(pin["tool"], "t3_thread_organize")
        self.assertIn(HUB, json.dumps(pin["args"]))
        self.assertIn("pin", pin["args"].values())
        self.turn()
        again = self.start("reentered")
        self.assertEqual(again["registration"]["epoch"], first["registration"]["epoch"])
        self.assertEqual(again["registration"]["turns"], 0)
        label = self.publish()["label"]
        for _ in range(2):
            retired = self.hub("retired", "retire", *self.hub_args())
            self.assertIn(label, json.dumps(retired["open"]))
        self.assertEqual(self.route("direct")["reason"], "retired")
        self.start(thread=NEXT)
        self.assertIn(label, json.dumps(self.turn(thread=NEXT)["items"]))

    def test_dead_holders_are_replaced_and_live_ones_kept(self):
        for inactive in (None, "settled", "archived", "deleted"):
            with self.subTest(inactive=inactive):
                self.state_file.unlink(missing_ok=True)
                self.start()
                old = self.epoch
                if inactive is None:
                    with self.unchanged():
                        result = self.start("conflict", *self.read(HUB, SCRATCH), thread=NEXT)
                    self.assertEqual(result["current"], dict(threadId=HUB, epoch=old, link=link(HUB)))
                else:
                    read = self.deleted(HUB) if inactive == "deleted" else self.read(HUB, SCRATCH, **{inactive: True})
                    result = self.start("replaced", *read, thread=NEXT)
                    self.assertEqual(result["reason"], inactive)
                    self.assertNotEqual(self.epoch, old)

    def test_takeover_needs_the_shown_holder_and_keeps_the_inbox(self):
        self.start()
        old = self.epoch
        label = self.publish()["label"]
        with self.unchanged():
            result = self.start("conflict", *self.read(HUB, SCRATCH), "--takeover", f"{HUB}:0-999", thread=NEXT)
        self.assertEqual(result["current"]["epoch"], old)
        self.start("taken_over", *self.read(HUB, SCRATCH), "--takeover", f"{HUB}:{old}", thread=NEXT)
        self.assertNotEqual(self.epoch, old)
        self.assertIn(SUMMARY, self.turn("--item", label, outcome="item", thread=NEXT)["text"])

    def test_missing_evidence_decides_nothing(self):
        with self.unchanged():
            result = self.start("evidence_required", own=False)
        self.assertIn({"threadId": HUB, "reason": "read"}, result["missing"])
        self.start()
        for evidence, reason in (((), "read"), (self.read(HUB, SCRATCH, age=301), "stale")):
            with self.subTest(reason=reason), self.unchanged():
                result = self.start("evidence_required", *evidence, thread=NEXT)
                self.assertIn({"threadId": HUB, "reason": reason}, result["missing"])
        with self.unchanged():
            result = self.start("evidence_required", *self.read(HUB, SCRATCH), thread=NEXT, link=None)
            self.assertEqual(result["missing"], [{"threadId": NEXT, "reason": "link"}])
            # The holder's link is already known from its own registration.
            result = self.start("conflict", *self.read(HUB, SCRATCH, link=None), thread=NEXT)
            self.assertEqual(result["current"]["link"], link(HUB))

    def test_two_starts_at_once_register_one(self):
        processes = [self.invoke(*self.start_args(thread), *self.read(peer, SCRATCH), background=True)
                     for thread, peer in ((HUB, NEXT), (NEXT, HUB))]
        results = [self.collect_process(process) for process in processes]
        self.assertEqual([result.returncode for result in results], [0, 0], results)
        self.assertCountEqual([json.loads(result.stdout)["outcome"] for result in results],
                              ["registered", "conflict"])

    def test_former_holder_changes_nothing(self):
        self.start()
        old = self.epoch
        self.start("taken_over", *self.read(HUB, SCRATCH), "--takeover", f"{HUB}:{old}", thread=NEXT)
        proof = self.proof([(1, "human", "Proceed")], active=1)
        commands = (("retire", ()), ("turn", ()), ("reply", ("--item", "1", *proof, *self.read(LEAD, PROJECT_A))),
                    ("request", (*proof, *self.selection())), ("dismiss", ("--item", "1", *proof)))
        for thread, epoch in ((HUB, self.epoch), (HUB, old), (NEXT, old)):
            for command, args in commands:
                with self.subTest(command=command, thread=thread, epoch=epoch), self.unchanged():
                    result = self.hub("superseded", command, *self.hub_args(thread, epoch), *args)
                    self.assertEqual(result["current"]["threadId"], NEXT)
                    self.assertNotIn("hostCall", result)

    def test_other_roles_cannot_register(self):
        self.launch_record(self.gid)
        archived = self.saved(self.listing([self.project(PROJECT_A, self.repo, archivedAt="2026-12-01T00:00:00Z")]))
        unlisted = self.saved(self.listing([self.project(SCRATCH, self.scratch)]))
        for thread, kwargs in ((LEAD, dict(project=PROJECT_A, projects=archived)),
                               (LEAD, dict(at=self.repo, projects=unlisted)), (DISPATCHER, {}), (WORKER, {})):
            with self.subTest(thread=thread, kwargs=kwargs):
                self.assertEqual(self.start("refused", thread=thread, **kwargs)["reason"], "role")
        self.assertEqual(self.start("refused", relationshipToParent="subagent", parentThreadId=LEAD)["reason"],
                         "subagent")
        self.bootstrap(lead=HUB, dispatcher=None, extra=("--stream", "after-refusal"))
        self.takeover()
        self.close(self.gid, lead=LEAD_B)
        self.bootstrap(lead="replacement-coordinator", project=PROJECT_A, dispatcher=None)
        for thread in (WORKER, DISPATCHER):
            with self.subTest(historical=thread):
                self.assertEqual(self.start("refused", thread=thread)["reason"], "role")
        self.start(thread=LEAD_B)

    def test_hub_thread_takes_no_other_role(self):
        self.start()
        with self.unchanged():
            self.refused("bootstrap", "--target", "main", "--project", PROJECT_B, "--lead", HUB,
                         "--no-inherit-prefs", "--no-send", repo=self.other)
            self.refused("bind-dispatcher", "--group", self.gid, "--dispatcher", HUB,
                         "--rotate", "--dead-evidence", "settled", "--no-send")
        self.hub("retired", "retire", *self.hub_args())
        self.coordinator(lead=HUB)
        candidate = "mcp:launch:candidate-hub"
        with self.paused(*self.start_args(candidate), destination="groups.lock", lock=True) as (child, release):
            self.refused("bootstrap", "--target", "main", "--project", PROJECT_B, "--lead", candidate,
                         "--stream", "candidate", "--no-inherit-prefs", "--no-send", repo=self.other)
            release.touch()
            result = self.result(self.collect_process(child), "registered")
            self.epoch = result["registration"]["epoch"]
        self.hub("retired", "retire", *self.hub_args(candidate))
        self.coordinator(lead=candidate, stream="candidate")

    def test_role_writers_race_a_start(self):
        # Read the field accesses used to build the sidebar's role index and Worker bindings.
        records = ast.parse((ROOT / "sidebar/records.py").read_text())
        methods = [node for node in ast.walk(records) if isinstance(node, ast.FunctionDef)
                   and node.name in ("_add_repository", "__post_init__")]
        fields = {node.value for method in methods for node in ast.walk(method) if isinstance(node, ast.Constant)
                  and isinstance(node.value, str) and (
                      node.value.lower().endswith("threadid") or node.value in
                      {"cleanupIntent", "thread", "coordinator", "historicalExcludedWorkers",
                       "retiredDispatchers", "previousLeads"})}
        covered = {"leadThreadId", "activeDispatcherThreadId", "workerThreadId", "remoteThreadId", "thread",
                   "coordinator", "historicalExcludedWorkers", "retiredDispatchers", "previousLeads", "threadId",
                   "cleanupIntent"}
        self.assertEqual(fields, covered)
        fresh = self.tmp / "first-bootstrap"
        self.git(self.tmp, "init", "-q", "-b", "main", fresh)
        self.git(fresh, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "base")
        projects = self.file(self.listing(self.rows(self.project("fresh", fresh))))
        first = ("group", "bootstrap", "--target", "main", "--project", "fresh", "--lead", WORKER,
                 "--no-inherit-prefs", "--no-send")
        self.role_race(first, fresh, projects=projects, thread=WORKER)

        dispatcher = ("group", "bind-dispatcher", "--group", self.gid, "--dispatcher", HUB,
                      "--rotate", "--dead-evidence", "settled", "--no-send")
        self.role_race(dispatcher, self.repo, thread=HUB)

        # task-state writes both Worker fields. Freeze a second task before any Worker was bound.
        self.submit_command(self.gid, "task.launch", "unbound", task=TASK, transportMode="local-direct-legacy")
        self.flow("group", "claim", "--group", self.gid, "--command", "unbound", "--dispatcher", HUB, "--epoch", 2)
        worker = ("group", "task-state", "--group", self.gid, "--task", TASK,
                  "--dispatcher", HUB, "--epoch", "2", "--environment", LOCAL, "--remote-thread", NEXT,
                  "--remote-run", run_id(NEXT, 1), "--worktree", self.worktree, "--status", "running")
        self.role_race(worker, self.repo, thread=NEXT)
        self.freeze_cleanup_role()
        self.legacy_roles()

    def role_race(self, args, at, *, projects=None, thread=HUB, destination=".json"):
        self.state_file.unlink(missing_ok=True)
        with self.paused(*args, destination=destination, at=at, cli=FLOW) as (writer, release):
            starter = self.invoke(*self.start_args(thread, projects=projects), background=True)
            deadline = time.monotonic() + 8
            while not self.state_file.exists() and starter.poll() is None and time.monotonic() < deadline:
                time.sleep(.01)
            if starter.poll() is not None:
                self.result(self.collect_process(starter), "refused")
            self.assertTrue(self.state_file.exists(), "start did not announce a candidate")
            release.touch()
            written = self.collect_process(writer)
            self.assertEqual(written.returncode, 0, (written.stdout, written.stderr))
            result = self.result(self.collect_process(starter), "refused")
            self.assertEqual(result["reason"], "role")
        self.bootstrap(lead=thread, dispatcher=None, extra=("--stream", f"after-{time.monotonic_ns()}"))
        return json.loads(written.stdout)

    def freeze_cleanup_role(self):
        cleanup_worker = "mcp:launch:cleanup-racer"
        self.submit_command(self.gid, "task.settle", CLEANUP, task="cleanup-only", workerThreadId=cleanup_worker,
                            payload={"worktreePath": str(self.worktree)})
        self.flow("group", "claim", "--group", self.gid, "--command", CLEANUP, "--dispatcher", HUB, "--epoch", 2)
        freeze = ("group", "freeze-cleanup", "--group", self.gid, "--command", CLEANUP, "--task", "cleanup-only",
                  "--worker-thread", cleanup_worker, "--worktree", self.worktree, "--dispatcher", HUB,
                  "--epoch", "2", "--environment", LOCAL)
        self.role_race(freeze, self.repo, thread=cleanup_worker)

    def legacy_roles(self):
        # A v1 flow writes coordinator during prepare and thread during bind.
        self.git(self.other, "branch", "legacy-base")
        self.worktree = self.tmp / "legacy-worker"
        self.git(self.other, "worktree", "add", "-q", "-b", "feat/task", self.worktree, "legacy-base")
        caps = {"inheritedProviderInstanceId": "antigravity",
                "providers": [{"providerInstanceId": "antigravity", "canRunChildTask": True,
                               "canRunCrossProviderChildTask": True, "access": "subscribed",
                               "models": [{"id": "gemini-4-neon", "version": "gemini-4-neon",
                                           "access": "subscribed", "options": [
                                               {"id": "thought_level", "values": ["low", "medium", "high"],
                                                "default": "high"}]}]}]}
        coordinator = "mcp:launch:legacy-coordinator"
        worker = "mcp:launch:legacy-worker"
        batch = json.loads(self.run_process(
            [sys.executable, "-B", ROOT / "model-settings/panel.py", "batch", "--repo", self.other,
             "--thread", coordinator, "--task", TASK, "--id", "legacy", "--roles", "HOST",
             "--capabilities", self.file(caps)], self.other))
        launch = self.launch_payload()
        launch["meta"].update(taskTitle="Legacy", baseRef="legacy-base", targetBranch="legacy-base",
                              expectedBaseSha=self.git(self.other, "rev-parse", "HEAD"),
                              coordinatorThreadId=coordinator, modelConfig=batch["modelConfig"],
                              workflowTier="single-track", tddExemptReason="fixture")
        common = ("--coordinator", coordinator, "--task", TASK, "--project", PROJECT_B)
        args = ("prepare", *common, "--stage", "1", "--tier", "ui-light",
                "--launch", self.file(launch), "--batch", "legacy")
        # `prepare` writes the registry of the coding cap first. The race is about the flow record.
        prepared = self.role_race(args, self.other, thread=coordinator, destination=digest([coordinator, TASK]) + ".json")
        self.role_race(("bind", *common, "--worker", self.worktree, "--thread", worker,
                        "--run", run_id(worker, 1), "--request", prepared["clientRequestId"],
                        "--selection", self.file(batch["modelSelection"])), self.other, thread=worker)

    def test_failed_and_killed_starts_block_nothing(self):
        self.start()
        self.start("conflict", *self.read(HUB, SCRATCH), thread=NEXT)
        self.coordinator(lead=NEXT)
        self.hub("retired", "retire", *self.hub_args())
        with self.paused(*self.start_args(), destination=self.state_file, occurrence=2) as (child, _):
            child.kill()
        result = self.invoke("group", "bootstrap", "--target", "main", "--stream", "after-kill",
                             "--project", PROJECT_A, "--lead", HUB, "--no-inherit-prefs", "--no-send",
                             at=self.repo, cli=FLOW, env=self.clock_shift(61))
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))

    def test_scratch_thread_can_register(self):
        for project in (SCRATCH, None):
            with self.subTest(project=project):
                own = self.thread(HUB, project)
                if project is None:
                    own["thread"].pop("projectId")
                result = self.start("registered", "--read", f"{HUB}={self.file(own)}", own=False)
                self.assertEqual(result["registration"]["link"], link(HUB))
                self.hub("retired", "retire", *self.hub_args())


class Recovering(KerriganFixture):
    def damage(self, data=b"{truncated"):
        self.state.mkdir(mode=0o700, exist_ok=True)
        self.state_file.write_bytes(data)
        self.state_file.chmod(0o600)

    def test_damage_is_reported_and_never_overwritten(self):
        for data in (b"{truncated", b'{"version": 99}'):
            with self.subTest(data=data):
                self.damage(data)
                with self.unchanged():
                    self.error(self.invoke(*self.start_args()), "start --recover")
                    self.assertEqual(self.route("direct")["reason"], "damaged")

    def test_recovery_starts_a_new_generation(self):
        self.start()
        old = self.epoch
        old_label = self.publish()["label"]
        self.damage()
        recovered = self.start("registered", "--recover")["recovered"]
        self.assertGreater(recovered["generation"], int(old.split("-")[0]))
        self.assertIn(b"{truncated", [p.read_bytes() for p in self.state.glob("state.json.damaged-*")])
        label = self.publish()["label"]
        self.assertNotEqual(label, old_label)
        self.assertTrue(label.startswith(f"#{recovered['generation']}-"), label)

    def test_interrupted_recovery_stays_damaged(self):
        self.damage()
        with self.paused(*self.start_args(), "--recover", destination=self.state_file) as (child, _):
            self.assertTrue(list(self.state.glob("state.json.damaged-*")))
            child.kill()
        with self.unchanged():
            self.error(self.invoke(*self.start_args()), "start --recover")
        self.state_file.unlink()
        with self.unchanged():
            self.error(self.invoke(*self.start_args()), "start --recover")
        self.start("registered", "--recover")

    def test_killed_write_keeps_the_old_state(self):
        self.start()
        before = self.publish()["label"]
        with self.paused(*self.publish_args(source="interrupted"), destination=self.state_file,
                         at=self.repo) as (child, _):
            old = self.state_file.read_bytes()
            child.kill()
        self.assertEqual(self.state_file.read_bytes(), old)
        self.assertIn(before, json.dumps(self.turn()["items"]))
        self.publish(source="interrupted")


class Routing(KerriganFixture):
    def test_without_a_registry_nothing_is_read_or_written(self):
        # A malformed repository record would fail if the no-registry path tried to load it.
        record = next((self.repo / ".git/t3-project-groups-v1/groups").glob("*.json"))
        original = record.read_bytes()
        record.write_text("{")
        before = git_snapshot(self.repo / ".git")
        result = self.route("direct")
        self.assertEqual(result["reason"], "none")
        self.assertEqual((result["items"], result["requests"]), ([], []))
        self.assertNotIn("hostCall", result)
        self.assertNotIn("calls", result)
        self.assertFalse(self.state.exists())
        self.assertEqual(git_snapshot(self.repo / ".git"), before)
        record.write_bytes(original)

    def test_every_direct_reason(self):
        with self.unchanged():
            self.assertEqual(self.publish("direct", read=False)["reason"], "none")
        self.start()
        for fields, reason in ((dict(settled=True), "settled"), (dict(archived=True), "archived"),
                                (dict(age=61), "unproven")):
            with self.subTest(reason=reason), self.unchanged():
                self.assertEqual(self.publish("direct", read=self.read(HUB, SCRATCH, **fields))["reason"], reason)
        with self.unchanged():
            self.assertEqual(self.publish("direct", read=self.deleted(HUB))["reason"], "deleted")
            self.assertEqual(self.publish("direct", read=False)["reason"], "unproven")
        with self.hold_locks([self.state / "state.lock"]), self.unchanged():
            self.assertEqual(self.route("direct")["reason"], "busy")
            self.assertEqual(self.publish("direct")["reason"], "busy")
            self.error(self.invoke("turn", *self.hub_args()))
        self.hub("retired", "retire", *self.hub_args())
        self.assertEqual(self.publish("direct")["reason"], "retired")
        self.state_file.write_text("{")
        self.assertEqual(self.publish("direct")["reason"], "damaged")

    def test_unfinished_items_reach_the_current_lead(self):
        self.start()
        self.publish()
        route = self.route()
        self.assertEqual(len(route["calls"]), 1)
        self.assertEqual(route["calls"][0]["tool"], "t3_thread_read")
        self.assertEqual(route["calls"][0]["args"]["threadId"], HUB)
        self.takeover()
        self.hub("retired", "retire", *self.hub_args())
        items = self.route("direct", lead=LEAD_B)["items"]
        self.assertEqual(len(items), 1)
        self.assertIn(SUMMARY, items[0]["text"])


class Publishing(KerriganFixture):
    def test_every_kind_reaches_the_hub(self):
        self.start()
        kinds = ("milestone", "blocker", "decision", "confirmation", "interview", "notice", "summary", "resolution")
        for kind in kinds:
            with self.subTest(kind=kind):
                fields = {}
                if kind in ("decision", "confirmation"):
                    fields["options"] = OPTIONS
                if kind == "milestone":
                    fields["event"] = "progress"
                if kind == "resolution":
                    fields["resolves"] = f"{numbered(blocker)}:1"
                result = self.publish(source=kind, body=envelope(kind, **fields))
                if kind == "blocker":
                    blocker = result["label"]
                message = self.send(result, HUB, "T3_KERRIGAN_ITEM_V1 ")
                self.assertEqual(message.splitlines()[0], f"T3_KERRIGAN_ITEM_V1 {result['label']} e{self.epoch}")
                self.assertIn(SUMMARY, self.displayed(result["label"]))

    def test_invalid_envelopes_and_foreign_senders_are_refused(self):
        self.start()
        markers = ("T3_CROSS_REPO_HANDOFF_V1", "T3_COORDINATOR_INQUIRY_V1", "T3_COORDINATOR_INQUIRY_REPLY_V1",
                   "T3_KERRIGAN_ITEM_V1", "T3_KERRIGAN_REPLY_V1", "T3_KERRIGAN_REQUEST_V1")
        invalid = [envelope(extra=True), envelope(summary="x" * 2001), envelope(summary="bad\x00text"),
                   envelope("decision", options=["one"]), envelope("milestone"), envelope("resolution"),
                   envelope("notice", options=OPTIONS), envelope(options=["same", "same"])]
        invalid.extend(envelope(summary=f"{marker} test") for marker in markers)
        for body in invalid:
            with self.subTest(body=body), self.unchanged():
                self.error(self.invoke(*self.publish_args(body=body), at=self.repo))
        for kwargs in ({"lead": LEAD_B}, {"group": "unknown"}):
            with self.subTest(kwargs=kwargs), self.unchanged():
                result = self.invoke(*self.publish_args(**kwargs), at=self.repo)
                if result.returncode == 0:
                    self.assertNotIn("hostCall", json.loads(result.stdout))
                    self.assertNotEqual(json.loads(result.stdout)["outcome"], "ready")
                    self.assertNotEqual(json.loads(result.stdout)["outcome"], "not_implemented")
                else:
                    self.error(result)

    def test_repeats_updates_and_late_versions(self):
        self.start()
        original = self.publish()
        again = self.publish()
        self.assertTrue(again["repeated"])
        self.assertEqual(again["hostCall"], original["hostCall"])
        new = envelope(summary="Changed format", options=OPTIONS)
        with self.unchanged():
            self.assertEqual(self.publish("exists", body=new)["rev"], 1)
        label = numbered(original["label"])
        updated = self.publish("ready", "--update", f"{label}:1", body=new)
        self.assertEqual(updated["rev"], 2)
        self.assertNotEqual(updated["hostCall"], original["hostCall"])
        with self.unchanged():
            self.publish("stale_version", "--update", f"{label}:1")
            self.assertEqual(self.publish("exists")["rev"], 2)

    def test_parallel_publications_keep_every_item(self):
        self.start()
        other = self.coordinator()
        jobs = [(self.repo, LEAD, self.gid), (self.other, LEAD_B, other)] * 3
        children = [self.invoke(*self.publish_args(source=str(index), lead=lead, group=gid),
                                at=repo, background=True) for index, (repo, lead, gid) in enumerate(jobs)]
        labels = [self.result(self.collect_process(child), "ready")["label"] for child in children]
        self.assertEqual(len(set(labels)), len(jobs))
        for label in labels:
            self.assertIn(SUMMARY, self.displayed(label))

    def test_closing_summaries(self):
        self.start()
        first = self.publish()["label"]
        second = self.publish(source="second")["label"]
        self.publish("ready", "--update", f"{numbered(first)}:1", body=envelope(summary="New question"))
        with self.unchanged():
            self.publish("stale_version", source="old-summary",
                         body=envelope("summary", resolves=f"{numbered(first)}:1"))
        self.publish(source="resolved", body=envelope("summary", resolves=f"{numbered(first)}:2"))
        self.hub("retired", "retire", *self.hub_args())
        result = self.publish("closed", source="resolved-late",
                              body=envelope("resolution", resolves=f"{numbered(second)}:1"))
        self.assertNotIn("hostCall", result)
        self.assertEqual(self.route("direct")["items"], [])

    def test_former_lead_changes_nothing(self):
        self.start()
        item = self.publish()
        commands = (("group", "bootstrap", "--target", "main", "--lead", LEAD_B, "--project", PROJECT_A,
                     "--takeover", "--no-inherit-prefs", "--no-send"),
                    ("group", "close", "--group", self.gid, "--lead", LEAD_B,
                     "--force", "--reason", "finished during publication"))
        for operation, lead in zip(commands, (LEAD, LEAD_B)):
            with self.subTest(operation=operation[1]):
                with self.paused(*operation, destination=".json", cli=FLOW, at=self.repo) as (writer, release):
                    publications = [
                        self.invoke(*self.publish_args(source="while-changing", body=body, lead=lead),
                                    at=self.repo, background=True)
                        for body in (envelope("notice"),
                                     envelope("summary", resolves=f"{numbered(item['label'])}:1"))]
                    before = self.snapshot()
                    release.touch()
                    result = self.collect_process(writer)
                    self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                    for publication in publications:
                        result = self.collect_process(publication)
                        if result.returncode:
                            self.error(result)
                        else:
                            self.assertNotIn(json.loads(result.stdout)["outcome"], ("ready", "not_implemented"))
                            self.assertNotIn("hostCall", json.loads(result.stdout))
                    self.assertEqual(self.snapshot(), before)
                if operation[1] == "bootstrap":
                    live = self.route(lead=LEAD_B)["items"]
                    self.assertEqual(len(live), 1)
                    changed = self.publish("exists", body=envelope(summary="Changed", options=OPTIONS), lead=LEAD_B)
                    for text in (live[0]["text"], changed["text"]):
                        self.assertIn(LEAD_B, text)
                        self.assertNotIn(link(LEAD), text)

    def test_replay_after_pruning_sends_nothing(self):
        self.start()
        milestone = envelope("milestone", event="progress")
        decision = envelope("decision", options=OPTIONS)
        old = self.publish(body=decision)["label"]
        first = self.publish(source="first-milestone", body=milestone)["label"]
        self.publish(source="resolution", body=envelope("resolution", resolves=f"{numbered(old)}:1"))
        for i in range(201):
            self.publish(source=f"progress-{i}", body=milestone)
        result = self.turn()
        shown = list(result["items"])
        while result["more"]:
            result = self.turn("--shown", result["batch"])
            shown += result["items"]
        # The 202 milestones and the resolution: nothing that the user has not seen may be pruned.
        self.assertEqual(len({item["label"] for item in shown}), 203)
        self.assertIn(first, [item["label"] for item in shown])
        self.turn("--shown", result["batch"])
        for source, body, label in (("question", decision, old), ("first-milestone", milestone, first)):
            with self.subTest(source=source), self.unchanged():
                replay = self.publish("closed", source=source, body=body)
                self.assertEqual(replay["label"], label)
                self.assertNotIn("hostCall", replay)


class Filtering(KerriganFixture):
    def pending(self, session, *, repo=None):
        self.autonomous("queue-pending", "--session", session, "--file", self.file({
            "category": "external-blocker-requires-human", "threadId": LEAD,
            "threadLink": link(LEAD), "blockingPoint": "Need a decision", "riskReason": "Input is required",
            "impactAnalysis": "Export stays pending", "options": OPTIONS, "recommendedOption": OPTIONS[0],
        }), repo=repo)

    def test_enabled_session_passes_only_milestones_and_blockers(self):
        self.start()
        self.pending(self.enable(self.gid)["SESSION_ID"])
        for event in ("progress", "pr-opened", "pr-merged", "settled", "autonomous-ended"):
            with self.subTest(event=event):
                self.publish("filtered" if event == "progress" else "ready",
                             source=event, body=envelope("milestone", event=event))
        for kind in ("blocker", "decision", "confirmation", "interview", "notice", "summary"):
            with self.subTest(kind=kind), self.unchanged():
                fields = dict(options=OPTIONS) if kind in ("decision", "confirmation") else {}
                self.publish("filtered", source=kind, body=envelope(kind, **fields))
        blocker = self.publish(source=None, body=envelope("blocker", pendingDecision="PD-001"))
        self.publish("filtered", source=None, body=envelope("blocker", pendingDecision="PD-999"))
        resolved = self.publish("closed", source="filtered-summary",
                                body=envelope("summary", resolves=f"{numbered(blocker['label'])}:1"))
        self.assertNotIn("hostCall", resolved)
        with self.unchanged():
            self.error(self.invoke(*self.publish_args(source="AD-001"), at=self.repo))

    def test_only_the_session_of_the_group_counts(self):
        self.start()
        self.autonomous("enable", "--target-branch", "main")
        other = self.coordinator()
        self.pending(self.autonomous("enable", "--group", other, "--target-ref", "refs/heads/main",
                                     "--coordinator", LEAD_B, repo=self.other)["SESSION_ID"], repo=self.other)
        self.publish()
        self.pending(self.enable(self.gid)["SESSION_ID"])
        a = self.publish(source=None, body=envelope("blocker", pendingDecision="PD-001"))
        b = self.publish(source=None, body=envelope("blocker", pendingDecision="PD-001"),
                         at=self.other, group=other, lead=LEAD_B)
        self.assertNotEqual(a["label"], b["label"])

    def test_damaged_session_is_direct(self):
        self.start()
        self.enable(self.gid)
        path = self.autonomous("path", "--group", self.gid, "--target-ref", "refs/heads/main")["STATE_FILE"]
        Path(path).write_text("{")
        with self.unchanged():
            self.assertEqual(self.publish("direct")["reason"], "session_damaged")
        other = self.coordinator()
        self.publish(at=self.other, group=other, lead=LEAD_B)


class Turning(KerriganFixture):
    def test_items_repeat_until_they_were_shown(self):
        self.start()
        item = self.publish()
        first = self.turn()
        second = self.turn()
        self.assertEqual(first["items"], second["items"])
        after = self.turn("--shown", second["batch"])
        self.assertEqual(after["items"], [])
        self.assertIn(item["label"], json.dumps(after["open"]))

    def test_refresh_and_reentry_lose_nothing(self):
        self.start()
        label = self.publish()["label"]
        for number in range(1, 13):
            result = self.turn()
            self.assertEqual(bool(result.get("refreshDue")), number >= 12)
        self.start("reentered")
        self.assertFalse(self.turn().get("refreshDue", False))
        self.assertIn(SUMMARY, self.displayed(label))

    def test_gone_groups_and_closed_decisions_end_items(self):
        self.start()
        self.launch_record(self.gid)
        self.decision(self.gid)
        decided = self.publish(source="pick", body=envelope("decision", options=["First", "Second"],
                                                           decision="pick"))["label"]
        self.publish(source="group")
        self.submit_command(self.gid, "task.resolve", "decide", task=TASK, decisionId="pick", choice="First")
        self.claim(self.gid, "decide")
        self.complete(self.gid, "decide")
        record = next((self.repo / ".git/t3-project-groups-v1/groups").glob("*.json"))
        original = record.read_bytes()
        record.unlink()
        unreadable = self.turn()
        self.assertTrue(unreadable["notes"])
        self.assertEqual(unreadable["closed"], [])
        record.write_bytes(original)
        record.chmod(0o600)
        self.assertIn(decided, json.dumps(self.turn()["closed"]))
        with self.unchanged():
            self.publish("decision_closed", source="late-decision",
                         body=envelope("decision", options=["First", "Second"], decision="pick"))
        self.close(self.gid)
        result = self.turn()
        self.assertTrue(result["closed"])
        self.assertEqual(result["open"], [])
        self.assertEqual(self.turn("--shown", result["batch"])["closed"], [])
