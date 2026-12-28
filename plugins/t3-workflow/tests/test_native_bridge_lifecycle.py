"""Lifecycle and context checks against isolated bridge processes."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import signal

from native_bridge_support import BridgeCase, THREAD, isolated_fixture


class Starting(BridgeCase):
    def test_parallel_starts_give_one_service(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.bridge_run("start"), range(4)))
        self.assertEqual([result.returncode for result in results], [0] * 4)
        payloads = [json.loads(result.stdout) for result in results]
        self.assertCountEqual([body["outcome"] for body in payloads],
                              ["started"] + ["already_running"] * 3)
        self.assertEqual(len({body["service"]["instanceId"] for body in payloads}), 1)

    def test_crash_and_reused_pid_do_not_block_a_start(self):
        service = self.start_bridge()
        os.kill(service["pid"], signal.SIGKILL)
        after = self.bridge_run("status")
        if json.loads(after.stdout)["outcome"] == "busy":
            self.wait(lambda: json.loads(self.bridge_run("status").stdout)["outcome"] == "not_running",
                      "The crashed process must release its lifetime lock")
        self.assertTrue(self.bridge_command("status", outcome="not_running")["staleRecord"])
        self.discovery["pid"] = os.getpid()
        self.discovery_file.write_text(json.dumps(self.discovery))
        restarted = self.start_bridge()
        self.assertNotEqual(service["instanceId"], restarted["instanceId"])

    def test_unresponsive_owner_is_busy_and_stays_alive(self):
        service = self.start_bridge()
        os.kill(service["pid"], signal.SIGSTOP)
        try:
            self.bridge_command("start", outcome="busy", code=1, timeout=12)
            os.kill(service["pid"], 0)
        finally:
            os.kill(service["pid"], signal.SIGCONT)
        self.assertEqual(self.bridge_command("status", outcome="running")["service"]["pid"], service["pid"])

    def test_other_source_is_replaced(self):
        from shutil import copytree
        from native_bridge_support import ROOT
        first = self.start_bridge()
        previous = self.cli_path
        clone = copytree(ROOT, self.sandbox / "updated-plugin")
        replacement = clone / "scripts/t3-native-bridge.py"
        with replacement.open("a") as stream:
            stream.write("\n# Sample replacement build\n")
        self.cli_path = replacement
        try:
            second = self.start_bridge(outcome="replaced")
            self.assertNotEqual(first["instanceId"], second["instanceId"])
            self.assertNotEqual(first["source"], second["source"])
        finally:
            self.stop_bridge()
            self.cli_path = previous

    def test_long_home_uses_the_short_socket(self):
        self.home = self.sandbox / ("long-home-" * 10)
        self.t3home = self.sandbox / ("long-t3-home-" * 10)
        self.home.mkdir()
        self.t3home.mkdir()
        self.bridge_env.update(HOME=str(self.home), T3CODE_HOME=str(self.t3home),
                               XDG_CONFIG_HOME=str(self.home / ".config"))
        self.start_bridge()
        expected = Path(f"/tmp/yoyo-nb-{os.getuid()}") / (self.runtime_directory.name + ".sock")
        self.assertEqual(Path(self.discovery["controlSocket"]), expected)
        self.assertEqual(self.control("status")["service"]["instanceId"], self.discovery["instanceId"])
        self.bridge_command("stop", outcome="stopped")
        self.assertFalse(expected.exists())

    def test_unsafe_runtime_directory_is_refused(self):
        self.runtime_directory.parent.mkdir(parents=True)
        outside = self.sandbox / "unrelated"
        outside.mkdir(mode=0o700)
        for unsafe in ("symlink", "wide"):
            with self.subTest(unsafe=unsafe):
                if unsafe == "symlink":
                    self.runtime_directory.symlink_to(outside)
                else:
                    self.runtime_directory.mkdir(mode=0o755)
                try:
                    response = self.bridge_command("start", outcome="failed", code=1)
                    self.assertEqual(response["reason"], "runtime_directory_unsafe")
                finally:
                    if self.runtime_directory.is_symlink():
                        self.runtime_directory.unlink()
                    else:
                        self.runtime_directory.rmdir()
        self.assertEqual(list(outside.iterdir()), [])


class Stopping(BridgeCase):
    def test_stop_signals_and_idle_end_leave_nothing(self):
        self.clock()
        for trigger in ("stop", signal.SIGTERM, signal.SIGINT, "idle"):
            with self.subTest(trigger=trigger):
                self.jump(0)
                service = self.start_bridge()
                control_socket = Path(self.discovery["controlSocket"])
                if trigger == "stop":
                    self.bridge_command("stop", outcome="stopped")
                elif trigger == "idle":
                    self.jump(1801)
                else:
                    os.kill(service["pid"], trigger)
                self.wait(lambda: not self.discovery_file.exists() and not control_socket.exists(),
                          "The stopped instance must remove discovery and its socket")
                self.assertFalse(self.bridge_command("status", outcome="not_running")["staleRecord"])

    def test_live_lease_keeps_the_service(self):
        self.clock()
        self.start_bridge()
        self.jump(1790)
        self.pair()
        self.jump(1801)
        self.assertEqual(self.control("status")["service"]["instanceId"], self.discovery["instanceId"])
        self.get("contexts", "missing")


    def test_stop_during_a_start(self):
        marker, release = self.replace_barrier(self.discovery_file)
        with ThreadPoolExecutor(max_workers=2) as pool:
            start = pool.submit(self.bridge_run, "start")
            try:
                self.wait(lambda: start.done() or marker.exists(), "The service must reach discovery publication")
                if not marker.exists():
                    self.assertEqual(json.loads(start.result().stdout)["outcome"], "started",
                                     "Start must launch a service that publishes discovery")
                self.assertFalse(self.discovery_file.exists())
                stop = pool.submit(self.bridge_run, "stop")
            finally:
                release.touch()
            self.assertEqual(json.loads(start.result().stdout)["outcome"], "started")
            self.assertEqual(json.loads(stop.result().stdout)["outcome"], "stopped")
        self.bridge_command("status", outcome="not_running")
        self.assertFalse(self.discovery_file.exists())


    def test_apply_survives_stop_signal_and_replacement(self):
        from shutil import copytree
        from native_bridge_support import ROOT, RetryCase

        for trigger in ("stop", "signal", "replacement"):
            with self.subTest(trigger=trigger), isolated_fixture(RetryCase) as sample:
                _, session = sample.retry_fixture()
                marker, release = sample.git_barrier(("apply", "--index"))
                target = sample.retry_target()
                pid = sample.discovery["pid"]
                params = {"kind": "adopt", "sessionId": session["id"], "winnerId": "c1"}
                code, _, body = sample.action("retry", "adopt.prepare", target, params)
                self.assertEqual(code, 200, body)
                prepared = body["data"]
                with ThreadPoolExecutor(max_workers=2) as pool:
                    job = pool.submit(sample.write_action, "retry", "adopt.confirm", target,
                                      prepared["expected"], params, confirmation=prepared["confirmation"]["id"])
                    try:
                        sample.wait(marker.exists, "The write must reach Git apply")
                        if trigger == "signal":
                            os.kill(pid, signal.SIGTERM)
                            end = None
                        elif trigger == "replacement":
                            copy = copytree(ROOT, sample.sandbox / "updated")
                            sample.cli_path = copy / "scripts/t3-native-bridge.py"
                            with sample.cli_path.open("a") as stream:
                                stream.write("\n# Replacement build\n")
                            end = pool.submit(sample.bridge_command, "start", outcome="replaced")
                        else:
                            end = pool.submit(sample.bridge_command, "stop", outcome="stopped")
                        sample.wait(lambda: sample.control("status")["draining"],
                                    "The original service must drain while apply is admitted")
                        self.assertFalse(job.done())
                    finally:
                        release.touch()
                    code, _, body = job.result()
                    self.assertEqual(code, 200, body)
                    self.assertEqual(body["data"]["operation"]["state"], "completed")
                    if end:
                        end.result()
                self.assertEqual((sample.checkout / "sample.txt").read_text(), "change for c1\n")
                self.assertEqual(sample.session(session["id"])["winnerId"], "c1")
                if trigger == "signal":
                    sample.wait(lambda: not sample.discovery_file.exists(), "Signal drain must finish")

    def test_plan_survives_stop(self):
        from native_bridge_support import ModelsCase

        sample = ModelsCase()
        self.addCleanup(sample.doCleanups)
        sample.setUp()
        snapshot = sample.store.create_snapshot(label="Snapshot", prompt="Sample",
                                                source_point={"type": "run", "runId": "sample-run"})
        marker, release = sample.git_barrier(("worktree", "add"), after=True)
        target = sample.retry_target()
        sample.post_catalog(target["checkoutId"])
        revision = sample.get("retry", **target)["revision"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            job = pool.submit(sample.write_action, "retry", "session.plan", target, revision,
                              {"snapshotId": snapshot["id"], "candidates": sample.candidates, "mode": "worktree"})
            try:
                sample.wait(marker.exists, "Planning must create a real candidate worktree")
                stop = pool.submit(sample.bridge_command, "stop", outcome="stopped")
                sample.wait(lambda: sample.control("status")["draining"], "Service must drain while planning")
                self.assertFalse(job.done())
            finally:
                release.touch()
            code, _, body = job.result()
            self.assertEqual(code, 200, body)
            operation = body["data"]["operation"]
            self.assertEqual(operation["state"], "completed")
            stop.result()
        session = sample.session(operation["result"]["sessionId"])
        self.assertEqual(len(session["candidates"]), 2)
        self.assertTrue(all(Path(row["worktreePath"]).is_dir() for row in session["candidates"]))

    def test_stop_while_a_write_waits_for_each_owner_lock(self):
        from native_bridge_support import LockCase

        for owner in LockCase.owners:
            with self.subTest(owner=owner), isolated_fixture(LockCase) as sample:
                lock, marker, write, fields = sample.owner_write_fixture(owner)
                before = sample.owner_inventory()
                holder = sample.hold_lock(lock)
                try:
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        pending = pool.submit(sample.write_action, *write, **fields)
                        sample.wait(marker.exists, f"Owner write must wait for {owner} before stop")
                        stop = pool.submit(sample.bridge_command, "stop", outcome="stopped", timeout=11)
                        sample.assert_http_error(pending.result(), 503, "busy")
                        stop.result()
                finally:
                    holder.communicate(timeout=5)
                self.assertEqual(sample.owner_inventory(), before)

        import test_native_bridge_adoption

        with isolated_fixture(test_native_bridge_adoption.Recovering) as sample:
            digest = hashlib.sha256(os.fsencode(sample.checkout.resolve())).hexdigest()[:16]
            lock = sample.store.common_dir / f"t3-retry-adopt-{digest}.lock"
            observed = []
            target, session, _ = sample.interrupted(
                "pending", before_restart=lambda fixture: observed.append(fixture.observe_lock(lock)))
            params = {"kind": "resume", "sessionId": session["id"]}
            code, _, body = sample.action("retry", "adopt.prepare", target, params)
            self.assertEqual(code, 200, body)
            before = sample.owner_inventory()
            holder = sample.hold_lock(lock)
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    pending = pool.submit(sample.confirm, target, body["data"], params)
                    sample.wait(observed[0].exists, "Resume must contend on the checkout adoption lock")
                    stop = pool.submit(sample.bridge_command, "stop", outcome="stopped", timeout=11)
                    sample.assert_http_error(pending.result(), 503, "busy")
                    stop.result()
            finally:
                holder.communicate(timeout=10)
            self.assertEqual(sample.owner_inventory(), before)


class Contexts(BridgeCase):
    def test_registered_repository_survives_a_restart(self):
        repo = self.repo()
        self.start_bridge()
        self.pair()
        original = self.registered_checkout(repo)
        self.bridge_command("stop", outcome="stopped")
        self.start_bridge()
        self.pair()
        only, = self.get("contexts")["data"]["repositories"]
        self.assertEqual(only["status"], "ok")
        checkout, = only["checkouts"]
        self.assertEqual(checkout["threads"], [THREAD])
        self.assertNotEqual(checkout["checkoutId"], original)

    def test_registration_input_and_limits(self):
        self.start_bridge()
        repo = self.repo()
        cases = ({}, {"threads": [{}]}, {"threads": [
            {"threadId": f"sample-{index}", "projectId": None, "checkout": str(repo)}
            for index in range(201)]})
        for payload in cases:
            with self.subTest(entries=len(payload.get("threads", []))):
                result = self.bridge_run("register-context", payload={"version": 1, **payload})
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.startswith("t3-native-bridge:"))
        good = self.register(repo)
        self.assertEqual(len(good["repositories"]), 1)

    def test_moved_repository_is_missing(self):
        repo = self.repo()
        self.start_bridge()
        self.pair()
        self.registered_checkout(repo)
        repo.rename(self.sandbox / "moved-repo")
        record, = self.get("contexts")["data"]["repositories"]
        self.assertEqual(record["status"], "missing")


    def test_facts_are_validated_and_expire(self):
        from native_bridge_support import THREAD, sample_catalog, RetryCase

        self.clock()
        self.start_bridge()
        self.pair()
        checkout = self.registered_checkout(self.repo())
        path = "/v1/contexts"
        fields = {"version": 1, "instanceId": self.discovery["instanceId"], "checkoutId": checkout}
        catalog = sample_catalog(RetryCase.candidates)
        run = {"runId": "sample-run", "ordinal": 1, "status": "completed"}
        cases = (({"threadId": "unknown-thread", "runs": [run]}, 404, "unknown_context"),
                 ({"threadId": THREAD, "runs": [run, {**run, "runId": "sample-second"}]},
                  400, "invalid_request"))
        for payload, status, code in cases:
            with self.subTest(code=code):
                self.assert_http_error(self.http("POST", path, payload={**fields, **payload}), status, code)
        payload = {**fields, "threadId": THREAD, "runs": [run], "catalog": catalog}
        code, _, body = self.http("POST", path, payload=payload)
        self.assertEqual(code, 200, body)
        self.assertEqual(body["data"]["runs"]["expiresInSeconds"], 60)
        self.assertEqual(body["data"]["catalog"]["expiresInSeconds"], 300)
        for offset, expected in ((61, {"runs": "expired", "catalog": "ok"}),
                                 (301, {"runs": "expired", "catalog": "expired"})):
            with self.subTest(offset=offset):
                self.jump(offset)
                self.pair()
                self.assertEqual(self.get("retry", "empty", checkoutId=checkout, threadId=THREAD)
                                 ["data"]["facts"], expected)
