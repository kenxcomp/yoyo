import json
import os
import selectors
import signal
import subprocess
import threading
import time

from cleanup_targets_support import SCRIPTS, TARGETS, WORKER, TargetFixture, fixture


class CleanupTargetsRecovery(TargetFixture):
    def test_crash_on_each_side_of_each_git_mutation(self):
        for target in TARGETS:
            for side in ("before", "after"):
                with self.subTest(target=target, side=side), fixture() as case:
                    path = case.standalone()
                    before = case.git_state(path)
                    operation = case.prepare(path, *TARGETS)["operationId"]
                    case.finish_standalone(path)
                    evidence, _ = case.observe("--operation", operation)
                    case.install_git_hook(f'''
import signal
if kind == {target!r}:
    if {side!r} == "after":
        run(*args)
    os.kill(os.getppid(), signal.SIGKILL)
    raise SystemExit(86)
''')
                    result = case.target_process("run", "--operation", operation, "--evidence", evidence)
                    self.assertEqual(result.returncode, -signal.SIGKILL, (result.stdout, result.stderr))
                    earlier = TARGETS[:TARGETS.index(target)]
                    removed = (*earlier, target) if side == "after" else earlier
                    case.assert_targets(path, before, removed)
                    journal = case.operation(operation)
                    self.assertEqual(journal["state"], "open")
                    self.assertEqual(next(r["status"] for r in journal["targets"] if r["target"] == target),
                                     "attempting")
                    case.install_git_hook("")
                    answer = case.execute(operation, command="resume")
                    row = next(r for r in answer["rows"] if r["target"] == target)
                    expected = ("skipped", "already_absent", "unknown") if side == "after" else (
                        "deleted", None, "executor")
                    self.assertEqual((row["status"], row["reason"], row["attribution"]), expected, row)
                    self.assertEqual(case.operation(operation)["state"], "finished")
                    case.assert_targets(path, before, TARGETS)
                    expected_calls = list(TARGETS)
                    if side == "before":
                        expected_calls.insert(TARGETS.index(target), target)
                    self.assertEqual(case.mutations(), expected_calls)
                    self.assertEqual(case.execute(operation, command="resume")["rows"], answer["rows"])
                    self.assertEqual(case.mutations(), expected_calls)

    def test_crash_before_and_after_attempt_and_terminal_records(self):
        for target in TARGETS:
            for state in ("attempting", "deleted"):
                for after in (False, True):
                    with self.subTest(target=target, state=state, after=after), fixture() as case:
                        path = case.standalone()
                        before = case.git_state(path)
                        operation = case.prepare(path, *TARGETS)["operationId"]
                        case.finish_standalone(path)
                        evidence, _ = case.observe("--operation", operation)
                        case.install_git_hook("")
                        hook = f'''
    if target.name == {operation + ".json"!r}:
        current = json.loads(Path(source).read_text())
        if any(r["target"] == {target!r} and r["status"] == {state!r} for r in current["targets"]):
            if {after!r}:
                replace(source, destination, *args, **kwargs)
            os._exit(86)
'''
                        with case.replace_hook(hook):
                            interrupted = case.target_process("run", "--operation", operation,
                                                              "--evidence", evidence)
                        self.assertEqual(interrupted.returncode, 86, (interrupted.stdout, interrupted.stderr))
                        earlier = TARGETS[:TARGETS.index(target)]
                        case.assert_targets(path, before, (*earlier, target) if state == "deleted" else earlier)
                        stored = next(row["status"] for row in case.operation(operation)["targets"]
                                      if row["target"] == target)
                        if after:
                            self.assertEqual(stored, state)
                        elif state == "deleted":
                            self.assertEqual(stored, "attempting")
                        else:
                            self.assertNotIn(stored, ("attempting", "deleted"))
                        finished = case.execute(operation, command="resume")
                        row = next(row for row in finished["rows"] if row["target"] == target)
                        if state == "deleted" and not after:
                            self.assertIn((row["status"], row["attribution"]),
                                          (("deleted", "executor"), ("skipped", "unknown")))
                        else:
                            self.assertEqual((row["status"], row["attribution"]), ("deleted", "executor"))
                        self.assertEqual(case.operation(operation)["state"], "finished")
                        case.assert_targets(path, before, TARGETS)
                        self.assertEqual(case.mutations(), list(TARGETS))

    def test_failed_attempt_write_starts_no_git_mutation(self):
        path = self.standalone()
        before = self.git_state(path)
        operation = self.prepare(path, *TARGETS)["operationId"]
        self.finish_standalone(path)
        evidence, _ = self.observe("--operation", operation)
        self.install_git_hook("")
        with self.replace_hook(f'''
    if target.name == {operation + ".json"!r}:
        rows = json.loads(Path(source).read_text())["targets"]
        if any(row["status"] == "attempting" for row in rows):
            raise OSError("fixture attempt write failure")
'''):
            result = self.target_process("run", "--operation", operation, "--evidence", evidence)
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer.get("status"), "finished", answer)
        self.assertTrue(all(row["status"] == "retained" and row["reason"] for row in answer["rows"]), answer)
        self.assertEqual(self.mutations(), [])
        self.assert_targets(path, before)

    def test_partial_worktree_removal_retains_local_targets(self):
        path = self.standalone()
        operation = self.prepare(path, *TARGETS)["operationId"]
        self.finish_standalone(path)
        before = self.git_state(path)
        away = self.tmp / "moved-before-readback"
        self.install_git_hook(f'''
if kind == "worktree":
    Path({str(path)!r}).rename({str(away)!r})
    raise SystemExit(1)
''')
        answer = self.execute(operation)
        self.assert_reason(answer, "worktree", "removal_incomplete")
        self.assert_reason(answer, "localBranch", "worktree_retained")
        self.assertEqual(answer["rows"][2]["status"], "deleted")
        self.assertEqual(self.git_state(path), (False, True, before[2], None))
        self.assertTrue(away.is_dir())

    def test_recreated_worktree_never_gets_second_deletion(self):
        path = self.standalone()
        operation = self.prepare(path, *TARGETS)["operationId"]
        self.finish_standalone(path)
        evidence, _ = self.observe("--operation", operation)
        self.install_git_hook('''
import signal
if kind == "worktree":
    run(*args)
    os.kill(os.getppid(), signal.SIGKILL)
    raise SystemExit(86)
''')
        first = self.target_process("run", "--operation", operation, "--evidence", evidence)
        self.assertEqual(first.returncode, -signal.SIGKILL, first.stderr)
        self.assertEqual(self.git_state(path)[:2], (False, False))
        path.mkdir()
        (path / "replacement").write_text("new owner")
        before = self.git_state(path)
        self.install_git_hook("")
        answer = self.execute(operation, command="resume")
        row = answer["rows"][0]
        self.assertEqual(row["status"], "retained", row)
        self.assertIn(row["reason"], ("confirmed_facts_changed", "removal_incomplete"), row)
        self.assertEqual(self.git_state(path)[:3], before[:3])
        self.assertEqual((path / "replacement").read_text(), "new owner")
        self.assertEqual(self.mutations().count("worktree"), 1)

    def test_orphan_git_process_fences_recovery(self):
        path = self.standalone()
        operation = self.prepare(path, *TARGETS)["operationId"]
        self.finish_standalone(path)
        evidence, _ = self.observe("--operation", operation)
        ready = self.tmp / "held-git"
        unblock = self.tmp / "unblock-git"
        os.mkfifo(unblock)
        self.install_git_hook(f'''
import signal
if kind == "worktree":
    Path({str(ready)!r}).write_text(str(os.getpid()))
    os.kill(os.getppid(), signal.SIGKILL)
    with open({str(unblock)!r}) as channel:
        channel.read()
    raise SystemExit(86)
''')
        argv = ["python3", "-B", SCRIPTS / "t3-cleanup-targets.py",
                "run", "--operation", operation, "--evidence", evidence]
        before = self.git_state(path)
        process = subprocess.Popen(argv, cwd=self.repo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
        try:
            self.assertEqual(process.wait(timeout=45), -signal.SIGKILL)
            self.assertTrue(ready.is_file())
            self.assertEqual(self.operation(operation)["state"], "open")
            result = self.execute(operation, command="resume", status="busy", evidence=evidence)
            self.assertIn(result["reason"], ("operation_running", "liveness_unknown"), result)
            self.assert_targets(path, before)
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if ready.exists():
                pid = int(ready.read_text())
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    status = subprocess.run([self.real_ps, "-o", "stat=", "-p", str(pid)], capture_output=True,
                                            text=True, timeout=3).stdout.strip()
                    if not status or status.startswith("Z"):
                        break
                    threading.Event().wait(0.01)
                else:
                    self.fail("Fixture Git process failed to exit")
            process.wait(timeout=5)
        self.install_git_hook("")
        finished = self.execute(operation, command="resume")
        self.assertEqual(finished["rows"][0]["status"], "deleted")
        self.assert_targets(path, before, TARGETS)

    def test_settlement_and_standalone_cannot_claim_same_worktree(self):
        gid = self.unit()
        path = self.member(gid, state=True)
        self.publish()
        self.admit_settle(gid, path, *TARGETS)
        self.settle_without_completing(gid)
        self.archive_worker()
        self.invoker = "standalone-invoker"
        self.host.add(self.invoker, branch="feat/task", worktreePath=str(path))
        prepared = self.prepare(path, *TARGETS)
        operation = prepared["operationId"]
        before = self.git_state(path)
        group_evidence, _ = self.observe("--group", gid, "--command", "settle")
        own_evidence, _ = self.observe("--operation", operation)
        release = self.tmp / "release-claim"
        os.mkfifo(release)
        hold = f'''
    if target.parent.name == "operations":
        current = json.loads(Path(source).read_text())
        if current["entry"] == "settlement" and any(row["status"] == "attempting" for row in current["targets"]):
            replace(source, destination, *args, **kwargs)
            print("claimed", flush=True)
            with open({str(release)!r}) as channel:
                channel.read()
            os._exit(86)
'''
        argv = ["python3", "-B", SCRIPTS / "t3-cleanup-targets.py", "run", "--group", gid,
                "--command", "settle", "--evidence", group_evidence]
        with self.replace_hook(hold), subprocess.Popen(argv, cwd=self.repo, text=True, stdout=subprocess.PIPE,
                                                       stderr=subprocess.PIPE) as owner:
            try:
                with selectors.DefaultSelector() as poller:
                    poller.register(owner.stdout, selectors.EVENT_READ)
                    self.assertTrue(poller.select(timeout=45), "Settlement never acquired a claim")
                    self.assertEqual(owner.stdout.readline().strip(), "claimed")
                self.assertTrue(self.host.thread(WORKER)["archived"])
                result = self.execute(operation, status="busy", evidence=own_evidence)
                self.assertEqual(result["reason"], "overlapping_operation")
                self.assert_targets(path, before)
            finally:
                if owner.poll() is None:
                    owner.kill()
                owner.communicate(timeout=5)
        self.assert_targets(path, before)
