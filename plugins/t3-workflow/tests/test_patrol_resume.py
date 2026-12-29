"""Work admission gives the correct role a repeatable way to wake patrols."""
import json
import os
import sys

from patrol_support import BRANCH, DISPATCHER, OTHER, SCRIPTS, PatrolFixture, call


class Hints(PatrolFixture):
    def test_submit_forms_and_identities(self):
        self.boot(dispatcher=None)
        self.pause()
        self.task_row("finished", branch=BRANCH)
        for form, submit in (("--file", self.submit_cli), ("--decision", self.submit_decision)):
            for stdin in (False, True):
                with self.subTest(form=form, stdin=stdin):
                    name = f"submit-{form[2:]}-{stdin}"
                    first = submit(name, stdin=stdin)
                    self.assertTrue(first["submitted"])
                    self.assertFalse(first["idempotent"])
                    hint = self.hint(first, "settle")
                    self.assertNotIn("--lead", hint["checkCommand"])
                    self.assertNotIn("hostCall", hint)
                    self.refuse(self.invoke(hint["checkCommand"], lead="another-thread"))
                    check = self.json_output(self.invoke(hint["checkCommand"], lead=self.lead))
                    self.assertIn(check["action"], ("observe", "resume"))
                    repeat = submit(name, lead=self.lead, stdin=stdin)
                    self.assertTrue(repeat["idempotent"])
                    self.assertEqual(repeat["command"], first["command"])
                    self.hint(repeat, "resume")
        self.hint_resume(self.hint(self.submit_cli("refresh", op="dispatcher.refresh", lead=self.lead),
                                   "resume"))

    def test_dispatcher_commands_carry_the_message(self):
        self.boot()
        request = self.worker_fixture()
        self.pause()
        meta = self.worker_result(request)
        self.assert_worker_wake(meta)
        self.hint(self.submit_cli("work"), "settle")
        board = self.flow("group", "board", "--group", self.gid)
        self.assertNotIn("autonomousPatrol", board)
        self.assertNotIn("autonomousPatrol", self.flow("group", "reconcile", "--group", self.gid, "--json"))
        note = self.dispatcher_note(self.claim(self.gid, "work"))
        self.deliver_notice(note)
        reconciled = self.reconcile_result(meta)
        self.assertIn("action", reconciled)
        self.dispatcher_note(reconciled)
        self.dispatcher_note(self.notice("additional-work"))
        completion = self.flow("group", "complete", "--group", self.gid, "--command", "work",
                               "--dispatcher", DISPATCHER, "--epoch", "1", "--status", "rejected",
                               "--no-send")
        self.dispatcher_note(completion)
        self.rotate_dispatcher("dispatcher-next")
        proc = self.run_cli([sys.executable, "-B", SCRIPTS / "t3-flow.py", "group", "claim",
                             "--group", self.gid, "--dispatcher", DISPATCHER, "--epoch", "1"])
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("autonomousPatrol", proc.stdout)

    def test_status_step_finds_a_reopened_pull_request(self):
        self.boot()
        self.host.add_pr(OTHER, state="closed")
        self.seed_pr_source("completedPublication", OTHER)
        self.pause()
        self.host.prs[OTHER]["state"] = "open"
        before = self.session_path.read_bytes()
        self.assertEqual(self.auto("status", *self.slot)["PATROL_STATE"], "idle_paused")
        self.assertEqual(self.session_path.read_bytes(), before)
        out = self.action(self.scan(), "resume")
        self.assertIn(OTHER, out["items"]["openPullRequests"])
        self.resume(out)

    def test_hint_is_cheap_and_never_fails(self):
        self.boot()
        self.pause()
        path = self.finished_flow()
        path.write_text("{")
        trace = self.tmp / "unexpected-reads"
        with self.hold_locks([path.with_suffix(".lock")]):
            admitted = self.submit_cli("refresh", op="dispatcher.refresh", lead=self.lead,
                                       trace=(path, self.worktree, trace))
            self.assertTrue(admitted["submitted"])
            self.hint(admitted, "resume")
            self.assertFalse(trace.exists(), "an open command must bypass flow and worktree reads")
        self.session_path.write_text("{")
        admitted = self.submit_cli("another", lead=self.lead)
        self.assertTrue(admitted["submitted"])
        self.hint(admitted, "unavailable")

    def test_shell_outputs_and_released_lock(self):
        self.boot()
        self.assertEqual(self.auto("status", *self.slot).get("PATROL_STATE"), "active")
        out = self.pause(settled=False)
        self.assertEqual(self.auto("status", *self.slot)["PATROL_OPERATION"], "pause")
        self.assertEqual(self.auto("enable", *self.scope, "--target-branch", "main")["PATROL_OPERATION"],
                         "pause")
        seen = self.tmp / "helper-lock"
        shim = self.bin / "python3"
        shim.write_text("#!" + sys.executable + "\n" +
                        "import fcntl, os, sys\nfrom pathlib import Path\n"
                        "if any('t3-autonomous-patrol.py' in arg for arg in sys.argv[1:]):\n"
                        "    try:\n"
                        "        os.fstat(9)\n"
                        "    except OSError:\n"
                        "        pass\n"
                        "    else:\n"
                        "        raise RuntimeError('queue helper inherited fd 9')\n"
                        "    with open(os.environ['PATROL_TEST_LOCK']) as handle:\n"
                        "        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                        "        Path(os.environ['PATROL_TEST_SEEN']).touch()\n"
                        "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n")
        shim.chmod(0o700)
        os.environ.update(PATROL_TEST_LOCK=str(self.session_lock), PATROL_TEST_SEEN=str(seen))
        queue = self.queue()
        self.assertIn("PATROL_HINT_JSON", queue)
        hint = json.loads(queue["PATROL_HINT_JSON"])
        self.action(hint, "settle")
        self.assertEqual(hint["operationId"], out["operationId"])
        self.assertNotIn("--lead", hint["checkCommand"])
        self.assertTrue(seen.exists(), "queue helper must run after its session lock was released")
        command = self.record_patrol()["PATROL_CHECK_COMMAND"]
        self.assertNotIn("--lead", command)
        self.json_output(self.invoke(command, lead=self.lead))
        for name, scopes in (("enable", ["--target-branch", "main"]), ("status", [])):
            with self.subTest(standalone=name):
                standalone = self.auto(name, "--coordinator", "standalone", *scopes)
                self.assertEqual(standalone["PATROL_STATE"], "active")
                self.assertNotIn("PATROL_OPERATION", standalone)
        standalone = self.show_record("--coordinator", "standalone")
        self.assertEqual(standalone["PATROL_STATE"], "active")


