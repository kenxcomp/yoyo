"""Unit tests of the read-only sidebar helper: extracted rules, reading, observations and departure."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from home_isolation import isolate_home
from communication import group_commands, group_store, groups, store
from sidebar import archive, layout, observations, placement, records, tidy

SCRIPT = ROOT / "scripts/t3-sidebar.py"
BG = layout.BACKGROUND_GROUP["id"]
RUN = "run:thread:W:ordinal:2"
SHA = "a" * 40


def row(thread, group=None, **fields):
    base = {"threadId": thread, "projectId": "p1", "title": thread, "status": "completed", "settled": False,
            "pinned": False, "group": {"id": group, "name": group} if group else None, "latestRunId": RUN,
            "waitingForInput": False, "pendingBackgroundTasks": [], "relationshipToParent": None}
    return {**base, **fields}


def read(thread="W", **fields):
    base = {"threadId": thread, "archived": False, "settled": True, "status": "completed", "latestRunId": RUN,
            "activeRunId": None, "pendingRequestCount": 0, "runCount": 2, "worktreePath": "/tmp/wt-w"}
    return {**base, **fields}


def actions(result):
    return [call["args"]["action"] for call in result["calls"]]


class ExtractedRulesTest(unittest.TestCase):
    def overlay(self, record, **entry):
        return groups.overlay_v2_task({"transportMode": "local-v2", "status": "queued", **entry}, record)

    def test_overlay_copies_live_fields_and_keeps_its_input(self):
        entry = {"transportMode": "local-v2", "status": "queued"}
        out = groups.overlay_v2_task(entry, {
            "thread": "W", "run": "r1", "worker": "/wt", "event": "blocked", "pauseKind": "plan-approval",
            "pendingGroupConvergence": {}, "reportedPublication": {}, "command": {"stage": 2}})
        self.assertEqual(out, {
            "transportMode": "local-v2", "status": "running", "workerThreadId": "W", "activeRunId": "r1",
            "worktreePath": "/wt", "flowEvent": "blocked", "pauseKind": "plan-approval",
            "pendingGroupConvergence": {}, "reportedPublication": {}, "stage": 2})
        self.assertEqual(entry, {"transportMode": "local-v2", "status": "queued"})

    def test_overlay_status(self):
        for record, status, expected in (
                ({}, "queued", "queued"), (None, "queued", "queued"),
                ({"command": {"stage": 1}}, "queued", "prepared"), ({"command": {"stage": 1}}, "held", "held"),
                ({"run": "r"}, "queued", "running"), ({"run": "r"}, "settled", "settled"),
                ({"run": "r", "event": "task.completed"}, "running", "completed"),
                ({"run": "r", "event": "task.completed"}, "closed", "closed")):
            with self.subTest(record=record, status=status):
                self.assertEqual(self.overlay(record, status=status)["status"], expected)

    def test_damaged_command_ends_the_overlay_without_hiding_convergence(self):
        out = self.overlay({"run": "r", "pendingGroupConvergence": {"x": 1}, "command": "broken"})
        self.assertEqual((out["status"], out["pendingGroupConvergence"]), ("queued", {"x": 1}))

    def test_other_transports_ignore_the_flow_record(self):
        entry = {"transportMode": "remote-legacy", "status": "running"}
        self.assertEqual(groups.overlay_v2_task(entry, {"thread": "X"}), entry)

    def test_task_is_open(self):
        for task, expected in (
                ({}, True), ({"status": "running"}, True), ({"status": "running", "cleanupIntent": None}, True),
                ({"status": "running", "cleanupIntent": {"settled": True}}, False),
                ({"status": "settled", "pendingGroupConvergence": {}}, True),
                *(({"status": status}, False) for status in groups.CLOSED_TASK_STATUSES)):
            with self.subTest(task=task):
                self.assertIs(groups.task_is_open(task), expected)


class RepositoryCase(unittest.TestCase):
    """A temporary repository whose records come from the existing commands."""

    def setUp(self):
        isolate_home(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        (self.tmp / "home").mkdir()
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        for name in [n for n in os.environ if n.startswith("GIT_")]:
            del os.environ[name]
        os.environ.update(HOME=str(self.tmp / "home"), T3_AUTONOMOUS_STATE_DIR=str(self.tmp / "home/autonomous"))
        self.repo = self.new_repo("repo")
        self.gid = self.new_group()
        self.state = self.repo / ".git" / group_store.GROUPS_DIR_NAME

    def new_repo(self, name):
        path = self.tmp / name
        subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
        return path

    def new_group(self, repo=None, lead="L", dispatcher="D", **options):
        repo = repo or self.repo
        gid = groups.bootstrap(repo, target_ref=options.pop("target", "main"), lead_thread=lead, project="p1",
                               inherit_prefs=False, **options)["groupId"]
        groups.bind_dispatcher(repo, group_id=gid, dispatcher_thread=dispatcher)
        for item in group_commands.pending_deliveries(repo, group_id=gid)["pending"]:
            group_commands.pending_deliveries(repo, group_id=gid, ack_outbox_id=item["outboxId"])
        return gid

    @contextlib.contextmanager
    def edit(self, repo=None, target="refs/heads/main"):
        with group_store.group_transaction(repo or self.repo, target) as group:
            yield group

    def task(self, task_id="t1", worker="W", repo=None, target="refs/heads/main", **fields):
        with self.edit(repo, target) as group:
            group["tasks"][task_id] = {"taskId": task_id, "transportMode": "local-direct-legacy",
                                       "status": "running", "workerThreadId": worker, **fields}

    def cleaned_task(self, task_id="t1", worker="W", run=RUN, **options):
        intent = {"commandId": "c-" + task_id, "taskId": task_id, "workerThreadId": worker, "environmentId": "local",
                  "cleanupRunId": run, "expectedWorktree": "/tmp/wt-w", "settled": True}
        intent.update(options.pop("intent", {}))
        self.task(task_id, worker, status=options.pop("status", "settled"), cleanupIntent=intent, **options)

    def flow(self, coordinator, task, repo=None, **fields):
        with store.transaction(repo or self.repo, coordinator, task) as record:
            record.update({"version": 1, "coordinator": coordinator, "task": task, "host": ["local", "p1"],
                           "command": {"stage": 1}, "history": [], **fields})

    def flow_v2(self, task, gid=None, **fields):
        gid = gid or self.gid
        self.flow("group-" + gid, task, version=2, groupId=gid, groupScopeId="group-" + gid,
                  writerRole="dispatcher", **fields)

    def submit(self, command_id, op, repo=None, gid=None, payload=None, **fields):
        return group_commands.submit(repo or self.repo, {
            "version": 1, "groupId": gid or self.gid, "targetRef": "refs/heads/main", "commandId": command_id,
            "op": op, "authSource": "user-confirmed", "evidenceRef": "chat", **fields}, payload=payload)

    def load(self, repo=None):
        return records.load_repository(repo or self.repo)

    def save(self, data, name=None):
        path = self.tmp / (name or f"evidence-{len(list(self.tmp.iterdir()))}.json")
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def cli(self, *args, cwd=None, stdin=None, code=0):
        proc = subprocess.run([sys.executable, "-B", str(SCRIPT), *map(str, args)], cwd=cwd or self.repo,
                              input=stdin, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, code, proc.stderr)
        return json.loads(proc.stdout) if code == 0 else proc.stderr

    def listing(self, *rows, project="p1", environment="local", complete=True):
        return self.save({"version": 1, "environmentId": environment, "projectId": project, "complete": complete,
                          "threads": list(rows)})

    def inventory(self, *roots, linked=(), environment="local", complete=True, projects=None):
        projects = projects or [{"id": f"p{i}", "workspaceRoot": str(r)} for i, r in enumerate(roots, 1)]
        return self.save({"environmentId": environment, "projects": projects, "complete": complete,
                          "linkedEnvironments": list(linked)})

    def check(self, *, thread=None, rows=None, others=(), worker="W", task="t1"):
        listing = self.listing(*(rows if rows is not None else [row("W", BG, settled=True)]))
        return archive.archive_worker(self.load(), [self.load(r) for r in others], group_id=self.gid, task_id=task,
                                      thread=worker, read=thread or read(), listing_paths=[listing])

    def plan(self, *rows, done=(), limit=40, inventory=None, repos=None):
        inventories = observations.load_inventories([inventory or self.inventory(self.repo)])
        listings = observations.Listings()
        listings.add_envelope(self.listing(*rows))
        planner = tidy.Planner(tidy.load_repositories(repos or [self.repo]), listings,
                               observations.coverage(inventories, listings))
        return planner.plan(tidy.done_items(done), limit)

    def show(self, plan):
        return [(i["kind"], i["threadId"]) for i in plan["items"]]


class RecordReadingTest(RepositoryCase):
    def names(self):
        return [name for name, _error in self.load().unreadable]

    def damage(self, path):
        """Yield each damaged form of one record and restore the file after it."""
        body, mode = path.read_bytes(), path.stat().st_mode & 0o777
        other = path.parent / "moved.txt"

        def symlink():
            path.rename(other)
            path.symlink_to(other)

        def dangling():
            path.unlink()
            path.symlink_to(path.parent / "nowhere")

        for name, change in (("symlink", symlink), ("dangling", dangling), ("mode", lambda: path.chmod(0o644)),
                             ("json", lambda: path.write_bytes(b"{broken")),
                             ("duplicate key", lambda: path.write_bytes(b'{"version":1,"version":1}')),
                             ("shape", lambda: path.write_bytes(b"[]"))):
            with self.subTest(file=path.name, damage=name):
                change()
                yield name
            path.unlink(missing_ok=True)
            other.unlink(missing_ok=True)
            path.write_bytes(body)
            path.chmod(mode)

    def test_every_damaged_record_is_reported_by_name(self):
        self.task()
        self.flow("legacy", "old", thread="V")
        self.submit("cmd-1", "task.steer", taskId="t1", summary="go")
        self.assertEqual(self.names(), [])
        for path in (next((self.state / "groups").glob("*.json")), next((self.state / "commands").glob("*.json")),
                     next((self.repo / ".git/t3-flow-v1").glob("*.json"))):
            for _damage in self.damage(path):
                self.assertIn(path.name, self.names())
                self.assertFalse(records.idle(self.load(), self.gid, "D", 1)["settle"])

    def test_wrong_scope_is_unreadable(self):
        self.flow("legacy", "old", thread="V")
        flow = next((self.repo / ".git/t3-flow-v1").glob("*.json"))
        flow.rename(flow.with_name("0" * 64 + ".json"))
        group = next((self.state / "groups").glob("*.json"))
        copy = group.with_name("1" * 64 + ".json")
        copy.write_bytes(group.read_bytes())
        copy.chmod(0o600)
        self.assertEqual(sorted(self.names()), ["0" * 64 + ".json", "1" * 64 + ".json"])

    def test_tampered_envelope_is_unreadable(self):
        self.submit("cmd-1", "dispatcher.refresh", freshContext=True)
        path = next((self.state / "commands").glob("*.json"))
        data = json.loads(path.read_text())
        data["payload"] = {"changed": True}
        path.write_text(json.dumps(data))
        self.assertEqual(self.names(), [path.name])

    def test_absent_records_and_folders_outside_git_are_empty(self):
        for repo in (self.new_repo("empty"), self.tmp):
            loaded = self.load(repo)
            self.assertEqual((loaded.groups, loaded.flows, loaded.unreadable), ([], [], []))
        self.assertEqual(self.load(self.tmp / "missing").unreadable[0][0], ".")

    def test_unsafe_directories(self):
        self.flow("legacy", "old")
        for path in (self.state, self.state / "groups", self.state / "commands", self.repo / ".git/t3-flow-v1",
                     self.state / "receipts"):
            with self.subTest(directory=path.name):
                path.chmod(0o755)
                result = records.idle(self.load(), self.gid, "D", 1)
                path.chmod(0o700)
                self.assertFalse(result["settle"])
                self.assertIn(("unreadable", path.name), [(w["kind"], w["id"]) for w in result["openWork"]])

    def test_receipts_are_checked_for_scope(self):
        receipts = self.state / "receipts"
        ack = {"version": 1, "groupId": self.gid, "taskId": "t1", "receiptId": "r1"}
        path = receipts / f"wake-ack-{self.gid}-r1.json"
        group_store.atomic_write_json(path, ack)
        self.assertTrue(records.idle(self.load(), self.gid, "D", 1)["settle"])
        for change in ({"groupId": "g-other"}, {"receiptId": "r2"}):
            group_store.atomic_write_json(path, {**ack, **change})
            self.assertFalse(records.idle(self.load(), self.gid, "D", 1)["settle"])
        # A receipt of another group says nothing about this one.
        path.rename(receipts / "wake-ack-g-other-r1.json")
        self.assertTrue(records.idle(self.load(), self.gid, "D", 1)["settle"])

    def test_roles_environments_and_orphans(self):
        self.task("t1", "W", environmentId="env-2", remoteThreadId="W", transportMode="remote-legacy")
        self.task("t2", None, transportMode="local-v2")
        self.flow_v2("t2", thread="X", run="r1", worker="/wt")
        self.flow_v2("gone", gid="g-000000000000", thread="Y")
        self.flow("old-lead", "v1", thread="Z")
        with self.edit() as group:
            group["historicalExcludedWorkers"] = ["H"]
            group["retiredDispatchers"] = ["D0"]
            group["previousLeads"] = [{"threadId": "L0"}]
        index = self.load().index
        labels = {key: index.label(key) for key in index.roles}
        self.assertEqual(labels, {
            ("local", "L"): "coordinator", ("local", "L0"): "former_coordinator", ("local", "D"): "dispatcher",
            ("local", "D0"): "retired_dispatcher", ("env-2", "W"): "worker", ("local", "X"): "worker",
            ("local", "Y"): "worker", ("local", "Z"): "worker", ("local", "H"): "worker",
            ("local", "old-lead"): "coordinator"})
        self.assertEqual(index.kinds(("local", "Y")) | index.kinds(("local", "Z")), {records.ORPHAN})

    def test_own_environment_means_local(self):
        repo = self.new_repo("named")
        gid = self.new_group(repo, environment="env-own")
        self.task(repo=repo, environmentId="env-own")
        self.assertIn(("local", "W"), self.load(repo).index.roles)
        result = self.cli("place", "--thread", "W", "--group", gid, "--environment", "env-own", cwd=repo)
        self.assertNotIn("environmentId", result["calls"][0]["args"])

    def test_conflict_needs_a_coordinator_and_a_bound_background_role(self):
        self.task("t1", "L0")
        self.flow("someone", "v1", thread="L")
        with self.edit() as group:
            group["previousLeads"] = [{"threadId": "L0"}]
        index = self.load().index
        self.assertTrue(index.conflicting(("local", "L0")))
        self.assertIsNone(index.label(("local", "L0")))
        self.assertFalse(index.conflicting(("local", "L")))

    def test_commands_write_nothing_and_ignore_held_locks(self):
        self.cleaned_task()
        self.flow("legacy", "old", thread="V")
        common = self.repo / ".git"

        def snapshot():
            return {str(p.relative_to(common)): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "dir"
                    for p in sorted(common.rglob("*"))}

        before = snapshot()
        thread = self.save({"thread": read()})
        rows = self.listing(row("W", BG, settled=True), row("D"), row("L"))
        with contextlib.ExitStack() as stack:
            for path in common.rglob("*.lock"):
                handle = stack.enter_context(open(path))
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(self.cli("idle", "--group", self.gid, "--dispatcher", "D", "--epoch", 1)["settle"])
            self.assertEqual(actions(self.cli("place", "--thread", "D", "--group", self.gid, "--listing", rows)), ["group"])
            self.assertEqual(actions(self.cli("pin", "--thread", "L", "--group", self.gid, "--listing", rows)), ["pin"])
            self.assertEqual(actions(self.cli("archive-worker", "--group", self.gid, "--task", "t1", "--thread", "W",
                                              "--read", thread, "--listing", rows)), ["archive"])
            plan = self.cli("tidy", "--inventory", self.inventory(self.repo), "--threads", rows)
            self.assertEqual(plan["counts"], {"pin": 1, "move": 1, "archive": 1})
        self.assertEqual(snapshot(), before)


class IdleTest(RepositoryCase):
    def kinds(self, **expected):
        result = records.idle(self.load(), self.gid, "D", 1)
        self.assertEqual(result["settle"], not result["reasons"])
        self.assertEqual(bool(result["calls"]), result["settle"])
        return {work["kind"] for work in result["openWork"]}

    def test_each_kind_of_open_work(self):
        self.assertEqual(self.kinds(), set())
        for expected, fields in (
                ("task", {}), ("remote_recheck", {"status": "completed", "awaitingRemoteRecheck": True}),
                ("continuation_check", {"status": "closed", "pendingContinuationCheck": {"state": "terminal_error"}}),
                ("cleanup", {"status": "completed", "cleanupIntent": {"settled": False}})):
            with self.subTest(expected):
                self.task(**fields)
                self.assertEqual(self.kinds(), {expected})
        self.task(status="completed")
        self.assertEqual(self.kinds(), set())
        self.submit("cmd-1", "task.steer", taskId="t1", summary="go")
        self.assertIn("command", self.kinds())

    def test_claimed_command_with_an_unacknowledged_wake_does_not_block(self):
        self.submit("cmd-1", "stage.advance", taskId="t1", stage=2)
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread="D", epoch=1)
        group_commands.complete(self.repo, group_id=self.gid, command_id="cmd-1", dispatcher_thread="D", epoch=1)
        self.assertEqual(self.kinds(), set())

    def test_acknowledged_refresh_and_open_decision(self):
        with self.edit() as group:
            item = group_store.enqueue_refresh_outbox(group)
            item["acked"] = True
        self.assertEqual(self.kinds(), {"refresh"})
        with self.edit() as group:
            group["outbox"][-1]["state"] = "claimed"
            group["decisions"]["q1"] = {"decisionId": "q1", "status": "open"}
        self.assertEqual(self.kinds(), {"decision"})

    def test_identity_and_drift(self):
        loaded = self.load()
        self.assertEqual(records.idle(loaded, self.gid, "D9", 1)["reasons"], ["not_active_dispatcher"])
        self.assertEqual(records.idle(loaded, self.gid, "D", 2)["reasons"], ["stale_epoch"])
        self.assertEqual(records.idle(loaded, "g-none", "D", 1)["reasons"], ["unknown_group"])
        with self.edit() as group:
            group["outbox"][0]["acked"] = False
        result = records.idle(self.load(), self.gid, "D", 1)
        self.assertEqual([w["id"] for w in result["openWork"]], ["unacked_outbox_lead"])
        self.task()
        groups.close_group(self.repo, group_id=self.gid, lead_thread="L", force=True, reason="test")
        self.assertIn("group_closed", records.idle(self.load(), self.gid, "D", 1)["reasons"])


class ObservationsTest(unittest.TestCase):
    def envelope(self, data):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        return observations.make_envelope(raw, "local", "p1")[0]

    def page(self, *rows, cursor=None, total=2, **fields):
        return {"projectId": "p1", "currentThreadId": "x", "threads": list(rows), "nextCursor": cursor,
                "total": total, **fields}

    def test_cli_arrays_are_complete(self):
        out = self.envelope([{**row("a"), "createdBy": "user"}])
        self.assertTrue(out["complete"])
        self.assertEqual(set(out["threads"][0]), set(observations.ROW_FIELDS))
        self.assertTrue(self.envelope([])["complete"])
        self.assertFalse(self.envelope([row("a", projectId="p2")])["complete"])

    def test_pages_must_cover_the_reported_total(self):
        a, b = row("a"), row("b")
        for name, data, complete in (
                ("one page", self.page(a, b), True),
                ("two pages", [self.page(a, cursor="1"), self.page(b)], True),
                ("empty", self.page(total=0), True),
                ("last cursor", self.page(a, b, cursor="1"), False),
                ("cursor missing", {k: v for k, v in self.page(a, b).items() if k != "nextCursor"}, False),
                ("lost page", [self.page(b)], False), ("repeated thread", [self.page(a, cursor="1"), self.page(a)], False),
                ("totals differ", [self.page(a, cursor="1", total=3), self.page(b)], False),
                ("no total", self.page(a, b, total=None), False),
                ("boolean total", self.page(a, total=True), False),
                ("other project", self.page(total=0, projectId="p2"), False)):
            with self.subTest(name):
                self.assertIs(self.envelope(data)["complete"], complete)

    def test_unusable_input_gives_an_empty_incomplete_envelope(self):
        for data in (b"", b"{", b"null", b"[1]", b"[" * 100000, {"threads": 1}, [{"title": "no ID"}],
                     [row("a"), self.page()], [row("a", settled="yes")], [{**row("a"), "group": {"name": "x"}}]):
            out, error = observations.make_envelope(
                data if isinstance(data, bytes) else json.dumps(data).encode(), "local", "p1")
            with self.subTest(data=str(data)[:40]):
                self.assertEqual((out["complete"], out["threads"]), (False, []))
                self.assertTrue(error)

    def listings(self, *sources, environment="local"):
        out = observations.Listings()
        with tempfile.TemporaryDirectory() as tmp:
            for i, data in enumerate(sources):
                path = Path(tmp) / f"{i}.json"
                path.write_text(data if isinstance(data, str) else json.dumps(data))
                out.add(str(path), environment)
            out.add(str(Path(tmp) / "missing.json"), environment)
        return out

    def test_listing_forms_merge_and_conflict(self):
        envelope = {"version": 1, "environmentId": "env-2", "projectId": "p1", "complete": True, "threads": [row("a")]}
        found = self.listings([row("a"), row("b")], self.page(row("a", title="renamed")), envelope, "{bad")
        self.assertEqual(sorted(found.rows), [("env-2", "a"), ("local", "a"), ("local", "b")])
        self.assertIsNone(found.lookup(("local", "a"))[1])
        self.assertEqual(found.complete, {("env-2", "p1")})
        self.assertEqual(found.lookup(("local", "c")), (None, "thread_not_listed"))
        self.assertEqual(self.listings("{bad").lookup(("local", "a")), (None, "listing_unavailable"))
        for change in ({"group": "G"}, {"pinned": True}, {"status": "running"}, {"projectId": "p2"},
                       {"pendingBackgroundTasks": [{}]}):
            with self.subTest(change=change):
                found = self.listings([row("a")], [row("a", **change)])
                self.assertEqual(found.lookup(("local", "a")), (None, "listing_conflict"))

    def test_an_envelope_cannot_claim_more_than_its_rows_show(self):
        data = {"version": 1, "environmentId": "local", "projectId": "p1", "complete": True,
                "threads": [row("a", projectId="p2")]}
        self.assertEqual(self.listings(data).complete, set())

    def test_coverage_is_computed(self):
        def inventory(environment="local", projects=("p1",), complete=True, **fields):
            return {"environmentId": environment, "complete": complete,
                    "projects": [{"id": p, "workspaceRoot": "/r/" + p} for p in projects], **fields}

        listings = observations.Listings()
        listings.complete = {("local", "p1"), ("env-2", "q1")}
        local = inventory(linkedEnvironments=["env-2"])
        for name, inventories, missing in (
                ("complete", [local, inventory("env-2", ("q1",))], []),
                ("no inventory", [], [("local", None)]),
                ("linked environment missing", [local], [("env-2", None)]),
                ("links unknown", [inventory()], [("local", None)]),
                ("two local files", [local, local, inventory("env-2", ("q1",))], [("local", None)]),
                ("inventory incomplete", [local, inventory("env-2", ("q1",), complete=False)], [("env-2", None)]),
                ("projects missing", [inventory(projects=("p1", "p2"), linkedEnvironments=["env-2"]),
                                      inventory("env-2", ("q1", "q2"))], [("local", "p2"), ("env-2", "q2")])):
            with self.subTest(name):
                found = observations.coverage(inventories, listings)
                self.assertEqual([(m["environmentId"], m["projectId"]) for m in found["missing"]], missing)
                self.assertIs(found["complete"], not missing)


class DepartureTest(RepositoryCase):
    def setUp(self):
        super().setUp()
        self.task()

    def context(self, *rows, **options):
        listings = observations.Listings()
        listings.add(self.listing(*rows), "local")
        own = self.load()
        return placement.Context(own, options.pop("others", []), listings, options.pop("confirmation", None))

    def place(self, *rows, thread="W", launched_by=None, **options):
        return placement.place(self.context(*rows, **options), ("local", thread), self.gid, launched_by)

    def test_background_and_loose_threads(self):
        self.assertEqual(self.place(row("W", BG))["reasons"], ["already_placed"])
        self.assertEqual(actions(self.place(row("W"))), ["group"])
        self.assertEqual(actions(placement.pin(self.context(row("L", BG)), "L", self.gid)), ["ungroup", "pin"])
        self.assertEqual(placement.pin(self.context(row("L", pinned=True)), "L")["reasons"], ["already_placed"])

    def test_a_worker_leaves_only_when_a_member_stays(self):
        for name, members, allowed in (
                ("alone", [], False), ("Coordinator", [row("L", "G")], True), ("unrecorded", [row("u", "G")], True),
                ("Dispatcher", [row("D", "G")], False), ("elsewhere", [row("u", "H")], False),
                ("conflicting row", [row("u", "G"), row("u")], False)):
            with self.subTest(name):
                result = self.place(row("W", "G"), *members)
                self.assertEqual(actions(result), ["ungroup", "group"] if allowed else [])
                self.assertEqual(result["reasons"], [] if allowed else ["cannot_leave_group"])

    def test_the_launcher_counts_only_in_the_same_group(self):
        self.assertEqual(actions(self.place(row("W", "G"), row("D", "G"), launched_by="D")), ["ungroup", "group"])
        self.assertEqual(actions(self.place(row("W", "G"), row("D", "H"), launched_by="D")), [])
        self.assertEqual(actions(self.place(row("W", "G"), launched_by="W")), [])

    def test_members_recorded_in_another_repository(self):
        other = self.new_repo("other")
        self.new_group(other, lead="L2", dispatcher="D2")
        rows = [row("W", "G"), row("D2", "G")]
        self.assertEqual(actions(self.place(*rows)), ["ungroup", "group"])
        self.assertEqual(actions(self.place(*rows, others=[self.load(other)])), [])

    def test_a_coordinator_never_leaves_without_confirmation(self):
        result = placement.pin(self.context(row("L", "G"), row("u", "G")), "L", self.gid)
        self.assertEqual((actions(result), result["reasons"]), (["pin"], ["cannot_leave_group"]))

    def test_former_leads_only_leave_the_background_group(self):
        with self.edit() as group:
            group["previousLeads"] = [{"threadId": "L0"}]
        for group_id, expected in ((BG, ["ungroup"]), ("G", []), (None, [])):
            for scope in (self.gid, None):
                result = placement.pin(self.context(row("L0", group_id)), "L0", scope)
                self.assertEqual((actions(result), result["reasons"]), (expected, ["not_active_lead"]))

    def test_roles(self):
        self.assertEqual(self.place(row("u"), thread="u")["reasons"], ["not_recorded"])
        self.assertIn("recorded_coordinator", self.place(row("L"), thread="L")["reasons"])
        self.assertIn("recorded_background_role", placement.pin(self.context(row("W")), "W")["reasons"])
        self.assertEqual(actions(placement.pin(self.context(row("u", BG)), "u")), ["ungroup", "pin"])
        self.flow("legacy", "v1", thread="V")
        self.assertEqual(placement.pin(self.context(row("V")), "V")["reasons"], ["recorded_background_role"])
        self.assertEqual(actions(placement.place(self.context(row("V")), ("local", "V"))), ["group"])

    def test_missing_evidence(self):
        for rows, reason in (([row("x")], "thread_not_listed"), ([row("W"), row("W", BG)], "listing_conflict")):
            self.assertEqual(self.place(*rows), {"calls": [], "reasons": [reason]})
        own = self.load()
        empty = placement.Context(own, [], observations.Listings())
        self.assertEqual(actions(placement.place(empty, ("local", "W"), self.gid)), ["group"])
        self.assertEqual(actions(placement.pin(empty, "L", self.gid)), ["pin"])
        own.unreadable.append(("x.json", "broken"))
        self.assertEqual(placement.place(empty, ("local", "W"), self.gid)["calls"], [])

    def test_confirmation(self):
        rows = [row("W", "G"), row("D", "G"), row("L", "G")]

        def plan(*members, group="G", environment="local"):
            return placement.parse_plan({"version": 1, "items": [], "confirm": [
                {"groupId": group, "environmentId": environment, "items": [],
                 "members": [{"threadId": m} for m in members]}]})

        def inventories(*projects):
            return [{"environmentId": "local", "complete": True, "linkedEnvironments": [],
                     "projects": [{"id": p} for p in projects]}]

        good = plan("W", "D", "L")
        for name, agreed, projects, members, allowed in (
                ("valid", good, ("p1",), rows, True), ("a member left", good, ("p1",), rows[:2], True),
                ("unlisted member", plan("W", "D"), ("p1",), rows, False),
                ("unrelated member", plan("W", "D", "L", "u"), ("p1",), [*rows, row("u", "G")], False),
                ("subagent", good, ("p1",), [*rows[:2], row("L", "G", relationshipToParent="subagent")], False),
                ("project not covered", good, ("p1", "p2"), rows, False),
                ("other environment", plan("W", "D", "L", environment="env-2"), ("p1",), rows, False),
                ("other group", plan("W", "D", "L", group="H"), ("p1",), rows, False), ("no plan", None, ("p1",), rows, False)):
            with self.subTest(name):
                confirmation = placement.Confirmation("G", agreed, inventories(*projects))
                result = self.place(*members, confirmation=confirmation)
                self.assertEqual(actions(result), ["ungroup", "group"] if allowed else [])
                self.assertEqual("confirmation_invalid" in result["reasons"], not allowed)
                result = placement.pin(self.context(*members, confirmation=confirmation), "L", self.gid)
                self.assertEqual("ungroup" in actions(result), allowed and len(members) == 3)

    def test_plans_with_a_wrong_shape_are_refused(self):
        for data in (None, [], {"version": 2, "items": [], "confirm": []}, {"version": 1, "items": [{}], "confirm": []},
                     {"version": 1, "items": [], "confirm": [{"groupId": "G", "environmentId": "local"}]}):
            with self.assertRaises(ValueError):
                placement.parse_plan(data)

    def test_usage_errors(self):
        for args in (("place",), ("place", "--thread", " "), ("pin", "--thread", "L", "--confirm-group", "G"),
                     ("tidy", "--inventory", "x"), ("tidy", "--inventory", "x", "--threads", "y", "--limit", "0"),
                     ("tidy", "--inventory", "x", "--threads", "y", "--done", "missing")):
            with self.subTest(args=args):
                self.assertTrue(self.cli(*args, code=2))


class ArchiveTest(RepositoryCase):
    def test_confirmed_cleanup_is_archived_once(self):
        self.cleaned_task()
        self.assertEqual(self.check(), {"calls": [layout.organize("archive", "W")], "reasons": []})
        for state, expected in (
                ({}, ["already_archived"]), ({"runCount": 3}, ["already_archived", "newer_run"]),
                ({"latestRunId": "run:thread:W:ordinal:3"}, ["already_archived", "newer_run"])):
            result = self.check(thread=read(archived=True, **state), rows=[])
            self.assertEqual(result, {"calls": [], "reasons": [*expected, "thread_not_listed"]})
        note = self.cli("archive-worker", "--group", self.gid, "--task", "t1", "--thread", "W", "--read",
                        self.save({"thread": read(archived=True, runCount=3)}), "--listing", self.listing())["note"]
        self.assertIn("queued message", note)

    def test_records_of_the_real_cleanup_commands(self):
        self.task(worktreePath="/tmp/wt-w", status="completed")
        self.submit("clean", "task.settle", taskId="t1", workerThreadId="W", payload={"worktreePath": "/tmp/wt-w"})
        fence = {"group_id": self.gid, "dispatcher_thread": "D", "epoch": 1}
        scope = {**fence, "command_id": "clean", "task_id": "t1"}
        group_commands.claim(self.repo, **fence, command_id="clean")
        group_commands.freeze_cleanup_intent(self.repo, **scope, worker_thread="W", expected_worktree="/tmp/wt-w")
        self.assertIn("cleanup_unconfirmed", self.check()["reasons"])
        group_commands.bind_cleanup_run(self.repo, **scope, cleanup_run_id=RUN)
        group_commands.write_cleanup_receipt(
            self.repo, group_id=self.gid, command_id="clean", worker_thread="W", receipt_data={
                "worktreePath": "/tmp/wt-w", "gitStatusClean": True, "removedWorktrees": [], "deletedBranches": [],
                "diskFreeSummary": "1Gi free", "taskId": "t1"})
        for confirm, expected in ((False, []), (True, ["archive"])):
            group_commands.settle_cleanup(self.repo, **scope, run_id=RUN, run_status="completed", run_idle=True,
                                          confirm_organized=confirm)
            self.assertEqual(actions(self.check()), expected)
        self.assertEqual({w["kind"] for w in records.idle(self.load(), self.gid, "D", 1)["openWork"]}, {"command"})
        group_commands.complete(self.repo, **fence, command_id="clean")
        self.assertEqual(actions(self.check()), ["archive"])
        self.assertTrue(records.idle(self.load(), self.gid, "D", 1)["settle"])

    def test_host_state(self):
        self.cleaned_task()
        for change, reason in (
                ({"settled": False}, "not_settled"), ({"status": "running"}, "busy"), ({"activeRunId": "r"}, "busy"),
                ({"pendingRequestCount": 1}, "busy"), ({"latestRunId": "other"}, "newer_run"),
                ({"worktreePath": "/tmp/else"}, "worktree_mismatch"), ({"worktreePath": None}, "worktree_mismatch"),
                ({"threadId": "X"}, "thread_mismatch")):
            with self.subTest(change=change):
                self.assertEqual(self.check(thread=read(**change))["reasons"], [reason])
        for name in read():
            with self.subTest(missing=name):
                state = {k: v for k, v in read().items() if k != name}
                self.assertEqual(self.check(thread=state)["reasons"], ["incomplete_evidence"])
        for change, reason in (({"waitingForInput": True}, "busy"), ({"pendingBackgroundTasks": [{}]}, "busy"),
                               ({"waitingForInput": None}, "incomplete_evidence"),
                               ({"group": "G"}, "in_other_group")):
            with self.subTest(row=change):
                self.assertEqual(self.check(rows=[row("W", **{"settled": True, **change})])["reasons"], [reason])

    def test_records(self):
        for options, reason in (
                ({"status": "completed"}, "task_open"), ({"awaitingRemoteRecheck": True}, "task_open"),
                ({"intent": {"settled": False}}, "cleanup_unconfirmed"),
                ({"environmentId": "env-2"}, "binding_mismatch"), ({"workerThreadId": "W2"}, "binding_mismatch"),
                ({"intent": {"taskId": "t9"}}, "binding_mismatch")):
            with self.subTest(options=options):
                if "workerThreadId" in options:
                    self.cleaned_task()
                    with self.edit() as group:
                        group["tasks"]["t1"].update(options)
                else:
                    self.cleaned_task(**json.loads(json.dumps(options)))
                result = self.check()
                self.assertEqual(result["calls"], [])
                self.assertIn(reason, result["reasons"])
        self.cleaned_task()
        self.task("t2")
        self.assertIn("task_open", self.check()["reasons"])

    def test_pending_convergence_wins_over_an_old_confirmation(self):
        self.cleaned_task(transportMode="local-v2")
        self.flow_v2("t1", thread="W", run="r1", worker="/tmp/wt-w", event="task.completed")
        self.assertEqual(self.check()["reasons"], [])
        self.flow_v2("t1", pendingGroupConvergence={"convergenceId": "c"})
        self.assertEqual(self.check()["reasons"], ["task_open"])

    def test_commands_decisions_roles_and_orphans(self):
        self.cleaned_task()
        self.submit("cmd-1", "task.settle", taskId="t2", workerThreadId="W",
                    payload={"worktreePath": "/tmp/other", "environmentId": "env-2"})
        self.assertEqual(self.check()["reasons"], [])  # The same thread ID in another environment.
        self.submit("c-t1", "task.settle", taskId="t1", payload={"worktreePath": "/tmp/wt-w"})
        self.assertEqual(self.check()["reasons"], [])  # The task's own cleanup command.
        self.submit("cmd-2", "task.settle", taskId="t3", workerThreadId="W", payload={"worktreePath": "/tmp/other"})
        self.assertEqual(self.check()["reasons"], ["open_command"])
        with self.edit() as group:
            group["commands"]["cmd-2"]["status"] = "completed"
            group["decisions"]["q"] = {"status": "open", "commandId": "c-t1"}
        self.assertEqual(self.check()["reasons"], ["open_decision"])
        with self.edit() as group:
            group["decisions"]["q"]["status"] = "resolved"
            group["retiredDispatchers"] = ["W"]
        self.flow("legacy", "v1", thread="W")
        self.assertEqual(self.check()["reasons"], ["role_conflict", "orphan_record"])

    def test_other_repositories(self):
        self.cleaned_task()
        other = self.new_repo("other")
        self.new_group(other, lead="L2", dispatcher="D2")
        self.assertEqual(self.check(others=[other])["reasons"], [])
        self.task(repo=other, environmentId="env-2", transportMode="remote-legacy")
        self.assertEqual(self.check(others=[other])["reasons"], [])
        self.task(repo=other)
        self.assertEqual(self.check(others=[other])["reasons"], ["foreign_reference"])
        next((other / ".git" / group_store.GROUPS_DIR_NAME / "groups").glob("*.json")).write_text("{")
        self.assertEqual(self.check(others=[other])["reasons"], [])
        (self.state / "groups" / "bad.json").write_text("{")
        self.assertIn("records_unreadable", self.check()["reasons"])

    def test_archive_check(self):
        before, after = read(), read(archived=True)
        for change, expected in (({}, []), ({"runCount": 3}, ["new_run"]), ({"latestRunId": "r"}, ["new_run"]),
                                 ({"activeRunId": "r"}, ["new_run"]), ({"pendingRequestCount": 1}, ["new_run"]),
                                 ({"archived": False}, ["not_archived"]), ({"threadId": "X"}, ["thread_mismatch"]),
                                 ({"runCount": None}, ["incomplete_evidence"])):
            with self.subTest(change=change):
                result = archive.archive_check("W", "env-2", before, {**after, **change})
                self.assertEqual(result["reasons"], expected)
                self.assertEqual(result["calls"], [layout.organize("unarchive", "W", "env-2")] * (expected == ["new_run"]))
        self.assertEqual(archive.archive_check("W", "local", after, {**after, "runCount": 9})["calls"], [])


class TidyTest(RepositoryCase):
    def test_an_inherited_group_keeps_its_coordinator_until_confirmation(self):
        self.task()
        rows = [row("L", "G"), row("D", "G"), row("W", "G")]
        plan = self.plan(*rows)
        self.assertEqual(self.show(plan), [("move", "D"), ("move", "W")])
        self.assertEqual(plan["leaves"][0]["threads"], ["D", "W"])
        (entry,) = plan["confirm"]
        self.assertEqual([(m["threadId"], m["role"]) for m in entry["members"]],
                         [("D", "dispatcher"), ("L", "coordinator"), ("W", "worker")])
        self.assertEqual(self.show(entry), [("pin", "L")])
        self.assertEqual(plan, self.plan(*rows))
        after = self.plan(row("L", "G"), row("D", BG), row("W", BG), done=[plan])
        self.assertEqual((after["items"], after["confirm"]), ([], []))

    def test_a_cleaned_worker_moves_after_confirmation_and_is_archived_by_the_next_plan(self):
        self.cleaned_task()
        first = self.plan(row("W", "G", settled=True), row("L", pinned=True))
        self.assertEqual((first["items"], self.show(first["confirm"][0])), ([], [("move", "W")]))
        self.assertEqual(first["counts"], {"pin": 0, "move": 1, "archive": 1})
        # When the move failed, this run has no work left for the Worker.
        failed = self.plan(row("W", "G", settled=True), row("L", pinned=True), done=[first])
        self.assertEqual((failed["confirm"], failed["counts"]), ([], {"pin": 0, "move": 0, "archive": 0}))
        listing, inventory = self.listing(row("W", "G", settled=True)), self.inventory(self.repo)
        item = first["confirm"][0]["items"][0]
        self.assertEqual(self.cli(*item["args"], "--listing", listing)["calls"], [])
        self.assertEqual(actions(self.cli(*item["args"], "--listing", listing, "--confirm-group", "G", "--plan",
                                          self.save(first), "--inventory", inventory)), ["ungroup", "group"])
        second = self.plan(row("W", BG, settled=True), done=[first])
        self.assertEqual(self.show(second), [("archive", "W")])
        self.assertEqual(second["items"][0]["args"][:7],
                         ["archive-worker", "--group", self.gid, "--task", "t1", "--thread", "W"])
        self.assertEqual(self.plan(row("W", BG, settled=True), done=[first, second])["items"], [])

    def test_archives_wait_for_moves(self):
        self.cleaned_task()
        plan = self.plan(row("W", BG, settled=True), row("D"))
        self.assertEqual((self.show(plan), plan["counts"]), ([("move", "D")], {"pin": 0, "move": 1, "archive": 1}))

    def test_groups_that_cannot_be_confirmed(self):
        plan = self.plan(row("L", "G"), row("u", "G"))
        self.assertEqual((self.show(plan), plan["confirm"]), ([("pin", "L")], []))
        self.assertEqual(plan["skipped"][0]["reasons"], ["cannot_leave_group", "unrelated_member"])
        plan = self.plan(row("D", "G"), inventory=self.inventory(self.repo, linked=["env-2"]))
        self.assertEqual((plan["items"], plan["confirm"]), ([], []))
        self.assertEqual(plan["skipped"][0]["reasons"], ["cannot_leave_group", "incomplete_coverage"])

    def test_reports_without_calls(self):
        self.task("t1", "W", status="settled")
        self.task("t2", "S")
        plan = self.plan(row("L", settled=True), row("W", BG), row("S", relationshipToParent="subagent"),
                         row("u", BG), row("v"), row("child", relationshipToParent="subagent"))
        self.assertEqual(plan["items"], [])
        self.assertEqual({s["threadId"]: s["reasons"] for s in plan["skipped"]}, {
            "L": ["settled_by_user"], "W": ["cleanup_unconfirmed"], "S": ["subagent"],
            "u": ["unrecorded_in_background"]})

    def test_damage_stops_one_repository_only(self):
        other = self.new_repo("other")
        self.new_group(other, lead="L2", dispatcher="D2")
        (self.state / "groups" / "bad.json").write_text("{")
        plan = self.plan(row("D"), row("D2"), repos=[self.repo, other, self.tmp, self.tmp / "gone"])
        self.assertEqual(self.show(plan), [("move", "D2")])
        self.assertEqual(plan["skipped"][0]["reasons"], ["records_unreadable"])
        self.assertEqual(plan["unreadable"], [{"cwd": str(self.repo), "file": "bad.json"},
                                              {"cwd": str(self.tmp / "gone"), "file": "."}])

    def test_limit_never_splits_a_confirmed_group(self):
        self.task()
        rows = [row("L"), row("D", "G"), row("W", "G")]
        plan = self.plan(*rows, limit=2)
        self.assertEqual((self.show(plan), plan["confirm"], plan["remaining"]), ([("pin", "L")], [], 2))
        plan = self.plan(*rows, limit=1, done=[plan])
        self.assertEqual((len(plan["confirm"][0]["items"]), plan["remaining"]), (2, 0))

    def test_legacy_and_former_coordinators_only_leave_the_background_group(self):
        self.flow("legacy", "v1", thread="V")
        with self.edit() as group:
            group["previousLeads"] = [{"threadId": "L0"}]
        plan = self.plan(row("legacy", BG), row("L0", BG), row("V", settled=True))
        self.assertEqual([i["args"] for i in plan["items"]],
                         [["pin", "--thread", "L0", "--group", self.gid], ["pin", "--thread", "legacy"]])
        self.assertEqual(self.plan(row("legacy", "G"), row("L0"))["items"], [])


AT, NEWER = "2026-01-02T03:04:05.000Z", "run:thread:W:ordinal:3"


def full(thread, group=None, *, settled=True, **fields):
    """A complete raw row, as the CLI gives it."""
    base = {"threadId": thread, "projectId": "p1", "title": thread, "status": "completed", "settled": settled,
            "settledAt": AT if settled else None, "snoozed": False, "snoozedUntil": None, "pinned": False,
            "waitingForInput": False, "blockedOnThreadWait": False, "pendingBackgroundTasks": [],
            "interactionMode": "default", "latestRunId": RUN, "parentThreadId": None, "relationshipToParent": None,
            **({"group": {"id": group, "name": group}} if group else {})}
    return {**base, **fields}


def compact(raw):
    """The same row as T3 Code 0.1.18 sends it to a caller inside a thread."""
    default, dropped = full("x"), ("settled", "projectId", "latestRunId")
    kept = ("threadId", "title", "status", "settledAt", "snoozedUntil")
    return {name: value for name, value in raw.items()
            if name in kept or name not in dropped and (name not in default or value != default[name])}


class HostFormCase(RepositoryCase):
    """Decisions from raw host rows, through the envelope as the commands read it."""

    def enveloped(self, *rows, project="p1"):
        page = {"projectId": project, "threads": list(rows), "total": len(rows), "nextCursor": None}
        return observations.make_envelope(json.dumps(page), "local", project)[0]

    def listings(self, *files):
        found = observations.Listings()
        for data in files:
            found.add(self.save(data), "local")
        return found

    def context(self, *files, confirmation=None):
        return placement.Context(self.load(), [], self.listings(*files), confirmation)

    def place(self, *files, **options):
        return placement.place(self.context(*files, **options), ("local", "W"), self.gid)

    def pin(self, *files, **options):
        return placement.pin(self.context(*files, **options), "L", self.gid)

    def archived(self, *files, **state):
        return archive.archive_worker(self.load(), [], group_id=self.gid, task_id="t1", thread="W", read=read(**state),
                                      listing_paths=[self.save(data) for data in files])

    def tidied(self, *envelopes, projects=("p1",)):
        inventory = [{"environmentId": "local", "complete": True, "linkedEnvironments": [],
                      "projects": [{"id": name, "workspaceRoot": str(self.repo)} for name in projects]}]
        listings = observations.Listings()
        for data in envelopes:
            listings.add_envelope(self.save(data))
        return tidy.Planner([self.load()], listings, observations.coverage(inventory, listings)).plan()

    def planned(self, plan):
        return {*self.show(plan), *(pair for entry in plan["confirm"] for pair in self.show(entry))}

    def skipped(self, plan):
        return {entry["threadId"]: entry["reasons"] for entry in plan["skipped"]}


class HostFormsTest(HostFormCase):
    def test_a_compact_plan_has_nothing_that_newer_work_could_forbid(self):
        self.cleaned_task()
        lead = full("L", settled=False, pinned=True)
        for name, rows in {
            "settled in the background": [full("W", BG), lead],
            "settled beside a staying member": [full("W", "G"), full("L", "G", settled=False)],
            "settled and to be confirmed": [full("W", "G"), lead],
            "unsettled": [full("W", settled=False), lead],
            "unsettled in a manual group": [full("W", "G", settled=False), lead],
        }.items():
            for deferred in (False, True):
                with self.subTest(name, deferred=deferred):
                    if deferred:
                        self.defer()
                    newer = self.tidied(self.enveloped({**rows[0], "latestRunId": NEWER}, rows[1]))
                    plan = self.tidied(self.enveloped(*map(compact, rows)))
                    self.assertTrue(plan["coverage"]["complete"])
                    self.assertLessEqual(self.planned(plan), self.planned(newer))
                    self.assertEqual(plan["counts"]["archive"], 0)
                    self.assertEqual(self.skipped(plan)["W"][-1], "latest_run_unproven")
                    self.assertEqual("archive_deferred" in self.skipped(plan)["W"], deferred)
                    self.undefer()

    def defer(self):
        self.submit("c-t1", "task.settle", taskId="t1", workerThreadId="W",
                    payload={"worktreePath": "/tmp/wt-w", "archiveBy": "lead"})

    def undefer(self):
        with self.edit() as group:
            group["commands"].pop("c-t1", None)

    def test_a_full_row_still_plans_the_archive(self):
        self.cleaned_task()
        self.assertEqual(self.show(self.tidied(self.enveloped(full("W", BG)))), [("archive", "W")])
        self.assertEqual(self.tidied(self.enveloped(full("W", "G")))["counts"], {"pin": 0, "move": 1, "archive": 1})

    def test_a_settled_worker_alone_in_a_manual_group_stays_there(self):
        self.cleaned_task()
        shown = self.enveloped(compact(full("W", "G")))
        plan = self.tidied(shown)
        self.assertEqual((plan["items"], plan["confirm"]), ([], []))
        self.assertEqual(plan["counts"], {"pin": 0, "move": 0, "archive": 0})
        self.assertEqual(self.skipped(plan), {"W": ["in_other_group", "latest_run_unproven"]})
        self.assertEqual(self.place(shown), {"calls": [], "reasons": ["cannot_leave_group"]})
        self.assertEqual(self.archived(shown), {"calls": [], "reasons": ["in_other_group"]})
        # Outside another group the fresh read alone proves the archive.
        self.assertEqual(actions(self.archived(self.enveloped(compact(full("W", BG))))), ["archive"])

    def test_a_shown_archive_gets_no_call(self):
        self.cleaned_task()
        gone = {"calls": [], "reasons": ["already_archived"]}
        for form in (dict, compact):
            for change in ({"archivedAt": AT}, {"archived": True}):
                for group in (None, "G"):
                    with self.subTest(form=form.__name__, change=change, group=group):
                        shown = self.enveloped(*(form({**full(name, group), **change}) for name in "WL"))
                        self.assertEqual((self.place(shown), self.pin(shown)), (gone, gone))
                        self.assertEqual(self.archived(shown), {"calls": [], "reasons": [
                            "already_archived", *(["in_other_group"] if group else [])]})
                        plan = self.tidied(shown)
                        self.assertEqual((plan["items"], plan["confirm"], plan["skipped"]), ([], [], []))

    def test_an_archived_thread_is_no_member_of_its_group(self):
        self.task()
        lead = {**full("L", "G", settled=False), "archivedAt": AT}
        shown = self.enveloped(full("W", "G", settled=False), lead)
        self.assertEqual(self.place(shown)["reasons"], ["cannot_leave_group"])
        (entry,) = self.tidied(shown)["confirm"]
        self.assertEqual([member["threadId"] for member in entry["members"]], ["W"])

    def test_an_older_envelope_is_no_conflict(self):
        self.cleaned_task()
        shown = self.enveloped(full("W", BG))
        older = {**shown, "threads": [{name: value for name, value in row.items() if name != "archived"}
                                      for row in shown["threads"]]}
        self.assertEqual(len(older["threads"][0]), len(shown["threads"][0]) - 1)
        denied = self.enveloped({**full("W", BG), "archived": False, "archivedAt": None})
        for files in ((older,), (older, shown), (shown, older), (older, denied), (denied, older)):
            self.assertEqual(self.archived(*files), {"calls": [layout.organize("archive", "W")], "reasons": []})
            self.assertEqual(self.show(self.tidied(*files)), [("archive", "W")])
        archived = self.enveloped({**full("W", BG), "archivedAt": AT})
        self.assertEqual(self.archived(older, archived)["reasons"], ["listing_conflict"])

    def test_a_higher_run_count_alone_does_not_block_an_unarchived_worker(self):
        self.cleaned_task()
        shown = self.enveloped(full("W", BG))
        self.assertEqual(self.archived(shown, runCount=5), {"calls": [layout.organize("archive", "W")], "reasons": []})
        self.assertEqual(self.archived(shown, runCount=5, latestRunId=NEWER)["reasons"], ["newer_run"])


class RefusedEvidenceTest(HostFormCase):
    """A file that cannot be used speaks against each thread that it names, whatever another file shows."""
    CONFLICT = {"calls": [], "reasons": ["listing_conflict"]}

    def setUp(self):
        super().setUp()
        self.cleaned_task()
        self.usable = self.enveloped(full("W", BG), full("L", settled=False))
        damaged = [{**full("W", BG), "settled": 0}, full("L", settled=False)]
        page = {"projectId": "p1", "total": 2, "nextCursor": None}
        envelope = {"version": 1, "environmentId": "local", "projectId": "p1", "complete": True}
        good = self.usable["threads"]
        self.raw = {"array": damaged, "one page": {**page, "threads": damaged},
                    "two pages": [{**page, "threads": damaged[:1]}, {**page, "threads": damaged[1:]}],
                    "rows of another project": {**page, "projectId": "p2", "threads": [full("W"), full("L")]}}
        self.stored = {**{"envelope of " + name: observations.make_envelope(json.dumps(data), "local", "p1")[0]
                          for name, data in self.raw.items()},
                       "malformed stored row": {**envelope, "threads": damaged},
                       "invalid envelope field": {**envelope, "complete": "yes", "threads": good},
                       "invalid refused list": {**envelope, "threads": good, "refusedThreads": ["W", 1]},
                       "refused list only": {**envelope, "threads": [], "refusedThreads": ["L", "W"]},
                       "refused list beside rows": {**envelope, "threads": good, "refusedThreads": ["W"]}}

    def orders(self, bad):
        return {"alone": (bad,), "first": (bad, self.usable), "last": (self.usable, bad)}.items()

    def test_the_usable_file_alone_allows_every_call(self):
        self.assertEqual(actions(self.pin(self.usable)), ["pin"])
        self.assertEqual(self.place(self.usable)["reasons"], ["already_placed"])
        self.assertEqual(actions(self.archived(self.usable)), ["archive"])
        self.assertEqual(self.planned(self.tidied(self.usable)), {("pin", "L")})

    def test_an_unusable_file_blocks_every_decision(self):
        for name, bad in {**self.raw, **self.stored}.items():
            if name in self.stored and name.startswith("envelope of"):
                self.assertEqual((bad["threads"], bad["complete"], bad["refusedThreads"]), ([], False, ["L", "W"]))
            for order, files in self.orders(bad):
                with self.subTest(name, order=order):
                    self.assertEqual(self.place(*files), self.CONFLICT)
                    self.assertEqual(self.pin(*files), self.CONFLICT)
                    self.assertEqual(self.archived(*files), self.CONFLICT)

    def test_tidy_skips_each_refused_thread(self):
        for name, bad in self.stored.items():
            for order, files in self.orders(bad):
                with self.subTest(name, order=order):
                    plan = self.tidied(*files)
                    self.assertEqual((plan["items"], plan["confirm"]), ([], []))
                    self.assertEqual(self.skipped(plan), {"L": ["listing_conflict"], "W": ["listing_conflict"]})
                    self.assertIn({"environmentId": "local", "projectId": None}, plan["coverage"]["missing"])

    def test_a_refused_thread_voids_a_confirmation(self):
        self.task("t2", "W2")
        shown = self.enveloped(full("W2", "G", settled=False))
        agreed = self.tidied(shown)
        self.assertEqual(self.planned(agreed), {("move", "W2")})
        inventories = [{"environmentId": "local", "complete": True, "linkedEnvironments": [],
                        "projects": [{"id": "p1"}]}]
        for name, bad in {"nothing": None, **self.stored}.items():
            for files in ((shown,),) if bad is None else ((bad, shown), (shown, bad)):
                with self.subTest(name, first=files[0] is bad):
                    context = self.context(*files, confirmation=placement.Confirmation("G", agreed, inventories))
                    result = placement.place(context, ("local", "W2"), self.gid)
                    self.assertEqual(actions(result), ["ungroup", "group"] if bad is None else [])
                    plan = self.tidied(*files)
                    self.assertEqual(len(plan["confirm"]), int(bad is None))
                    if bad is not None:
                        self.assertEqual(result["reasons"], ["confirmation_invalid", "cannot_leave_group"])
                        self.assertEqual(self.skipped(plan)["W"], ["listing_conflict"])

    def test_an_unusable_file_shows_no_row(self):
        for name, bad in {**self.raw, **self.stored}.items():
            with self.subTest(name):
                self.assertEqual(self.listings(bad).rows, {})

    def test_an_envelope_of_an_unusable_file_allows_no_call_for_another_thread(self):
        self.task("t2", "W2")
        bad = self.stored["refused list only"]
        self.assertEqual(placement.place(self.context(bad), ("local", "W2"), self.gid),
                         {"calls": [], "reasons": ["thread_not_listed"]})

    def test_an_empty_page_of_an_invalid_project_is_unusable(self):
        page = {"projectId": 1, "threads": [], "total": 0, "nextCursor": None}
        envelope, error = observations.make_envelope(json.dumps(page), "local", "p1")
        self.assertIn("projectId", error)
        self.assertIs(envelope["complete"], False)
        self.assertEqual(self.listings(page).lookup(("local", "W")), (None, "listing_unavailable"))

    def test_a_missing_file_refuses_nothing(self):
        listings = observations.Listings()
        listings.add(str(self.tmp / "gone.json"), "local")
        listings.add(self.save({"threads": [{"threadId": ""}]}), "local")
        context = placement.Context(self.load(), [], listings)
        self.assertEqual((listings.refused, listings.lookup(("local", "W"))), (set(), (None, "listing_unavailable")))
        self.assertEqual(actions(placement.pin(context, "L", self.gid)), ["pin"])
        # The same thread ID in another environment is another thread.
        other = observations.Listings()
        other.add(self.save(self.raw["array"]), "env-2")
        other.add_envelope(self.save(self.usable))
        self.assertIsNone(other.lookup(("local", "W"))[1])
        self.assertEqual(other.lookup(("env-2", "W"))[1], "listing_conflict")


class CleanupBindingTest(RepositoryCase):
    """A confirmed cleanup proves nothing about a Worker that no current record binds."""

    def assert_only_reported(self):
        with self.subTest("archive-worker"):
            self.assertEqual(self.check(), {"calls": [], "reasons": ["binding_mismatch"]})
        for group in (BG, None, "G"):
            with self.subTest("tidy", group=group):
                plan = self.plan(row("W", group, settled=True))
                self.assertEqual((plan["items"], plan["confirm"], plan["counts"]["archive"]), ([], [], 0))
                self.assertIn("binding_mismatch", plan["skipped"][0]["reasons"])
        plan = self.plan(row("W"))
        self.assertEqual(self.show(plan), [("move", "W")])
        self.assertEqual(plan["skipped"][0]["reasons"], ["binding_mismatch", "not_settled"])

    def test_an_explicit_cleanup_without_a_binding_is_not_archived(self):
        self.submit("clean", "task.settle", taskId="t1", workerThreadId="W", payload={"worktreePath": "/tmp/wt-w"})
        fence = {"group_id": self.gid, "dispatcher_thread": "D", "epoch": 1}
        scope = {**fence, "command_id": "clean", "task_id": "t1"}
        group_commands.claim(self.repo, **fence, command_id="clean")
        group_commands.freeze_cleanup_intent(self.repo, **scope, worker_thread="W", expected_worktree="/tmp/wt-w")
        group_commands.bind_cleanup_run(self.repo, **scope, cleanup_run_id=RUN)
        group_commands.write_cleanup_receipt(
            self.repo, group_id=self.gid, command_id="clean", worker_thread="W", receipt_data={
                "worktreePath": "/tmp/wt-w", "gitStatusClean": True, "removedWorktrees": [], "deletedBranches": [],
                "diskFreeSummary": "1Gi free", "taskId": "t1"})
        for confirm in (False, True):
            group_commands.settle_cleanup(self.repo, **scope, run_id=RUN, run_status="completed", run_idle=True,
                                          confirm_organized=confirm)
        group_commands.complete(self.repo, **fence, command_id="clean")
        (use,) = self.load().uses
        self.assertEqual((use.task["status"], use.intent["settled"], use.bindings), ("settled", True, set()))
        self.assert_only_reported()
        # The cleanup itself is finished, so the Dispatcher may settle.
        self.assertTrue(records.idle(self.load(), self.gid, "D", 1)["settle"])

    def test_a_lost_binding_is_not_archived(self):
        for mode in ("local-direct-legacy", "local-v2"):
            with self.subTest(mode=mode):
                self.cleaned_task(transportMode=mode)
                self.assertEqual(actions(self.check()), ["archive"])
                with self.edit() as group:
                    del group["tasks"]["t1"]["workerThreadId"]
                self.assert_only_reported()


class ContinuationCheckTest(RepositoryCase):
    """The key is removed when the check is finished, so any value that is present is open work."""
    CHECKS = ((None, "missing or not recognized"), ({}, "missing or not recognized"),
              ({"runId": "r1"}, "missing or not recognized"),
              ({"state": None}, "missing or not recognized"), ({"state": 7}, "missing or not recognized"),
              ({"state": "paused"}, "paused"), ({"state": "waiting"}, "waiting"))

    def test_every_present_check_keeps_the_dispatcher_active(self):
        for check, detail in self.CHECKS:
            with self.subTest(check=check):
                self.task(status="closed", pendingContinuationCheck=check)
                result = records.idle(self.load(), self.gid, "D", 1)
                self.assertEqual((result["settle"], result["calls"]), (False, []))
                (work,) = result["openWork"]
                self.assertEqual((work["kind"], work["id"]), ("continuation_check", "t1"))
                self.assertIn(detail, work["detail"])

    def test_every_present_check_blocks_the_archive(self):
        for check, _detail in self.CHECKS:
            self.cleaned_task(pendingContinuationCheck=check)
            with self.subTest("archive-worker", check=check):
                self.assertEqual(self.check(), {"calls": [], "reasons": ["task_open"]})
            with self.subTest("tidy", check=check):
                self.assertEqual(self.plan(row("W", BG, settled=True))["items"], [])
                self.assertEqual(self.show(self.plan(row("W", settled=True))), [("move", "W")])

    def test_a_missing_key_means_finished(self):
        self.cleaned_task()
        self.assertTrue(records.idle(self.load(), self.gid, "D", 1)["settle"])
        self.assertEqual(actions(self.check()), ["archive"])
        self.assertEqual(self.show(self.plan(row("W", BG, settled=True))), [("archive", "W")])


class DamagedMarkerTest(RepositoryCase):
    """No command stores an empty marker, so an empty one is damage and never means that nothing is pending."""

    def assert_blocked(self, *expected):
        result = records.idle(self.load(), self.gid, "D", 1)
        self.assertEqual((result["settle"], result["calls"]), (False, []))
        self.assertEqual([(w["kind"], w["detail"]) for w in result["openWork"]], list(expected))

    def assert_not_archived(self, reason):
        self.assertEqual(self.check(), {"calls": [], "reasons": [reason]})
        self.assertNotIn("archive", [kind for kind, _thread in self.show(self.plan(row("W", BG, settled=True)))])

    def test_an_empty_cleanup_request_is_open_work(self):
        self.task(status="completed")
        self.assertTrue(records.idle(self.load(), self.gid, "D", 1)["settle"])
        for intent in ({}, None):
            with self.subTest(intent=intent):
                self.task(status="completed", cleanupIntent=intent)
                self.assert_blocked(("cleanup", "cleanup was requested and is not settled"))

    def test_an_empty_remote_recheck_is_open_work(self):
        self.cleaned_task(awaitingRemoteRecheck=False)
        self.assertTrue(records.idle(self.load(), self.gid, "D", 1)["settle"])
        self.assertEqual(actions(self.check()), ["archive"])
        for value in (None, "", 0):
            with self.subTest(value=value):
                self.cleaned_task(awaitingRemoteRecheck=value)
                self.assert_blocked(("remote_recheck", "the remote Worker must be checked again"))
                self.assert_not_archived("task_open")

    def test_a_refresh_without_a_known_state_is_open_work(self):
        with self.edit() as group:
            group_store.enqueue_refresh_outbox(group)["acked"] = True
        for name, value in (("state", None), ("state", "paused"), ("epoch", None)):
            with self.subTest(name=name, value=value):
                with self.edit() as group:
                    group["outbox"][-1].update({"state": "pending", "epoch": 1, name: value})
                self.assert_blocked(("refresh", "the refresh is not claimed"))
        for state in ("claimed", "superseded"):
            with self.edit() as group:
                group["outbox"][-1].update(state=state, epoch=1)
            self.assertTrue(records.idle(self.load(), self.gid, "D", 1)["settle"])

    def test_a_null_convergence_is_unreadable(self):
        self.cleaned_task(transportMode="local-v2")
        self.flow_v2("t1", thread="W", run="r1", worker="/tmp/wt-w", event="task.completed")
        self.assertEqual(self.check()["reasons"], [])
        self.flow_v2("t1", pendingGroupConvergence=None)
        self.assert_blocked(("unreadable", "invalid pendingGroupConvergence"))
        self.assert_not_archived("records_unreadable")

    def test_a_null_container_is_unreadable(self):
        self.cleaned_task()
        path = next((self.state / "groups").glob("*.json"))
        original = json.loads(path.read_text())
        for name in ("commands", "decisions", "tasks", "outbox", "previousLeads", "retiredDispatchers",
                     "historicalExcludedWorkers"):
            with self.subTest(name=name):
                path.write_text(json.dumps({**original, name: None}))
                self.assert_blocked(("unreadable", "invalid " + name))
                self.assertIn("records_unreadable", self.check()["reasons"])


class MachineNamesTest(RepositoryCase):
    """The thread of a flow record is local. Its host names this machine for its own task only."""
    OWN = "1c9f7c52-6f0e-4a3b-9d55-0f3b7a1f2e64"

    def assert_local_orphan(self, repo):
        with self.subTest("index"):
            self.assertEqual(self.load(repo).index.kinds(("local", "W")), {records.ORPHAN})
        place = ("place", "--thread", "W", "--listing", self.listing(row("W")))
        with self.subTest("place"):
            self.assertEqual(self.cli(*place, cwd=repo)["calls"], [layout.group("W")])
            # On the command line this machine is written `local`. Only a group's own environment also works.
            result = self.cli(*place, "--environment", self.OWN, cwd=repo)
            self.assertEqual((result["calls"], result["reasons"]), ([], ["thread_not_listed"]))
        with self.subTest("tidy"):
            (item,) = self.plan(row("W"), repos=[repo])["items"]
            self.assertEqual((item["kind"], item["threadId"], item["environmentId"]), ("move", "W", "local"))
            self.assertNotIn("--environment", item["args"])

    def test_a_version_1_record_with_a_stored_environment_is_local(self):
        repo = self.new_repo("ungrouped")
        self.flow("legacy", "v1", repo, thread="W", host=[self.OWN, "p1"])
        self.assert_local_orphan(repo)
        # The orphan also blocks the archive of a Worker that a group binds without an environment.
        self.flow("legacy", "v1", thread="W", host=[self.OWN, "p1"])
        self.cleaned_task()
        self.assertEqual(self.check()["reasons"], ["orphan_record"])

    def test_an_orphan_version_2_record_with_a_stored_environment_is_local(self):
        repo = self.new_repo("orphaned")
        self.flow("group-g-000000000000", "gone", repo, version=2, groupId="g-000000000000",
                  groupScopeId="group-g-000000000000", writerRole="dispatcher", thread="W", host=[self.OWN, "p1"])
        self.assert_local_orphan(repo)

    def test_a_bound_record_with_a_stored_environment_is_local(self):
        flow = {"thread": "W", "run": "r1", "worker": "/tmp/wt-w", "host": [self.OWN, "p1"]}
        self.task(worker=None, transportMode="local-v2")
        self.flow_v2("t1", **flow)
        place = ("place", "--group", self.gid, "--thread", "W", "--listing", self.listing(row("W")))
        with self.subTest("place"):
            result = self.cli(*place)
            self.assertEqual((result["calls"], result["reasons"]), ([layout.group("W")], []))
            result = self.cli(*place, "--environment", self.OWN)
            self.assertEqual((result["calls"], result["reasons"]), ([], ["not_recorded", "thread_not_listed"]))
        with self.subTest("tidy"):
            self.assertEqual(self.show(self.plan(row("W"))), [("move", "W")])
        # freeze-cleanup copies the environment of the flow host.
        self.cleaned_task(worker=None, transportMode="local-v2", intent={"workerThreadId": "W",
                                                                         "environmentId": self.OWN})
        self.flow_v2("t1", **flow, event="task.completed")
        with self.subTest("archive-worker"):
            self.assertEqual(self.check(), {"calls": [layout.organize("archive", "W")], "reasons": []})
        with self.subTest("tidy archive"):
            self.assertEqual(self.show(self.plan(row("W", BG, settled=True))), [("archive", "W")])
        # An open command that names this machine by the same ID reaches the Worker.
        self.submit("other", "task.settle", taskId="t2", workerThreadId="W",
                    payload={"worktreePath": "/tmp/other", "environmentId": self.OWN})
        self.assertEqual(self.check()["reasons"], ["open_command"])

    def test_a_remote_worker_stays_remote(self):
        self.flow("legacy", "v1", thread="V", host=[self.OWN, "p1"])
        self.task(environmentId="env-2", transportMode="remote-legacy")
        self.assertEqual(self.load().index.kinds(("local", "W")), set())
        listing = self.listing(row("W"), environment="env-2")
        place = ("place", "--group", self.gid, "--thread", "W")
        self.assertEqual(self.cli(*place, "--environment", "env-2", "--listing", listing)["calls"],
                         [layout.group("W", "env-2")])
        self.assertEqual(self.cli(*place, "--listing", self.listing(row("W")))["reasons"], ["not_recorded"])
        plan = self.cli("tidy", "--inventory", self.inventory(self.repo), "--threads", listing)
        self.assertEqual([(i["environmentId"], i["args"][-2:]) for i in plan["items"]],
                         [("env-2", ["--environment", "env-2"])])
        self.cleaned_task(environmentId="env-2", transportMode="remote-legacy", intent={"environmentId": "env-2"})
        listing = self.listing(row("W", BG, settled=True), environment="env-2")
        result = self.cli("archive-worker", "--group", self.gid, "--task", "t1", "--thread", "W",
                          "--read", self.save({"thread": read()}), "--listing", listing)
        self.assertEqual((result["calls"], result["reasons"]), ([layout.organize("archive", "W", "env-2")], []))

    def test_an_unrelated_flow_host_does_not_make_a_remote_worker_local(self):
        self.flow("legacy", "v1", thread="V", host=["env-2", "p1"])
        remote = {"environmentId": "env-2", "transportMode": "remote-legacy"}
        self.task(**remote)
        index = self.load().index
        with self.subTest("index"):
            self.assertEqual((index.kinds(("env-2", "W")), index.kinds(("local", "W"))), ({records.WORKER}, set()))
            self.assertEqual(index.kinds(("local", "V")), {records.ORPHAN})

        def listings(shown):
            return {"envelope": self.listing(shown, environment="env-2"), "array": self.save([shown])}

        for form, listing in listings(row("W")).items():
            for group in ((), ("--group", self.gid)):
                with self.subTest("place", form=form, group=group):
                    result = self.cli("place", "--thread", "W", *group, "--environment", "env-2", "--listing", listing)
                    self.assertEqual((result["calls"], result["reasons"]), ([layout.group("W", "env-2")], []))
        with self.subTest("tidy move"):
            plan = self.cli("tidy", "--inventory", self.inventory(self.repo), "--threads",
                            listings(row("W"))["envelope"])
            self.assertEqual([(i["kind"], i["environmentId"], i["args"][-2:]) for i in plan["items"]],
                             [("move", "env-2", ["--environment", "env-2"])])
        self.cleaned_task(**remote, intent={"environmentId": "env-2"})

        def archived(listing):
            result = self.cli("archive-worker", "--group", self.gid, "--task", "t1", "--thread", "W",
                              "--read", self.save({"thread": read()}), "--listing", listing)
            return result["calls"], result["reasons"]

        settled = listings(row("W", BG, settled=True))
        for form, listing in settled.items():
            with self.subTest("archive-worker", form=form):
                self.assertEqual(archived(listing), ([layout.organize("archive", "W", "env-2")], []))
        with self.subTest("tidy archive"):
            plan = self.cli("tidy", "--inventory", self.inventory(self.repo), "--threads", settled["envelope"])
            self.assertEqual([(i["kind"], i["environmentId"]) for i in plan["items"]], [("archive", "env-2")])
        self.submit("other", "task.settle", taskId="t2", workerThreadId="W",
                    payload={"worktreePath": "/tmp/other", "environmentId": "env-2"})
        for form, listing in settled.items():
            with self.subTest("open command", form=form):
                self.assertEqual(archived(listing), ([], ["open_command"]))

    def test_a_command_reaches_a_local_worker_by_any_name_of_this_machine(self):
        self.cleaned_task()
        self.submit("other", "task.settle", taskId="t2", workerThreadId="W",
                    payload={"worktreePath": "/tmp/other", "environmentId": self.OWN})
        self.assertEqual(self.check()["reasons"], [])
        self.flow("legacy", "v1", thread="V", host=[self.OWN, "p1"])
        self.assertEqual(self.check()["reasons"], ["open_command"])


if __name__ == "__main__":
    unittest.main()
