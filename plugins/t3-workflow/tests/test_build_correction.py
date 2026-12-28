import json

from build_output_support import BuildFixture, FLOW, allocated_file, entry, row
from retirement_support import DISPATCHER, LOCAL, WORKER
from sidebar_support import git_snapshot


def bind_correction(test, job, correction):
    run = test.host.call("t3_thread_send", {
        "threadId": job["worker"], "mode": "queue",
        "clientRequestId": correction["clientRequestId"], "message": correction["authorizedMessage"],
    }, DISPATCHER)["runId"]
    test.group_flow(job["gid"], "bind-cleanup", job["command"], "--task", job["task"], "--run", run)
    return job | {"run": run}


class CorrectionFixture(BuildFixture):
    def start_refusal(self):
        path, job = self.job()
        cache = self.tmp / "cache"
        cache.mkdir()
        (cache / "data").write_text("keep")
        self.add(path, row(cache))
        self.submit_receipt(job)
        return path, job, cache

    def correction(self, job, attempt=1, *flags, status="completed"):
        result = self.settle(job, *flags, status=status)
        self.assertEqual(result.get("action"), "correct_receipt", result)
        self.assertEqual(result.get("correctionAttempt"), attempt)
        marker = f"[t3-cleanup:{job['gid']}:{job['command']}:fix-{attempt}]"
        self.assertEqual(result["correlationMarker"], marker)
        self.assertEqual(result["workerThreadId"], job["worker"])
        self.assertTrue(result["clientRequestId"])
        self.assertIn(marker, result["authorizedMessage"])
        self.assertIn(str(FLOW), result["authorizedMessage"])
        for finding in result["findings"]:
            self.assertIn(finding["path"], result["authorizedMessage"])
            self.assertIn(finding["code"], result["authorizedMessage"])
        return result

    def finish_correction(self, path, job, cache, attempt=1, *extra):
        self.add(path, row(cache, "retained"))
        result = self.submit_receipt(job, *extra, correctionAttempt=attempt, cleanupRunId=job["run"],
                                     buildOutputs=[entry(cache, reason="Retained for QA")])
        self.assertEqual(result.get("findings"), [])
        self.assertEqual(self.settle(job).get("action"), "organize_once")
        return self.settle(job, "--confirm-organized")


