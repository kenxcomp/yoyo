"""Release gates and races against real worktrees, files and processes."""

import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import time

from peer_inquiry_support import (
    SHAPES, TASK, WORKER, WORKFLOW, PeerFixture, run_id,
)


class Releasing(PeerFixture):
    def observe(self, resource, status, *, worktree, reason=None, extra=None):
        envelope = self.envelope(resource=resource)
        result = self.answer("reply", envelope, status=status, reason=reason,
                             extra=self.owner_evidence(worktree) if extra is None else extra)
        return envelope, result["reply"]["evidence"]

    def test_orphaned_listener_is_stopped(self):
        worktree, holder, resource = self.release_case("tcp-port")
        head = self.git(worktree, "rev-parse", "HEAD")
        envelope, evidence = self.observe(resource, "released", worktree=worktree)
        self.assertEqual(evidence["holderBefore"]["pid"], holder.pid)
        self.assertEqual(evidence["taskId"], TASK)
        self.assertEqual([gate["gate"] for gate in evidence["gates"]], [1, 2, 3, 4])
        self.assertTrue(all(gate["passed"] is True for gate in evidence["gates"]))
        self.assertEqual(holder.wait(timeout=5), -15)
        self.assertEqual(self.git(worktree, "rev-parse", "HEAD"), head)
        self.answer("reply", envelope, status="released", extra=self.owner_evidence(worktree))

    def test_stale_lockfile_is_removed(self):
        worktree, holder, resource = self.release_case()
        sentinel = worktree / "unrelated"
        sentinel.write_text("keep")
        path = Path(resource["id"])
        before = self.git(worktree, "ls-files", "--stage")
        envelope, evidence = self.observe(resource, "released", worktree=worktree)
        self.assertEqual(evidence["holderBefore"]["pid"], holder.pid)
        self.assertFalse(path.exists())
        self.assertEqual(sentinel.read_text(), "keep")
        self.assertEqual(self.git(worktree, "ls-files", "--stage"), before)
        first = self.answer("reply", envelope, status="released", extra=self.owner_evidence(worktree))
        again = self.answer("reply", envelope, status="released", extra=self.owner_evidence(worktree))
        self.assertEqual(first["text"], again["text"])

    def test_unregistered_holders_are_never_released(self):
        for kind in ("lockfile", "tcp-port"):
            with self.subTest(kind=kind):
                fixture = Releasing()
                fixture.setUp()
                try:
                    worktree, holder, resource = fixture.release_case(kind, register=False)
                    fixture.observe(resource, "declined", worktree=worktree, reason="ownership_unproven")
                    if kind == "lockfile":
                        self.assertEqual(Path(resource["id"]).read_text(), f"{holder.pid}\n")
                    else:
                        self.assertIsNone(holder.poll())
                finally:
                    fixture.doCleanups()

    def test_kept_open_and_running_work_is_never_released(self):
        cases = ("keep", "unsettled", "open task", "running Worker", "later Worker", "missing Worker",
                 "open command", "active direct thread", "pending child", "open PR", "active delegate")
        for case in cases:
            with self.subTest(case=case):
                fixture = Releasing()
                fixture.setUp()
                try:
                    worktree, holder, resource = fixture.release_case(
                        "tcp-port", lifetime="keep" if case == "keep" else "task",
                        settle=case != "unsettled", finish=case != "open task")
                    worker = None
                    others = []
                    status, reason = "idle_retained", None
                    if case in ("open task", "running Worker", "open command", "active direct thread", "pending child"):
                        status = "in_use"
                    if case == "missing Worker":
                        status, reason = "declined", "lifecycle_unproven"
                    if case in ("running Worker", "later Worker"):
                        active = case == "running Worker"
                        worker = fixture.thread(WORKER, status="running" if active else "completed",
                                                settled=not active, activeRunId=run_id(WORKER, 10) if active else None,
                                                latestRunId=run_id(WORKER, 10), runCount=10, worktreePath=str(worktree))
                    if case == "open command":
                        fixture.submit_in(fixture.target_gid, "new-steer", "task.steer", at=fixture.other,
                                          summary="Check the task")
                    if case == "active direct thread":
                        others.append(fixture.thread("mcp:launch:direct", status="running",
                                                     activeRunId=run_id("mcp:launch:direct", 1),
                                                     worktreePath=str(worktree)))
                    if case == "pending child":
                        others.append(fixture.thread("mcp:launch:child", parentThreadId=WORKER,
                                                     relationshipToParent="subagent", pendingRequestCount=1))
                    extra = fixture.owner_evidence(worktree, worker=worker, others=others,
                                                   omit_worker=case == "missing Worker")
                    if case == "missing Worker":
                        envelope = fixture.envelope(resource=resource, event="first")
                        needed = fixture.answer("evidence_required", envelope, extra=extra)
                        fixture.assertEqual([call["args"] for call in needed["calls"]], [{"threadId": WORKER}])
                        extra += ["--read", f"{WORKER}={fixture.saved(SHAPES['deletedThread'])}"]
                    if case == "open PR":
                        url = "https://github.com/sample/repo/pull/31"
                        notification = {"version": 1, "groupId": fixture.target_gid, "epoch": 1,
                                        "taskId": TASK, "notificationId": "published-pr", "kind": "milestone",
                                        "terminal": True, "summary": "Published pull request", "prUrl": url,
                                        "state": "completed"}
                        receipt = fixture.flow("group", *fixture.notify_args(notification), repo=fixture.other)
                        fixture.assertEqual(receipt["notification"]["prUrl"], url)
                        saved = fixture.saved({
                            "url": url, "state": "OPEN", "baseRefName": "main",
                            "headRefName": f"feat/{TASK}", "headRefOid": fixture.git(worktree, "rev-parse", "HEAD"),
                        })
                        extra += ["--pr", f"{url}={saved}"]
                    if case == "active delegate":
                        fixture.run_process(["bash", WORKFLOW, "upsert-delegate", "--file", fixture.file({
                            "role": "blue", "step": "step2", "generation": 1, "clientRequestId": "active-delegate",
                            "hasWorktree": False, "terminalState": "active", "disposition": "active",
                        })], worktree)
                        status = "in_use"
                    fixture.observe(resource, status, reason=reason, worktree=worktree, extra=extra)
                    self.assertIsNone(holder.poll())
                finally:
                    fixture.doCleanups()

    def test_unsafe_holders_are_never_released(self):
        for case in ("client", "changed content", "symlink", "flock"):
            with self.subTest(case=case):
                fixture = Releasing()
                fixture.setUp()
                try:
                    worktree, holder, resource = fixture.release_case("tcp-port" if case == "client" else "lockfile")
                    path = Path(resource["id"])
                    status, reason = "declined", "holder_unverifiable"
                    if case == "client":
                        connection = socket.create_connection(("127.0.0.1", int(resource["id"])), timeout=3)
                        fixture.addCleanup(connection.close)
                        reason = "holder_has_clients"
                    elif case == "changed content":
                        reason = "ownership_unproven"   # no registration of this file
                        path.write_text(f"{holder.pid}\n\n")
                    elif case == "symlink":
                        reason = "ownership_unproven"
                        backup = path.rename(worktree / "original.lock")
                        path.symlink_to(backup.name)
                    else:
                        reason = "holder_not_stale"
                        ready = fixture.tmp / "flock-ready"
                        lock = fixture.child(
                            "import fcntl,pathlib,signal,sys; f=open(sys.argv[1]); "
                            "fcntl.flock(f,fcntl.LOCK_EX); pathlib.Path(sys.argv[2]).touch(); signal.pause()",
                            at=fixture.tmp, args=[path, ready])
                        fixture.await_file(ready, lock)
                    before = path.read_bytes() if case != "client" else None
                    fixture.observe(resource, status, reason=reason, worktree=worktree)
                    if case == "client":
                        self.assertIsNone(holder.poll())
                    else:
                        self.assertEqual(path.read_bytes(), before)
                        self.assertEqual(path.is_symlink(), case == "symlink")
                finally:
                    fixture.doCleanups()

    def test_kinds_without_an_adapter(self):
        worktree, _, resource = self.release_case("test-device")
        self.observe(resource, "declined", worktree=worktree, reason="no_release_adapter")