class Wakes(PatrolFixture):
    def test_worker_result_without_deliver_wakes_the_dispatcher(self):
        self.boot()
        request = self.worker_fixture()
        self.pause()
        for flags in ((), ("--no-send",)):
            with self.subTest(flags=flags):
                meta = self.worker_result(request, *flags)
                self.assert_worker_wake(meta)
        env = dict(os.environ)
        env.pop("T3_FLOW_AUTO_DELIVER", None)
        meta = self.worker_result(request, env=env)
        self.assertEqual(meta["delivery"]["status"], "delivered")
        wake, = self.flush_transport("worker-finished")
        self.assertEqual(wake["args"]["threadId"], DISPATCHER)

    def test_second_work_event_restores_the_schedule(self):
        self.boot()
        request = self.worker_fixture()
        self.pause()
        self.assertNotIn("autonomousPatrol", self.claim(self.gid))
        for index in (1, 2):
            flags = ("--human-direct", "--op-key", "second-work-event") if index == 2 else ()
            self.assert_worker_wake(self.worker_result(request, *flags))
            note = self.dispatcher_note(self.claim(self.gid))
            self.deliver_notice(note)
            self.assertGreater(self.host.thread(self.lead)["pendingRequestCount"], 0)
            self.host.thread(self.lead)["pendingRequestCount"] = 0
            if index == 1:
                initial = note["notificationId"]
                self.assertFalse(self.host.schedules[self.schedule]["enabled"])
            else:
                self.assertNotEqual(note["notificationId"], initial)
        self.resume(self.scan())


