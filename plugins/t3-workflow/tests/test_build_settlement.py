import json
from pathlib import Path
import subprocess
import time

from build_output_support import BuildFixture, STATE, allocated_file, entry, row
from sidebar_support import git_snapshot


class Findings(BuildFixture):
    def test_unexplained_folder_at_the_threshold(self):
        path, job = self.job()
        registered = self.build_path(path)
        sibling = registered.parent / "sibling"
        receipt = {"buildOutputs": [entry(registered, reason="working cache")]}
        self.add(path, row(registered, "retained", kind="derived-data"))
        for blocks_delta in (-16, 0, 16):
            with self.subTest(blocks_delta=blocks_delta):
                # The threshold falls inside a block. Zero reaches the first qualifying block.
                measured = allocated_file(sibling / "payload", (50_000_000 + 4095) // 4096 + blocks_delta)
                report = self.report(path, receipt)
                child = next(item for item in report["root"]["children"] if item["path"] == str(sibling))
                self.assertEqual(any(f["code"] == "unexplained_directory" and f["path"] == str(sibling)
                                     for f in report["findings"]), blocks_delta >= 0)
                if blocks_delta >= 0:
                    self.assertGreaterEqual(measured, 50_000_000)
                self.assertGreaterEqual(child["allocatedBytes"], measured)
                self.assertFalse(child["explained"])
        stored = self.submit_receipt(job, **receipt)
        self.assertIn("unexplained_directory", {finding["code"] for finding in stored["findings"]})
        before = git_snapshot(registered.parent)
        self.assertEqual(self.settle(job).get("action"), "correct_receipt")
        self.assertEqual(git_snapshot(registered.parent), before)

    def test_empty_registry_with_a_filled_root(self):
        path, job = self.job()
        path_in_root = self.build_path(path)
        self.edit_state(path, ownership=self.state(path)["ownership"] | {"buildOutputs": []})
        allocated_file(path_in_root / "cache", 12_208)
        for fields in ({}, {"buildOutputs": []}):
            with self.subTest(fields=fields):
                result = self.submit_receipt(job, **fields)
                self.assertIn("unexplained_directory", {f["code"] for f in result.get("findings", [])})
                self.assertTrue(self.receipt_path(job).is_file())
        before = git_snapshot(path_in_root.parent)
        self.assertEqual(self.settle(job).get("action"), "correct_receipt")
        self.assertEqual(git_snapshot(path_in_root.parent), before)

    def test_every_row_needs_a_true_disposition(self):
        path = self.tree("rows")
        self.workflow(path)
        cache, evidence, gone = (self.tmp / name for name in ("cache", "evidence", "gone"))
        cache.mkdir()
        evidence.mkdir()
        self.add(path, row(cache))
        self.add(path, row(evidence, **{"class": "evidence"}))
        self.add(path, row(gone, "cleaned"))
        findings = self.report(path, {"buildOutputs": []})["findings"]
        actual = {(value["code"], value["path"]) for value in findings}
        self.assertIn(("missing_disposition", str(cache)), actual)
        self.assertIn(("row_mismatch", str(cache)), actual)
        self.assertIn(("row_mismatch", str(evidence)), actual)
        self.assertNotIn(("missing_disposition", str(evidence)), actual)
        self.assertFalse(any(value["path"] == str(gone) for value in findings))
        self.add(path, row(cache, "cleaned"))
        findings = self.report(path, {"buildOutputs": [entry(cache, "already_absent")]})["findings"]
        self.assertTrue({"still_present", "row_mismatch"} <= {
            value["code"] for value in findings if value["path"] == str(cache)})

    def test_contradictions_and_missing_reasons(self):
        path = self.tree("contradictions")
        self.workflow(path)
        cache = self.tmp / "cache"
        cache.mkdir()
        self.add(path, row(cache, "retained"))
        for entries, code in (
            ([entry(cache)], "missing_reason"),
            ([entry(cache, "deleted", remainingBytes=1)], "contradictory_entry"),
            ([entry(cache), entry(cache, "deleted")], "contradictory_entry"),
        ):
            with self.subTest(code=code):
                report = self.report(path, {"buildOutputs": entries})
                self.assertIn((code, str(cache)), {(f["code"], f["path"]) for f in report["findings"]})
        cache.rmdir()
        report = self.report(path, {"buildOutputs": [entry(cache, reason="keep")]})
        self.assertIn("contradictory_entry", {f["code"] for f in report["findings"]})

    def test_unproven_root_is_never_scanned(self):
        path = self.tree("unproven")
        self.workflow(path)
        output = self.build_path(path)
        root = output.parent
        (root / ".t3-build-root.json").unlink()
        self.edit_state(path, ownership=self.state(path)["ownership"] | {"buildOutputs": []})
        probe = self.tmp / "scanned"
        with self.instrument(f"""
import os
original = os.scandir
def scandir(path='.'):
    if not isinstance(path, int) and os.fsdecode(path) == {str(root)!r}:
        open({str(probe)!r}, 'w').close()
    return original(path)
os.scandir = scandir
"""):
            result = self.report(path, {"buildOutputs": []})
        self.assertFalse(probe.exists())
        self.assertEqual(result["root"]["status"], "unproven")
        self.assertFalse(result["root"].get("children"))
        self.assertIn(("root_unproven", str(root)), {(f["code"], f["path"]) for f in result["findings"]})

    def test_draft_and_verdicts(self):
        path = self.tree("verdicts")
        self.workflow(path)
        cache, free, gone = (self.tmp / name for name in ("cache", "free", "gone"))
        evidence = cache / "evidence"
        evidence.mkdir(parents=True)
        free.mkdir()
        for value in (row(cache), row(free), row(evidence, **{"class": "evidence"}), row(gone, "cleaned")):
            self.add(path, value)
        report = self.report(path)
        self.assertEqual(report["findings"], [])
        verdicts = {value["path"]: value["verdict"] for value in report["rows"]}
        self.assertEqual(verdicts[str(cache)], "keep")
        self.assertEqual(verdicts[str(evidence)], "keep")
        self.assertEqual(verdicts[str(free)], "candidate")
        drafts = {value["path"] for value in report["draft"]["buildOutputs"]}
        self.assertIn(str(free), drafts)
        self.assertNotIn(str(evidence), drafts)
        self.assertNotIn(str(gone), drafts)
        managed = self.build_path(path)
        other = self.new_repo("foreign")
        foreign = self.home / ".t3/worktrees/foreign/task"
        foreign.parent.mkdir(parents=True)
        self.git("worktree", "add", "-q", "-b", "feat/foreign", foreign, at=other)
        self.workflow(foreign)
        overlap = managed / "foreign-output"
        self.assertEqual(self.upsert(foreign, row(overlap)).returncode, 2)
        # A previous writer could have saved this three-field row before foreign-root checks.
        self.edit_state(foreign, ownership=self.state(foreign)["ownership"] | {"buildOutputs": [row(overlap)]})
        report = self.report(path)
        observed = next(value for value in report["rows"] if value["path"] == str(managed))
        self.assertEqual(observed["verdict"], "keep")


class Settling(BuildFixture):
    def test_complete_receipt_settles_as_verified(self):
        path, job = self.job()
        cache = self.tmp / "deleted"
        self.add(path, row(cache, "cleaned"))
        receipt = self.submit_receipt(job, buildOutputs=[
            entry(cache, "deleted", reclaimedBytes=4096, remainingBytes=0, measurement="complete")])
        self.assertEqual(receipt.get("findings"), [])
        self.assertTrue(self.receipt_path(job).exists())
        first = self.settle(job)
        self.assertEqual(first.get("action"), "organize_once")
        check = first["buildOutputCheck"]
        self.assertEqual(check["status"], "verified")
        self.assertIsNone(check["reason"])
        self.assertEqual(check["stateId"], self.state(path)["buildRootId"])
        self.assertTrue(check["receiptDigest"])
        self.assertTrue(check["checkedAt"])
        self.assertEqual(self.intent(job)["buildOutputCheck"], check)
        self.assertEqual(self.settle(job, "--confirm-organized")["buildOutputCheck"], check)
        self.assertFalse(cache.exists())

    def test_busy_and_evidence_outputs_are_kept(self):
        path, job = self.job()
        cache = self.build_path(path)
        evidence = self.tmp / "evidence"
        evidence.mkdir()
        (evidence / "report").write_text("acceptance evidence")
        lock = cache / ".kenotex-runner.lock"
        lock.touch()
        self.add(path, row(cache, "retained", kind="derived-data"))
        self.add(path, row(evidence, "retained", **{"class": "evidence"}))
        with self.hold_locks([lock]):
            active = subprocess.Popen(["python3", "-B", "-c",
                                       "import sys; print('ready', flush=True); sys.stdin.read()"],
                                      cwd=cache, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            with active:
                try:
                    self.assertEqual(active.stdout.readline().strip(), "ready")
                    before = (git_snapshot(cache), git_snapshot(evidence))
                    report = self.report(path)
                    output = next(item for item in report["rows"] if item["path"] == str(cache))
                    self.assertEqual(output["verdict"], "keep")
                    self.assertTrue(output["locked"])
                    self.submit_receipt(job, buildOutputs=[entry(cache, reason="busy and locked")])
                    self.assertEqual(self.settle(job)["buildOutputCheck"]["status"], "verified")
                    self.assertEqual((git_snapshot(cache), git_snapshot(evidence)), before)
                finally:
                    active.stdin.close()
                    active.wait(timeout=5)

    def test_registry_changes_during_the_check(self):
        path, job = self.job()
        cache = self.tmp / "retained"
        cache.mkdir()
        self.add(path, row(cache, "retained"))
        self.submit_receipt(job)
        original = self.intent(job)
        added = self.tmp / "concurrent"
        command = ["bash", str(STATE), "upsert-build-output", "--json", json.dumps(row(added))]
        marker = self.tmp / "state-change"
        with self.instrument(f"""
import os
import subprocess
original = os.lstat
def lstat(path, *args, **kwargs):
    if not isinstance(path, int) and os.fsdecode(path) == {str(cache)!r} and not os.path.exists({str(marker)!r}):
        with open({str(marker)!r}, 'x') as evidence:
            result = subprocess.run({command!r}, cwd={str(path)!r}, capture_output=True, timeout=4)
            evidence.write(str(result.returncode))
    return original(path, *args, **kwargs)
os.lstat = lstat
"""):
            result = self.settle(job)
        self.assertEqual(result.get("action"), "retry_settle", result)
        self.assertEqual(marker.read_text(), "0")
        self.assertEqual(self.intent(job), original)
        self.assertIn(str(added), {value["path"] for value in self.rows(path)})
        self.assertEqual(self.settle(job).get("action"), "correct_receipt")

        # Observe the write boundary on a fresh attempt. A nonblocking state lock
        # acquisition at the atomic group write models all state-script writers.
        self.assertFalse(self.intent(job).get("organizePending"))
        correction = self.settle(job)
        from test_build_correction import bind_correction
        job = bind_correction(self, job, correction)
        self.add(path, row(added, "cleaned"))
        self.submit_receipt(job, correctionAttempt=1,
                            buildOutputs=[entry(cache, reason="Keep for QA")])
        group_file = self.group_file(job["gid"])
        state_lock = self.workflow_file(path).with_name("t3-workflow-state.lock")
        observed = self.tmp / "commit-lock"
        with self.instrument(f"""
import fcntl
import os
original = os.replace
def replace(src, dst, *args, **kwargs):
    if os.fsdecode(dst) == {str(group_file)!r}:
        with open({str(state_lock)!r}, 'rb') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                result = 'held'
            else:
                result = 'free'
            with open({str(observed)!r}, 'w') as evidence:
                evidence.write(result)
    return original(src, dst, *args, **kwargs)
os.replace = replace
"""):
            result = self.settle(job)
        self.assertEqual(result.get("action"), "organize_once")
        self.assertTrue(observed.is_file())
        self.assertEqual(observed.read_text(), "held")

    def test_unfinished_scan_is_never_verified(self):
        path, job = self.job()
        cache = self.tmp / "blocked"
        cache.mkdir()
        self.add(path, row(cache, "retained"))
        self.submit_receipt(job)
        marker = self.tmp / "blocked-scan"
        with self.instrument(f"""
import os
import time
original = os.scandir
def scandir(path='.'):
    if not isinstance(path, int) and os.fsdecode(path) == {str(cache)!r}:
        open({str(marker)!r}, 'w').close()
        time.sleep(60)
    return original(path)
os.scandir = scandir
"""):
            start = time.monotonic()
            result = self.settle(job)
        self.assertEqual(result.get("action"), "correct_receipt", result)
        self.assertTrue(marker.exists())
        self.assertLess(time.monotonic() - start, 15)
        self.assertIn(("scan_incomplete", str(cache)), {(f["code"], f["path"]) for f in result["findings"]})

    def test_too_many_outputs_settle_as_unverified(self):
        path, job = self.job()
        outputs = []
        for index in range(4097):
            target = self.tmp / "outputs" / str(index)
            target.mkdir(parents=True)
            outputs.append(row(target))
        self.edit_state(path, ownership=self.state(path)["ownership"] | {"buildOutputs": outputs})
        self.submit_receipt(job)
        result = self.settle(job)
        self.assertEqual(result.get("action"), "correct_receipt", result)
        self.edit_state(path, ownership=self.state(path)["ownership"] | {
            "buildOutputs": [value | {"disposition": "retained"} for value in outputs]})
        from test_build_correction import bind_correction
        next_job = bind_correction(self, job, result)
        self.submit_receipt(next_job, correctionAttempt=1, buildOutputsOmitted=4097)
        check = self.settle(next_job).get("buildOutputCheck", {})
        self.assertEqual((check.get("status"), check.get("reason")), ("unverified", "too_many_outputs"))
        self.assertTrue(all(Path(value["path"]).is_dir() for value in outputs))

    def test_skipped_and_damaged_cases_are_named(self):
        for number, reason in enumerate(("state_missing", "state_damaged", "worktree_missing")):
            with self.subTest(reason=reason):
                gid = self.unit(lead=f"lead-{number}", dispatcher=f"dispatcher-{number}",
                                extra=("--stream", f"case-{number}"))
                task, worker = f"task-{number}", f"worker-{number}"
                path = self.member(gid, task=task, worker=worker, dispatcher=f"dispatcher-{number}",
                                   state=reason == "state_damaged")
                command = f"settle-{number}"
                self.submit_command(gid, command, "task.settle", task=task, workerThreadId=worker,
                                    payload={"worktreePath": str(path)})
                job = self.start_settle(gid, command)
                if reason == "state_damaged":
                    self.workflow_file(path).write_text("{")
                elif reason == "worktree_missing":
                    self.git("worktree", "remove", path)
                self.submit_receipt(job)
                result = self.settle(job)
                self.assertEqual(result.get("buildOutputCheck", {}).get("reason"), reason, result)
                self.assertEqual(result["buildOutputCheck"]["status"],
                                 "unverified" if reason == "state_damaged" else "skipped")


class Preserved(BuildFixture):
    def test_old_receipts_and_finished_settlements(self):
        path, job = self.job()
        old = self.state(path)
        old.pop("buildRootId", None)
        self.workflow_file(path).write_text(json.dumps(old))
        self.submit_receipt(job)
        receipt = self.receipt_path(job)
        before = receipt.read_bytes()
        first = self.settle(job)
        self.assertEqual(first.get("action"), "organize_once")
        if "buildOutputCheck" in first:
            self.assertNotIn("stateId", first["buildOutputCheck"])
        cache = self.tmp / "new-cache"
        cache.mkdir()
        self.add(path, row(cache))
        self.assertEqual(self.settle(job)["action"], "organize_once")
        self.assertEqual(self.settle(job, "--confirm-organized")["action"], "settled")
        self.assertEqual(self.settle(job)["action"], "already_settled")
        self.assertEqual(receipt.read_bytes(), before)
        self.assertTrue(cache.is_dir())