class RaceFixture(PeerFixture):
    def blocked_answer(self, resource, worktree, *stages, event="race", environment=None):
        envelope = self.envelope(resource=resource, event=event)
        directory, env = self.barriers(envelope, *stages)
        args = self.answer_args(envelope, extra=self.owner_evidence(worktree))
        child = self.invoke(*args, at=self.other, background=True, env={**env, **(environment or {})})
        for stage in stages:
            self.addCleanup((directory / f"{stage}.go").touch)
        return envelope, directory, child

    def reached(self, directory, stage, child):
        try:
            self.await_file(directory / f"{stage}.ready", child)
        except AssertionError:
            if child.poll() is not None:
                self.result(child, "reply")
            raise

    def release_barrier(self, directory, stage):
        (directory / f"{stage}.go").touch()

    def refused_release(self, child, *, status=None, reason=None):
        result = self.result(child, "reply")
        self.assertNotEqual(result["status"], "released")
        if status:
            self.assertEqual(result["status"], status)
        if reason:
            self.assertEqual(result["reply"]["reason"], reason)
        return result["reply"]["evidence"]


class Racing(RaceFixture):
    def test_replaced_process_and_file_are_not_touched(self):
        for kind in ("tcp-port", "lockfile"):
            with self.subTest(kind=kind):
                fixture = Racing()
                fixture.setUp()
                try:
                    worktree, holder, resource = fixture.release_case(kind)
                    _, directory, child = fixture.blocked_answer(resource, worktree, "prelock")
                    fixture.reached(directory, "prelock", child)
                    if kind == "tcp-port":
                        fixture.stop(holder)
                        code = ("import socket,sys,signal\ns=socket.socket()\n"
                                f"s.bind(('127.0.0.1', {resource['id']}))\ns.listen()\n"
                                "print(s.getsockname()[1],flush=True)\nsignal.pause()")
                        replacement, _ = fixture.listener(worktree, code=code)
                    else:
                        path = Path(resource["id"])
                        path.rename(worktree / "original")
                        path.write_text("replacement\n")
                        inode = path.stat().st_ino
                    fixture.release_barrier(directory, "prelock")
                    fixture.refused_release(child)
                    if kind == "tcp-port":
                        self.assertIsNone(replacement.poll())
                    else:
                        self.assertEqual(path.read_text(), "replacement\n")
                        self.assertEqual(path.stat().st_ino, inode)
                finally:
                    fixture.doCleanups()

    def test_other_stream_binds_the_worktree(self):
        worktree, holder, resource = self.release_case("tcp-port")
        gid = self.coordinator("mcp:launch:another", stream="another", dispatcher="another-dispatcher")
        _, directory, child = self.blocked_answer(resource, worktree, "prelock")
        self.reached(directory, "prelock", child)
        self.open_task(gid, at=self.other, worktree=worktree, task="other-task",
                       worker="other-worker", dispatcher="another-dispatcher")
        self.release_barrier(directory, "prelock")
        self.refused_release(child, status="declined", reason="ownership_contradictory")
        self.assertIsNone(holder.poll())

    def test_test_claim_and_group_command_change_the_answer(self):
        for obstacle in ("test claim", "group submit"):
            with self.subTest(obstacle=obstacle):
                fixture = Racing()
                fixture.setUp()
                try:
                    worktree, holder, resource = fixture.release_case("tcp-port")
                    _, directory, child = fixture.blocked_answer(resource, worktree, "prelock")
                    fixture.reached(directory, "prelock", child)
                    if obstacle == "group submit":
                        fixture.submit_in(fixture.target_gid, "concurrent", "task.steer", at=fixture.other,
                                          summary="Check the task")
                    else:
                        fixture.claim_test_run(worktree)
                    fixture.release_barrier(directory, "prelock")
                    fixture.refused_release(child, status="in_use")
                    self.assertIsNone(holder.poll())
                finally:
                    fixture.doCleanups()

    def claim_test_run(self, worktree):
        process = self.child("import signal; signal.pause()", at=self.tmp)
        state = json.loads(self.run_process(["bash", WORKFLOW, "show"], worktree))
        gate = state["testGate"]
        run = {"runId": "race-test", "pid": process.pid, "pgid": os.getpgid(process.pid),
               "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "headSha": self.git(worktree, "rev-parse", "HEAD"),
               "treeHash": self.git(worktree, "rev-parse", "HEAD^{tree}"),
               "tier": "focused", "suiteKey": "fixture-suite", "commandHash": "test-command",
               "commandSummary": "python3 -m unittest fixture"}
        revision = gate["revision"]
        self.run_process(["bash", WORKFLOW, "update-test-gate", "--expected-revision", revision,
                          "--file", self.file({**gate, "activeRun": run})], worktree)

    def test_ordinary_test_in_the_worktree(self):
        worktree, holder, resource = self.release_case("tcp-port")
        _, directory, child = self.blocked_answer(resource, worktree, "prelock")
        self.reached(directory, "prelock", child)
        ordinary = self.child("import signal; signal.pause()", at=worktree)
        self.assertIsNone(ordinary.poll())
        self.release_barrier(directory, "prelock")
        evidence = self.refused_release(child, status="in_use")
        self.assertEqual(evidence["code"], "worktree_in_use")
        self.assertIsNone(holder.poll())

    def test_lockfile_staged_before_the_action(self):
        for stage in ("finished", "still running"):
            with self.subTest(stage=stage):
                fixture = Racing()
                fixture.setUp()
                try:
                    worktree, _, resource = fixture.release_case()
                    path = Path(resource["id"])
                    original = path.read_bytes()
                    _, directory, child = fixture.blocked_answer(resource, worktree, "prelock")
                    fixture.reached(directory, "prelock", child)
                    if stage == "finished":
                        fixture.git(worktree, "add", "-f", "--", path.name)
                    else:
                        fixture.stage_with_filter(worktree, path)
                    fixture.release_barrier(directory, "prelock")
                    fixture.refused_release(child)
                    if stage == "still running":
                        fixture.filter_proceed.touch()
                        stdout, stderr = fixture.staging.communicate(timeout=8)
                        self.assertEqual(fixture.staging.returncode, 0, (stdout, stderr))
                    self.assertEqual(path.read_bytes(), original)
                    self.assertEqual(fixture.git(worktree, "show", f":{path.name}"), original.decode().strip())
                finally:
                    fixture.doCleanups()

    def stage_with_filter(self, worktree, path):
        ready = self.tmp / "filter-ready"
        self.filter_proceed = self.tmp / "filter-go"
        script = self.tmp / "clean-filter.py"
        script.write_text(f"""import pathlib, sys, time
pathlib.Path({str(ready)!r}).touch()
end = time.monotonic() + 8
while not pathlib.Path({str(self.filter_proceed)!r}).exists() and time.monotonic() < end:
    time.sleep(.01)
sys.stdout.buffer.write(sys.stdin.buffer.read())
""")
        attributes = Path(self.git(worktree, "rev-parse", "--path-format=absolute", "--git-path", "info/attributes"))
        attributes.parent.mkdir(exist_ok=True)
        attributes.write_text(f"{path.name} filter=peer-test\n")
        self.git(worktree, "config", "filter.peer-test.clean", shlex.join([sys.executable, str(script)]))
        self.git(worktree, "config", "filter.peer-test.required", "true")
        self.staging = subprocess.Popen(["git", "add", "-f", "--", path.name], cwd=worktree,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, self.staging)
        self.addCleanup(self.filter_proceed.touch)
        self.await_file(ready, self.staging)
        lock = Path(self.git(worktree, "rev-parse", "--path-format=absolute", "--git-path", "index.lock"))
        self.assertTrue(lock.is_file())

    def test_slow_probes_and_git_do_not_block_a_group_writer(self):
        for stage in ("prelock", "lsof", "ps", "index"):
            with self.subTest(stage=stage):
                fixture = Racing()
                fixture.setUp()
                try:
                    is_git = stage in ("prelock", "index")
                    worktree, holder, resource = fixture.release_case("lockfile" if is_git else "tcp-port")
                    other = fixture.coordinator("mcp:launch:writer", stream="writer", dispatcher="writer-dispatcher")
                    fixture.open_task(other, at=fixture.other, task="writer-task", worker="writer-worker",
                                      dispatcher="writer-dispatcher")
                    extra = fixture.owner_evidence(worktree, others=[
                        fixture.thread("mcp:launch:writer"), fixture.thread("writer-dispatcher"),
                        fixture.thread("writer-worker")])
                    envelope = fixture.envelope(resource=resource)
                    directory, env = fixture.barriers(envelope, stage)
                    child = fixture.invoke(*fixture.answer_args(envelope, extra=extra), at=fixture.other,
                                           background=True, env=env)
                    fixture.reached(directory, stage, child)
                    start = time.monotonic()
                    for group, task in ((fixture.target_gid, TASK), (other, "writer-task")):
                        fixture.submit_in(group, f"writer-{task}", "task.steer", at=fixture.other, task=task,
                                          summary="Retain the work")
                    self.assertLess(time.monotonic() - start, 6)
                    fixture.release_barrier(directory, stage)
                    fixture.refused_release(child)
                    if is_git:
                        self.assertTrue(Path(resource["id"]).exists())
                    else:
                        self.assertIsNone(holder.poll())
                finally:
                    fixture.doCleanups()

        with self.subTest(stage="deadline during journal sync"):
            self.expired_before_action()

    def expired_before_action(self):
        worktree, holder, resource = self.release_case("tcp-port")
        shift = self.tmp / "shift"
        shift.write_text("0")
        _, directory, child = self.blocked_answer(resource, worktree, "prelock",
                                                   environment={"PEER_TEST_SHIFT_FILE": str(shift)})
        self.reached(directory, "prelock", child)
        next_shift = self.tmp / "next-shift"
        next_shift.write_text("91")
        next_shift.replace(shift)
        self.release_barrier(directory, "prelock")
        self.refused_release(child)
        self.assertIsNone(holder.poll())

    def test_two_answers_at_once(self):
        for same in (True, False):
            with self.subTest(same=same):
                fixture = Racing()
                fixture.setUp()
                try:
                    worktree, _, resource = fixture.release_case()
                    envelope = fixture.envelope(resource=resource, event="one")
                    other = envelope if same else fixture.envelope(resource=resource, event="two")
                    processes = [fixture.invoke(*fixture.answer_args(message, extra=fixture.owner_evidence(worktree)),
                                                at=fixture.other, background=True) for message in (envelope, other)]
                    first, second = [fixture.result(child, "reply") for child in processes]
                    if same:
                        self.assertEqual(first["status"], "released")
                        self.assertEqual(first["text"], second["text"])
                    else:
                        self.assertEqual([first["status"], second["status"]].count("released"), 1)
                    self.assertFalse(Path(resource["id"]).exists())
                finally:
                    fixture.doCleanups()


class Recovering(RaceFixture):
    def test_stop_while_releasing_is_never_repeated(self):
        worktree, holder, resource = self.release_case("tcp-port")
        envelope, directory, child = self.blocked_answer(resource, worktree, "prelock")
        self.reached(directory, "prelock", child)
        self.assertEqual(json.loads(self.journal(envelope).read_bytes())["state"], "releasing")
        try:
            child.kill()
        finally:
            self.release_barrier(directory, "prelock")
            child.communicate(timeout=8)
        status = self.result(self.invoke("status", "--inquiry", envelope["inquiryId"], at=self.other), "status")
        self.assertTrue(status["interrupted"])
        extra = self.owner_evidence(worktree)
        other = self.envelope(resource=resource, event="recovery-other")
        self.answer("reply", other, status="declined", reason="prior_release_unconfirmed", extra=extra)
        reply = self.answer("reply", envelope, status="declined", reason="release_unconfirmed", extra=extra)
        self.assertIs(reply["reply"]["evidence"]["resourceNowFree"], False)
        self.assertIsNone(holder.poll())