class Races(PatrolFixture):
    def test_work_around_the_intent(self):
        for boundary in ("before intent", "after intent", "before settlement"):
            with self.subTest(boundary=boundary):
                self.boot()
                request = self.worker_fixture()
                body = self.reading(self.observe())
                if boundary == "before intent":
                    with self.barrier(body, side="before") as finish:
                        self.assertEqual(self.worker_result(request)["receiptState"], "actionable")
                        out = self.json_output(finish())
                    if out["action"] == "observe":
                        out = self.check(self.reading(out))
                    self.action(out, "busy")
                elif boundary == "after intent":
                    with self.barrier(body) as finish:
                        meta = self.worker_result(request)
                        out = self.json_output(finish())
                    if out["action"] != "busy":
                        self.assert_worker_wake(meta)
                        self.action(out, "pause")
                        self.host.answer(out["hostCall"], self.lead)
                        self.deliver_notice(self.dispatcher_note(self.claim(self.gid)))
                        self.resume(self.scan())
                    else:
                        self.assertNotIn("patrolOperation", self.state())
                else:
                    out = self.action(self.check(body), "pause")
                    fact = self.host.answer(out["hostCall"], self.lead)
                    self.assert_worker_wake(self.worker_result(request))
                    self.deliver_notice(self.dispatcher_note(self.claim(self.gid)))
                    self.resume(self.settle(out, fact))
                self.assert_single_running()
                self.disable()

    def test_receipt_during_a_second_check_keeps_the_operation(self):
        self.boot()
        request = self.worker_fixture()
        paused = self.pause()
        check = self.observe()
        body = self.reading(check)
        child = self.lock_barrier(self.session_lock, "t3-autonomous-patrol.py", "patrol-check", *self.slot,
                                  "--lead", self.lead, "--file", self.file(body))
        self.assert_worker_wake(self.worker_result(request))
        out = self.json_output(child.finish())
        if out["action"] == "observe":
            out = self.check(self.reading(out))
        self.assertEqual(self.state().get("patrolOperation", {}).get("id"), paused["operationId"])
        self.resume(out)

    def test_late_enable_and_old_answers(self):
        self.boot()
        first = self.pause()
        old_fact = self.update(enabled=True)
        self.running_after(self.settle(first, old_fact))
        second = self.pause()
        self.assertNotEqual(first["operationId"], second["operationId"])
        late = self.update(enabled=True)
        before = self.session_path.read_bytes()
        out = self.action(self.settle(first, late), "observe")
        self.reason(out, code="operation_changed")
        self.assertEqual(self.session_path.read_bytes(), before)
        new = self.action(self.scan(), "pause")
        self.assertNotEqual(new["operationId"], second["operationId"])
        self.action(self.settle(new, self.host.answer(new["hostCall"], self.lead)), "idle_paused")
        self.assertFalse(self.host.schedules[self.schedule]["enabled"])

    def test_publication_around_the_final_scan(self):
        for boundary in ("before final scan", "after host call", "settled after host call"):
            with self.subTest(boundary=boundary):
                self.boot()
                request = self.worker_fixture()
                self.host.add_pr(OTHER)
                body = self.reading(self.observe())
                if boundary == "before final scan":
                    with self.barrier(body) as finish:
                        self.publish_url(OTHER)
                        self.action(self.json_output(finish()), "busy")
                    self.assert_single_running()
                else:
                    out = self.action(self.check(body), "pause")
                    fact = self.host.answer(out["hostCall"], self.lead)
                    if boundary == "after host call":
                        self.publish_url(OTHER)
                    else:
                        self.reconcile_publication(request, OTHER)
                        # The milestone of the publication is open work until its delivery is acknowledged.
                        self.acknowledge("notification.deliver")
                    observe = self.action(self.settle(out, fact), "observe")
                    step = self.check(self.reading(observe))
                    if step["action"] == "observe":
                        step = self.check(self.reading(step))
                    self.resume(step)
                self.disable()