class Correcting(CorrectionFixture):
    def test_refused_receipt_is_corrected_and_settled(self):
        path, job, cache = self.start_refusal()
        before = git_snapshot(cache)
        original_receipt = self.receipt_path(job).read_bytes()
        correction = self.correction(job)
        self.assertFalse(self.receipt_path(job).exists())
        self.assertEqual(self.receipt_path(job, 0).read_bytes(), original_receipt)
        intent = self.intent(job)
        self.assertIsNone(intent["cleanupRunId"])
        history = intent["cleanupRunHistory"]
        self.assertEqual([(item["runId"], item["attempt"]) for item in history], [(job["run"], 0)])
        self.assertTrue(history[0]["receiptDigest"])
        next_job = bind_correction(self, job, correction)
        result = self.finish_correction(path, next_job, cache)
        self.assertEqual(result.get("action"), "settled")
        self.assertEqual(result["buildOutputCheck"]["status"], "verified")
        self.assertEqual(result["refusedReceipts"], [str(self.receipt_path(job, 0))])
        self.assertEqual(git_snapshot(cache), before)

    def test_late_and_repeated_calls_change_nothing(self):
        path, job, cache = self.start_refusal()
        correction = self.correction(job)
        record = self.group_file(job["gid"])
        directory = self.receipt_path(job).parent
        before = (record.read_bytes(), git_snapshot(directory))
        self.assertEqual(self.correction(job)["clientRequestId"], correction["clientRequestId"])
        result = self.receipt_process(job, self.receipt(job, cleanupRunId=job["run"]))
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.startswith("t3-flow:"))
        self.assertEqual((record.read_bytes(), git_snapshot(directory)), before)
        self.add(path, row(cache, "retained"))
        # The Worker can write before bind, but a stale attempt cannot replace its receipt.
        sent = self.submit_receipt(job, correctionAttempt=1, buildOutputs=[
            entry(cache, reason="Retained for QA")])
        self.assertEqual(sent.get("findings"), [])
        next_job = bind_correction(self, job, correction)
        before = (record.read_bytes(), git_snapshot(directory))
        result = self.receipt_process(next_job, self.receipt(next_job, correctionAttempt=2))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((record.read_bytes(), git_snapshot(directory)), before)
        self.assertEqual(self.settle(next_job).get("action"), "organize_once")

    def test_stop_between_move_and_commit_is_recovered(self):
        _, job, _ = self.start_refusal()
        active, refused = self.receipt_path(job), self.receipt_path(job, 0)
        original = active.read_bytes()
        record = self.group_file(job["gid"])
        before = record.read_bytes()
        with self.instrument(f"""
import os
original = os.rename
def rename(src, dst, *args, **kwargs):
    result = original(src, dst, *args, **kwargs)
    if os.fsdecode(src).endswith({active.name!r}) and os.fsdecode(dst).endswith({refused.name!r}):
        os._exit(71)
    return result
os.rename = rename
"""):
            process = self.process(FLOW, *self.settle_args(job))
        self.assertEqual(process.returncode, 71, process.stdout)
        self.assertFalse(active.exists())
        self.assertEqual(refused.read_bytes(), original)
        self.assertEqual(record.read_bytes(), before)
        late = self.receipt_process(job, self.receipt(job))
        self.assertNotEqual(late.returncode, 0)
        self.assertEqual(record.read_bytes(), before)
        self.correction(job)
        self.assertFalse(active.exists())
        self.assertEqual(refused.read_bytes(), original)
        self.assertEqual(len(self.intent(job)["cleanupRunHistory"]), 1)

    def test_refused_receipt_no_longer_counts(self):
        _, job, cache = self.start_refusal()
        self.correction(job)
        self.assertFalse(self.receipt_path(job).exists())
        self.assertTrue(self.receipt_path(job, 0).is_file())
        self.assertFalse(self.intent(job).get("organizePending"))
        # Changing disk alone must never restore the previously refused receipt.
        (cache / "data").unlink()
        cache.rmdir()
        self.correction(job)
        self.assertFalse(self.receipt_path(job).exists())

    def test_run_without_a_receipt_opens_the_next_attempt(self):
        _, job, _ = self.start_refusal()
        attempt = bind_correction(self, job, self.correction(job))
        self.correction(attempt, 2)
        history = self.intent(job)["cleanupRunHistory"]
        self.assertEqual(history[-1]["runId"], attempt["run"])
        self.assertEqual(history[-1]["attempt"], 1)
        self.assertIsNone(history[-1]["receiptDigest"])
        self.assertFalse(self.receipt_path(job, 1).exists())

    def test_limit_and_its_extension(self):
        path, original, cache = self.start_refusal()
        job = original
        for attempt in range(1, 4):
            job = bind_correction(self, job, self.correction(job, attempt))
            self.submit_receipt(job, correctionAttempt=attempt)
        exhausted = self.settle(job)
        self.assertEqual(exhausted.get("action"), "correction_exhausted")
        self.assertTrue(exhausted["findings"])
        self.assertTrue(self.intent(job)["correction"]["exhausted"])
        record = self.group_file(job["gid"])
        before = record.read_bytes()
        self.assertEqual(self.settle(job).get("action"), "correction_exhausted")
        self.assertEqual(record.read_bytes(), before)
        job = bind_correction(self, job, self.correction(job, 4, "--extend-correction", "--evidence", "user-approved"))
        self.assertEqual(self.finish_correction(path, job, cache, 4)["action"], "settled")

    def test_local_remote_legacy_task(self):
        gid = self.unit()
        _, path = self.declared_member(gid, environment=LOCAL)
        self.git("branch", "feat/target-worker", "HEAD", at=path)
        self.git("symbolic-ref", "HEAD", "refs/heads/feat/target-worker", at=path)
        self.workflow(path)
        cache = self.build_path(path)
        self.edit_state(path, ownership=self.state(path)["ownership"] | {"buildOutputs": []})
        allocated_file(cache / "data", 12_208)
        job = self.start_job(gid, path)
        writer = ("--from-dispatcher", "--dispatcher", DISPATCHER, "--epoch", "1")
        result = self.submit_receipt(job, *writer, cleanupRunId=job["run"])
        self.assertIn("unexplained_directory", {f["code"] for f in result.get("findings", [])})
        job = bind_correction(self, job, self.correction(job))
        result = self.submit_receipt(job, *writer, correctionAttempt=1, cleanupRunId=job["run"],
                                     buildOutputs=[entry(cache, reason="Keep for investigation")])
        self.assertEqual(result.get("findings"), [])
        self.assertEqual(self.settle(job)["buildOutputCheck"]["status"], "verified")
        self.assertEqual(self.settle(job, "--confirm-organized")["action"], "settled")
        self.assertTrue((cache / "data").is_file())


