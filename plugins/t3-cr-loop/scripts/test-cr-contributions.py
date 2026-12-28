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


    def evidence_files(self, **files):
        for name, content in {"tests/test_panel.py": "assert True\n", **files}.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            self.run_ok("git", "add", name)
        self.run_ok("git", "commit", "-qm", "Add review evidence")

    def panel_finding(self, title="Assertion is too loose",
                     pattern="The assertion accepts any nonempty label", **fields):
        location = "tests/test_panel.py:1"
        return dict({"title": title, "pattern": pattern, "severity": "P2", "reopens": "",
                     "location": location, "instances": [location], "still_wrong": "",
                     "fix": "Adjust the test", "prevent": "Review the test"}, **fields)

    def merged_finding(self, item, slots="AB", index=0):
        return dict(item, sources=list(slots), merged_from=[dict(slot=s, index=index) for s in slots],
                    merge_rationale="Same concern in the panel test")

    def cr_result(self, *args):
        return subprocess.run(["bash", self.scripts / "t3-cr-state.sh", *args],
                              capture_output=True, text=True, env=self.env, cwd=self.repo)

    def project_test_policy(self, tier="ui-light", skip="1"):
        self.env.update(CR_LOOP_TIER=tier, CR_LOOP_SKIP_P3=skip)

    def assert_reclassified(self, out, classes=("C1",), indices=None):
        if indices is None:
            indices = range(len(classes))
        expected = [{"index": index, "class": cause, "original": "P2", "effective": "P3",
                     "rule": "ui-test-only-v1"} for index, cause in zip(indices, classes)]
        line = out.get("RECLASSIFIED")
        self.assertIsNotNone(line, "finish must expose the reclassification audit")
        self.assertEqual(json.loads(line), expected)
        self.assertNotRegex(line, r"\s")
        verdict = (self.directory / "verdict").read_text().splitlines()
        self.assertEqual([row for row in verdict if row.startswith("RECLASSIFIED=")],
                         ["RECLASSIFIED=" + line])
        seal = json.loads((self.directory / "active_round.json").read_text())
        self.assertEqual(seal.get("reclassified"), expected)
        return expected

    def assert_skipped_test_findings(self, out, count=1):
        self.assertEqual(tuple(out.get(key) for key in ("VERDICT", "P2", "P3")),
                         ("p3-only", "0", str(count)), "test-only P2 findings must count as skipped P3")
        self.assertEqual(out["DIRTY_SINCE_STEP_BACK"].split("/")[0], "0")
        self.assertEqual(out["RISK_PROMPT_MANDATORY"], "0")
        self.assertEqual(out["STOP_REQUIRED"], "0")

    def test_prompt_states_rule_of_each_tier(self):
        head = self.run_ok("git", "rev-parse", "HEAD")
        base = self.run_ok("git", "rev-parse", "main")
        ui_rule = ("This tier has no exception: a finding about tests alone is P3. Start its pattern "
                   "with [test-only:<kind>], where <kind> is assertion, style, synthetic-edge, "
                   "environment, mutation or obsolete-ui.")
        core_rule = ("The only exception, for P2: a real, unverified core business or data-safety "
                     "behavior. Name that behavior and explain why the existing tests would miss "
                     "its regression.")
        shared = [
            "- Severity (classify strictly; if a finding fails ANY requirement of a level, downgrade it):",
            "  - P0: Data loss/corruption, wrong persistent write, security/privacy breach, or common-path crash/deadlock.",
            "  - P1: MUST satisfy BOTH (a) reproducible on a normal user/API path without narrow timing "
            "interleaving or contrived host setups, AND (b) causes material functional failure, "
            "broken contract, or wrong persistent state.",
            "  - P2: Real defects that fail P1's bar — e.g. narrow/sub-frame concurrency races, "
            "fail-closed/zero-wrong-write edge cases recoverable by retry, platform/OS API limits, "
            "measurable perf regressions, or non-breaking UX/copy imprecision.",
            "  - P3: Minor defensive or cleanup items.",
        ]
        details = [
            "- Without a production defect these are P3: assertion strictness, test style, missing "
            "synthetic edge tests, missing mutation proof, and assumptions about a narrow test environment.",
            "- Judge a test that damages real data or an external system by that damage in every tier, "
            "and name the affected data or system.",
            "- UI polish (styling, animation, color, copy, localized layout): do NOT request host-rendered "
            "pixel-sampling harnesses or mutation cycles. Report layout, pixel or snapshot tests that "
            "still expect a removed or redesigned UI as P3, unless they hide a production defect.",
        ]
        purposes = [("initial-full", "full"), ("full", "full"), ("incremental", "incremental"),
                    ("step-back", "step-back"), ("confirmation-full", "full"),
                    ("post-rebase-confirmation", "full")]
        for tier in ("ui-light", "standard", "high-risk"):
            self.project_test_policy(tier)
            for purpose, mode in purposes:
                args = ["--since", base] if mode == "incremental" else []
                prepared = self.cr("prepare", "--purpose", purpose, "--mode", mode,
                                   "--base", "main", "--slots", "A", "--owner", OWNER, *args)
                directory = Path(prepared["ROUND_DIR"])
                prompt = Path(prepared["PROMPT"]).read_text()
                self.cr("cancel-round", directory, "--owner", OWNER)
                self.assertEqual(prompt.splitlines()[1:8], [
                    f"Repository root: {self.repo}", "Branch: feature", f"Review base: main ({base})",
                    f"Reviewed HEAD: {head}", f"Round: {prepared['ROUND']}   Purpose: {purpose}   Mode: {mode}",
                    f"Review tier: {tier}", "",
                ], "the tier must immediately follow the five context header lines")
                self.assertEqual(prompt.count("Review tier:"), 1)
                self.assertNotIn("narrow-env test-only assumptions", prompt)
                rule = ui_rule if tier == "ui-light" else core_rule
                block = shared + ["- Every P1 or P2 MUST name a concrete defect in production code. " + rule] + details
                self.assertIn("\n".join(block) + "\n", prompt)
                self.assertIn(
                    "- Proportionality & anti-over-engineering: requested fixes MUST be commensurate "
                    "with real user/business impact under this repo's actual threat model. Do NOT demand "
                    "heavy custom parsers, multi-layer locking, or speculative adversarial hardening for "
                    "low-probability or contrived scenarios. Suggestions whose fix complexity clearly "
                    "outweighs real benefit belong in P3 or out_of_scope[], never P0/P1/P2.", prompt)

    def test_test_only_p2_converges_in_ui_light(self):
        self.evidence_files()
        self.project_test_policy()
        self.prepare("A")
        self.dispatch("A", report(self.panel_finding()))
        first = self.cr("finish", self.directory)
        self.assert_skipped_test_findings(first)
        self.assert_reclassified(first)
        self.assertEqual(self.cr("next", "--base", "main")["PURPOSE"], "confirmation-full")
        self.reject("mark-converged", "--base", "main")
        self.prepare("A", purpose="confirmation-full")
        self.dispatch("A", report(
            self.panel_finding("Weak assertion in panel test",
                              "[test-only:assertion] Weak assertion on the label"),
            self.panel_finding("Unclear test name", "Test naming does not follow the suite style"),
            self.panel_finding("Missing synthetic edge test", "No test for a contrived empty label"),
            self.panel_finding("Test assumes a narrow environment", "The test assumes the locale of the host"),
            self.panel_finding("Missing mutation proof", "No mutation proof for the color change"),
            self.panel_finding("Obsolete snapshot test", "The snapshot test expects the removed sidebar layout"),
            self.panel_finding(pattern="The assertion accepts any nonempty label, no production defect"),
        ))
        second = self.cr("finish", self.directory)
        self.assert_skipped_test_findings(second, count=7)
        self.assert_reclassified(second, tuple(f"C{i}" for i in range(2, 9)))
        self.cr("mark-converged", "--base", "main")
        self.assertEqual(self.cr("next", "--base", "main")["CONVERGENCE_RECORDED"], "1")

    def test_council_test_only_p2_converges(self):
        self.evidence_files()
        self.project_test_policy()
        self.cr("init", "--tier", "ui-light", "--routine")
        self.prepare("A,B")
        item = self.panel_finding()
        self.dispatch("A", report(item))
        self.dispatch("B", report(dict(item, severity="P3")))
        slots = {slot: self.directory / f"result-{slot}-a1.json" for slot in "AB"}
        original = {slot: file.read_bytes() for slot, file in slots.items()}
        merged = self.merged_finding(item)
        refused = self.cr_result("finish", self.directory, "--merged",
                                 self.save("premature", report(dict(merged, severity="P3"))))
        self.assertEqual(refused.returncode, 5, refused.stderr + refused.stdout)
        path = self.save("merged", report(merged))
        expected = path.read_bytes()
        out = self.cr("finish", self.directory, "--merged", path)
        self.assert_skipped_test_findings(out)
        self.assert_reclassified(out)
        seal = json.loads((self.directory / "active_round.json").read_text())
        self.assertEqual(seal.get("mergedSha256"), sha256(expected).hexdigest())
        for slot, file in slots.items():
            self.assertEqual(file.read_bytes(), original[slot])
            self.assertEqual(seal["slots"][slot]["resultSha256"], sha256(original[slot]).hexdigest())
        archived = self.directory / "merged-result.json"
        self.assertEqual(Path(out["RESULT_JSON"]), archived)
        self.assertEqual(archived.read_bytes(), expected)
        self.assertEqual(out["ROUTINE_BASIS"], "initial-full")
        self.assertEqual(self.cr("next", "--base", "main")["CONVERGENCE_RECORDED"], "0")
        self.cr("mark-converged", "--base", "main")
        self.assertEqual(self.cr("next", "--base", "main")["CONVERGENCE_RECORDED"], "1")

    def test_production_or_unclear_evidence_blocks(self):
        # Both rounds use a base that already contains app.txt.
        base = self.run_ok("git", "rev-parse", "HEAD")
        self.evidence_files(**{"Sources/SpeedTest.swift": "struct SpeedTest {}\n",
                               "tests/README.md": "Panel guide\n"})
        self.project_test_policy()
        self.directory = Path(self.cr("prepare", "--purpose", "initial-full", "--mode", "full",
                                      "--base", base, "--slots", "A", "--owner", OWNER)["ROUND_DIR"])
        item = self.panel_finding()
        rejected = [
            self.panel_finding("Save path is untested", "No test covers saving a draft"),
            self.panel_finding("Test deletes the real observation store", "The test clears user records on the host"),
            self.panel_finding("Panel coverage", "[test-only:style] The assertion accepts any nonempty label"),
            self.panel_finding("Panel coverage", "[test-only:assertion] Save path is untested"),
            self.panel_finding(fix="Adjust app.txt"),
            self.panel_finding(prevent="Check https://example.invalid/panel"),
            self.panel_finding(instances=["tests/test_panel.py:1", "app.txt:1"]),
            self.panel_finding(location="tests/test_panel.py:1, app.txt:1"),
            self.panel_finding(location="Sources/SpeedTest.swift:1"),
            self.panel_finding(location="tests/README.md:1"),
            self.panel_finding(location="tests/../tests/test_panel.py:1"),
        ]
        self.dispatch("A", report(*rejected, item))
        out = self.cr("finish", self.directory)
        self.assert_reclassified(out, (f"C{len(rejected) + 1}",), (len(rejected),))
        self.assertEqual((out["VERDICT"], out["P2"], out["P3"]), ("dirty", str(len(rejected)), "1"))
        self.directory = Path(self.cr("prepare", "--purpose", "full", "--mode", "full",
                                      "--base", base, "--slots", "A,B", "--owner", OWNER)["ROUND_DIR"])
        self.dispatch("A", report(item))
        self.dispatch("B", report(dict(item, fix="Adjust app.txt")))
        out = self.cr("finish", self.directory, "--merged", self.save("merged", report(self.merged_finding(item))))
        self.assertEqual((out["VERDICT"], out["P2"], out["P3"]), ("dirty", "1", "0"))
        self.assertNotIn("RECLASSIFIED", out)

    def test_severe_finding_disables_reclassification(self):
        self.evidence_files()
        self.project_test_policy()
        self.env["CR_LOOP_MAX_ROUNDS"] = "20"
        self.prepare("A")
        item = self.panel_finding()
        self.dispatch("A", report(item))
        self.assert_reclassified(self.cr("finish", self.directory))
        for tier in ("ui-light", "standard", "high-risk"):
            self.project_test_policy(tier)
            for severe in ("P0", "P1"):
                self.prepare("A", purpose="full")
                self.dispatch("A", report(item, dict(item, severity=severe, title="Draft save crashes",
                                                     pattern="Saving an ordinary draft causes a crash")))
                out = self.cr("finish", self.directory)
                self.assertEqual((out["VERDICT"], out[severe], out["P2"], out["P3"]),
                                 ("dirty", "1", "1", "0"))
                self.assertNotIn("RECLASSIFIED", out)
                self.assertNotIn("reclassified", json.loads((self.directory / "active_round.json").read_text()))
        self.project_test_policy()
        self.prepare("A,B", purpose="full")
        severe = dict(item, severity="P1", title="Draft save crashes", pattern="Saving a draft causes a crash")
        self.dispatch("A", report(item))
        self.dispatch("B", report(severe))
        merged = self.save("merged", report(self.merged_finding(item, slots="A")))
        refused = self.cr_result("finish", self.directory, "--merged", merged)
        self.assertEqual(refused.returncode, 5, refused.stderr + refused.stdout)
        dismissed = self.save("dismissed", [dict(
            slot="B", index=0, title=severe["title"], severity="P1", reopens=None,
            code_evidence="The panel test replaces the save handler in this fixture", outcome="false_positive")])
        out = self.cr("finish", self.directory, "--merged", merged, "--dismissed-findings", dismissed)
        self.assertEqual((out["VERDICT"], out["P1"], out["P2"], out["P3"]), ("dirty", "0", "1", "0"))
        self.assertNotIn("RECLASSIFIED", out)

    def test_core_test_gap_blocks_outside_ui_light(self):
        self.evidence_files()
        item = self.panel_finding()
        self.project_test_policy()
        self.prepare("A")
        self.dispatch("A", report(item))
        self.assert_reclassified(self.cr("finish", self.directory))
        for tier in ("standard", "high-risk"):
            self.project_test_policy(tier)
            self.prepare("A", purpose="full")
            gap = self.panel_finding("Save path is untested", "No test covers saving a draft")
            self.dispatch("A", report(gap, dict(item, severity="P3")))
            out = self.cr("finish", self.directory)
            first_class = out["NEW_CLASSES"].split(",")[0]
            self.assertEqual((out["VERDICT"], out["P2"], out["P3"], out["RISK_CLASSES"]),
                             ("dirty", "1", "1", first_class))
            self.assertNotIn("RECLASSIFIED", out)

    def test_reclassified_finding_blocks_when_p3_counts(self):
        self.evidence_files()
        self.project_test_policy(skip="0")
        self.prepare("A")
        self.dispatch("A", report(self.panel_finding()))
        out = self.cr("finish", self.directory)
        self.assertEqual(tuple(out.get(key) for key in ("VERDICT", "P2", "P3", "RISK_CLASSES")),
                         ("dirty", "0", "1", "C1"), "a counted P3 must block at its effective severity")
        self.assert_reclassified(out)
        accepted = self.cr("accept-risk", out["RISK_FP"], "--all", "--reason", "Accept the assertion risk")
        self.assertEqual(accepted["ACCEPTED_RISK"], "C1")

        self.evidence_files(**{"REVIEW.md": "# Panel review guidance\n\n"
                               "You MUST run the full suite before shipping.\n"})
        rules_base = self.run_ok("git", "rev-parse", "HEAD")
        self.evidence_files(**{"REVIEW.md": "# Panel review guidance\n"})
        self.project_test_policy()
        self.directory = Path(self.cr("prepare", "--purpose", "full", "--mode", "full",
                                      "--base", rules_base, "--slots", "A", "--owner", OWNER)["ROUND_DIR"])
        self.dispatch("A", report(self.panel_finding()))
        held = self.cr("finish", self.directory)
        self.assert_reclassified(held, ("C2",))
        self.assertEqual((held["VERDICT"], held["RULES_NEED_HUMAN"]), ("needs-human", "1"))
        self.reject("mark-converged", "--base", rules_base)

    def test_finish_is_stable_after_policy_change_and_interruption(self):
        self.evidence_files()
        self.project_test_policy()
        self.env.update(CR_LOOP_ROUND_CAP="2", CR_LOOP_MAX_ROUNDS="4")
        self.prepare("A,B")
        item = self.panel_finding()
        for slot in "AB":
            self.dispatch(slot, report(item))
        merged = self.directory / "merged-result.json"
        merged.write_text(json.dumps(report(self.merged_finding(item))))
        original = merged.read_bytes()
        pending = self.directory.parents[1] / "pending.tx"
        state_paths = self.cr("paths")
        state = Path(state_paths["STATE"])
        ledger = Path(state_paths["LEDGER"])
        state_before, ledger_before = state.read_bytes(), ledger.read_bytes()

        self.project_test_policy("standard", "0")
        self.env.update(CR_LOOP_ROUND_CAP="1", CR_LOOP_MAX_ROUNDS="1")
        pending.mkdir()
        failed = self.cr_result("finish", self.directory, "--merged", merged)
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertIn("pending.tx", failed.stderr)
        self.assertFalse((self.directory / "finished").exists())
        self.assertEqual((state.read_bytes(), ledger.read_bytes()), (state_before, ledger_before))
        self.assertEqual(merged.read_bytes(), original)
        pending.rmdir()

        self.project_test_policy("high-risk", "0")
        self.env.update(CR_LOOP_ROUND_CAP="3", CR_LOOP_MAX_ROUNDS="2")
        out = self.cr("finish", self.directory, "--merged", merged)
        self.assert_skipped_test_findings(out)
        self.assert_reclassified(out)
        self.assertEqual((out["ROUNDS_IN_CYCLE"], out["DIRTY_SINCE_STEP_BACK"]), ("1/4", "0/2"))
        self.assertEqual(merged.read_bytes(), original)
        ledger_after = ledger.read_bytes()

        tx = self.directory / "tx"
        review = self.directory / "review.md"
        fragment = self.directory / "ledger-fragment.md"
        first_review, first_fragment = review.read_bytes(), fragment.read_bytes()
        sealed_fragment = tx / fragment.name
        self.assertTrue(sealed_fragment.is_file(), "replay must have a staged ledger fragment")
        saved_fragment = sealed_fragment.read_bytes()
        sealed_fragment.unlink()
        (self.directory / "finished").unlink()
        review.unlink()
        fragment.unlink()
        pending.write_text(f"tx_dir={tx}\ntx_branch=feature\ntx_kind=finish\ntx_round_dir={self.directory}\n")

        failed_replay = self.cr_result("finish")
        self.assertNotEqual(failed_replay.returncode, 0, failed_replay.stdout)
        self.assertTrue(pending.is_file())
        self.assertFalse((self.directory / "finished").exists())
        sealed_fragment.write_bytes(saved_fragment)
        self.cr("finish")
        self.assertFalse(pending.exists())
        self.assertTrue((self.directory / "finished").is_file())
        self.assertEqual(self.cr("finish", self.directory), out)
        self.assertEqual((review.read_bytes(), fragment.read_bytes()), (first_review, first_fragment))
        self.assertEqual(ledger.read_bytes(), ledger_after)
        self.assertEqual(merged.read_bytes(), original)

    def test_round_without_policy_snapshot_keeps_old_rules(self):
        self.evidence_files()
        self.project_test_policy()
        # Only a routine review records an escalation that outlives CR_LOOP_TIER.
        self.cr("init", "--tier", "ui-light", "--routine")
        item = self.panel_finding()
        keys = {"severity_policy", "cr_tier", "skip_p3", "round_cap", "max_step_backs",
                "max_rounds", "max_class_reopens", "max_cycles", "risk_prompt_round"}
        self.prepare("A")
        self.dispatch("A", report(item))
        meta = self.directory / "meta"
        original = meta.read_text().splitlines()
        legacy = [line for line in original if line.split("=", 1)[0] not in keys]
        meta.write_text("\n".join(legacy) + "\n")
        out = self.cr("finish", self.directory)
        self.assertEqual((out["VERDICT"], out["P2"], out["P3"]), ("dirty", "1", "0"))
        self.assertNotIn("RECLASSIFIED", out)
        self.assertNotIn("reclassified", json.loads((self.directory / "active_round.json").read_text()))

        self.prepare("A", purpose="full")
        self.dispatch("A", report(item))
        meta = self.directory / "meta"
        original = meta.read_text().splitlines()
        policy = [line for line in original if line.split("=", 1)[0] in keys]
        self.assertCountEqual([line.split("=", 1)[0] for line in policy], keys,
                              "prepare must write the nine policy snapshot keys once each")
        self.assertIn("severity_policy=test-only-v1", policy)
        self.assertIn("cr_tier=ui-light", policy)
        self.assertIn("skip_p3=1", policy)
        state_paths = self.cr("paths")
        state, ledger = Path(state_paths["STATE"]), Path(state_paths["LEDGER"])
        before = (state.read_bytes(), ledger.read_bytes())
        for name, damaged in [
            ("missing", [line for line in original if not line.startswith("skip_p3=")]),
            ("duplicate", original + ["skip_p3=1"]),
            ("unknown version", ["severity_policy=other" if line.startswith("severity_policy=") else line
                                 for line in original]),
            ("unknown tier", ["cr_tier=other" if line.startswith("cr_tier=") else line for line in original]),
            ("invalid skip", ["skip_p3=2" if line.startswith("skip_p3=") else line for line in original]),
            ("invalid limit", ["max_rounds=many" if line.startswith("max_rounds=") else line
                               for line in original]),
        ]:
            with self.subTest(damage=name):
                meta.write_text("\n".join(damaged) + "\n")
                refused = self.cr_result("finish", self.directory)
                self.assertNotEqual(refused.returncode, 0, refused.stdout)
                self.assertTrue(refused.stderr.strip())
                self.assertFalse((self.directory / "finished").exists())
                self.assertFalse((self.directory / "verdict").exists())
                self.assertEqual((state.read_bytes(), ledger.read_bytes()), before)
        meta.write_text("\n".join(original) + "\n")
        self.assert_reclassified(self.cr("finish", self.directory), ("C2",))
        self.prepare("A", purpose="confirmation-full")
        self.dispatch("A", report())
        self.cr("finish", self.directory)
        self.cr("mark-converged", "--base", "main")
        self.cr("verify-final-gate", "--base", "main")
        self.project_test_policy(skip="0")
        self.reject("verify-final-gate", "--base", "main")
        self.assertEqual(self.cr("init", "--tier", "high-risk")["CR_LOOP_TIER"], "high-risk")
        self.assertEqual(self.cr("init")["CR_LOOP_TIER"], "high-risk")

    def report_result(self, *flags):
        return subprocess.run(["perl", self.scripts / "t3-cr-report.pl", *flags, OWNER, self.directory],
                              capture_output=True, text=True, env=self.env, cwd=self.repo)

    def remove_finding_receipts(self):
        for path in (self.home / ".t3-workflow-observations").rglob("*.json"):
            if json.loads(path.read_text())["data"]["kind"] == "cr_finding":
                path.unlink()

    def test_receipts_and_report_show_both_severities(self):
        self.evidence_files()
        self.project_test_policy()
        self.prepare("A,B")
        item = self.panel_finding()
        self.dispatch("A", report(item))
        self.dispatch("B", report(dict(item, severity="P3")))
        identity = self.cr("contribution-id", self.directory)
        out = self.cr("finish", self.directory, "--merged",
                      self.save("merged", report(self.merged_finding(item))))
        audit = self.assert_reclassified(out)
        self.assertEqual(self.cr("contribution-id", self.directory), dict(identity, FINDINGS="C1"))
        for filename in ("review.md", "ledger-fragment.md"):
            artifact = (self.directory / filename).read_text()
            self.assertIn("[P3] " + item["title"], artifact)
            self.assertIn("  Reclassified: P2 to P3 by ui-test-only-v1", artifact.splitlines())
        self.assertIn("### C1 [P3]", Path(out["LEDGER"]).read_text())
        receipts = self.rows("cr_finding")
        self.assertCountEqual(
            [(r["case"], r["round"], r["finding"], r["slot"], r["original_severity"], r["severity"])
             for r in receipts],
            [(digest(identity["CASE"]), digest(identity["ROUND"]), digest("C1"), digest(slot), original, "P3")
             for slot, original in (("A", "P2"), ("B", "P3"))],
        )
        self.remove_finding_receipts()
        self.assertEqual(self.cr("finish", self.directory), out)
        self.assertCountEqual(self.rows("cr_finding"), receipts)
        indexed = self.report_result("--index")
        self.assertEqual(indexed.returncode, 0, indexed.stderr)
        indexed_round, = json.loads(indexed.stdout)["rounds"]
        finish = indexed_round["finish"]
        self.assertEqual(finish.get("RECLASSIFIED"), audit)
        self.assertEqual((str(finish["P2"]), str(finish["P3"])), ("0", "1"))
        markdown = self.report_result()
        self.assertEqual(markdown.returncode, 0, markdown.stderr)
        self.assertIn("C1 P2 to P3", markdown.stdout)

    @staticmethod
    def engine_json(obj):
        return json.dumps(obj, indent=3, sort_keys=True, separators=(",", " : "), ensure_ascii=False) + "\n"

    def test_inconsistent_audit_is_refused(self):
        self.evidence_files()
        self.project_test_policy()
        self.prepare("A")
        self.dispatch("A", report(self.panel_finding(),
                                  self.panel_finding("Save path is untested", "No test covers saving a draft")))
        out = self.cr("finish", self.directory)
        audit = self.assert_reclassified(out)
        initial_report = self.report_result("--index")
        self.assertEqual(initial_report.returncode, 0, initial_report.stderr)
        self.assertTrue(self.rows("cr_finding"), "the observer must accept the valid audit first")
        self.remove_finding_receipts()
        seal = json.loads((self.directory / "active_round.json").read_text())
        verdict = (self.directory / "verdict").read_text().splitlines()
        self.assertEqual(self.engine_json(seal), (self.directory / "active_round.json").read_text())
        entry, = audit
        invalid = [
            ("missing", None, None),
            ("extra", audit + [dict(entry, index=1, **{"class": "C2"})], None),
            ("duplicate index", audit + audit, None),
            ("out-of-range index", [dict(entry, index=2)], None),
            ("wrong class", [dict(entry, **{"class": "C2"})], None),
            ("wrong original", [dict(entry, original="P3")], None),
            ("wrong effective", [dict(entry, effective="P2")], None),
            ("wrong rule", [dict(entry, rule="unknown")], None),
            ("different verdict", audit, [dict(entry, **{"class": "C2"})]),
        ]
        for label, entries, verdict_override in invalid:
            with self.subTest(audit=label):
                changed = dict(seal)
                if entries is None:
                    changed.pop("reclassified")
                else:
                    changed["reclassified"] = entries
                lines = [line for line in verdict if not line.startswith("RECLASSIFIED=")]
                if entries is not None:
                    payload = entries if verdict_override is None else verdict_override
                    lines.append("RECLASSIFIED=" + json.dumps(payload, separators=(",", ":"), sort_keys=True))
                # Keep the two durable copies equal so equality alone cannot reject the mutation.
                # The report accepts only the engine's own encoding, so use it here. Otherwise
                # it refuses every rewritten file and the audit check itself is never reached.
                for filename in ("active_round.json", "tx/active_round.json"):
                    (self.directory / filename).write_text(self.engine_json(changed))
                for filename in ("verdict", "tx/verdict.out"):
                    (self.directory / filename).write_text("\n".join(lines) + "\n")
                indexed = self.report_result("--index")
                self.assertNotEqual(indexed.returncode, 0, indexed.stdout)
                self.assertNotIn("unexpected active round encoding", indexed.stderr)
                observer = subprocess.run(
                    [sys.executable, "-I", "-B", self.scripts / "t3-cr-observe.py",
                     self.repo, self.directory.parents[1], "finish", self.directory],
                    capture_output=True, text=True, env=self.env, cwd=self.repo,
                )
                self.assertNotEqual(observer.returncode, 0, observer.stdout)
                self.assertEqual(self.rows("cr_finding"), [], "the observer must reject the inconsistent audit")

    def test_reopened_class_counts_effective_severity(self):
        self.evidence_files()
        self.project_test_policy()
        self.env["CR_LOOP_MAX_CLASS_REOPENS"] = "1"
        self.prepare("A")
        item = self.panel_finding()
        self.dispatch("A", report(item))
        self.assert_reclassified(self.cr("finish", self.directory))

        self.prepare("A", purpose="confirmation-full")
        reopened = dict(item, reopens="C1", still_wrong="The same assertion remains loose")
        self.dispatch("A", report(reopened))
        second = self.cr("finish", self.directory)
        self.assert_reclassified(second)
        self.assert_skipped_test_findings(second)
        self.assertEqual((second["REOPENED"], second["RECURRING"], second["REOPEN_BREACHED"]), ("C1", "C1", ""))

        self.prepare("A", purpose="full")
        self.dispatch("A", report(dict(reopened, location="app.txt:1", instances=["app.txt:1"],
                                      still_wrong="The label still shows a wrong result on this path",
                                      fix="Adjust the label in app.txt")))
        third = self.cr("finish", self.directory)
        self.assertEqual((third["VERDICT"], third["P2"], third["P3"], third["REOPENED"]),
                         ("dirty", "1", "0", "C1"))
        self.assertEqual(third["REOPEN_BREACHED"], "C1(1)")
        self.assertNotIn("RECLASSIFIED", third)


if __name__ == "__main__":
    unittest.main()
