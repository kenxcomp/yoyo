#!/usr/bin/env python3
"""Exercise actual state commands and optional workflow collection in a private home."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parent
sys.path.append(str(SCRIPTS.parents[1] / "t3-workflow/tests"))
from home_isolation import isolate_home

COLLECTOR = SCRIPTS.parents[1] / "t3-workflow/scripts/t3-contribution.py"
OWNER = "private-review-owner"


def digest(value):
    return sha256(value.encode()).hexdigest()


def report(*items):
    return dict(summary="private review", verdict="findings" if items else "clean",
                findings=items, step_back=[], out_of_scope=[])


class ReviewCapture(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name).resolve()
        self.repo = self.home / "repo"
        self.repo.mkdir()
        self.env = dict(HOME=str(self.home), PATH=os.environ["PATH"], GIT_CONFIG_NOSYSTEM="1",
                        T3_WORKFLOW_METRICS="1", T3_CR_LOOP_CONFIG=str(self.home / "config.json"))
        self.scripts = SCRIPTS
        for args in ("init -q -b main", "config user.name Test", "config user.email anon@example.invalid",
                     "commit -qm base --allow-empty", "switch -qc feature"):
            self.run_ok("git", *args.split())
        (self.repo / "app.txt").write_text("sample\n")
        self.run_ok("git", "add", "app.txt")
        self.run_ok("git", "commit", "-qm", "sample")

    def run_ok(self, *args):
        proc = subprocess.run(args, capture_output=True, text=True, env=self.env, cwd=self.repo)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertNotIn("metrics unavailable", proc.stderr)
        return proc.stdout.strip()

    def cr(self, *args):
        out = self.run_ok("bash", self.scripts / "t3-cr-state.sh", *args)
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def prepare(self, slots="A,B,C", purpose="initial-full"):
        self.directory = Path(self.cr("prepare", "--purpose", purpose, "--mode", "full",
                                      "--base", "main", "--slots", slots, "--owner", OWNER)["ROUND_DIR"])

    def save(self, name, obj):
        path = self.home / name
        path.write_text(json.dumps(obj))
        return path

    def bind_workflow(self):
        project = digest(json.dumps(str(self.repo / ".git")))
        route = dict(project=project, version=1, task="private-task", thread=OWNER)
        workflow = dict(taskMeta=dict(modelConfig={"_routing": route}, coordinatorThreadId=OWNER))
        self.env["T3_MODEL_WORKFLOW"] = str(self.save("workflow.json", workflow))

    def launch(self, slot, attempt="1"):
        args = [self.directory, "--owner", OWNER, "--slot", slot, "--attempt", attempt]
        self.cr("claim-slot", *args, "--provider", "codex", "--model", "private-model-" + slot,
                "--options-json", '{"reasoningEffort":"high"}' if slot == "A" else "{}")
        self.cr("record-dispatch", *args, "--task-id", "private-task", "--child-thread-id", "private-thread",
                "--child-run-id", f"private-run-{slot}-{attempt}")
        return args

    def dispatch(self, slot, output, attempt="1"):
        args = self.launch(slot, attempt)
        if output is None:
            self.cr("update-slot", *args, "--state", "interrupted", "--reason", "private reason")
        else:
            self.cr("record-result", *args, "--input", self.save("result", output))

    def reject(self, *args):
        proc = subprocess.run(["bash", self.scripts / "t3-cr-state.sh", *args],
                              capture_output=True, text=True, env=self.env, cwd=self.repo)
        self.assertIn(proc.returncode, (1, 2), proc.stdout + proc.stderr)

    def test_routine_complete_council_pins_policy(self):
        self.reject("init", "--tier", "high-risk", "--routine")
        self.cr("init", "--tier", "standard", "--routine")
        self.assertEqual(self.cr("init")["ROUTINE_REVIEW"], "1")
        self.prepare()
        for slot in "ABC":
            self.dispatch(slot, report())
        out = self.cr("finish", self.directory, "--merged", self.save("merged", report()))
        self.assertEqual((out["ROUTINE_BASIS"], out["CLEAN_STREAK"]), ("initial-full", "1"))
        self.assertEqual(self.cr("next", "--base", "main")["CONVERGENCE_RECORDED"], "0")
        self.reject("mark-converged", "--base", "HEAD")
        self.cr("mark-converged", "--base", "main")
        self.assertEqual(self.cr("next", "--base", "main")["CONVERGENCE_RECORDED"], "1")
        self.cr("verify-final-gate", "--base", "main")
        if COLLECTOR.is_file():
            self.assertEqual(len(self.rows("cr_end")), 1)
        self.env["CR_LOOP_TIER"] = "high-risk"
        self.assertEqual(self.cr("next", "--base", "main")["PURPOSE"], "confirmation-full")
        self.assertEqual(self.cr("release-state", "get")["CONVERGED_HEAD"], "")
        self.reject("mark-converged", "--base", "main")
        self.reject("verify-final-gate", "--base", "main")

    def test_routine_escalation_survives_original_stage_environment(self):
        self.env["CR_LOOP_TIER"] = "standard"
        self.cr("init", "--tier", "standard", "--routine")
        self.cr("init", "--tier", "high-risk")
        status = self.cr("init")
        self.assertEqual(status["CR_LOOP_TIER"], "high-risk")
        self.assertEqual(status["ROUND_CAP"], "3")
        self.assertEqual(status["MAX_ROUNDS"], "8")
        self.assertEqual(status["RISK_PROMPT_ROUND"], "2")
        self.assertEqual(status["ROUTINE_REVIEW"], "0")
        self.reject("init", "--tier", "standard")

    def test_routine_partial_cannot_close(self):
        self.cr("init", "--tier", "ui-light", "--routine")
        self.prepare()
        for slot in "ABC":
            self.dispatch(slot, None if slot == "C" else report())
        self.cr("finish", self.directory, "--merged", self.save("merged", report()),
                "--partial-approved", "accepted missing C")
        self.assertEqual(self.cr("next", "--base", "main")["PURPOSE"], "confirmation-full")
        self.reject("mark-converged", "--base", "main")

    def test_existing_standard_cannot_opt_in(self):
        self.cr("init", "--tier", "standard")
        self.reject("init", "--tier", "standard", "--routine")
        self.assertEqual(self.cr("init")["ROUTINE_REVIEW"], "0")

    def local_review(self, evidence):
        self.cr("init", "--tier", "standard", "--routine")
        self.prepare("A,B")
        item = dict(title="Missing guard", severity="P2", reopens="", location="app.txt:1",
                    pattern="Unchecked input", still_wrong="", instances=["app.txt:1"],
                    fix="Validate", prevent="Add test")
        self.dispatch("A", report(item))
        self.dispatch("B", report())
        merged = dict(item, sources=["A"], merged_from=[dict(slot="A", index=0)])
        first = self.cr("finish", self.directory, "--merged", self.save("merged", report(merged)))
        (self.repo / "app.txt").write_text("checked\n")
        self.run_ok("git", "commit", "-qam", "single local fix")
        self.directory = Path(self.cr("prepare", "--purpose", "incremental", "--mode", "incremental",
                                      "--since", first["REVIEWED_HEAD"], "--base", "main",
                                      "--slots", "A", "--owner", OWNER)["ROUND_DIR"])
        self.dispatch("A", report())
        self.reject("finish", self.directory, "--local-impact", " ")
        return self.cr("finish", self.directory, *evidence)

    def test_local_incremental_requires_evidence(self):
        self.local_review([])
        self.assertEqual(self.cr("next", "--base", "main")["PURPOSE"], "confirmation-full")
        self.reject("mark-converged", "--base", "main")

    def test_local_incremental_preserves_real_streak(self):
        evidence = "only app input handling, focused test_input passed"
        out = self.local_review(["--local-impact", evidence])
        self.assertEqual((out["ROUTINE_BASIS"], out["CLEAN_STREAK"]), ("local-impact", "1"))
        self.assertIn(evidence, Path(out["LEDGER"]).read_text())
        self.cr("mark-converged", "--base", "main")
        self.cr("verify-final-gate", "--base", "main")
        (self.repo / "app.txt").write_text("uncommitted candidate\n")
        self.reject("verify-final-gate", "--base", "main")

    def rows(self, kind):
        rows = []
        for path in (self.home / ".t3-workflow-observations").rglob("*.json"):
            raw = path.read_text()
            self.assertNotIn("private", raw)
            self.assertNotIn("app.txt", raw)
            entry = json.loads(raw)
            if entry["data"]["kind"] == kind:
                rows.append(entry["data"])
        return rows

    def lose_receipt(self, kind, status):
        # Simulate a stopped observer after the native CAS or transaction.
        for path in (self.home / ".t3-workflow-observations").rglob("*.json"):
            entry = json.loads(path.read_text())["data"]
            if entry["kind"] == kind and entry.get("status") == status:
                path.unlink()
                return
        self.fail("missing receipt to discard")

    @unittest.skipUnless(COLLECTOR.is_file(), "workflow plugin absent")
    def test_council_and_adjudication(self):
        self.prepare()
        self.assertIn("Independently review the entire diff", (self.directory / "prompt.md").read_text())
        identity = self.cr("contribution-id", self.directory)
        self.assertEqual(identity["ROUND"], "1")
        self.assertEqual(identity["FINDINGS"], "")
        self.assertEqual(identity["BASE"], self.run_ok("git", "rev-parse", "main"))
        self.assertEqual(identity["HEAD"], self.run_ok("git", "rev-parse", "HEAD"))
        original = dict(title="Missing null guard", severity="P1", reopens="", location="app.txt:1",
                        pattern="Unchecked input", still_wrong="", instances=["app.txt:1"],
                        fix="Validate at boundary", prevent="Add invariant test")
        dismissed = dict(original, title="Other issue", severity="P2")
        reopen = dict(dismissed, title="Disproved reopen", reopens="C1", still_wrong="Reported again")
        self.dispatch("A", report(original, dismissed, reopen))
        self.dispatch("B", report(dict(original, severity="P2")))
        self.dispatch("C", None)
        self.dispatch("C", report(), "2")
        merged = dict(original, sources=["A", "B"], merged_from=[dict(slot=s, index=0) for s in "AB"],
                      merge_rationale="Same missing null guard on the same line")
        outcome = dict(slot="A", index=1, title=dismissed["title"], severity="P2",
                       code_evidence="private code evidence", outcome="false_positive", reopens=None)
        second = dict(outcome, title=reopen["title"], index=2, reopens="C1")
        verdict = self.cr("finish", self.directory, "--merged", self.save("merged", report(merged)),
                          "--dismissed-findings", self.save("dismissed", [outcome, second]))
        self.cr("finish", self.directory)
        self.assertEqual(self.cr("contribution-id", self.directory), dict(identity, FINDINGS="C1"))
        start, = self.rows("cr_start")
        self.assertEqual(start["case"], digest(identity["CASE"]))
        self.assertEqual(start["round"], digest(identity["ROUND"]))
        self.assertEqual(start["purpose"], "initial-full")
        receipts = self.rows("cr_slot")
        self.assertEqual(len(receipts), 12)
        self.assertEqual(sum(e["status"] == "interrupted" for e in receipts), 1)
        self.assertEqual(sum(e["status"] == "completed" for e in receipts), 3)
        for event in receipts:
            self.assertEqual(event["effort"], "high" if event["slot"] == digest("A") else "")
        findings = self.rows("cr_finding")
        self.assertEqual({(r["slot"], r["finding"], r["outcome"]) for r in findings},
                         {(digest(s), digest("C1"), "confirmed") for s in "AB"} |
                         {(digest("A"), digest(f"U1-1-{i}"), "false_positive") for i in (1, 2)})
        self.assertFalse(any(r["reopened"] for r in findings))
        self.assertEqual({(r["original_severity"], r["severity"]) for r in findings
                          if r["finding"] == digest("C1")}, {("P2", "P1"), ("P1", "P1")})
        end, = self.rows("cr_end")
        self.assertEqual((end["status"], end["findings"]), ("completed", 4))
        def summary():
            output = self.run_ok("python3", "-B", COLLECTOR.with_name("t3-insights.py"),
                                 "contributions", "--repo", self.repo)
            return json.loads(output)["reviews"]["team"]

        before = summary()
        self.assertEqual(before["false_positive"], 2)
        self.assertEqual((before["shared_p0_p1"], before["p1"], before["zero_findings"]), (1, 1, 1))
        self.assertEqual((before["attempts"], before["interrupted_attempts"]), (4, 1))
        self.cr("adjudicate-scope", verdict["DISPUTE_FP"], "--base", "main", "--classes", "C1",
                "--decision", "out-of-scope", "--user-confirmed", "--reason", "private reason",
                "--scope-boundary", "private boundary", "--evidence", "private evidence")
        revision, = self.rows("cr_revision")
        self.assertEqual((revision["outcome"], revision["finding"]), ("excluded", digest("C1")))
        self.assertEqual(revision["round"], start["round"])
        self.assertEqual(revision["basis"], "out-of-scope")
        after = summary()
        self.assertEqual((after["p1"], after["excluded"], after["false_positive"]), (0, 1, 2))
        self.assertEqual(after["adjustments"], {"out-of-scope": 1})

    @unittest.skipUnless(COLLECTOR.is_file(), "workflow plugin absent")
    def test_opt_out_cancellation_and_zero_findings(self):
        self.env["T3_WORKFLOW_METRICS"] = "0"
        self.prepare("A")
        self.cr("cancel-round", self.directory, "--owner", OWNER, "--reason", "private")
        self.assertFalse((self.home / ".t3-workflow-observations").exists())
        self.env["T3_WORKFLOW_METRICS"] = "1"
        self.prepare("A", purpose="full")
        self.dispatch("A", report())
        self.cr("finish", self.directory)
        self.prepare("A", purpose="confirmation-full")
        self.cr("cancel-round", self.directory, "--owner", OWNER, "--reason", "private")
        self.assertEqual({e["purpose"] for e in self.rows("cr_start")}, {"full", "confirmation-full"})
        self.assertEqual({(e["status"], e.get("findings")) for e in self.rows("cr_end")},
                         {("cancelled", None), ("completed", 0)})

    @unittest.skipUnless(COLLECTOR.is_file(), "workflow plugin absent")
    def test_running_and_cancel_replay_cannot_backfill_opt_out(self):
        self.env["T3_WORKFLOW_METRICS"] = "0"
        self.prepare("A")
        slot = self.launch("A")
        self.env["T3_WORKFLOW_METRICS"] = "1"
        self.cr("update-slot", *slot, "--state", "running")
        self.assertEqual(self.rows("cr_slot"), [])
        cancel = ["cancel-round", self.directory, "--owner", OWNER]
        self.env["T3_WORKFLOW_METRICS"] = "0"
        self.cr(*cancel)
        self.env["T3_WORKFLOW_METRICS"] = "1"
        self.cr(*cancel)
        self.assertFalse((self.home / ".t3-workflow-observations").exists())

    @unittest.skipUnless(COLLECTOR.is_file(), "workflow plugin absent")
    def test_cancel_preserves_slot_eligibility_and_original_scope(self):
        self.prepare("A,B")
        first = self.launch("A")
        self.lose_receipt("cr_slot", "dispatched")
        self.bind_workflow()
        self.cr("update-slot", *first, "--state", "running")
        self.assertFalse(any(e["status"] == "dispatched" for e in self.rows("cr_slot")))
        self.env.pop("T3_MODEL_WORKFLOW")
        self.cr("update-slot", *first, "--state", "running")
        self.assertTrue(any(e["status"] == "dispatched" for e in self.rows("cr_slot")))
        self.launch("B")
        self.env["T3_WORKFLOW_METRICS"] = "0"
        self.cr("update-slot", *first, "--state", "cancelled")
        self.env["T3_WORKFLOW_METRICS"] = "1"
        cancel = ["cancel-round", self.directory, "--owner", OWNER]
        self.cr(*cancel)
        original, = self.rows("cr_end")
        cancelled, = [e for e in self.rows("cr_slot") if e["status"] == "cancelled"]
        self.assertEqual(cancelled["slot"], digest("B"))
        self.lose_receipt("cr_end", "cancelled")
        self.lose_receipt("cr_slot", "cancelled")
        self.bind_workflow()
        self.cr(*cancel)
        self.assertEqual(self.rows("cr_end"), [])
        self.assertFalse(any(e["status"] == "cancelled" for e in self.rows("cr_slot")))
        self.env.pop("T3_MODEL_WORKFLOW")
        self.cr(*cancel)
        self.assertEqual(self.rows("cr_end"), [original])
        self.assertEqual([e for e in self.rows("cr_slot") if e["status"] == "cancelled"], [cancelled])

    @unittest.skipUnless(COLLECTOR.is_file(), "workflow plugin absent")
    def test_result_and_finish_replay_restore_lost_receipts(self):
        self.prepare("A")
        self.dispatch("A", report())
        self.lose_receipt("cr_slot", "completed")
        for _ in range(2):
            duplicate = self.cr("record-result", self.directory, "--owner", OWNER, "--slot", "A",
                                "--attempt", "1", "--input", self.home / "result")
            self.assertEqual(duplicate["DUPLICATE_NOOP"], "1")
        self.assertEqual(sum(e["status"] == "completed" for e in self.rows("cr_slot")), 1)
        verdict = self.cr("finish", self.directory)
        closed, = self.rows("cr_end")
        self.assertGreater(closed["closed_ms"], 0)
        self.lose_receipt("cr_end", "completed")
        # A sealed round can no longer accept record-result. The finish
        # receipt must be sufficient to restore the final slot as well.
        self.lose_receipt("cr_slot", "completed")
        self.assertEqual(self.cr("finish", self.directory), verdict)
        self.assertEqual(sum(e["status"] == "completed" for e in self.rows("cr_slot")), 1)
        self.assertEqual(self.cr("finish", self.directory), verdict)
        self.assertEqual(self.rows("cr_end"), [closed])

    @unittest.skipUnless(COLLECTOR.is_file(), "workflow plugin absent")
    def test_finish_cannot_backfill_opted_out_findings(self):
        self.prepare("A")
        self.env["T3_WORKFLOW_METRICS"] = "0"
        self.dispatch("A", report(dict(title="Missing check", severity="P1", reopens="", location="app.txt:1",
                                       pattern="Unchecked input", still_wrong="", instances=["app.txt:1"],
                                       fix="Validate", prevent="Add test")))
        self.env["T3_WORKFLOW_METRICS"] = "1"
        self.cr("finish", self.directory)
        self.cr("finish", self.directory)
        self.assertEqual(self.rows("cr_slot") + self.rows("cr_finding"), [])
        self.assertEqual(self.rows("cr_end")[0]["findings"], 1)

    @unittest.skipUnless(COLLECTOR.is_file(), "workflow plugin absent")
    def test_idempotent_replay_respects_original_opt_out(self):
        self.env["T3_WORKFLOW_METRICS"] = "0"
        self.prepare("A")
        self.dispatch("A", report())
        self.env["T3_WORKFLOW_METRICS"] = "1"
        self.cr("record-result", self.directory, "--owner", OWNER, "--slot", "A",
                "--attempt", "1", "--input", self.home / "result")
        self.env["T3_WORKFLOW_METRICS"] = "0"
        self.cr("finish", self.directory)
        self.env["T3_WORKFLOW_METRICS"] = "1"
        self.cr("finish", self.directory)
        self.assertFalse((self.home / ".t3-workflow-observations").exists())

    @unittest.skipUnless(COLLECTOR.is_file(), "workflow plugin absent")
    def test_bound_partial_and_transaction_recovery(self):
        self.bind_workflow()
        self.prepare("A,B")
        self.dispatch("A", report())
        self.dispatch("B", None)
        self.cr("finish", self.directory, "--partial-approved", "private approval")
        self.lose_receipt("cr_end", "partial")
        self.lose_receipt("cr_slot", "interrupted")
        state = self.directory.parents[1]
        # Replay an interrupted finish publication using its existing sealed data.
        (state / "pending.tx").write_text(
            f"tx_dir={self.directory}/tx\ntx_branch=feature\ntx_kind=finish\ntx_round_dir={self.directory}\n")
        self.cr("finish")
        end, = self.rows("cr_end")
        self.assertEqual(end["status"], "partial")
        self.assertEqual(sum(e["status"] == "interrupted" for e in self.rows("cr_slot")), 1)
        self.assertFalse((state / "pending.tx").exists())
        paths = (self.home / ".t3-workflow-observations").rglob("*.json")
        self.assertEqual({json.loads(path.read_text())["scope"] for path in paths}, {"bound"})

    @unittest.skipUnless(COLLECTOR.is_file(), "workflow plugin absent")
    def test_drift_discards_completed_reports(self):
        self.prepare("A")
        self.dispatch("A", report())
        state = Path(self.cr("paths")["STATE"])
        active = state.read_bytes()
        self.run_ok("git", "commit", "-qm", "next", "--allow-empty")
        proc = subprocess.run(["bash", SCRIPTS / "t3-cr-state.sh", "finish", self.directory],
                              capture_output=True, text=True, cwd=self.repo, env=self.env)
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertIn("VERDICT=head-drift", proc.stdout)
        end, = self.rows("cr_end")
        self.assertEqual(end["status"], "cancelled")
        self.assertNotIn("findings", end)

        # Crash between sealing drift and releasing the active branch pointer.
        seal = self.directory / "active_round.json"
        sealed = seal.read_bytes()
        self.assertEqual(json.loads(sealed)["status"], "drifted")
        state.write_bytes(active)
        for action in ("diagnose", "verify-final-gate"):
            with self.subTest(action=action):
                result = subprocess.run(["bash", self.scripts / "t3-cr-state.sh", action, "--base", "main"],
                                        capture_output=True, text=True, cwd=self.repo, env=self.env)
                self.assertEqual(result.returncode, int(action == "verify-final-gate"))
                self.assertIn("run next", result.stdout)
                self.assertEqual(state.read_bytes(), active)
        for args in (("accept-risk", "missing", "--all"), ("downgrade-p1", "missing", "--all"),
                     ("adjudicate-scope", "missing", "--classes", "C1", "--decision", "must-fix",
                      "--user-confirmed", "--evidence", "fixture")):
            with self.subTest(action=args[0]):
                state.write_bytes(active)
                result = subprocess.run(["bash", self.scripts / "t3-cr-state.sh", *args, "--reason", "fixture"],
                                        capture_output=True, text=True, cwd=self.repo, env=self.env)
                self.assertEqual(result.returncode, 2)  # No valid pending decision.
                self.assertNotIn("active round", result.stderr)
                self.assertNotIn(str(self.directory), state.read_text())
                self.assertEqual(seal.read_bytes(), sealed)
        state.write_bytes(active)
        self.assertNotEqual(self.cr("next", "--base", "main")["PURPOSE"], "resume")
        self.assertNotIn(str(self.directory), state.read_text())
        self.prepare("A")
        self.assertEqual(seal.read_bytes(), sealed)
        self.assertEqual(self.rows("cr_end"), [end])

    def test_round_pointer_is_classified_once(self):
        source = (SCRIPTS / "t3-cr-state.sh").read_text()
        self.assertEqual(source.count("$(sget active_round_dir)"), 1)

    def test_optional_observer_does_not_gate(self):
        self.scripts = self.home / "plugins/t3-cr-loop/scripts"
        shutil.copytree(SCRIPTS, self.scripts)
        self.prepare("A")
        self.dispatch("A", report())
        broken = self.home / "plugins/t3-workflow/scripts/t3-contribution.py"
        broken.parent.mkdir(parents=True)
        broken.write_text("raise RuntimeError('private')\n")
        proc = subprocess.run(["bash", self.scripts / "t3-cr-state.sh", "finish", self.directory],
                              capture_output=True, text=True, cwd=self.repo, env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("VERDICT=clean", proc.stdout)
        self.assertIn("metrics unavailable", proc.stderr)
        self.assertNotIn("private", proc.stderr)


if __name__ == "__main__":
    unittest.main()
