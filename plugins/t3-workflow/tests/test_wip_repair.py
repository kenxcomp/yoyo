"""Loss, interrupted publication, and private store safety."""
import fcntl
import stat

from observation_support import ROOT
from wip_support import CodingFixture


class Loss(CodingFixture):
    def test_lost_store_requires_override_and_recounts_before_payload(self):
        fresh = self.request("after-loss", grouped=False)
        request = self.requests[fresh]
        with self.marked_fixture() as marked:
            gid = marked.source()
            current, path, messages = marked.bound(gid)
            launch = marked.declared(gid, task="pending", request="pending")
            marked.intent(gid, launch)
            send = marked.choice(gid, current, "task.steer")
            running = marked.pages(messages, path, runs={1: "running"}, status="running",
                                 activeRunId=messages[0]["runId"])
            marked.finish(gid, send, "--status", "dispatched", "--worker-read", marked.file(running))
            for name in ("registry.json", "registry.mirror.json"):
                (marked.registry / name).unlink(missing_ok=True)
            for renderer, command in (("worker-launch", launch), ("worker-send", send)):
                with self.subTest(renderer=renderer):
                    proc = marked.raw("t3-cross-repo.py", renderer, *marked.owner(gid, command))
                    marked.failure(proc, "wip_registry_damaged", exit_code=2)
            marked.run_process(["python3", "-B", ROOT / "model-settings/panel.py", "batch", "--roles", "HOST",
                                "--repo", request["repo"], "--thread", request["scope"], "--task", fresh,
                                "--id", request["batch_id"], "--capabilities", self.capabilities], request["repo"])
            marked.failure(marked.raw("t3-flow.py", *request["initial_args"], repo=request["repo"]),
                           "wip_registry_damaged")
            lock = marked.registry / "registry.lock"
            marked.assertTrue(lock.is_file(), "loss simulation must retain the initialized lock")
            direct = marked.direct(gid, task="direct")
            marked.failure(marked.raw("t3-flow.py", "group", "prepare-direct", *marked.owner(gid, direct)),
                         "wip_registry_damaged")
            marked.failure(marked.raw("t3-flow.py", "wip", "repair"), "wip_registry_lost")
            reset = marked.outcome(marked.flow("wip", "repair", "--accept-lost-registry"), "reset")
            marked.assertEqual(marked.flow("group", "board", "--group", gid, "--json")["wip"]["override"]["generation"],
                             reset["generation"])
            marked.used(0)
            marked.outcome(marked.worker("worker-launch", gid, launch), "ready")
            marked.used(1)
            marked.outcome(marked.worker("worker-send", gid, send), "ready")
            marked.used(2)
            marked.edit(gid, lambda record: record["commands"][send].update(sendIntentAt="2000-01-01T00:00:00Z"))
            marked.outcome(marked.worker("worker-send", gid, send), "reconcile_required")

    def test_no_payload_while_damaged(self):
        self.fill(2, bind_first=True)
        fresh = self.request("fresh")
        self.cap(0)
        (self.registry / "registry.json").write_bytes(b"truncated")
        request = self.requests[fresh]
        self.failure(self.raw("t3-flow.py", *request["initial_args"], repo=request["repo"]),
                     "wip_registry_damaged")
        with self.request_context("holder-1"):
            self.failure(self.raw("t3-flow.py", *self.retry_arguments()), "wip_registry_damaged")
        result = self.finish_run("holder-0")
        self.assertEqual(result.get("wip", {}).get("debt"), "wip_registry_damaged",
                         "terminal result must commit and report repair debt")
        with self.marked_fixture() as marked:
            gid = marked.source()
            current, path, messages = marked.bound(gid)
            current_lease = marked.lease(current)
            marked.outcome(marked.observe(current_lease, pages=marked.pages(messages, path), idle=True), "released")
            send = marked.choice(gid, current)
            marked.intent(gid, send)
            launch = marked.declared(gid, task="launch", request="launch")
            marked.intent(gid, launch)
            queued = marked.declared(gid, task="new", request="new")
            direct = marked.direct(gid, task="direct")
            before = marked.records()
            (marked.registry / "registry.json").write_bytes(b"truncated")
            for script, args in (
                ("t3-flow.py", ["group", "prepare-direct", *marked.owner(gid, direct)]),
                ("t3-flow.py", ["group", "complete", *marked.owner(gid, queued), "--status", "dispatched", "--no-send"]),
                ("t3-cross-repo.py", ["worker-launch", *marked.owner(gid, launch)]),
                ("t3-cross-repo.py", ["worker-send", *marked.owner(gid, send)]),
            ):
                with self.subTest(command=args[:2]):
                    marked.failure(marked.raw(script, *args), "wip_registry_damaged")
                    self.assertEqual(marked.records(), before, "damage must prevent new origin intents")



