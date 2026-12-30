"""Unit tests of the inquiry package: canonical IDs, closed shapes, the journal and the asking side."""
import contextlib
import dataclasses
import fcntl
import json
import os
import random
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

from cross_repo_support import AUTONOMOUS, DISPATCHER_B, LEAD_B, PROJECT_A, PROJECT_B, SHAPES, CrossRepoFixture, run_id
from sidebar_support import CLEANUP, LEAD, ROOT, TASK, WORKER
from autonomous_audit import panel, sessions as audit_sessions
from communication.contracts import digest
from inquiry import answering, commands, gates, journal, peers, probe, release, resuming, wire
from retirement import listings
from sidebar import records
from standing import context

CLI = ROOT / "scripts/t3-peer-inquiry.py"
PORT = {"kind": "tcp-port", "id": "3000"}
UDID = "0a1b2c3d-0000-1111-2222-333344445555"
PEER = {"projectId": "project-b", "groupId": "group-b", "leadThreadId": "lead-b"}
SOURCE = {"projectId": "project-a", "groupId": "group-a", "leadThreadId": "lead-a"}


def question(**fields):
    """A stored question whose send was ordered."""
    subject = fields.pop("subject", {**PORT, "details": {}})
    kind = wire.OCCUPANCY if "id" in subject else wire.FACT
    now = time.time()
    return {"inquiryId": wire.inquiry_id("group-a", "event-1", PEER, kind, subject), "eventId": "event-1", "kind": kind,
            "subject": subject, "source": SOURCE, "target": PEER, "createdAt": wire.iso(now),
            "deadline": wire.iso(now + 90), **fields}


class CanonicalIds(unittest.TestCase):
    def test_aliases_have_one_id_or_are_refused(self):
        folder = os.path.realpath("/tmp")
        for kind, name, expected in (
            ("tcp-port", "3000", "3000"), ("tcp-port", "65535", "65535"),
            ("lockfile", "/tmp/a.lock", f"{folder}/a.lock"), ("lockfile", f"{folder}/x/../a.lock", f"{folder}/a.lock"),
            ("simulator", UDID, UDID.upper()), ("gpu", "Card 1", "Card 1"),
        ):
            with self.subTest(kind=kind, name=name):
                self.assertEqual(wire.canonical(kind, name), {"kind": kind, "id": expected})
        for kind, name in (("tcp-port", "03000"), ("tcp-port", "localhost:3000"), ("tcp-port", "0"), ("tcp-port", "65536"),
                           ("tcp-port", "http://localhost:3000"), ("tcp-port", " 3000"), ("tcp-port", "３０００"),
                           ("lockfile", "a.lock"), ("lockfile", "/tmp/"), ("lockfile", "/tmp/.."), ("simulator", "x"),
                           ("Port", "1"), ("gpu", "x" * 501), ("gpu", "a\nb"), ("gpu", "")):
            with self.subTest(kind=kind, name=name), self.assertRaises(ValueError):
                wire.canonical(kind, name)

    def test_only_the_canonical_form_is_accepted_from_a_peer(self):
        self.assertTrue(wire.is_canonical(PORT))
        for resource in ({"kind": "simulator", "id": UDID}, {"kind": "tcp-port", "id": "03000"},
                         {"kind": "lockfile", "id": "/tmp/../tmp/a.lock"}):
            self.assertFalse(wire.is_canonical(resource), resource)

    def test_reserved_texts(self):
        for text in ("resume-after-peer-fact", " \n resume-after-verified-release tcp-port 3000"):
            self.assertTrue(wire.reserved(text))
        for text in (None, "", "continue on port 3001", "please resume-after-peer-fact"):
            self.assertFalse(wire.reserved(text))