class Retiring(CorrectionFixture):
    def retirement_job(self, *, managed=False, registered=False):
        gid = self.unit()
        path = self.member(gid, state=True)
        child = self.child(path)
        cache = None
        if managed:
            cache = self.build_path(path)
        elif registered:
            cache = self.tmp / "cache"
            cache.mkdir()
            self.add(path, row(cache))
        self.approve()
        issued = self.next()
        self.assertEqual(issued["action"]["step"], "settle-task")
        self.assertEqual(self.perform(issued["action"]), "ok")
        command, = self.queued_settles(gid)
        job = self.start_settle(gid, command)
        return path, child, job, cache

    def test_grouped_retirement_continues_after_a_correction(self):
        path, child, job, cache = self.retirement_job(managed=True)
        receipt = self.clean_worker(job, receipt=False)
        self.assertTrue(receipt["gitStatusClean"], receipt)
        self.assertFalse(child.exists())
        self.assertEqual(receipt["removedWorktrees"], [str(child)])
        orphan = cache.parent / "unexplained"
        allocated_file(orphan / "data", 12_208)
        self.add(path, row(cache, "retained", kind="derived-data"))
        initial = receipt | {"buildOutputs": [entry(cache, reason="QA cache")]}
        self.success(self.receipt_process(job, initial))
        correction = self.correction(job)
        self.assertIn("report-only", correction["authorizedMessage"])
        self.assertIn(str(orphan), correction["authorizedMessage"])
        job = bind_correction(self, job, correction)
        self.submit_receipt(job, cleanupRunId=job["run"], correctionAttempt=1, buildOutputs=[
            entry(cache, reason="QA cache"), entry(orphan, reason="Inspect later")])
        self.host.finish(WORKER)
        self.assertEqual(self.settle(job).get("action"), "organize_once")
        self.end_settle(job)
        self.host.finish(DISPATCHER)
        self.assertTrue((orphan / "data").is_file())
        _, answer = self.drive(until="deliver-summary")
        self.assertEqual(answer.get("state"), "action", answer)
        summary = "\n".join(answer["action"]["mustInclude"])
        self.assertEqual(summary.count(str(child)), 1)
        branch, = receipt["deletedBranches"]
        self.assertEqual(summary.count(branch), 1)

    def test_restored_receipt_continues_and_malformed_receipt_halts(self):
        path, _, job, cache = self.retirement_job(registered=True)
        result = self.clean_worker(job, receipt=True)
        receipt = self.receipt_path(job)
        valid = receipt.read_bytes()
        correction = self.correction(job)
        self.assertNotEqual(self.next("ok").get("reason"), "cleanup_receipt_missing")
        job = bind_correction(self, job, correction)
        self.add(path, row(cache, "retained"))
        self.submit_receipt(job, correctionAttempt=1, buildOutputs=[entry(cache, reason="QA")])
        self.host.finish(WORKER)
        self.assertEqual(self.settle(job).get("action"), "organize_once")
        self.assertNotEqual(self.next().get("reason"), "cleanup_receipt_missing")
        self.assertTrue(result["gitStatusClean"])
        self.assertEqual(self.receipt_path(job, 0).read_bytes(), valid)
        self.assertFalse(self.intent(job).get("settled"))

        # An invalid active file in the first attempt still halts retirement.
        # Use a fresh confirmation because the halt is terminal for its ledger.
        scenario = Retiring()
        scenario.setUp()
        try:
            _, _, malformed_job, _ = scenario.retirement_job()
            scenario.clean_worker(malformed_job, receipt=True)
            scenario.receipt_path(malformed_job).write_text("{")
            answer = scenario.next("ok")
            self.assertEqual(answer.get("state"), "halt", answer)
            self.assertEqual(answer.get("reason"), "cleanup_receipt_missing", answer)
        finally:
            scenario.doCleanups()

    def test_exhausted_correction_halts(self):
        _, _, job, _ = self.retirement_job(registered=True)
        self.submit_receipt(job)
        for attempt in range(1, 4):
            self.host.finish(WORKER)
            job = bind_correction(self, job, self.correction(job, attempt))
            self.submit_receipt(job, correctionAttempt=attempt)
        self.host.finish(WORKER)
        self.assertEqual(self.settle(job).get("action"), "correction_exhausted")
        self.assertEqual(self.next("ok").get("reason"), "cleanup_failed")