class Mirror(CodingFixture):
    def test_mirror_restores_leases_and_order(self):
        self.fill()
        expected = []
        for name in ("oldest", "youngest"):
            self.request(name)
            expected.append(self.queued(self.start(name))["ticketId"])
        for name in ("registry.mirror.json", "registry.json"):
            for boundary in ("before", "after"):
                with self.subTest(file=name, boundary=boundary):
                    waiter = self.request(f"new-{name.replace('.', '-')}-{boundary}")
                    with self.request_context(waiter):
                        self.expect_crash(name, boundary, *self.initial_args)
                    (self.registry / "registry.json").write_bytes(b"damaged")
                    self.outcome(self.flow("wip", "repair"), "restored")
                    projection = self.inspect()
                    self.assertEqual([entry["ticketId"] for entry in projection["tickets"][:2]], expected)
                    self.assertEqual({lease["executionProject"]["name"] for lease in projection["leases"]},
                                     {f"repo-holder-{index}" for index in range(3)})

        with self.marked_fixture() as marked:
            gid = marked.source()
            ended, path, messages = marked.bound(gid)
            lease = marked.lease(ended)
            marked.outcome(marked.observe(lease, pages=marked.pages(messages, path), idle=True), "released")
            live, _, _ = marked.bound(gid, task="live", request="live",
                                      thread="mcp:launch:live", name="live-worker")
            orphan = marked.lease(live)
            marked.close(gid)
            reused = marked.bootstrap(lead="mcp:launch:new-lead", dispatcher="mcp:launch:new-dispatcher")
            self.assertNotEqual(reused, gid, "a reused group slot must have a distinct identity")
            (marked.registry / "registry.json").write_bytes(b"damaged")
            marked.outcome(marked.flow("wip", "repair"), "restored")
            restored = marked.lease(live)
            self.assertTrue(restored["orphan"])
            self.assertEqual(restored["admissionId"], orphan["admissionId"])
            self.assertEqual(restored["executionProject"], orphan["executionProject"])
            marked.outcome(marked.observe(lease, pages=marked.pages(messages, path), idle=True), "already_released")
            marked.used(1)

    def test_repair_counts_inflight_reservation(self):
        name = self.request("inflight")
        with self.request_context(name):
            origin = self.flow_origin()
            with self.pause_before_replace(origin, *self.initial_args):
                self.used(1)
                (self.registry / "registry.json").write_bytes(b"broken")
                self.outcome(self.flow("wip", "repair"), "restored")
                self.used(1)
            self.assertIn("clientRequestId", self.prepare())
            self.used(1)

        with self.marked_fixture() as marked:
            gid = marked.source()
            command = marked.declared(gid)
            args = ["group", "complete", *marked.owner(gid, command), "--status", "dispatched", "--no-send"]
            origin, = marked.records()
            with marked.pause_before_replace(origin, *args):
                marked.used(1)
                (marked.registry / "registry.json").write_bytes(b"broken")
                marked.outcome(marked.flow("wip", "repair"), "restored")
                marked.used(1)
            marked.intent(gid, command)
            marked.outcome(marked.worker("worker-launch", gid, command), "ready")
            marked.used(1)

    def test_interrupted_initialization_is_not_damage(self):
        for name, phase in (("registry.mirror.json", "before"), ("registry.mirror.json", "after"),
                            ("registry.json", "before"), ("registry.json", "after")):
            with self.subTest(file=name, phase=phase):
                # Each interrupted first write needs a distinct, empty registry.
                previous = self.registry
                if previous.exists():
                    previous.rename(previous.with_name(f"previous-{name}-{phase}"))
                request = self.request(f"{name.replace('.', '-')}-{phase}")
                with self.request_context(request):
                    self.expect_crash(name, phase, *self.initial_args)
                    self.assertIn("clientRequestId", self.prepare(),
                                  "interrupted empty first revision must permit the next request")
                self.used(1)


class Safety(CodingFixture):
    def test_unsafe_store_and_busy_lock(self):
        name = self.request("refused")
        repo = self.requests[name]["repo"]
        args = self.requests[name]["initial_args"]
        self.registry.parent.mkdir(parents=True, exist_ok=True)
        outside = self.tmp / "outside"
        outside.mkdir(mode=0o700)
        self.registry.symlink_to(outside, target_is_directory=True)
        self.failure(self.raw("t3-flow.py", *args, repo=repo), "wip_registry_unsafe")
        self.assertEqual(list(outside.iterdir()), [])
        self.registry.unlink()
        self.registry.mkdir(mode=0o755)
        self.failure(self.raw("t3-flow.py", *args, repo=repo), "wip_registry_unsafe")
        self.registry.chmod(0o700)
        lock = self.registry / "registry.lock"
        lock.symlink_to(outside / "lock")
        self.failure(self.raw("t3-flow.py", *args, repo=repo), "wip_registry_unsafe")
        lock.unlink()
        lock.touch(mode=0o600)
        with lock.open("r+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.failure(self.raw("t3-flow.py", *args, repo=repo), "wip_registry_busy")
        self.assertIn("clientRequestId", self.start(name))
        for path in self.registry.iterdir():
            if path.name in ("registry.json", "registry.mirror.json", "registry.lock"):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