class ClosedShapes(unittest.TestCase):
    def refusal(self, change=None, *, marked=None, raw=None):
        record = question()
        text = wire.render_inquiry(record)
        data = json.loads(text.splitlines()[-1])
        if change:
            change(data)
        parsed = wire.parse_inquiry(raw or "x\n" + json.dumps(data))
        return wire.refusal(parsed, marked or wire.marked_id(text), PEER)

    def test_each_refusal(self):
        self.assertIsNone(self.refusal())
        for expected, change in (
            ("unsupported_version", lambda d: d.update(version=2)), ("unsupported_version", lambda d: d.update(version=True)),
            ("hop_limit", lambda d: d.update(hop=0)), ("hop_limit", lambda d: d.update(hop=True)),
            ("hop_limit", lambda d: d.update(maxHops="1")), ("hop_limit", lambda d: d.update(maxHops=2)),
            ("invalid_inquiry", lambda d: d.update(extra=1)), ("invalid_inquiry", lambda d: d.pop("deadline")),
            ("invalid_inquiry", lambda d: d.update(deadline="2026-01-01T00:00:00Z")),
            ("invalid_inquiry", lambda d: d["resource"].update(id="3001")),
            ("invalid_inquiry", lambda d: d["resource"].update(details={"a": []})),
            ("invalid_inquiry", lambda d: d["target"].update(extra="x")),
            ("invalid_inquiry", lambda d: d.update(kind="readonly-fact")),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(self.refusal(change), expected)
        self.assertEqual(self.refusal(marked="pi-other"), "invalid_inquiry")

    def test_another_target_with_its_own_id_is_wrong(self):
        other = {**PEER, "groupId": "group-c"}
        subject = {**PORT, "details": {}}
        record = question(target=other, inquiryId=wire.inquiry_id("group-a", "event-1", other, wire.OCCUPANCY, subject))
        text = wire.render_inquiry(record)
        self.assertEqual(wire.refusal(wire.parse_inquiry(text), wire.marked_id(text), PEER), "wrong_target")

    def test_text_that_is_no_inquiry(self):
        for text in ("x", "x\n[]", 'x\n{"source": {}}', 'x\n{"source": {"a": 1}, "source": {}}', "x\nNaN"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                wire.parse_inquiry(text)
        self.assertIsNone(wire.marked_id("> " + wire.render_inquiry(question())))

    def test_replies_must_match_the_question(self):
        record = question()
        good = wire.reply(record["inquiryId"], PEER, "not_owned", evidence={"observed": "free"})
        self.assertEqual(wire.replies_at("Note\n" + wire.render_reply(good) + "\nDone", record, 99), [good])
        for change in ({"terminal": False}, {"status": "fact_answered"}, {"status": "declined"}, {"answeredBy": SOURCE},
                       {"reason": "x"}, {"version": True}, {"extra": 1}, {"answeredAt": "now"}):
            with self.subTest(change=change):
                self.assertEqual(wire.replies_at(wire.render_reply({**good, **change}), record, 99), [])
        self.assertEqual(wire.replies_at(wire.render_reply(good), record, 0), [])
        with self.assertRaises(ValueError):
            wire.render_reply({**good, "evidence": {"answer": "x" * 8000}})


class InquiryFixture(CrossRepoFixture):
    """Repo A has the group of `LEAD`, and Repo B has the only other coordinator."""

    def setUp(self):
        super().setUp()
        self.gid = self.source()
        self.peer = self.coordinator()
        self.shift = 0

    def cli(self, *args, expected=0, env=None, cwd=None):
        shim = self.tmp / "shim"
        shim.mkdir(exist_ok=True)
        (shim / "sitecustomize.py").write_text(
            "import os, time\nreal = time.time\ntime.time = lambda: real() + float(os.environ['SHIFT'])\n")
        proc = subprocess.run([sys.executable, "-B", str(CLI), *map(str, args)], cwd=cwd or self.repo, capture_output=True,
                              text=True, env={**os.environ, "PYTHONPATH": str(shim), "SHIFT": str(self.shift), **(env or {})})
        self.assertEqual(proc.returncode, expected, (args, proc.stdout, proc.stderr))
        if expected:
            self.assertEqual(proc.stdout, "")
            self.assertRegex(proc.stderr, r"\At3-peer-inquiry: [^\n]+\n\Z")
            return proc.stderr
        self.assertEqual(len(proc.stdout.splitlines()), 1)
        return json.loads(proc.stdout)

    def side(self):
        return ["--lead", LEAD, "--group", self.gid]

    def fresh(self, value):
        path = self.file(value)
        os.utime(path, (time.time() + self.shift,) * 2)
        return path

    def projects(self, *more):
        return ["--projects", self.fresh(self.listing(self.rows(*more)))]

    def lead(self, thread=LEAD_B, **fields):
        return ["--read", f"{thread}={self.fresh(self.thread(thread, **fields))}"]

    def free_port(self):
        """A port below the ephemeral range, where no other process gets one by chance."""
        while True:
            port = random.randrange(20000, 45000)
            with socket.socket() as server:
                if server.connect_ex(("127.0.0.1", port)):
                    return port

    @contextlib.contextmanager
    def listening(self, port=0):
        """A listener of this test process. Yields its port."""
        with socket.socket() as server:
            server.bind(("127.0.0.1", int(port)))
            server.listen()
            yield str(server.getsockname()[1])

    def wrapper(self, name, script):
        """A `git`, `lsof` or `ps` in front of the real one."""
        folder = self.tmp / "wrappers"
        folder.mkdir(exist_ok=True)
        (folder / name).write_text(f"#!/bin/bash\nREAL={shutil.which(name)}\n{script}\nexec $REAL \"$@\"\n")
        (folder / name).chmod(0o755)
        return {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"}

    def pause(self, option):
        self.launch_v2_record(self.gid)
        self.edit(self.gid, lambda group: group["decisions"].update(pick={
            "decisionId": "pick", "status": "open", "taskId": TASK, "options": [option, "Use another port"],
            "originKind": "worker-pause", "originReceiptId": "receipt-1", "summary": "Blocked"}))


class Asking(InquiryFixture):
    """The asking side through the real CLI."""

    def discover(self, *args, **options):
        return self.cli("discover", *self.side(), *self.projects(), *args, **options)

    def candidate(self):
        found = self.discover("--target-project", PROJECT_B, *self.lead())
        self.assertEqual((found["outcome"], found["match"]), ("one", "selected"))
        return found["candidates"][0]

    def ask(self, *args, resource=PORT, question=None, event="event-1", by="--event", candidate=None, **options):
        subject = ("--question", self.file(question)) if question else ("--resource", self.file(resource))
        return self.cli("ask", *self.side(), *self.projects(), "--candidate", self.file(candidate or self.candidate()),
                        *self.lead(), *subject, by, event, *args, **options)

    def collect(self, *args, event="event-1", **options):
        return self.cli("collect", *self.side(), "--event", event, *args, **options)

    def page(self, sent, *texts, status="completed", at=None, started=True, ended=None, cut=False, ordinal=1, sender=LEAD,
             reach=True, queued=0):
        """The newest page of the asked lead with the marked run, or with so many `queued` messages without a run."""
        at = at or wire.iso(time.time() + self.shift)
        old = self.message("Old", position=0, ordinal=ordinal, thread=LEAD_B, updatedAt="2026-01-01T00:00:00.000Z")
        first = self.message(sent["hostCall"]["args"]["message"], position=1, ordinal=ordinal + 1, thread=LEAD_B,
                             sender=sender, updatedAt=at)
        asked = [{**first, "runId": None, "status": "queued", "position": 1 + number} for number in range(queued)] or [first]
        answers = [{**SHAPES["assistantMessage"], "position": 2 + number, "sourceThreadId": LEAD_B, "textTruncated": cut,
                    "runId": run_id(LEAD_B, ordinal + 1), "text": text, "updatedAt": at}
                   for number, text in enumerate(texts)]
        page = self.pages([*([old] if reach else []), *asked, *answers], self.other, thread=LEAD_B)[0]["page"]
        page["earlierPosition"] = None if reach else 0
        for run in page["recentRuns"]:
            run.update(status=status if run["ordinal"] == ordinal + 1 else "completed", startedAt=at if started else None,
                       completedAt=ended or (at if status == "completed" else None))
        return ["--read", f"{LEAD_B}={self.fresh(page)}"]

    def deleted(self):
        return ["--read", f"{LEAD_B}={self.fresh(SHAPES['deletedThread'])}"]

    def stored(self):
        """The bytes of all questions of this side."""
        return {path.name: path.read_bytes() for path in (self.repo / ".git" / journal.DIRECTORY / "sent").glob("*.json")}

    def answer(self, sent, status="not_owned", **fields):
        return wire.render_reply(wire.reply(sent["inquiryId"], sent["target"], status, **fields))

    # ---- discover ----
    def test_discover_outcomes(self):
        port = self.file({**PORT, "id": str(self.free_port())})
        self.assertEqual(self.discover("--resource", port)["outcome"], "evidence_required")
        found = self.discover("--resource", port, *self.lead())
        self.assertEqual((found["outcome"], found["match"]), ("one", "only_peer"))
        for state in ("archived", "settled"):
            self.assertEqual(self.discover("--resource", port, *self.lead(**{state: True}))["outcome"], "none")
        self.assertEqual(self.discover("--resource", port, "--scope", "same-repo")["outcome"], "none")
        self.assertEqual(self.discover("--target-project", PROJECT_A)["outcome"], "none")
        self.assertEqual(self.discover("--target-project", PROJECT_B, "--environment", "env-other")["outcome"], "remote_only")
        self.discover("--target-project", "unknown", expected=2)

    def test_an_uninspectable_project_blocks_only_unproven_answers(self):
        gone = self.project("project-gone", self.tmp / "gone")
        port = self.file({**PORT, "id": str(self.free_port())})
        found = self.cli("discover", *self.side(), *self.projects(gone), "--resource", port, *self.lead())
        self.assertEqual((found["outcome"], found["unchecked"][0]["projectId"]), ("incomplete", "project-gone"))
        found = self.cli("discover", *self.side(), *self.projects(gone), "--target-project", PROJECT_B, *self.lead())
        self.assertEqual(found["outcome"], "one")
        found = self.cli("discover", *self.side(), *self.projects(gone), "--target-project", "project-gone")
        self.assertEqual(found["outcome"], "incomplete")

    def test_a_visible_holder_without_a_record_is_no_peer(self):
        with self.listening() as port:
            resource = self.file({**PORT, "id": port})
            # Without a row of `lsof` the port looks like one of another account.
            for env in ({}, self.wrapper("lsof", "exit 1")):
                with self.subTest(env=env):
                    found = self.discover("--resource", resource, *self.lead(), env=env)
                    self.assertEqual((found["outcome"], found.get("holder")), ("none", "unrecorded"))
        path = self.tmp / "app.lock"
        ended = subprocess.Popen(["true"])
        ended.wait()
        for pid, expected in ((os.getpid(), ("none", "unrecorded", None)), (ended.pid, ("one", None, "only_peer"))):
            with self.subTest(expected=expected):
                path.write_text(str(pid))
                found = self.discover("--resource", self.file({"kind": "lockfile", "id": str(path)}), *self.lead())
                self.assertEqual((found["outcome"], found.get("holder"), found.get("match")), expected)

    # ---- ask ----
    def test_one_event_orders_one_send(self):
        sent = self.ask()
        self.assertEqual(sent["outcome"], "ready")
        call = sent["hostCall"]
        self.assertEqual((call["tool"], call["args"]["mode"], call["args"]["threadId"]), ("t3_thread_send", "queue", LEAD_B))
        self.assertEqual(wire.moment(sent["sendBefore"]) - wire.moment(sent["deadline"]), 15 - 90)
        again = self.ask()
        self.assertEqual((again["outcome"], again["issuedCall"]), ("already_asked", call))
        self.assertEqual(self.ask(resource={**PORT, "id": "3001"})["inquiryId"], sent["inquiryId"])
        self.assertEqual(self.ask(resource={**PORT, "id": "3001"})["outcome"], "event_conflict")
        self.ask(resource={**PORT, "id": "03000"}, event="event-2", expected=2)

    def test_wait_option(self):
        for number, (value, env, seconds) in enumerate(((None, {}, 90), ("30", {}, 30), ("300", {}, 300),
                                                        (None, {"T3_PEER_INQUIRY_WAIT_SECONDS": "45"}, 45),
                                                        ("60", {"T3_PEER_INQUIRY_WAIT_SECONDS": "45"}, 60))):
            sent = self.ask(*(["--wait-seconds", value] if value else []), event=f"event-{number}", env=env)
            self.assertEqual(wire.moment(sent["deadline"]) - wire.moment(sent["sendBefore"]), seconds - 15)
        for value in ("29", "301", "90.0", "+90", "x"):
            self.ask("--wait-seconds", value, event="event-x", expected=2)

    def test_changed_targets_and_damage(self):
        row = self.candidate()
        self.assertEqual(self.ask(candidate={**row, "threadId": "other"})["reason"], "lead_changed")
        self.assertEqual(self.ask(candidate={**row, "groupId": "other"})["reason"], "group_closed")
        self.ask(candidate={**row, "extra": 1}, expected=2)
        self.ask()
        record = next((self.repo / ".git" / journal.DIRECTORY / "sent").glob("*.json"))
        record.write_text("{}")
        self.ask(expected=2)
        self.collect(expected=2)
        self.assertEqual(record.read_text(), "{}")

    def test_a_question_cannot_use_a_pause_for_a_release(self):
        self.pause("resume-after-verified-release tcp-port 3000")
        asked = {"question": "Is it merged?"}
        self.assertIn("another subject", self.ask(question=asked, event="pick", by="--decision", expected=2))
        self.edit(self.gid, lambda group: group["decisions"]["pick"].update(options=["resume-after-peer-fact", "Stop"]))
        self.assertEqual(self.ask(question=asked, event="pick", by="--decision")["outcome"], "ready")

    # ---- collect ----
    def test_waits_stop_at_the_deadline(self):
        self.ask()
        for shift, limit in ((0, 45000), (60, 30000)):
            self.shift = shift
            step = self.collect("--run-id", "run:thread:b:ordinal:2")
            self.assertEqual((step["outcome"], step["calls"][0]["tool"]), ("waiting", "t3_thread_wait"))
            self.assertLessEqual(step["calls"][0]["args"]["timeoutMs"], limit)
        self.collect("--run-id", "run:thread:b:ordinal:3", expected=2)
        self.shift = 91
        self.assertEqual(self.collect()["calls"][0]["tool"], "t3_thread_read")
        self.shift = 121
        final = self.collect()
        self.assertEqual((final["outcome"], final["reason"], final["terminal"]), ("timeout", "not_finished", True))

    def test_state_table(self):
        cases = (
            ("one reply", lambda s: self.page(s, self.answer(s)), ("not_owned", None)),
            ("a reply before another message", lambda s: self.page(s, self.answer(s), "Done"), ("not_owned", None)),
            ("a split reply", lambda s: self.page(s, *self.halves(self.answer(s))), ("not_owned", None)),
            ("two replies", lambda s: self.page(s, self.answer(s), self.answer(s, "declined", reason="x")),
             ("unreachable", "no_valid_reply")),
            ("no reply", lambda s: self.page(s, "Hello"), ("unreachable", "no_valid_reply")),
            ("a cut text", lambda s: self.page(s, self.answer(s), cut=True), ("unreachable", "evidence_incomplete")),
            ("a failed run", lambda s: self.page(s, status="failed"), ("unreachable", "run_failed")),
            ("no reach", lambda s: self.page(s, self.answer(s), reach=False), ("unreachable", "evidence_incomplete")),
            ("another sender", lambda s: self.page(s, self.answer(s), sender="other"), ("unreachable", "delivery_unproven")),
        )
        for number, (name, page, expected) in enumerate(cases):
            with self.subTest(name):
                sent = self.ask(event=f"case-{number}")
                final = self.collect(*page(sent), event=f"case-{number}")
                self.assertEqual((final["outcome"], final["reason"]), expected)
                self.assertEqual(self.collect(event=f"case-{number}"), final)

    def halves(self, text):
        return text[:len(text) // 2], text[len(text) // 2:]

    def test_send_failures_are_final(self):
        for reason in ("expired", "refused"):
            self.ask(event=reason)
            final = self.collect("--send-failed", reason, event=reason)
            self.assertEqual((final["outcome"], final["reason"]), ("unreachable", f"send_{reason}"))

    def test_a_run_id_and_a_failed_send_exclude_each_other(self):
        self.ask()
        before = self.stored()
        self.collect("--run-id", run_id(LEAD_B, 2), "--send-failed", "refused", expected=2)
        self.assertEqual(self.stored(), before)

    def test_a_deleted_target_ends_an_open_question_only(self):
        for event, args, reason in (("sent", (), "delivery_unproven"),
                                    ("running", ("--run-id", run_id(LEAD_B, 2)), "evidence_incomplete")):
            with self.subTest(event):
                self.ask(event=event)
                final = self.collect(*args, *self.deleted(), event=event)
                self.assertEqual((final["outcome"], final["reason"]), ("unreachable", reason))
                self.assertEqual(self.collect(*self.deleted(), event=event), final)
        sent = self.ask(event="answered")
        final = self.collect(*self.page(sent, self.answer(sent)), event="answered")
        self.assertEqual(self.collect(*self.deleted(), event="answered"), final)

    def test_a_queued_message_is_pending_until_the_deadline(self):
        sent = self.ask()
        before = self.stored()
        for _ in range(2):
            step = self.collect(*self.page(sent, queued=1))
            self.assertEqual((step["outcome"], step["readAfterEnd"]["tool"]), ("waiting", "t3_thread_read"))
            # It waits for the run that keeps the thread busy instead of reading again and again.
            call, = step["calls"]
            self.assertEqual((call["tool"], set(call["args"])), ("t3_thread_wait", {"threadId", "timeoutMs"}))
            self.assertTrue(1000 < call["args"]["timeoutMs"] <= 45000)
            self.assertEqual(self.stored(), before)
        self.assertEqual(self.collect(*self.page(sent, self.answer(sent)))["outcome"], "not_owned")
        for event, queued, shift in (("two", 2, 0), ("late", 1, 91)):
            with self.subTest(event):
                self.shift = 0
                sent = self.ask(event=event)
                self.shift = shift
                final = self.collect(*self.page(sent, queued=queued), event=event)
                self.assertEqual((final["outcome"], final["reason"]), ("unreachable", "delivery_unproven"))

    def test_a_release_continues_only_while_the_resource_is_free(self):
        port = str(self.free_port())
        self.pause(f"resume-after-verified-release tcp-port {port}")
        sent = self.ask(resource={**PORT, "id": port}, event="pick", by="--decision")
        free = self.collect(*self.page(sent, self.answer(sent, "released")), event="pick")
        self.assertEqual((free["outcome"], free["resourceNow"]), ("released", "free"))
        before, submit = self.stored(), ("submit", "--file", self.file(free["resume"]["command"]), "--no-send")
        with self.listening(port):
            self.assertEqual(self.collect(event="pick"), {**free, "resourceNow": "busy", "resume": None})
            self.assertIn("not free any more", self.refused(*submit))
        self.assertEqual((self.collect(event="pick"), self.stored()), (free, before))
        self.assertFalse(self.flow("group", *submit)["idempotent"])
        with self.listening(port):
            self.assertTrue(self.flow("group", *submit)["idempotent"])

    def test_a_late_reply_only_adds_a_mark(self):
        sent = self.ask()
        self.shift = 100
        page = self.page(sent, self.answer(sent))
        final = self.collect(*page)
        self.assertEqual((final["outcome"], final["reason"], final["reply"]), ("timeout", "not_started", None))
        final = self.collect(*page)
        self.assertEqual((final["outcome"], final["late"]), ("timeout", True))

    def test_the_session_gets_the_entry_and_its_outcome(self):
        session = self.enable(self.gid)["SESSION_ID"]
        sent = self.ask()
        self.collect("--send-failed", "expired")
        shown = json.loads(self.run_process(["bash", AUTONOMOUS, "show", "--group", self.gid, "--target-ref",
                                             "refs/heads/main", "--session", session], self.repo))
        key = f"peer-inquiry-{sent['inquiryId']}"
        self.assertEqual([row["dedupeKey"] for row in shown["autoDecisions"]], [key, f"{key}-outcome"])


LISTENER = """
import socket, sys, time
servers = []
for port in sys.argv[1:]:
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", int(port)))
    server.listen()
    servers.append(server)
print("ready", flush=True)
time.sleep(60)
"""


class OwnerFixture(InquiryFixture):
    """`LEAD` owns a task with a real worktree. The lead of Repo B asks. The test starts every holder itself."""

    def setUp(self):
        super().setUp()
        self.git(self.repo, "worktree", "add", "-q", "-b", "feat/task", self.worktree, "main")
        self.run_process(["bash", ROOT / "scripts/t3-workflow-state.sh", "init"], self.worktree, data="")
        self.port = str(self.free_port())
        self.peer_row = {"projectId": PROJECT_B, "groupId": self.peer, "leadThreadId": LEAD_B}
        self.own_row = {"projectId": PROJECT_A, "groupId": self.gid, "leadThreadId": LEAD}
        self.pulls, self.replaced = {}, {}
        self.host.add(LEAD, project=PROJECT_A, status="running", activeRunId=run_id(LEAD, 2), latestRunId=run_id(LEAD, 2),
                      runCount=2)

    def start(self, code, *args, cwd=None):
        """A process of this test without a terminal. It ends with the test."""
        process = subprocess.Popen([sys.executable, "-c", code, *map(str, args)], cwd=cwd or self.worktree, text=True,
                                   stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline(), "ready\n")
        return process

    def listener(self, *ports, cwd=None):
        return self.start(LISTENER, *(ports or [self.port]), cwd=cwd)

    def register(self, name=None, kind="tcp-port", lifetime="task", *more, cwd=None, expected=0):
        return self.cli("register", "--kind", kind, "--id", name or self.port, "--lifetime", lifetime, *more,
                        cwd=cwd or self.worktree, expected=expected)

    def open_task(self):
        self.launch_v2_record(self.gid)

    def finish_task(self, local_v2=True):
        """The Worker of the open task ends, and its cleanup is settled."""
        if not local_v2:
            with unittest.mock.patch.object(self, "launch_record", lambda gid, **_fields: self.bind_worker(
                    gid, status="completed")):
                return self.cleaned(self.gid, project=PROJECT_A)
        launch, self.launch_v2_record = self.launch_v2_record, lambda gid, **fields: self.flow_record(
            f"group-{gid}", gid=gid, **fields)
        try:
            return self.cleaned(self.gid, project=PROJECT_A, local_v2=True)
        finally:
            self.launch_v2_record = launch

    def settled_listener(self, lifetime="task"):
        """A listener of a task whose cleanup left it behind."""
        self.open_task()
        process = self.listener()
        self.register(lifetime=lifetime)
        self.finish_task()
        return process

    def inquiry(self, resource=None, event="event-1", **fields):
        subject = {**(resource or {"kind": "tcp-port", "id": self.port}), "details": {}} if "subject" not in fields else (
            fields.pop("subject"))
        kind = wire.OCCUPANCY if "id" in subject else wire.FACT
        return wire.render_inquiry({
            **question(subject=subject), "eventId": event, "source": self.peer_row, "target": self.own_row,
            "inquiryId": wire.inquiry_id(self.peer, event, self.own_row, kind, subject), **fields})

    def own_page(self, message, **fields):
        old = self.message("Old", position=0, ordinal=1, thread=LEAD)
        first = {**self.message(message, position=1, ordinal=2, thread=LEAD, sender=LEAD_B), **fields}
        page = self.pages([old, first], self.repo, thread=LEAD)[0]["page"]
        page["thread"].update(self.host.read(LEAD)["thread"], activeRunId=run_id(LEAD, 2))
        return page

    def provide(self, call):
        """The host result of one read-only call."""
        args = call["args"]
        if call["tool"] == "t3_thread_list":
            return self.host.list(project=args["projectId"])
        if call["tool"] == "pull_request_read":
            return self.pulls[args["number"]]
        thread = args["threadId"]
        return self.replaced.get(thread) or (self.thread(LEAD_B) if thread == LEAD_B else self.host.read(thread))

    def answer(self, text=None, *more, expected=0, page=None, rounds=5, env=None):
        """Run `answer` and make its read-only calls until it has a result."""
        given = ["--own-read", self.fresh(page or self.own_page(text or self.inquiry())),
                 "--read", f"{LEAD_B}={self.fresh(self.provide(peers.thread_call(LEAD_B)))}"]
        for _round in range(rounds):
            found = self.cli("answer", *self.side(), *self.projects(), *given, *more, expected=expected, env=env)
            if expected or found["outcome"] != "evidence_required":
                return found
            for call in found["calls"]:
                self.assertIn(call["tool"], ("t3_thread_read", "t3_thread_list", "pull_request_read"))
                option, name = call["save"].split(" ", 1)
                given += [option, f"{name}={self.fresh(self.provide(call))}"]
        return found

    def state_of(self, found):
        return self.stored(found["reply"]["inquiryId"])["state"]

    def stored(self, inquiry):
        return journal.Journal(self.repo / ".git").read(journal.RECEIVED, inquiry)


class SavedHost:
    """Host evidence of one ended Worker `worker` with the cleanup run 2."""

    def __init__(self):
        self.threads = {"worker": {"archived": False, "settled": True, "status": "completed", "latestRunId": run_id("w", 2),
                                   "activeRunId": None, "pendingRequestCount": 0, "runCount": 2, "worktreePath": "/work/a"},
                        "lead": {"worktreePath": None}}
        self.listed = {"worker": self.row(), "lead": self.row(status="running")}
        self.pulls, self.missing = {}, []

    @staticmethod
    def row(**fields):
        return {"status": "completed", "waitingForInput": False, "pendingBackgroundTasks": [], "waits": None,
                "parent": None, **fields}

    def thread(self, name):
        return self.threads.get(name, {})

    def pull_request(self, url):
        return self.pulls.get(url, "none")

    def rows(self):
        return self.listed

    def settle(self):
        if self.missing:
            raise gates.Missing(self.missing)


class Gates(unittest.TestCase):
    """One case for each condition. Every case starts from facts that pass and changes one of them."""
    PULL = "https://example.com/owner/repo/pull/7"

    def facts(self, change=None, kind="tcp-port", releasable=True):
        def process(pid, parent=1, start=1000):
            return probe.Process(pid, parent, pid, os.getuid(), False, start, "server")
        intent = {"settled": True, "taskId": "task", "commandId": "cleanup", "workerThreadId": "worker",
                  "cleanupRunId": run_id("w", 2), "expectedWorktree": "/work/a"}
        entry = {"status": "settled", "workerThreadId": "worker", "worktreePath": "/work/a", "cleanupIntent": intent}
        group = {"groupId": "own", "groupScopeId": "group-own", "status": "active", "targetRef": "refs/heads/main",
                 "tasks": {"task": entry}, "commands": {}, "decisions": {}, "leadThreadId": "lead", "project": "p"}
        repository = records.Repository("/work", None, [group])
        records._join_flows(repository)
        resource = {"kind": kind, "id": "3000" if kind == "tcp-port" else "/work/a/x.lock"}
        holder, file = process(50), {"inode": 1} if kind == "lockfile" else None
        registration = {"resource": resource, "lifetime": "task", "holder": holder.shown(), "file": file,
                        "worktree": "/work/a", "groupId": "own", "taskId": "task"}
        seen = probe.Seen("busy", holder, "/work/a", ports=frozenset(["3000"]), table={50: holder}) if (
            kind == "tcp-port") else probe.Seen("busy", file=file) if kind == "lockfile" else None
        state = {"ownership": {name: [] for name in ("allDelegates", "replaySlots", "simulators", "buildOutputs")},
                 "crState": {"prUrl": ""}, "testGate": {"activeRun": None}}
        facts = gates.Facts(group, repository, resource, ("/work/main", "/work/a"), SavedHost(), releasable, seen,
                            registration, [], repository.uses[0], state)
        if change:
            change(facts)
        return facts

    def check(self, expected, change=None, **options):
        status, reason, evidence = gates.evaluate(self.facts(change, **options))
        failed = next((gate for gate in evidence.get("gates", ()) if gate["passed"] is False), {})
        self.assertEqual((status, reason or evidence.get("observed"), failed.get("gate"), failed.get("code")), expected)

    def rebuild(self, facts, **fields):
        """The same records with another task entry or group field."""
        for name, value in fields.items():
            facts.group["tasks"]["task"][name] = value
        self.join(facts)

    def join(self, facts, flows=()):
        facts.repository.uses, facts.repository.orphans, facts.repository.flows = [], [], [("x", row) for row in flows]
        records._join_flows(facts.repository)
        facts.task = facts.repository.uses[0]

    def test_everything_passes(self):
        for kind in ("tcp-port", "lockfile"):
            with self.subTest(kind):
                status, reason, evidence = gates.evaluate(self.facts(kind=kind))
                self.assertEqual((status, reason, [gate["passed"] for gate in evidence["gates"]]),
                                 (None, None, [True] * 4))
            self.check(("declined", "no_release_adapter", 4, "no_release_adapter"), kind=kind, releasable=False)
        self.check(("declined", "no_release_adapter", 4, "no_release_adapter"), kind="gpu", releasable=False)

    def test_ownership(self):
        def unregistered(facts, **fields):
            facts.registration = facts.task = None
            facts.located = [use for use in facts.repository.uses if fields.get("located", True)]

        def other_group(facts):
            facts.registration["groupId"] = "other"

        def other_claim(facts, status="active"):
            other = {**facts.group, "groupId": "other", "groupScopeId": "group-other", "status": status}
            facts.repository.groups.append(other)
            self.join(facts)
            facts.task = next(use for use in facts.repository.uses if use.group is facts.group)

        def standalone(facts):
            self.join(facts, [{"version": 1, "task": "x", "coordinator": "c", "worker": "/work/a"}])

        contradictory = "declined", "ownership_contradictory", 1, "ownership_contradictory"
        for name, expected, change in (
            ("free", ("not_owned", "free", None, None), lambda f: setattr(f, "seen", probe.Seen("free"))),
            ("a holder of another user", ("declined", "holder_unverifiable", 1, "holder_unverifiable"),
             lambda f: setattr(f, "seen", probe.Seen("busy"))),
            ("several listeners", ("declined", "holder_unverifiable", 1, "holder_unverifiable"),
             lambda f: setattr(f, "seen", probe.Seen("busy", several=True))),
            ("no working directory", ("declined", "holder_unverifiable", 1, "holder_unverifiable"),
             lambda f: setattr(f.seen, "directory", None)),
            ("no registration", ("declined", "ownership_unproven", 1, "ownership_unproven"), unregistered),
            ("elsewhere", ("not_owned", "other_holder", None, None), lambda f: unregistered(f, located=False)),
            ("registered by another group", ("not_owned", "other_group", None, None), other_group),
            ("the task is gone", contradictory, lambda f: setattr(f, "task", None)),
            ("the main checkout", contradictory, lambda f: setattr(f, "checkouts", ("/work/a", "/work/b"))),
            ("an unregistered worktree", contradictory, lambda f: setattr(f, "checkouts", ("/work/main",))),
            ("another worktree than the task", contradictory, lambda f: f.registration.update(worktree="/work/b")),
            ("a task of another group", contradictory, other_claim),
            ("a task of a closed group", contradictory, lambda f: other_claim(f, "closed")),
            ("a standalone flow record", contradictory, standalone),
        ):
            with self.subTest(name):
                self.check(expected, change)

    def test_a_location_only_keeps_the_asker_away(self):
        def located(facts, **fields):
            self.rebuild(facts, **fields)
            facts.registration, facts.located = None, facts.repository.uses

        self.check(("in_use", None, 1, "task_open"), lambda f: located(f, status="running", cleanupIntent=None))
        self.check(("idle_retained", None, 1, "cleanup_unsettled"), lambda f: located(f, status="closed", cleanupIntent=None))
        for kind, ownership in (("lockfile", "located"), ("simulator", "recorded")):
            facts = self.facts(lambda f: located(f, status="running", cleanupIntent=None), kind=kind)
            facts.seen = None if kind == "simulator" else facts.seen
            self.assertEqual(gates.evaluate(facts)[2]["ownership"], ownership)
        self.check(("declined", "no_release_adapter", 1, "no_release_adapter"), located, kind="simulator")

    def test_lifecycle_records(self):
        def owned(kind, **row):
            return lambda f: f.state["ownership"][kind].append({"childThreadId": "", "canonicalWorktreePath": "", **row})

        def run(**fields):
            return lambda f: f.state["testGate"].update(activeRun=fields)

        def cleanup(**fields):
            return lambda f: self.rebuild(f, cleanupIntent={**f.task.intent, **fields})

        def child_task(facts, path="/work/child", **fields):
            owned("allDelegates", canonicalWorktreePath="/work/child", disposition="integrated")(facts)
            facts.group["tasks"]["task-2"] = {"status": "running", "workerThreadId": "w2", "worktreePath": path, **fields}
            self.join(facts)

        def settled_child_task(facts, path="/work/child"):
            facts.host.threads["w2"] = {**facts.host.threads["worker"], "worktreePath": path}
            facts.host.listed["w2"] = facts.host.row()
            child_task(facts, path, status="settled", cleanupIntent={
                **facts.task.intent, "taskId": "task-2", "commandId": "cleanup-2", "workerThreadId": "w2",
                "expectedWorktree": path})

        unproven = "declined", "lifecycle_unproven", 2, "records_incomplete"
        for name, expected, change in (
            ("open task in a child worktree", ("in_use", None, 2, "task_open"), child_task),
            # Its own workflow state can record a resource, a test run or a pull request that nobody read.
            ("settled task in a child worktree", unproven, settled_child_task),
            # On a volume that distinguishes case this is another folder with a state of its own.
            ("settled task in a worktree with another case", unproven, lambda f: settled_child_task(f, "/work/A")),
            ("settled task in the same worktree", (None, None, None, None), lambda f: settled_child_task(f, "/work/a")),
            ("open task", ("in_use", None, 2, "task_open"), lambda f: self.rebuild(f, status="running", cleanupIntent=None)),
            ("open command", ("in_use", None, 2, "open_command"),
             lambda f: f.group["commands"].update(c={"status": "claimed", "taskId": "task"})),
            ("own cleanup command", (None, None, None, None),
             lambda f: f.group["commands"].update(cleanup={"status": "claimed", "taskId": "task"})),
            ("open decision", ("in_use", None, 2, "open_decision"),
             lambda f: f.group["decisions"].update(d={"status": "open", "taskId": "task"})),
            ("active delegate", ("in_use", None, 2, "resource_active"),
             owned("allDelegates", terminalState="active", disposition="integrated")),
            ("active simulator", ("in_use", None, 2, "resource_active"), owned("simulators", disposition="active")),
            ("running test", ("in_use", None, 2, "test_run_active"), run(pid=50, pgid=9)),
            ("group of a running test", ("in_use", None, 2, "test_run_active"), run(pid=9, pgid=50)),
            ("dead test", (None, None, None, None), run(pid=9, pgid=9)),
            ("test without a process ID", unproven, run(pid=0, pgid=0)),
            ("keep", ("idle_retained", None, 2, "kept"), lambda f: f.registration.update(lifetime="keep")),
            ("no lifetime", unproven, lambda f: f.registration.update(lifetime=None)),
            ("completed only", ("idle_retained", None, 2, "cleanup_unsettled"),
             lambda f: self.rebuild(f, status="completed", cleanupIntent=None)),
            ("unsettled cleanup", ("idle_retained", None, 2, "cleanup_unsettled"), cleanup(settled=False)),
            ("another Worker", unproven, cleanup(workerThreadId="other")),
            ("retained output", ("idle_retained", None, 2, "resource_retained"), owned("buildOutputs", disposition="retained")),
            ("no workflow state", unproven, lambda f: setattr(f, "state", None)),
        ):
            with self.subTest(name):
                self.check(expected, change)

    def test_workers_after_their_cleanup(self):
        def worker(**fields):
            return lambda f: f.host.threads["worker"].update(fields)

        unseen = "declined", "lifecycle_unproven", 2, "worker_message_unseen"
        for name, expected, change in (
            # An archive cancels a queued message, and only the count can show it.
            ("archived, count above", unseen, worker(archived=True, runCount=3)),
            ("archived, count equal", (None, None, None, None), worker(archived=True, runCount=2)),
            ("archived, count below", (None, None, None, None), worker(archived=True, runCount=1)),
            ("settled, count above", unseen, worker(runCount=3)),
            ("running", ("in_use", None, 2, "worker_running"), worker(status="running", activeRunId=run_id("w", 3))),
            ("queued", ("in_use", None, 2, "worker_running"), worker(pendingRequestCount=1)),
            ("a later run", ("idle_retained", None, 2, "worker_not_ended"), worker(latestRunId=run_id("w", 3), runCount=3)),
            ("neither settled nor archived", ("idle_retained", None, 2, "worker_not_ended"), worker(settled=False)),
            ("deleted", ("declined", "lifecycle_unproven", 2, "worker_unproven"), lambda f: f.host.threads.pop("worker")),
            ("no count", ("declined", "lifecycle_unproven", 2, "worker_unproven"),
             lambda f: f.host.threads["worker"].pop("runCount")),
            ("no active run field", ("declined", "lifecycle_unproven", 2, "worker_unproven"),
             lambda f: f.host.threads["worker"].pop("activeRunId")),
        ):
            with self.subTest(name):
                self.check(expected, change)

    def test_a_malformed_or_reduced_read_proves_no_state(self):
        def changed(name, **fields):
            return lambda f: f.host.threads[name].update(fields)

        def reduced(facts):
            facts.host.threads["worker"] = {"threadId": "worker", "title": "Worker", "link": "x"}

        def foreign(facts):
            facts.host.threads["lead"] = {"threadId": "lead", "title": "Lead", "link": "x"}

        for name, code, change in (
            ("negative count", "worker_unproven", changed("worker", runCount=-1)),
            ("negative pending count", "worker_unproven", changed("worker", pendingRequestCount=-1)),
            ("boolean count", "worker_unproven", changed("worker", runCount=True)),
            ("settlement that denies its time", "worker_unproven",
             changed("worker", settled=False, settledAt="2026-01-02T03:04:05.000Z")),
            ("Worker folder that is no text", "worker_unproven", changed("worker", worktreePath=["/work/a"])),
            ("reduced header of the Worker", "worker_unproven", reduced),
            ("folder that is no text", "thread_unproven", changed("lead", worktreePath=["/work/a"])),
            ("folder that is false", "thread_unproven", changed("lead", worktreePath=False)),
            ("reduced header of a busy thread", "thread_unproven", foreign),
        ):
            with self.subTest(name):
                self.check(("declined", "lifecycle_unproven", 2, code), change)

    def test_pull_requests(self):
        def pull(state, url=self.PULL):
            def change(facts):
                facts.state["crState"]["prUrl"] = url
                facts.host.pulls[url] = state
            return change

        for state, expected in (("open", ("idle_retained", None, 2, "pull_request_open")),
                                ("merged", (None, None, None, None)), ("closed", (None, None, None, None)),
                                ("none", ("declined", "lifecycle_unproven", 2, "pull_request_unknown"))):
            with self.subTest(state):
                self.check(expected, pull(state))
        self.check(("declined", "lifecycle_unproven", 2, "pull_request_unknown"), pull("merged", "https://example.com/x"))

        def earlier(facts):
            facts.host.pulls[self.PULL] = "open"
            self.rebuild(facts, settledPublications=[{"prUrl": self.PULL}])
        self.check(("idle_retained", None, 2, "pull_request_open"), earlier)

    def test_other_threads(self):
        def listed(name, read=None, **row):
            def change(facts):
                facts.host.listed[name] = SavedHost.row(**row)
                if read is not None:
                    facts.host.threads[name] = read
            return change

        def delegate(facts):
            facts.state["ownership"]["allDelegates"].append({"childThreadId": "helper", "canonicalWorktreePath": ""})
            listed("helper", {"worktreePath": None}, waitingForInput=True)(facts)

        def crowd(facts):
            facts.host.listed.update({f"t{number}": SavedHost.row(status="running") for number in range(20)})

        def incomplete(facts):
            facts.host.rows = lambda: listings.read({"threads": [], "total": 3, "nextCursor": None}, "p")

        unproven = "declined", "lifecycle_unproven", 2, "listing_incomplete"
        for name, expected, change in (
            ("an idle child with background work", ("in_use", None, 2, "background_work"),
             listed("child", parent="worker", pendingBackgroundTasks=[{}])),
            ("a grandchild that runs", ("in_use", None, 2, "background_work"), lambda f: (
                listed("child", parent="worker")(f), listed("next", parent="child", status="running")(f))),
            ("a delegate that waits", ("in_use", None, 2, "background_work"), delegate),
            ("a child without a state", unproven, listed("child", parent="worker", waitingForInput=None)),
            ("a Worker that is not listed", unproven, lambda f: f.host.listed.pop("worker")),
            ("an incomplete listing", unproven, incomplete),
            ("a direct thread in the worktree", ("in_use", None, 2, "thread_in_worktree"),
             listed("direct", {"worktreePath": "/work/a/sub"}, status="running")),
            ("a direct thread with an unknown state", ("in_use", None, 2, "thread_in_worktree"),
             listed("direct", {"worktreePath": "/work/a"}, pendingBackgroundTasks=None)),
            ("a thread elsewhere", (None, None, None, None), listed("direct", {"worktreePath": "/work/b"}, status="running")),
            ("a thread that hides its folder", ("declined", "lifecycle_unproven", 2, "thread_unproven"),
             listed("direct", {}, status="running")),
            ("too many threads", ("declined", "lifecycle_unproven", 2, "too_many_threads"), crowd),
        ):
            with self.subTest(name):
                self.check(expected, change)
        facts = self.facts()
        facts.host.missing.append("read")
        with self.assertRaises(gates.Missing):
            gates.evaluate(facts)

    def test_stale_holder(self):
        def seen(**fields):
            return lambda f: [setattr(f.seen, name, value) for name, value in fields.items()]

        def unverifiable(_roots):
            raise probe.Unverifiable("x")

        alive = self.facts().seen.holder
        for name, expected, change, kind in (
            ("client", ("declined", "holder_has_clients", 3, "holder_has_clients"), seen(clients=True), "tcp-port"),
            ("second port", ("declined", "holder_not_stale", 3, "holder_not_stale"),
             seen(ports=frozenset(["3000", "3001"])), "tcp-port"),
            ("terminal", ("declined", "holder_not_stale", 3, "holder_not_stale"),
             seen(holder=dataclasses.replace(alive, terminal=True)), "tcp-port"),
            ("living process", ("declined", "holder_not_stale", 3, "holder_not_stale"), seen(holder=alive), "lockfile"),
            ("reused process ID", ("declined", "holder_unverifiable", 3, "holder_unverifiable"),
             seen(holder=dataclasses.replace(alive, start=2000)), "lockfile"),
            ("held flock", ("declined", "holder_not_stale", 3, "holder_not_stale"), seen(locked=True), "lockfile"),
            ("open file", ("declined", "holder_not_stale", 3, "holder_not_stale"), seen(clients=True), "lockfile"),
            ("another process in the worktree", ("in_use", None, 3, "worktree_in_use"),
             lambda f: setattr(f, "others", lambda roots: [77]), "tcp-port"),
            ("unknown processes", ("declined", "worktree_unverifiable", 3, "worktree_unverifiable"),
             lambda f: setattr(f, "others", unverifiable), "lockfile"),
        ):
            with self.subTest(name):
                self.check(expected, change, kind=kind)


class Answering(OwnerFixture):
    def test_a_stale_port_is_answered(self):
        self.settled_listener()
        found = self.answer()
        self.assertEqual(found["status"], "released")

    # ---- the message ----
    def test_only_the_message_that_started_the_run_counts(self):
        text = self.inquiry()
        for fields in ({"visibility": "inherited"}, {"createdBy": "user"}, {"creationSource": "web"}, {"senderThreadId": None},
                       {"textTruncated": True}, {"sourceThreadId": "other"}, {"text": "> " + text}):
            with self.subTest(fields=fields):
                self.answer(page=self.own_page(text, **fields), expected=2)
        page = self.own_page(text)
        page["thread"]["activeRunId"] = run_id(LEAD, 3)
        self.answer(page=page, expected=2)
        old = self.fresh(self.own_page(text))
        os.utime(old, (time.time() - 90,) * 2)
        found = self.cli("answer", *self.side(), *self.projects(), "--own-read", old)
        self.assertEqual((found["outcome"], found["calls"][0]["save"]), ("evidence_required", "--own-read"))
        self.assertEqual(found["calls"][0]["args"]["limit"], 100)
        found = self.cli("answer", *self.side(), *self.projects(), "--own-read", self.fresh(self.own_page(text)))
        self.assertEqual((found["outcome"], found["calls"][0]["save"]), ("evidence_required", f"--read {LEAD_B}"))
        self.assertFalse((self.repo / ".git" / journal.DIRECTORY).exists())

    def test_ineligible_senders_are_ignored(self):
        text = self.inquiry()
        for name, page in (("another sender", self.own_page(text, senderThreadId="other")),
                           ("no JSON", self.own_page(text.rsplit("\n", 1)[0]))):
            with self.subTest(name):
                self.assertEqual(self.answer(page=page)["outcome"], "ignore")
        for name, fields in (("archived", {"archived": True}), ("settled", {"settled": True}),
                             ("subagent", {"relationshipToParent": "subagent"}), ("moved", {"projectId": PROJECT_A})):
            with self.subTest(name):
                self.replaced[LEAD_B] = self.thread(LEAD_B, **fields)
                self.assertEqual(self.answer()["outcome"], "ignore")
        self.assertFalse((self.repo / ".git" / journal.DIRECTORY).exists())

    def test_refusals_of_a_trusted_sender_store_nothing(self):
        for expected, text in (
            ("wrong_target", self.inquiry(target={**self.own_row, "projectId": "x"},
                                          inquiryId=wire.inquiry_id(self.peer, "event-1", self.own_row, wire.OCCUPANCY,
                                                                    {"kind": "tcp-port", "id": self.port, "details": {}}))),
            ("deadline_passed", self.inquiry(createdAt="2026-01-01T00:00:00.000Z", deadline="2026-01-01T00:01:30.000Z")),
            ("invalid_resource", self.inquiry({"kind": "tcp-port", "id": "0" + self.port})),
        ):
            with self.subTest(expected):
                found = self.answer(text)
                self.assertEqual((found["status"], found["reply"]["reason"]), ("declined", expected))
        self.assertFalse((self.repo / ".git" / journal.DIRECTORY).exists())

    def test_the_first_answer_is_returned_byte_for_byte(self):
        text = self.inquiry()
        found = self.answer(text)
        self.assertEqual((found["status"], found["reply"]["evidence"]), ("not_owned", {"observed": "free"}))
        self.listener(cwd=self.repo)
        self.assertEqual(self.answer(text), found)
        # The same ID with another envelope is another message.
        self.assertEqual(self.answer(self.inquiry(createdAt=wire.iso(0)))["reply"]["reason"], "invalid_inquiry")
        self.shift = 200
        self.assertEqual(self.answer(text), found)

    def test_a_retiring_owner_and_a_damaged_session_decline(self):
        self.enable(self.gid)
        folder = next((self.tmp / "home").rglob("groups/*.json"))
        saved = folder.read_text()
        folder.write_text("{")
        self.assertEqual(self.answer()["reply"]["reason"], "session_unverified")
        folder.write_text(saved)
        ledger = self.repo / ".git/t3-coordinator-cleanup-v1"
        ledger.mkdir(mode=0o700)
        (ledger / f"{digest(LEAD)}.json").write_text("{}")
        self.assertEqual(self.answer()["reply"]["reason"], "owner_retiring")

    # ---- facts ----
    def test_a_fact_is_answered_at_one_commit(self):
        subject = {"question": "Is it merged?", "references": []}
        text = self.inquiry(subject=subject)
        found = self.answer(text)
        head = self.git(self.repo, "rev-parse", "main")
        self.assertEqual((found["outcome"], found["ref"], found["commit"]), ("fact_required", "refs/heads/main", head))
        fact = {"answer": "Yes.\nSee the log.", "references": ["a.py:1"]}
        for damaged in ({"answer": ""}, {**fact, "extra": 1}, {"declined": ""}, {**fact, "answer": "x" * 4001}):
            self.answer(text, "--fact", self.file(damaged), expected=2, rounds=1, page=self.own_page(text))
        # Each quotation mark counts twice, so the reply is too long although the answer is not.
        self.assertIn("more than 8000 characters", self.answer(
            text, "--fact", self.file({**fact, "answer": '"' * 4000}), expected=2))
        self.assertIsNone(self.stored(wire.marked_id(text))["reply"])
        found = self.answer(text, "--fact", self.file(fact))
        self.assertEqual(found["reply"]["evidence"], {**fact, "ref": "refs/heads/main", "commit": head})
        self.assertEqual(self.answer(text), found)
        for event, expected in (("event-2", "fact_declined"), ("event-3", "ref_moved")):
            text = self.inquiry(subject=subject, event=event)
            self.answer(text)
            if expected == "ref_moved":
                self.git(self.repo, "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "x", "--allow-empty")
            saved = self.file({"declined": "Not here"} if expected == "fact_declined" else fact)
            self.assertEqual(self.answer(text, "--fact", saved)["reply"]["reason"], expected)

    # ---- the journal ----
    def record(self, state, name="a", **fields):
        """A stored inquiry about the port of this test."""
        data = wire.parse_inquiry(self.inquiry(event=name))
        store = journal.Journal(self.repo / ".git")
        with store.lock(journal.RECEIVED):
            store.write(journal.RECEIVED, data["inquiryId"], {
                "version": 1, "state": state, "inquiryId": data["inquiryId"], "envelope": data, "audit": None, "commit": None,
                "attempt": None, "reply": None, **fields})
        return wire.render_inquiry({**data, "subject": data["resource"]})

    def test_each_stored_state(self):
        self.open_task()
        self.listener()
        self.register()
        owned = journal.Journal(self.repo / ".git").owned({"kind": "tcp-port", "id": self.port})
        renamed = self.tmp / "left.lock"
        renamed.write_text("1")
        attempt = {"registration": owned, "gates": [], "renamed": str(renamed)}
        for state in (journal.ADMITTING, journal.ADMITTED):
            self.assertEqual(self.answer(self.record(state, state))["status"], "in_use")
        text = self.record(journal.RELEASING, "interrupted", attempt=attempt)
        found = self.cli("status")["interrupted"]
        self.assertEqual([(row["state"], row["leftover"]) for row in found], [("releasing", str(renamed))])
        self.assertEqual(self.answer()["reply"]["reason"], "prior_release_unconfirmed")
        self.shift = 200         # The deadline does not hide an interrupted release.
        found = self.answer(text)
        self.assertEqual((found["reply"]["reason"], found["reply"]["evidence"]),
                         ("release_unconfirmed", {"resourceNowFree": False, "leftover": str(renamed)}))
        self.assertEqual((self.state_of(found), self.answer(text)), ("answered", found))
        self.assertEqual(self.cli("status")["interrupted"], [])
        self.record("unknown", "broken")
        self.cli("status", expected=2)

    # ---- the session ----
    def entries(self, session):
        """(category, key) of all entries of a live or archived session."""
        project = next((self.tmp / "home").rglob("archive"), None)
        files = [*(self.tmp / "home").rglob("groups/*.json"), *(project.glob("*.json") if project else ())]
        data = next(data for data in (json.loads(path.read_text()) for path in files) if data["sessionId"] == session)
        return [row["dedupeKey"] for row in data["autoDecisions"]]

    def disable(self):
        self.autonomous("disable", "--group", self.gid, "--target-ref", "refs/heads/main")

    def test_a_stop_between_the_entry_and_its_stored_id(self):
        session = self.enable(self.gid)["SESSION_ID"]
        found = self.answer()
        name = found["reply"]["inquiryId"]
        self.assertEqual(self.entries(session), [f"peer-inquiry-{name}", f"peer-inquiry-{name}-outcome"])
        audit = self.stored(name)["audit"]
        for replaced in (False, True):
            with self.subTest(replaced=replaced):
                self.disable()
                if replaced:
                    self.assertNotEqual(self.enable(self.gid)["SESSION_ID"], session)
                self.answer(self.record(journal.ADMITTING, "event-1", audit={**audit, "decisionId": None, "outcome": None}))
                record = self.stored(name)
                self.assertEqual((record["audit"]["decisionId"], record["audit"]["outcome"]), (audit["decisionId"], "written"))
                self.assertEqual(len(self.entries(session)), 2)

    def test_an_outcome_after_the_session_ended(self):
        session = self.enable(self.gid)["SESSION_ID"]
        subject = {"question": "Is it merged?", "references": []}
        text = self.inquiry(subject=subject)
        self.answer(text)
        self.disable()
        self.enable(self.gid)
        found = self.answer(text, "--fact", self.file({"answer": "Yes", "references": []}))
        self.assertEqual(len(self.entries(session)), 1)
        self.assertEqual(self.stored(found["reply"]["inquiryId"])["audit"]["outcome"], "closed")
        self.assertEqual(self.cli("audit", *self.side()), {"outcome": "audited", "written": 0, "closed": 0, "pending": 0})

    def test_audit_repeats_an_open_outcome(self):
        session = self.enable(self.gid)["SESSION_ID"]
        name = self.answer()["reply"]["inquiryId"]
        record = self.stored(name)
        record["audit"]["outcome"] = None
        store = journal.Journal(self.repo / ".git")
        with store.lock(journal.RECEIVED):
            store.write(journal.RECEIVED, name, record)
        self.assertEqual(self.cli("status")["auditPending"][0]["sessionId"], session)
        self.assertEqual(self.cli("audit", *self.side())["written"], 1)
        self.assertEqual(len(self.entries(session)), 2)

    def panel(self, session):
        ctx = context.resolve(self.repo)
        source = audit_sessions.find(ctx, audit_sessions.Selector(session=session))
        rows = next(row for row in panel.AuditPanelApp(ctx, source).state()["categories"] if row["category"] == "peer-inquiry")
        return [(row.get("peerInquiry") or {}).get("outcome") for row in rows["decisions"]]

    def test_the_panel_shows_each_outcome(self):
        session = self.enable(self.gid)["SESSION_ID"]
        text = self.inquiry(subject={"question": "Is it merged?", "references": []})
        self.answer(text)
        self.assertEqual(self.panel(session), ["open"])
        self.disable()
        self.answer(text, "--fact", self.file({"declined": "No"}))
        self.assertEqual(self.panel(session), ["declined"])
        path = next((self.repo / ".git" / journal.DIRECTORY / "received").glob("*.json"))
        saved = path.read_text()
        for damage in ("{", saved.replace(session, "another-session")):
            path.write_text(damage)
            self.assertEqual(self.panel(session), ["unreadable"])


class Releasing(OwnerFixture):
    def lockfile(self, *later, name="app.lock"):
        """A lockfile of a settled task whose process has ended. `later` registers it again under another spelling."""
        self.open_task()
        holder = self.start("import time; print('ready', flush=True); time.sleep(60)")
        path = self.worktree / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"pid": holder.pid}))
        self.register(name, "lockfile")
        if later and not (self.worktree / "APP.lock").exists():
            self.skipTest("this volume distinguishes case")
        for lifetime in later:
            self.register("APP.lock", "lockfile", lifetime)
        holder.kill()
        holder.wait()
        self.finish_task()
        return path, {"kind": "lockfile", "id": str(path)}

    def releasing(self, action):
        """Run `action` once at the first Git command after the `releasing` entry is on disk."""
        received = self.repo / ".git" / journal.DIRECTORY / "received"
        mark = self.tmp / "done"
        return self.wrapper("git", f"if grep -qs '\"state\": *\"releasing\"' {received}/*.json && mkdir {mark} 2>/dev/null; "
                                   f"then {action}; fi")

    def test_a_stale_port_is_released_once(self):
        process = self.settled_listener()
        text = self.inquiry()
        found = self.answer(text)
        self.assertEqual((found["status"], process.wait(timeout=5)), ("released", -signal.SIGTERM))
        evidence = found["reply"]["evidence"]
        self.assertEqual((evidence["holderBefore"]["pid"], evidence["stateAfter"], evidence["taskId"]),
                         (process.pid, "free", TASK))
        again = self.listener()
        self.assertEqual(self.answer(text), found)
        self.assertIsNone(again.poll())

    def test_a_stale_lockfile_is_released(self):
        path, resource = self.lockfile()
        before = self.git(self.worktree, "status", "--porcelain")
        found = self.answer(self.inquiry(resource))
        self.assertEqual((found["status"], before), ("released", "?? app.lock"))
        self.assertEqual([item.name for item in self.worktree.iterdir()], [".git"])

    def check_kept(self, count, *later):
        path, resource = self.lockfile(*later)
        found = self.answer(self.inquiry(resource))
        self.assertEqual((found["status"], found["reply"]["evidence"].get("code")), ("idle_retained", "kept"))
        self.assertTrue(path.exists())
        store = journal.Journal(self.repo / ".git")
        self.assertEqual(len(store.names(journal.OWNED)), count)
        row = peers.registered(resource, [unittest.mock.Mock(common=self.repo / ".git")], probe.look(resource, probe.Budget(9)))
        self.assertEqual(row["lifetime"], "keep")

    def test_keep_under_another_spelling_changes_the_record_of_the_file(self):
        self.check_kept(1, "keep")

    def test_the_newest_record_of_a_file_counts_under_every_spelling(self):
        self.check_kept(2, "task", "keep")

    def interrupt(self, resource):
        """Store an inquiry whose owner stopped during the release. Return its message."""
        store = journal.Journal(self.repo / ".git")
        attempt = {"registration": store.owned(resource), "gates": [], "renamed": None}
        text = self.inquiry(resource, event="interrupted")
        data = wire.parse_inquiry(text)
        with store.lock(journal.RECEIVED):
            store.write(journal.RECEIVED, data["inquiryId"], {
                "version": 1, "state": journal.RELEASING, "inquiryId": data["inquiryId"], "envelope": data, "audit": None,
                "commit": None, "attempt": attempt, "reply": None})
        return text

    def test_an_unconfirmed_release_protects_its_holder_after_the_reply(self):
        process, resource = self.settled_listener(), {"kind": "tcp-port", "id": self.port}
        self.refuse(self.answer(self.interrupt(resource)), "declined", "release_unconfirmed", state="answered")
        for event in ("event-1", "event-2"):
            self.refuse(self.answer(self.inquiry(event=event)), "declined", "prior_release_unconfirmed", state="answered")
        self.assertIsNone(process.poll())
        # Another holder of the same port is not the one of that attempt.
        process.kill()
        process.wait()
        self.assertEqual(self.answer(self.inquiry(event="event-3"))["reply"]["evidence"], {"observed": "free"})

    def damaged_session(self, damage):
        """(answer, process, audit before, audit after) when a session file breaks after the audit entry was written."""
        process = self.settled_listener()
        self.enable(self.gid)
        text = self.inquiry()
        self.assertEqual(self.answer(text, rounds=1)["outcome"], "evidence_required")
        before = self.stored(wire.marked_id(text))["audit"]
        self.assertTrue(before["decisionId"])
        found = damage(text, next((self.tmp / "home").rglob("groups/*.json")))
        return found, process, before, self.stored(wire.marked_id(text))["audit"]

    def test_a_session_damaged_before_the_retry_refuses(self):
        def damage(text, path):
            path.write_text("{")
            return self.answer(text)
        found, process, before, after = self.damaged_session(damage)
        self.refuse(found, "declined", "session_unverified", state="answered")
        self.assertEqual((process.poll(), after), (None, before))

    def test_a_session_damaged_during_the_release_refuses(self):
        found, process, before, after = self.damaged_session(
            lambda text, path: self.answer(text, env=self.releasing(f"echo '{{' > '{path}'")))
        self.refuse(found, "declined", "changed_during_release")
        self.assertEqual((process.poll(), after), (None, before))

    def test_an_interrupted_release_counts_under_every_spelling(self):
        path, resource = self.lockfile("task")
        self.interrupt(resource)
        found = self.answer(self.inquiry({**resource, "id": str(path.with_name("APP.lock"))}))
        self.assertEqual((found["reply"]["reason"], path.exists()), ("prior_release_unconfirmed", True))

    def test_interrupted_releases_need_one_look_at_most(self):
        def row(number, kind="lockfile"):
            return {"state": journal.RELEASING, "envelope": {"resource": {"kind": kind, "id": str(number)}},
                    "attempt": {"registration": {"file": {"inode": number}, "holder": None}}}
        case = unittest.mock.Mock()
        case.store.rows.return_value = [row(1), row(2), row(3), row(3000, "tcp-port")]
        for resource, looks in (({"kind": "lockfile", "id": "9"}, 1), (PORT, 1), ({**PORT, "id": "3001"}, 0)):
            with self.subTest(resource), unittest.mock.patch.object(probe, "look", return_value=probe.Seen("busy")) as look:
                self.assertFalse(answering.Case._is_interrupted(case, resource, None))
                self.assertEqual(look.call_count, looks)

    def test_the_own_project_is_always_listed(self):
        process = self.settled_listener()
        # Nothing else misses the listing, because an archived Worker is in none.
        self.host.thread(WORKER).update(archived=True)
        self.host.add("direct", project=PROJECT_A, status="running", worktreePath=str(self.worktree))
        rows = [self.project(PROJECT_A, self.repo, archivedAt="2026-01-01T00:00:00.000Z"), self.project(PROJECT_B, self.other)]
        with unittest.mock.patch.object(self, "rows", lambda: rows):
            found = self.answer()
        self.assertEqual((found["status"], found["reply"]["evidence"].get("code")), ("in_use", "thread_in_worktree"))
        self.assertIsNone(process.poll())

    def test_a_repository_with_only_legacy_tasks(self):
        flows = self.repo / ".git" / records.FLOW_DIR_NAME
        self.launch_record(self.gid)
        process = self.listener()
        self.register()
        self.finish_task(local_v2=False)
        # An unsafe directory proves nothing, also when it became unsafe after the first check.
        found = self.answer(env=self.releasing(f"chmod 755 {flows}"))
        self.refuse(found, "declined", "changed_during_release")
        self.assertIsNone(process.poll())
        shutil.rmtree(flows)
        self.assertEqual(self.answer(self.inquiry(event="event-2"))["status"], "released")
        self.assertEqual((process.wait(timeout=5), flows.exists()), (-signal.SIGTERM, False))

    def refuse(self, found, status, reason, state="aborted"):
        self.assertEqual((found["status"], found["reply"]["reason"], self.state_of(found)), (status, reason, state))

    def test_a_lockfile_is_put_back(self):
        path, resource = self.lockfile()
        text, inode = path.read_text(), path.stat().st_ino
        index = self.git(self.worktree, "rev-parse", "--absolute-git-dir")
        for number, action in enumerate((f"touch {index}/index.lock",
                                         f"rm -f {index}/index.lock; cd {self.worktree} && $REAL add app.lock; cd - >/dev/null")):
            with self.subTest(action=action):
                (self.tmp / "done").rmdir() if number else None
                # The first failure changed the inode's times, so the file needs a registration that fits again.
                if number:
                    store = journal.Journal(self.repo / ".git")
                    row = store.owned(resource)
                    with probe.open_lockfile(path) as handle:
                        row["file"] = probe.identity(handle)
                    with store.lock(journal.RECEIVED):
                        store.write(journal.OWNED, wire.key(resource), row)
                found = self.answer(self.inquiry(resource, f"event-{number}"), env=self.releasing(action))
                self.refuse(found, "declined", "changed_during_release")
                self.assertEqual((path.read_text(), path.stat().st_ino), (text, inode))
                self.assertEqual(len(list(self.worktree.iterdir())), 2)

    def test_a_repository_that_appears_around_a_lockfile(self):
        path, resource = self.lockfile(name="sub/app.lock")
        found = self.answer(self.inquiry(resource), env=self.releasing(
            f"cd {self.worktree} && $REAL add sub/app.lock && $REAL init -q sub; cd - >/dev/null"))
        self.refuse(found, "declined", "changed_during_release")
        self.assertEqual((path.exists(), self.git(self.worktree, "ls-files")), (True, "sub/app.lock"))

    def test_a_repository_that_exists_only_during_the_lookup(self):
        folder = self.worktree / "sub"
        folder.mkdir()
        (folder / "app.lock").write_text("1")
        (folder / "new.lock").write_text("1")
        self.git(self.worktree, "add", "sub/app.lock")
        run = probe.Budget.run

        def flicker(budget, *argv, **options):
            if "ls-files" not in argv:
                return run(budget, *argv, **options)
            self.git(folder, "init", "-q")
            try:
                return run(budget, *argv, **options)
            finally:
                shutil.rmtree(folder / ".git")
        with unittest.mock.patch.object(probe.Budget, "run", flicker):
            for name, expected in (("app.lock", True), ("APP.lock", True), ("new.lock", False)):
                with self.subTest(name):
                    self.assertEqual(probe.tracked([str(folder / name)], str(self.worktree), probe.Budget(9)), expected)

    def test_worktrees_that_differ_only_in_case(self):
        """Neither a holder in the other worktree nor the other worktree's task belongs to this one."""
        other = self.worktree.with_name(self.worktree.name.swapcase())
        if other.exists():
            self.skipTest("this volume ignores case")
        self.git(self.repo, "worktree", "add", "-q", "-b", "feat/other", other, "main")
        self.open_task()
        self.listener(cwd=other)
        self.register(expected=2)
        self.assertIsNone(self.register(cwd=other)["taskId"])

    def test_changes_after_the_first_check(self):
        process = self.settled_listener()
        work = f"(cd {self.worktree} && exec -a other sleep 20 >/dev/null 2>&1 &)"
        found = self.answer(env=self.releasing(work))
        self.addCleanup(subprocess.run, ["pkill", "-f", "-u", str(os.getuid()), "^other 20$"])
        self.refuse(found, "in_use", None)
        self.assertEqual(found["reply"]["evidence"]["code"], "worktree_in_use")
        self.assertIsNone(process.poll())

    def test_a_replaced_process_gets_no_signal(self):
        process = self.settled_listener()
        ready = self.tmp / "ready"
        swap = (f"kill -9 {process.pid}; (cd {self.repo}; {sys.executable} -c '{LISTENER}' {self.port} >{ready} 2>&1 & "
                f"echo $! >{self.tmp}/pid); while ! grep -q ready {ready}; do sleep 0.05; done")
        found = self.answer(env=self.releasing(swap))
        other = int((self.tmp / "pid").read_text())
        self.addCleanup(os.kill, other, signal.SIGKILL)
        os.kill(other, 0)
        self.refuse(found, "not_owned", None)

    def test_slow_probes_and_git_end_without_an_action(self):
        process = self.settled_listener()
        found = self.answer(env=self.wrapper("lsof", "sleep 1.9"))
        self.refuse(found, "declined", "time_budget", state="answered")
        self.assertIsNone(self.stored(found["reply"]["inquiryId"])["attempt"])
        # A probe that becomes slow only under the locks.
        slow = self.releasing(f"touch {self.tmp}/slow")
        self.wrapper("lsof", f"if [ -e {self.tmp}/slow ]; then sleep 6; fi")
        found = self.answer(self.inquiry(event="event-2"), env=slow)
        self.refuse(found, "declined", "time_budget")
        self.assertIsNone(process.poll())

    def test_another_stream_that_names_the_worktree(self):
        process = self.settled_listener()
        other = self.bootstrap(project=PROJECT_A, lead="lead-2", dispatcher=None, extra=["--stream", "two"])
        script = self.tmp / "bind.py"
        script.write_text(
            "import sys; sys.path.insert(0, sys.argv[1])\nfrom communication import group_store as g\n"
            "with g.group_transaction(sys.argv[2], 'refs/heads/main', stream='two') as record:\n"
            "    record.setdefault('tasks', {})['x'] = {'taskId': 'x', 'status': 'running', 'worktreePath': sys.argv[3],\n"
            "        'transportMode': 'local-direct-legacy', 'workerThreadId': 'w2'}\n")
        found = self.answer(env=self.releasing(f"{sys.executable} -B {script} {ROOT} {self.repo} {self.worktree}"))
        self.assertIn("x", self.group(other)["tasks"])
        self.refuse(found, "declined", "ownership_contradictory")
        self.assertIsNone(process.poll())

    def test_a_writer_is_not_blocked_by_slow_git(self):
        process, resource = self.lockfile()
        slow = self.releasing(f"touch {self.tmp}/slow")
        # Only the index check runs Git under the locks.
        path = self.tmp / "wrappers/git"
        path.write_text(path.read_text().replace("exec $REAL", 'case "$*" in *ls-files*--*.lock*) touch '
                                                 f"{self.tmp}/locked; sleep 6;; esac\nexec $REAL"))
        text = self.inquiry(resource)
        found = []
        thread = threading.Thread(target=lambda: found.append(self.answer(text, env=slow)))
        thread.start()
        try:
            end = time.monotonic() + 20
            while not (self.tmp / "locked").exists() and time.monotonic() < end:
                time.sleep(0.05)
            self.assertTrue((self.tmp / "locked").exists())
            self.submit(self.gid, "later", "task.launch", task="next", transportMode="local-direct-legacy")
        finally:
            thread.join()
        self.refuse(found[0], "declined", "time_budget")
        self.assertTrue(process.exists())

    def test_two_answers_at_once_release_once(self):
        process = self.settled_listener()
        texts = [self.inquiry(event=f"event-{number}") for number in range(2)]
        found = []
        threads = [threading.Thread(target=lambda text=text: found.append(self.answer(text))) for text in texts]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(row["status"] for row in found), ["not_owned", "released"])
        self.assertEqual(process.wait(timeout=5), -signal.SIGTERM)

    def test_the_linux_handle_gets_one_signal(self):
        calls = []
        with contextlib.ExitStack() as held, unittest.mock.patch.object(os, "pidfd_open", create=True, side_effect=[
                os.open(os.devnull, os.O_RDONLY), ProcessLookupError]), unittest.mock.patch.object(
                    signal, "pidfd_send_signal", create=True, side_effect=lambda *args: calls.append(args[1])):
            release._attach(4242, held)()
            with self.assertRaises(ValueError):
                release._attach(4242, held)()
        self.assertEqual(calls, [signal.SIGTERM])

    def test_an_ended_process_gets_no_signal(self):
        process = self.listener()
        with contextlib.ExitStack() as held:
            stop = release._attach(process.pid, held)
            process.kill()
            process.wait()
            for refused in (stop, release._attach(process.pid, held)):
                with unittest.mock.patch.object(os, "kill") as kill, self.assertRaises(ValueError):
                    refused()
                kill.assert_not_called()

    def test_a_holder_that_survives(self):
        self.open_task()
        process = self.start(LISTENER.replace("import socket", "import signal; signal.signal(15, signal.SIG_IGN)\nimport socket"),
                             self.port)
        self.register()
        self.finish_task()
        found = self.answer()
        self.refuse(found, "declined", "release_failed", state="answered")
        self.assertIsNone(process.poll())


class Registering(OwnerFixture):
    def test_a_port_needs_one_process_of_the_task(self):
        self.register(expected=2)
        early = self.listener()
        time.sleep(1.1)
        self.open_task()
        self.assertIn("older than the task", self.register(expected=2))
        early.kill()
        early.wait()
        outside = self.listener(cwd=self.tmp)
        self.assertIn("not in this worktree", self.register(expected=2))
        outside.kill()
        outside.wait()
        both = self.listener(self.port, self.free_port())
        self.assertIn("another port", self.register(expected=2))
        both.kill()
        both.wait()
        self.assertFalse(list((self.repo / ".git" / journal.DIRECTORY / "owned").iterdir()))
        process = self.listener()
        found = self.register()
        self.assertEqual((found["holder"]["pid"], found["taskId"], found["groupId"]), (process.pid, TASK, self.gid))

    def test_only_a_lockfile_of_a_live_process(self):
        self.open_task()
        holder = self.start("import time; print('ready', flush=True); time.sleep(60)")
        path = self.worktree / "app.lock"

        def refuse(text):
            self.assertIn(text, self.register("app.lock", "lockfile", expected=2))

        refuse("no single live process")
        for text in ("20.1.0", '{"name": "app"}', '{"pid": "7"}', "999999", "1"):
            path.write_text(text)
            refuse("no single live process")
        path.write_text(str(holder.pid))
        os.link(path, self.tmp / "second")
        refuse("no single live process")
        (self.tmp / "second").unlink()
        with open(path) as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            refuse("flock")
        self.git(self.worktree, "add", "app.lock")
        refuse("tracks")
        self.git(self.worktree, "rm", "-q", "--cached", "app.lock")
        found = self.register("./app.lock", "lockfile")
        self.assertEqual(found["resource"]["id"], str(path))
        path.rename(self.worktree / "real")
        path.symlink_to("real")
        refuse("no single live process")
        inside = self.repo / ".git/worktrees/cleaned-worktree/x.lock"
        inside.write_text(str(holder.pid))
        self.register(inside, "lockfile", expected=2)
        self.register(self.tmp / "second", "lockfile", expected=2)

    def test_a_version_file_with_a_process_id_is_no_lockfile(self):
        path = self.worktree / ".nvmrc"
        path.write_text("18")
        time.sleep(2.1)
        holder = self.start("import time; print('ready', flush=True); time.sleep(60)")
        seen = probe.Seen("busy", probe.processes(probe.Budget(9))[holder.pid], file={"changed": path.stat().st_ctime_ns})
        with self.assertRaisesRegex(ValueError, "older than the process"):
            commands._check_holder({"kind": "lockfile", "id": str(path)}, seen, str(self.worktree), None, None)

    def test_keep_changes_only_the_lifetime(self):
        self.settled_listener()
        store = journal.Journal(self.repo / ".git")
        before = store.owned({"kind": "tcp-port", "id": self.port})
        found = self.register(None, "tcp-port", "keep", "--reason", "Manual check")
        after = store.owned({"kind": "tcp-port", "id": self.port})
        self.assertEqual(after, {**before, "lifetime": "keep", "reason": "Manual check"})
        self.assertEqual((found["taskId"], self.answer()["status"]), (TASK, "idle_retained"))
        # The way back is a new registration, and the task has ended.
        self.assertIsNone(self.register()["taskId"])

    def test_aliases_name_one_record(self):
        self.open_task()
        for name in (UDID, UDID.upper()):
            self.register(name, "simulator")
        self.register("Card 1", "gpu")
        self.register("Card 1", "gpu", cwd=self.repo)
        self.assertEqual(len(list((self.repo / ".git" / journal.DIRECTORY / "owned").iterdir())), 2)
        self.assertIsNone(journal.Journal(self.repo / ".git").owned({"kind": "gpu", "id": "Card 1"})["taskId"])
        self.register("0" + self.port, expected=2)
        self.assertEqual(self.answer(self.inquiry({"kind": "simulator", "id": UDID.upper()}))["status"], "in_use")


class Continuing(InquiryFixture):
    """The text that continues a paused Worker."""

    def setUp(self):
        super().setUp()
        self.resource = {**PORT, "id": str(self.free_port())}
        self.option = f"resume-after-verified-release tcp-port {self.resource['id']}"

    def result(self, decision="pick", **final):
        fact = final["outcome"] == "fact_answered"
        return {**question(subject={**self.resource, "details": {}}), "state": "final", "source": {**SOURCE, "groupId": self.gid},
                "pause": {"decisionId": decision, "taskId": TASK, "originReceiptId": "receipt-1",
                          "option": wire.FACT_OPTION if fact else self.option},
                "final": {"reason": None, "late": False, "reply": None, **final}, "resume": None, "audit": None,
                "kind": wire.FACT if fact else wire.OCCUPANCY}

    def resumed(self, **fields):
        os.chdir(self.repo)
        self.addCleanup(os.chdir, ROOT)
        return resuming.resume(".", self.group(self.gid), self.result(**fields))

    def test_only_a_proven_result_of_the_open_pause_resumes(self):
        self.pause(self.option)
        found = self.resumed(outcome="released", resourceNow="free")
        command = found["command"]
        self.assertTrue(command["commandId"].startswith("peer-resume-"))
        self.assertEqual((command["op"], command["choice"], command["authSource"], found["cardLineRequired"]),
                         ("task.resolve", self.option, "user-confirmed", True))
        for fields in ({"outcome": "released", "resourceNow": "busy"}, {"outcome": "released", "resourceNow": "unknown"},
                       {"outcome": "in_use"}, {"outcome": "timeout"},
                       {"decision": "other", "outcome": "released", "resourceNow": "free"}):
            with self.subTest(fields=fields):
                self.assertIsNone(self.resumed(**fields))
        self.edit(self.gid, lambda group: group["decisions"]["pick"].update(status="superseded"))
        self.assertIsNone(self.resumed(outcome="released", resourceNow="free"))

    def test_a_fact_reaches_the_worker_with_its_source(self):
        self.pause("resume-after-peer-fact")

        def answered(text):
            return {"outcome": "fact_answered", "reply": {"evidence": {
                "answer": text, "references": ["a.py:1"], "ref": "refs/heads/main", "commit": "c" * 40}}}
        choice = self.resumed(**answered("It is 3001."))["command"]["choice"]
        for part in ("resume-after-peer-fact", "It is 3001.", "a.py:1", "refs/heads/main", "c" * 40):
            self.assertIn(part, choice)
        self.assertIsNone(self.resumed(**answered("x" * 2000)))

    def store_result(self, record, found):
        store = journal.Journal(self.repo / ".git")
        fields = {name: record.get(name) for name in journal.FIELDS[journal.SENT]}
        with store.lock(journal.SENT):
            store.write(journal.SENT, journal.sent_name(self.gid, record["eventId"]), {
                **fields, "version": 1, "resume": found})

    def test_a_rejected_policy_command_gets_a_confirmed_successor(self):
        self.pause(self.option)
        session = self.enable(self.gid)["SESSION_ID"]
        record = {**self.result(outcome="released", resourceNow="free"), "audit": {"sessionId": session, "decisionId": "AD-001"}}
        os.chdir(self.repo)
        self.addCleanup(os.chdir, ROOT)

        def command():
            found = resuming.resume(".", self.group(self.gid), record)
            self.assertEqual(resuming.resume(".", self.group(self.gid), record), found)
            self.store_result(record, found)
            return found["command"]

        def submit(body):
            return self.flow("group", "submit", "--file", self.file(body), "--no-send")
        first = command()
        self.assertEqual(first["authSource"], "autonomous-policy")
        self.assertFalse(submit(first)["idempotent"])
        self.assertTrue(submit(command())["idempotent"])
        self.autonomous("disable", "--group", self.gid, "--target-ref", "refs/heads/main")
        # The first command is still open, so a second one must not get through.
        waiting = command()
        self.assertEqual((waiting["authSource"], waiting["commandId"]), ("user-confirmed", first["commandId"]))
        self.assertIn("commandId conflict", self.refused("submit", "--file", self.file(waiting), "--no-send"))
        self.claimed(self.gid, first["commandId"])
        self.assertFalse(self.flow("group", "permit", *self.owner(self.gid, first["commandId"]))["permitted"])
        second = command()
        self.assertEqual(second, {**waiting, "commandId": second["commandId"]})
        self.assertNotEqual(second["commandId"], first["commandId"])
        self.assertFalse(submit(second)["idempotent"])
        self.assertTrue(submit(command())["idempotent"])
        # A rejected command with the same authorization is no reason for another one.
        self.edit(self.gid, lambda group: group["commands"][second["commandId"]].update(status="rejected"))
        self.assertEqual(command(), second)

    def test_submit_needs_the_stored_text(self):
        self.pause(self.option)
        body = self.command(self.gid, "task.resolve", "r1", task=TASK, decisionId="pick", choice=" resume-after-verified-release x")
        self.assertIn("claims a peer result", self.refused("submit", "--file", self.file(body), "--no-send"))
        steer = self.command(self.gid, "task.steer", "s1", task=TASK, summary="\tresume-after-peer-fact: go on")
        self.assertIn("claims a peer result", self.refused("submit", "--file", self.file(steer), "--no-send"))
        found = self.resumed(outcome="released", resourceNow="free")
        self.store_result(self.result(outcome="released", resourceNow="free"), found)
        other = {**found["command"], "commandId": "r2", "choice": found["command"]["choice"] + " now"}
        self.assertIn("claims a peer result", self.refused("submit", "--file", self.file(other), "--no-send"))
        self.assertTrue(self.flow("group", "submit", "--file", self.file(found["command"]), "--no-send")["submitted"])


class Probing(unittest.TestCase):
    def test_json_and_version_files_name_no_process(self):
        for text in ("v18.2.0", "lts/*", '{"name": "x"}', '{"pid": "12"}', '{"pid": true}', "[12]", "1.5", "007", ""):
            with self.subTest(text=text), self.file(text) as handle, self.assertRaises(ValueError):
                probe._recorded_pid(handle)
        for text, pid in (("123\n", 123), ('{"pid": 45, "host": "x"}', 45)):
            with self.file(text) as handle:
                self.assertEqual(probe._recorded_pid(handle), pid)

    def file(self, text):
        handle = tempfile.TemporaryFile()
        handle.write(text.encode())
        handle.flush()
        return handle

    def clients(self, connection):
        """Whether port 3000 has a client when `lsof` shows this end of a connection besides the listener."""
        def run(*argv, **_options):
            if argv[0] == "ps":
                return f"50 1 50 {os.getuid()} ?? S Thu Jan  1 00:16:40 2026 server\n"
            return ("p50\nfcwd\nn/work\n" if "cwd" in argv else
                    f"p50\nf3\nn127.0.0.1:3000\nTST=LISTEN\np60\nf3\nn{connection}\nTST=ESTABLISHED\n")
        return probe.look(PORT, unittest.mock.Mock(run=run)).clients

    def test_a_waiting_client_of_any_local_address(self):
        for connection, expected in (
            ("127.0.0.1:50000->127.0.0.1:3000", True), ("127.0.0.9:50000->127.0.0.1:3000", True),
            ("127.0.0.9:50000->127.0.0.1:3001", False), ("192.0.2.5:50000->192.0.2.7:3000", False),
            ("[2001:db8::5]:50000->[2001:db8::7]:3000", False), ("192.0.2.5:50000->unknown:3000", True),
            # macOS writes the zone into the address.
            *([("[::1]:50000->[fe80:1::1]:3000", True), ("[fe80:1::1]:50000->[::1]:3000", True),
               ("[fe80:1::1]:50000->[fe80:1::2:3]:3000", False)] if sys.platform == "darwin" else ()),
        ):
            with self.subTest(connection):
                self.assertEqual(self.clients(connection), expected)

    def test_an_exhausted_budget_starts_nothing(self):
        budget = probe.Budget(0)
        with self.assertRaises(probe.OutOfTime):
            budget.run("false")
        with self.assertRaises(probe.OutOfTime):
            probe.Budget(0.2).run("sleep", "5")

    def test_messages_on_stderr_prove_nothing(self):
        with self.assertRaises(probe.Unverifiable):
            probe.Budget(5).run("sh", "-c", "echo row; echo gap >&2")


if __name__ == "__main__":
    unittest.main()
