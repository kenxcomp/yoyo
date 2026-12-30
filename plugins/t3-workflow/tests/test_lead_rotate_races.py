import json
import os
import re
import select
import shutil
import subprocess
import sys

from lead_rotate_support import FLOW, LEAD, LeadFixture, SCRIPTS
from patrol_support import LOCK_ADAPTER, PENDING, REF
from observation_support import ProcessBarrier
from peer_inquiry_support import EVENT, INQUIRY, PeerFixture
from retirement_support import RetirementFixture
from cross_repo_support import LEAD_B, PROJECT_A
from communication import group_store


def collect(child, argv):
    out, err = child.communicate(timeout=20)
    return subprocess.CompletedProcess(argv, child.returncode, out, err)


class LeadRetirement(RetirementFixture):
    """The retirement of the lead after a rotation, whose thread is not the one that the shared fixture names."""

    def answer(self, request):
        result = super().answer(request)
        return {**result, "currentThreadId": self.host.lead} if request["kind"] == "identity" else result


class Transfer(LeadFixture):
    def competition(self, rival, *, expected):
        self.start()
        pending = self.prepare_rotation()
        child = self.launch_rotation(pending)
        duplicate = "mcp:launch:duplicate"
        self.host.add(duplicate, runCount=0)
        self.host.message(duplicate, pending["hostCall"]["args"]["message"], senderThreadId=LEAD)
        accept = self.accept_args(pending, child, "--no-send")
        other = (self.rotation_args("cancel") if rival == "cancel"
                 else self.accept_args(pending, duplicate, "--no-send"))
        first, second = (other, accept) if expected == "cancelled" else (accept, other)
        with self.replace_barrier(first, "before") as (winner, release):
            args = [sys.executable, "-B", FLOW, *second]
            with subprocess.Popen(list(map(str, args)), cwd=self.repo, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as loser:
                release()
                self.outcome(collect(winner, first), expected)
                self.refused_rotation(collect(loser, second))
        self.assertEqual(self.record()["leadThreadId"], LEAD if expected == "cancelled" else child)
        self.assertEqual(len(self.record()["previousLeads"]), int(expected == "accepted"))

    def test_two_accepts_have_one_winner(self):
        self.competition("accept", expected="accepted")

    def test_accept_against_cancel(self):
        for winner in ("accepted", "cancelled"):
            with self.subTest(winner=winner):
                self.competition("cancel", expected=winner)

    def test_role_that_appears_under_the_lock_is_refused(self):
        """The accepting thread becomes the lead of another slot while `accept` waits for the shared lock."""
        self.start()
        pending = self.prepare_rotation()
        child = self.launch_rotation(pending)
        stream = ("--stream", "second")
        self.bootstrap(lead="other-lead", dispatcher=None, extra=stream)
        accept = self.accept_args(pending, child, "--no-send")
        before = self.snapshot()
        takeover = ("group", "bootstrap", "--target", "main", "--project", self.project, "--lead", child,
                    "--takeover", "--no-send", "--no-inherit-prefs", *stream)
        second = group_store.group_path(self.repo, REF, "second")
        with self.replace_barrier(takeover, "before", second) as (winner, release):
            with subprocess.Popen(list(map(str, [sys.executable, "-B", FLOW, *accept])), cwd=self.repo, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as waiting:
                with self.assertRaises(subprocess.TimeoutExpired):
                    waiting.wait(timeout=2)
                release()
                self.okay(collect(winner, takeover))
                self.refused_rotation(collect(waiting, accept), "role_conflict")
        self.assertEqual(self.snapshot(), before)


class LateWrites(LeadFixture):
    def test_takeover_and_close_with_a_stuck_rotation(self):
        for phase in ("pending", "cancelled", "pin", "wait", "messages", "patrol", "watches", "archive"):
            with self.subTest(phase=phase):
                self.start(enable=phase == "patrol")
                if phase == "watches":
                    self.host.add_pr(1)
                pending = self.prepare_rotation()
                if phase == "cancelled":
                    self.outcome(self.rotation("cancel"), "cancelled")
                elif phase not in ("pending", "cancelled"):
                    self.accept_rotation(pending, self.launch_rotation(pending))
                    if phase != "wait":
                        self.host.finish(LEAD)
                    if phase != "pin":
                        self.pin()
                    if phase == "messages":
                        self.host.say("Unreviewed instruction", LEAD)
                        self.host.finish(LEAD)
                    plan, _ = self.check_plan()
                    expected = {"pin": "not_pinned", "wait": "lead_active", "messages": "messages_open",
                                "patrol": "patrol_open", "watches": "continuation_missing",
                                "archive": "still_pinned"}
                    self.entry(plan, expected[phase])
                self.takeover("third")
                self.close(self.gid, lead="third")
                self.assertIsNotNone(self.record().get("closedAt"))

    def test_late_submit_of_the_former_lead(self):
        self.start()
        self.rotate()
        for lead in (None, LEAD):
            with self.subTest(lead=lead):
                payload = dict(version=1, groupId=self.gid, targetRef=REF, commandId="late",
                               op="task.launch", taskId="late-task", authSource="user-confirmed",
                               evidenceRef="user:approved", transportMode="local-direct-legacy")
                before = self.snapshot()
                result = self.command("group", "submit", "--no-send", "--file", self.file(payload),
                                      *(("--lead", lead) if lead else ()))
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(self.snapshot(), before)
        self.submit_cli("live", lead=self.lead)

    def test_late_bind_of_the_former_lead(self):
        """The first bind, a new link and a rotation of the Dispatcher are writes of the lead."""
        dispatcher = "dispatcher-of-the-new-lead"
        link = ("--dispatcher-link", "[Late](t3-thread://v2/local/late)")
        rotation = ("--rotate", "--dead-evidence", "gone")
        for bound in (False, True):
            self.start(**({} if bound else {"dispatcher": None}))
            present = self.record()["activeDispatcherThreadId"]
            self.assertIs(bool(present), bound)
            changes = [(present, link), (dispatcher, rotation)] if bound else [(dispatcher, link)]

            def bind(change, lead):
                return self.command("group", "bind-dispatcher", "--group", self.gid, "--dispatcher", change[0],
                                    *change[1], *(("--lead", lead) if lead else ()))
            before = self.snapshot()
            self.assertNotEqual(bind(changes[0], "foreign").returncode, 0)
            self.assertEqual(self.snapshot(), before)
            self.rotate()
            for change in changes:
                for lead in (None, LEAD):
                    with self.subTest(bound=bound, change=change, lead=lead):
                        before = self.snapshot()
                        self.assertNotEqual(bind(change, lead).returncode, 0)
                        self.assertEqual(self.snapshot(), before)
                self.okay(bind(change, self.lead))
            self.assertEqual(self.record()["activeDispatcherThreadId"], dispatcher)

    def writer_args(self):
        patrol = dict(threadsChecked=0, forgottenReportsRecovered=0, autoDecisionsMade=0,
                      pendingAdded=0, summary="No work", activeThreads=[])
        decision = dict(category="peer-inquiry", threadId=LEAD, threadLink=self.host.thread(LEAD)["link"],
                        summary="Ask the other lead", availableOptions=["Ask", "Skip"], recommendedChoice="Ask",
                        riskLevel="low", rationale="One bounded question", evidence={"id": "test"},
                        dedupeKey="decision:test")
        return {
            "enable": ("--target-branch", "main"),
            "bind-schedule": ("--scheduled-task-id", "schedule-1"),
            "record-decision": ("--json", json.dumps(decision)),
            "queue-pending": ("--json", json.dumps(PENDING)),
            "record-patrol": ("--json", json.dumps(patrol)),
            "disable": ("--schedule-cleanup-status", "deleted"),
        }

    def reject_writer(self, name, *args):
        before = self.snapshot()
        result = self.auto_raw(name, *args)
        self.assertEqual(result.returncode, 2, (name, result.stdout, result.stderr))
        self.assertIn("--lead", result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_session_writers_need_the_live_lead(self):
        for rotate in (False, True):
            with self.subTest(rotated=rotate):
                self.start(enable=True)
                if rotate:
                    self.rotate()
                for writer, options in self.writer_args().items():
                    selectors = [self.slot]
                    if writer != "enable":
                        selectors.append(("--session", self.sid))
                    for selector in selectors:
                        with self.subTest(writer=writer, selector=selector):
                            invalid_lead = LEAD if rotate else "foreign"
                            self.reject_writer(writer, *selector, *options, "--lead", invalid_lead)
                            if rotate:
                                self.reject_writer(writer, *selector, *options)
                    self.okay(self.auto_raw(writer, *self.slot, *options, "--lead", self.lead))
                    if not rotate:
                        self.okay(self.auto_raw(writer, *self.slot, *options))

    def test_enable_of_the_former_lead_around_accept(self):
        self.start()
        pending = self.prepare_rotation()
        child = self.launch_rotation(pending)
        # Create the lock path independently of enabling the session.
        self.session_lock.parent.mkdir(parents=True, exist_ok=True)
        self.session_lock.touch(mode=0o600, exist_ok=True)
        adapter = self.tmp / "accept-at-session-lock.py"
        adapter.write_text(LOCK_ADAPTER.format(script=str(FLOW)))
        self.env = os.environ.copy()
        args = self.accept_args(pending, child, "--no-send")
        real_perl = shutil.which("perl")
        self.assertIsNotNone(real_perl)
        reader, ready = os.pipe()
        release, writer = os.pipe()
        shim = self.bin / "perl"
        shim.write_text(f"""#!{sys.executable} -B
import os, sys
if os.environ.get("T3_AUTO_LOCK_HELD") == "1" and "enable" in sys.argv[1:]:
    os.write({ready}, b"1")
    if os.read({release}, 1) != b"g":
        sys.exit(88)
os.execv({real_perl!r}, [{real_perl!r}, *sys.argv[1:]])
""")
        shim.chmod(0o700)
        argv = ["bash", SCRIPTS / "t3-autonomous-state.sh", "enable", *self.scope,
                "--target-branch", "main", "--lead", LEAD]
        with subprocess.Popen(list(map(str, argv)), cwd=self.repo, text=True, pass_fds=(ready, release),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as enabling:
            os.close(ready)
            os.close(release)
            try:
                self.assertTrue(select.select([reader], [], [], 20)[0], "enable must reach the session write")
                self.assertEqual(os.read(reader, 1), b"1", "the former lead must hold the session lock")
                process = ProcessBarrier(self, adapter, "before-lock", self.session_lock.stat().st_ino, args)
                process.ready()
                process.release_child()
                self.assertEqual(self.record()["leadThreadId"], LEAD)
                self.assertFalse(self.session_path.exists())
                os.write(writer, b"g")
                self.okay(collect(enabling, argv))
                before = self.session_path.read_bytes()
                self.outcome(process.finish(released=True), "accepted")
            finally:
                if enabling.poll() is None:
                    enabling.kill()
                os.close(reader)
                os.close(writer)
                shim.unlink()
        self.lead = child
        self.assertEqual(self.session_path.read_bytes(), before)
        self.reject_writer("enable", *self.scope, "--target-branch", "main", "--lead", LEAD)
        self.outcome(self.rotation("finish", "--waive", "Confirmed"), "finished")
        self.prepare_rotation(confirmation="message:second")
        self.outcome(self.rotation("cancel"), "cancelled")
        self.reject_writer("enable", *self.scope, "--target-branch", "main")
        self.okay(self.auto_raw("enable", *self.scope, "--coordinator", self.record()["groupScopeId"],
                                "--target-branch", "main", "--lead", child))

    def test_every_session_writer_and_caller_is_known(self):
        source = (SCRIPTS / "t3-autonomous-state.sh").read_text()
        branches = re.split(r"(?m)^  ([a-z][a-z-]*)\)\s*$", source)
        cases = [name for name, block in zip(branches[1::2], branches[2::2])
                 if "with_session_lock" in block]
        self.assertEqual(set(cases), set(self.writer_args()))
        root = SCRIPTS.parent
        callers = set()
        for path in root.rglob("*.py"):
            relative = path.relative_to(root)
            if relative.parts[0] in ("tests", "benchmarks"):
                continue
            text = path.read_text()
            if "t3-autonomous-state.sh" in text and any(re.search(rf'[\x22\x27]{writer}[\x22\x27],\s*[\x22\x27]--', text)
                                                       for writer in self.writer_args()):
                callers.add(str(relative))
        expected = {"inquiry/sessions.py", "retirement/phases.py", "crossrepo/guard.py"}
        self.assertEqual(callers, expected)
        self.start()
        self.reject_writer("enable", "--coordinator", "standalone",
                           "--target-branch", "main", "--lead", LEAD)

    def test_callers_pass_the_live_lead(self):
        self.start(enable=True, project=PROJECT_A)
        peer = self.peer_fixture()
        self.rotate()
        routed = peer.dispatch(self.gid)
        self.assertIn("queuePending", routed, routed)
        argv = routed["queuePending"]
        self.assertIn("--lead", argv, argv)
        self.assertEqual(argv[argv.index("--lead") + 1], self.lead)

        self.move_patrol(enabled=True)
        retirement = LeadRetirement()
        retirement.tmp, retirement.repo, retirement.repos = self.tmp, self.repo, self.repos
        retirement.host, retirement.outputs = self.host, 0
        self.host.lead = self.lead
        flags = ("--thread", self.lead)
        accepted = retirement.accepts([f"session_enabled:{self.sid}"])
        plan = retirement.retire("preflight", *flags, "--evidence", retirement.evidence(thread=self.lead),
                                 *accepted)
        self.assertEqual(plan["verdict"], "clean", plan)
        self.host.reply(self.lead, "\n".join(plan["mustInclude"]))
        self.host.say(plan["code"], self.lead)
        confirmed = retirement.retire("confirm", *flags, "--plan", plan["digest"],
                                      "--evidence", retirement.evidence(thread=self.lead), *accepted)
        self.assertTrue(confirmed["confirmed"])
        result = None
        for _ in range(12):
            step = retirement.retire("next", *flags, "--evidence", retirement.evidence(thread=self.lead),
                                     *(("--result", result) if result else ()))
            self.assertEqual(step["state"], "action", step)
            action = step["action"]
            if action["kind"] == "command" and "disable" in action["argv"]:
                args = action["argv"]
                self.assertIn("--lead", args, action)
                self.assertEqual(args[args.index("--lead") + 1], self.lead)
                break
            result = retirement.perform(action)
        else:
            self.fail("the retirement plan must produce its grouped session disable command")

    def peer_fixture(self):
        peer = PeerFixture()
        peer.tmp, peer.repo, peer.repos = self.tmp, self.repo, self.repos
        peer.other = self.new_repo("peer")
        peer.clock = self.tmp
        peer.source_gid = self.gid
        peer.target(dispatcher="peer-dispatcher")
        peer.projects = peer.saved(peer.listing(peer.rows()))
        return peer

    def test_late_bookkeeping_keeps_the_rebound_entries(self):
        self.start()
        self.notice()
        before = {entry["outboxId"] for entry in self.record()["outbox"]}
        self.rotate()
        current = {entry["outboxId"] for entry in self.record()["outbox"] if not entry["acked"]} - before
        self.assertTrue(current)
        for item in before:
            self.flow("group", "pending-deliveries", "--group", self.gid, "--ack", item, "--no-send")
        self.flow("group", "pending-deliveries", "--group", self.gid, "--rebind", "--no-send")
        self.assertLessEqual(current, {entry["outboxId"] for entry in self.record()["outbox"] if not entry["acked"]})
        self.submit_cli("dispatch", lead=self.lead)
        self.assertTrue(self.acknowledge("command.wake"))

    def test_inquiry_across_a_rotation_gets_one_outcome(self):
        self.start(enable=True, project=PROJECT_A)
        peer = self.peer_fixture()
        issued = peer.issue()
        before = self.state()
        self.host.add(LEAD_B, project="project-b", runCount=0)
        self.host.answer(issued["hostCall"], LEAD)
        self.rotate()
        envelope = peer.envelope()
        self.host.reply(LEAD_B, peer.reply_text(envelope))
        self.host.finish(LEAD_B)
        target = self.host.pages(LEAD_B)[0]
        target["thread"].update(projectId=envelope["target"]["projectId"])
        read = peer.saved(target)
        argv = [sys.executable, "-B", INQUIRY, "collect", "--group", self.gid, "--lead", self.lead,
                "--event", EVENT, "--read", f"{LEAD_B}={read}"]
        first = self.json_output(self.run_cli(argv))
        self.assertIs(first["terminal"], True)
        after = self.state()
        self.assertEqual(after["sessionId"], before["sessionId"])
        original = [row for row in before["autoDecisions"] if row.get("threadId") == LEAD]
        self.assertTrue(original)
        added = [row for row in after["autoDecisions"] if row not in before["autoDecisions"]]
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["threadId"], LEAD)
        self.assertTrue(added[0]["dedupeKey"])
        self.assertNotEqual(added[0]["dedupeKey"], original[0]["dedupeKey"])
        self.json_output(self.run_cli(argv))
        audit = self.json_output(self.run_cli([sys.executable, "-B", INQUIRY, "audit", "--group",
                                              self.gid, "--lead", self.lead]))
        self.assertEqual(audit["pending"], 0)
        stored = [json.loads(path.read_text())["audit"]["outcome"]
                  for path in (self.repo / ".git/t3-peer-inquiry-v1/sent").glob("*.json")]
        self.assertEqual(stored, ["written"])
        self.assertEqual(self.state()["autoDecisions"], after["autoDecisions"])
        self.reject_writer("record-decision", *self.slot, "--json", json.dumps(added[0]), "--lead", LEAD)


class Preserved(LeadFixture):
    def test_unrotated_and_standalone_calls_without_lead(self):
        self.start(enable=True)
        self.assertEqual(self.auto("status", *self.slot)["SESSION_ID"], self.sid)
        self.assertTrue(self.record_patrol())
        self.okay(self.auto_raw("enable", "--coordinator", "standalone", "--target-branch", "main"))
