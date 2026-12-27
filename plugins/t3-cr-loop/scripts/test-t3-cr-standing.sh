#!/usr/bin/env bash
# Exercise standing rulings through the same entry points as review workers.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd -P)
TMP=$(mktemp -d "${TMPDIR:-/tmp}/t3-cr-standing-test.XXXXXX")
trap 'rm -rf "$TMP"' EXIT
export HOME="$TMP/home"
mkdir -p "$HOME"
python3 -B - "$HERE" "$@" <<'PY'
from concurrent.futures import ThreadPoolExecutor
import copy
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest

HERE = Path(sys.argv.pop(1)).resolve()
ROOT = HERE.parents[2]
CR = HERE / "t3-cr-state.sh"
WORKFLOW = HERE.parents[1] / "t3-workflow" / "scripts"
AUTO = WORKFLOW / "t3-autonomous-state.sh"
BASELINE = "cede359d4ebe88acd250165ff18cd40cc242668e"
CATEGORY = {
    "accept-risk": "cr-4r-known-risk",
    "downgrade-p1": "p1-dispute-or-downgrade",
    "adjudicate-scope": "cr-4d-scope-adjudication",
    "ack-rules": "rule-file-edit-4h",
}
FP_KEY = dict(zip(CATEGORY, ("RISK_FP", "P1_APPEAL_FP", "DISPUTE_FP", "RULES_FP")))
VARIANTS = (
    ("accept-risk", ""), ("downgrade-p1", ""), ("ack-rules", ""),
    ("adjudicate-scope", "out-of-scope"), ("adjudicate-scope", "downgrade-to-risk"),
    ("adjudicate-scope", "must-fix"),
)
RULE_ID = "SR-0123456789abcdef"
STAMP = "2026-01-02T03:04:05Z"
SESSION_TOKEN = "fixture-session-token"


def fields(stdout):
    return dict(line.split("=", 1) for line in stdout.splitlines() if "=" in line)


class StandingCR(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="t3-cr-standing-")
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        if ROOT == cls.root or ROOT in cls.root.parents:
            raise RuntimeError("Fixtures must be outside the checkout")
        cls.released = cls.root / "released"
        cls.released.mkdir()
        archive = subprocess.check_output(
            ["git", "-C", str(ROOT), "archive", BASELINE, "plugins/t3-cr-loop"]
        )
        with tarfile.open(fileobj=io.BytesIO(archive)) as files:
            files.extractall(cls.released)
        cls.baseline = cls.released / "plugins/t3-cr-loop/scripts/t3-cr-state.sh"
        cls.isolated = cls.root / "isolated/t3-cr-loop"
        shutil.copytree(HERE.parent, cls.isolated)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir(mode=0o700)
        self.storage = self.tmp / "auto"
        self.storage.mkdir(mode=0o700)
        self.rules = self.storage / "standing/rules.json"
        self.rules.parent.mkdir(mode=0o700)
        (self.rules.parent / "rules.lock").touch(mode=0o600)
        self.file = self.tmp / "decision.json"
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("T3_", "CR_LOOP_", "GIT_", "XDG_"))
        }
        self.env.update(
            HOME=str(self.home), T3_AUTONOMOUS_STATE_DIR=str(self.storage),
            T3_CR_LOOP_CONFIG=str(self.tmp / "cr-config.json"), T3_WORKFLOW_METRICS="0",
            GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
            GIT_AUTHOR_EMAIL="fixture", GIT_COMMITTER_EMAIL="fixture",
            LC_ALL="C", TMPDIR=str(self.tmp),
        )
        self.git("init", "-qb", "main")
        (self.repo / "app.txt").write_text("one\ntwo\nthree\n")
        (self.repo / "REVIEW.md").write_text("# Review\nPreserve existing behavior.\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.git("switch", "-qc", "feature")
        self.commit("feature")
        self.project = self.storage / self.auto("path")["PROJECT_KEY"]
        self.project.mkdir(mode=0o700, exist_ok=True)
        self.audits = self.project / "standing-audit"
        self.audits.mkdir(mode=0o700)
        self.paths = self.cr("paths")
        self.ledger = Path(self.paths["LEDGER"])
        self.round_number = 0

    def run_command(self, *args, env=None):
        return subprocess.run(
            [str(arg) for arg in args], cwd=self.repo, env=env or self.env,
            text=True, capture_output=True, timeout=15,
        )

    def check(self, result, label):
        self.assertEqual(result.returncode, 0, f"{label} must exit 0: {result.stdout}{result.stderr}")
        return result.stdout

    def git(self, *args):
        return self.check(self.run_command("git", *args), f"git {args[0]}").strip()

    def auto(self, *args):
        return fields(self.check(self.run_command("bash", AUTO, *args), args[0]))

    def cr(self, *args, script=CR):
        return fields(self.check(self.run_command("bash", script, *args), args[0]))

    def commit(self, label, name="app.txt"):
        if name == "REVIEW.md":
            (self.repo / name).write_text(f"# Review\n{label}\n")
        else:
            with (self.repo / name).open("a") as handle:
                handle.write(label + "\n")
        self.git("commit", "-qam", label)

    def write_json(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")
        path.chmod(0o600)

    def write_rules(self, *commands):
        rule = dict(ruleId=RULE_ID, revision=1, createdAt=STAMP, updatedAt=STAMP,
                    origin=dict(via="panel", sessionId=SESSION_TOKEN))
        self.write_json(self.rules, {
            "schemaVersion": 1, "global": {},
            "projects": {self.project.name: {CATEGORY[cmd]: rule for cmd in commands}},
        })

    def revoke(self, command):
        digest = hashlib.sha256(self.rules.read_bytes()).hexdigest()
        self.check(self.run_command(
            "python3", "-B", WORKFLOW / "t3-standing.py", "rules", "revoke",
            "--scope", "project", "--category", CATEGORY[command], "--digest", digest,
        ), "revoke standing rule")

    def prepare(self, purpose="initial-full", since=None):
        mode = "incremental" if purpose == "incremental" else "full"
        options = ["--since", since] if since else []
        return self.cr("prepare", "--purpose", purpose, "--mode", mode, "--base", "main",
                       "--slots", "s1", "--owner", "fixture-owner", *options)["ROUND_DIR"]

    def round(self, severity="P2", count=1, *, since=None, reopens=""):
        self.round_number += 1
        rd = self.prepare("incremental" if since else "initial-full", since)
        task = f"review-{self.round_number}"
        slot = ("--slot", "s1", "--attempt", "1", "--owner", "fixture-owner")
        self.cr("claim-slot", rd, *slot, "--provider", "codex", "--model", "gpt-6.2-sol",
                "--options-json", "{}")
        self.cr("record-dispatch", rd, *slot, "--task-id", task,
                "--child-thread-id", task)
        findings = []
        for index in range(1, count + 1):
            location = f"app.txt:{index}"
            reopened = f"C{index}" if reopens == "all" else reopens if index == 1 else ""
            findings.append(dict(severity=severity, reopens=reopened, title=f"Edge {index}",
                                 location=location, pattern=f"Pattern {index}",
                                 still_wrong="Edge persists" if reopens else "",
                                 instances=[location], fix=f"Fix {index}", prevent="Add check"))
        review = self.tmp / "review.json"
        self.write_json(review, dict(summary="Fixture review", findings=findings,
                                     verdict="findings" if findings else "clean",
                                     step_back=[], out_of_scope=[]))
        self.cr("record-result", rd, *slot, "--task-id", task, "--input", review)
        return self.cr("finish", rd)

    def pending(self, command, count=1):
        if command == "ack-rules":
            self.commit("rule revision", "REVIEW.md")
            finished = self.round(count=0)
        elif command == "downgrade-p1":
            for index in range(2):
                self.round("P1", count, reopens="all" if index else "")
                self.commit(f"fix attempt {index}")
            finished = self.round("P1", count, reopens="all")
            self.assertEqual(finished.get("P1_APPEAL_CLASSES"),
                             ",".join(f"C{i}" for i in range(1, count + 1)))
        else:
            finished = self.round(count=count)
        return self.fingerprint(command, finished)

    def fingerprint(self, command, output):
        self.assertRegex(output.get(FP_KEY[command], ""), r"^[0-9a-f]{8,64}$",
                         f"fixture must expose {FP_KEY[command]}")
        return output[FP_KEY[command]]

    def dossier(self, command, fp, decision="", classes=("C1",)):
        action = dict(kind="cr.command", command=command, fingerprint=fp)
        if command == "ack-rules":
            action["note"] = "Review text approved"
        else:
            action.update(classes=list(classes), reason="Only retry formatting is affected")
        if command == "accept-risk" or decision == "out-of-scope":
            action["scopeBoundary"] = "Retry display only"
        if decision:
            action.update(decision=decision, evidence="app.txt:1 shows the display path")
        return dict(schemaVersion=1, category=CATEGORY[command], threadId=self.repo.name,
                    threadLink="", summary="Review the pending ruling",
                    availableOptions=[
                        dict(label="Apply", action=action),
                        dict(label="Hold", action=dict(kind="choice", outcome="Fix findings")),
                    ], recommendedChoice="Apply", rationale="The impact is limited",
                    evidence={"review": "app.txt:1"}, effects=[])

    def snapshot(self):
        roots = [self.storage, *(self.repo / ".git").glob("t3-*")]
        paths = []
        for root in roots:
            paths.extend(root.rglob("*") if root.is_dir() else [root])
        return {path: (path.stat().st_mode, path.read_bytes()) for path in paths if path.is_file()}

    def standing(self, command, fp, *extra, script=CR, base="main"):
        return self.run_command("bash", script, command, "--standing-decision", self.file,
                                fp, "--base", base, *extra)

    def refuse(self, invoke):
        before = self.snapshot()
        result = invoke()
        self.assertIn(result.returncode, (1, 2), "invalid authorization must be refused")
        self.assertEqual(self.snapshot(), before, "refusal changed files, state or ledger")

    def authorize(self, command, fp, dossier, *, base="main"):
        self.write_json(self.file, dossier)
        result = self.standing(command, fp, base=base)
        out = fields(self.check(result, "valid standing authorization"))
        audit = out.get("STANDING_AUDIT_ID", "")
        self.assertRegex(audit, r"^SA-[0-9a-f]{32}$")
        self.assertTrue(out.get("STANDING_NOTE"))
        actor = f"standing rule {RULE_ID} audit {audit}"
        lines = [line for line in self.ledger.read_text().splitlines() if actor in line]
        self.assertTrue(lines, "ledger must identify the rule and audit")
        self.assertRegex(lines[-1], re.escape(actor) + r"(?:;| via scope/severity adjudication;| \(fingerprint )")
        receipt = self.audits / (audit + ".json")
        self.assertTrue(receipt.is_file(), "authorization must publish an audit receipt")
        self.assertEqual(json.loads(receipt.read_text())["action"],
                         dossier["availableOptions"][0]["action"])
        return audit

    def replay(self, command, fp, audit, decision=""):
        before = self.snapshot()
        out = fields(self.check(self.standing(command, fp), "identical standing replay"))
        expected = dict(IDEMPOTENT_REPLAY="1", STANDING_AUDIT_ID=audit,
                        STANDING_DECISION=decision or command, NEXT_ACTION="diagnose")
        self.assertEqual({key: out.get(key) for key in expected}, expected)
        self.assertTrue(out.get("STANDING_NOTE"))
        self.assertEqual(self.snapshot(), before, "replay wrote another receipt or ledger line")

    def legacy(self, command, fp, decision="", session="", script=CR, classes="C1"):
        args = ["--autonomous-session", session] if session else []
        if command == "adjudicate-scope" and not session:
            args.append("--user-confirmed")
        if command == "ack-rules":
            args.append("Review text approved")
        else:
            args.extend(("--classes", classes, "--reason", "Only retry formatting is affected"))
            if command == "accept-risk" or decision == "out-of-scope":
                args.extend(("--scope-boundary", "Retry display only"))
            if decision:
                args.extend(("--decision", decision, "--evidence", "app.txt:1 shows the display path"))
        return self.run_command("bash", script, command, fp, "--base", "main", *args)

    def a11(self, command, decision):
        fp = self.pending(command)
        self.write_rules(command)
        dossier = self.dossier(command, fp, decision)
        alternate = "ack-rules" if command != "ack-rules" else "accept-risk"
        other = self.dossier(alternate, fp)["availableOptions"][0]["action"]
        wrong_fp = ("1" if fp.startswith("0") else "0") + fp[1:]
        for action in (other, dict(dossier["availableOptions"][0]["action"], fingerprint=wrong_fp)):
            changed = copy.deepcopy(dossier)
            changed["availableOptions"][0]["action"] = action
            self.write_json(self.file, changed)
            self.refuse(lambda: self.standing(command, fp))
        self.file.unlink()
        self.refuse(lambda: self.standing(command, fp))
        self.file.write_text("{")
        self.refuse(lambda: self.standing(command, fp))
        self.write_json(self.file, dossier)
        if decision in ("", "out-of-scope"):
            extras = [("--autonomous-session", SESSION_TOKEN), ("--user-confirmed",)]
            if command == "ack-rules":
                extras.append(("Override the note",))
            else:
                extras.extend([("--all",), ("--classes", "C1"), ("--reason", "Override")])
            if command in ("accept-risk", "adjudicate-scope"):
                extras.append(("--scope-boundary", "Override"))
            if decision:
                extras.extend([("--decision", decision), ("--evidence", "Override")])
            for extra in extras:
                self.refuse(lambda: self.standing(command, fp, *extra))
        raw_rules = self.rules.read_bytes()
        self.rules.unlink()
        self.refuse(lambda: self.standing(command, fp))
        self.rules.write_text("{")
        self.rules.chmod(0o600)
        self.refuse(lambda: self.standing(command, fp))
        # Model a user's revocation before trying the same valid action.
        self.write_rules()
        self.refuse(lambda: self.standing(command, fp))
        self.rules.write_bytes(raw_rules)
        self.authorize(command, fp, dossier)

    def test_SR_I_2_D2_effect_arguments_and_ledger(self):
        command = "adjudicate-scope"
        fp = self.pending(command)
        self.write_rules(command)
        dossier = self.dossier(command, fp, "out-of-scope")
        action = dossier["availableOptions"][0]["action"]
        alternate = self.dossier("accept-risk", fp)["availableOptions"][0]
        alternate["label"] = "Accept risk"
        dossier["availableOptions"].append(alternate)
        audit = self.authorize(command, fp, dossier)
        line, = [line for line in self.ledger.read_text().splitlines()
                 if audit in line and "scope-excluded" in line]
        self.assertIn(f'boundary: {action["scopeBoundary"]} | reason: {action["reason"]} | '
                      f'evidence: {action["evidence"]}', line)
        for problem in ("reason", "recommendation"):
            changed = copy.deepcopy(dossier)
            if problem == "reason":
                changed["availableOptions"][0]["action"]["reason"] = "Different rationale"
            else:
                changed["recommendedChoice"] = "Accept risk"
            self.write_json(self.file, changed)
            self.refuse(lambda: self.standing(command, fp))
        self.write_json(self.file, dossier)
        self.replay(command, fp, audit, "out-of-scope")

    def test_SR_I_12_D20_acknowledgement_ledger_and_diagnosis(self):
        command = "ack-rules"
        fp = self.pending(command)
        self.write_rules(command)
        before = int(self.cr("diagnose", "--base", "main")["PENDING_HUMAN_ROUNDS"])
        self.assertGreater(before, 0)
        audit = self.authorize(command, fp, self.dossier(command, fp))
        self.assertEqual(int(self.cr("diagnose", "--base", "main")["PENDING_HUMAN_ROUNDS"]),
                         before - 1)
        self.assertIn(f"rule-file edits approved by standing rule {RULE_ID} audit {audit} "
                      f"(fingerprint {fp})", self.ledger.read_text())

    def test_SR_I_12_D20_reader_counts_existing_standing_acknowledgement(self):
        command = "ack-rules"
        fp = self.pending(command)
        before = int(self.cr("diagnose", "--base", "main")["PENDING_HUMAN_ROUNDS"])
        self.assertGreater(before, 0)
        self.check(self.legacy(command, fp), "manual acknowledgement fixture")
        manual = f"rule-file edits approved by a person (fingerprint {fp})"
        audit = "SA-" + "0" * 32
        standing = f"rule-file edits approved by standing rule {RULE_ID} audit {audit} (fingerprint {fp})"
        ledger = self.ledger.read_text()
        self.assertIn(manual, ledger)
        self.ledger.write_text(ledger.replace(manual, standing))
        self.assertEqual(int(self.cr("diagnose", "--base", "main")["PENDING_HUMAN_ROUNDS"]),
                         before - 1, "reader must recognize the persisted standing acknowledgement")

    def choice_receipt(self, command, decision=""):
        fp = self.pending(command)
        self.write_rules(command)
        dossier = self.dossier(command, fp, decision)
        choice = copy.deepcopy(dossier)
        choice["recommendedChoice"] = "Hold"
        self.write_json(self.file, choice)
        out = self.auto("record-standing-decision", "--file", self.file, "--dedupe-key", "fix")
        self.assertEqual(out.get("ALLOWED"), "1", "standing choice must succeed independently")
        audit = out["STANDING_AUDIT_ID"]
        self.refuse(lambda: self.standing(command, fp))
        self.refuse(lambda: self.run_command("bash", CR, command, "--standing-decision",
                                             audit, fp, "--base", "main"))
        self.authorize(command, fp, dossier)

    def partial_replay(self, command, decision=""):
        fp = self.pending(command, count=2)
        self.write_rules(command)
        dossier = self.dossier(command, fp, decision)
        audit = self.authorize(command, fp, dossier)
        next_fp = self.fingerprint(command, self.cr("diagnose", "--base", "main"))
        for script in (CR, self.baseline):
            for token in ("", audit):
                self.refuse(lambda: self.legacy(command, fp, decision, session=token, script=script))
        self.authorize(command, next_fp, self.dossier(command, next_fp, decision, classes=("C2",)))
        self.revoke(command)
        self.write_json(self.file, dossier)
        self.replay(command, fp, audit, decision)
        for script in (CR, self.baseline):
            for token in ("", audit):
                self.refuse(lambda: self.legacy(command, fp, decision, session=token, script=script))

    def test_SR_I_16_same_fingerprint_keeps_multiple_must_fix_rulings(self):
        command = "adjudicate-scope"
        fp = self.pending(command, count=3)
        self.write_rules(command)
        first = self.dossier(command, fp, "must-fix")
        audit = self.authorize(command, fp, first)
        self.assertIn("standing-must-fix", self.ledger.read_text())
        self.authorize(command, fp, self.dossier(command, fp, "must-fix", ("C2",)))
        self.authorize(command, fp, self.dossier(command, fp, "out-of-scope", ("C3",)))
        self.write_json(self.file, first)
        self.replay(command, fp, audit, "must-fix")
        self.revoke(command)
        self.replay(command, fp, audit, "must-fix")

    def test_SR_I_16_manual_ruling_never_replays_as_standing(self):
        for command in ("accept-risk", "downgrade-p1"):
            with self.subTest(command=command):
                self.setUp()
                fp = self.pending(command, count=2)
                self.check(self.legacy(command, fp), "manual ruling")
                self.write_rules(command)
                self.write_json(self.file, self.dossier(command, fp))
                self.refuse(lambda: self.standing(command, fp))

    def ack_over_cap(self, manual):
        self.env["CR_LOOP_ROUND_CAP"] = "1"
        self.round()
        previous = self.git("rev-parse", "HEAD")
        self.commit("rule revision", "REVIEW.md")
        command = "accept-risk"
        fp = self.fingerprint(command, self.round(since=previous, reopens="C1"))
        self.write_rules(command, "ack-rules")
        self.authorize(command, fp, self.dossier(command, fp))
        ack = self.fingerprint("ack-rules", self.cr("next", "--base", "main"))
        if manual:
            self.check(self.legacy("ack-rules", ack), "manual acknowledgement")
        else:
            self.authorize("ack-rules", ack, self.dossier("ack-rules", ack))
        self.assertEqual(fields(Path(self.paths["STATE"]).read_text()).get("risk_confirm_head"),
                         self.git("rev-parse", "HEAD"))
        self.assertEqual(self.cr("next", "--base", "main").get("PURPOSE"), "confirmation-full")

    def test_SR_I_16_D4_over_cap_standing_ack(self):
        self.ack_over_cap(manual=False)

    def test_SR_I_16_D4_over_cap_manual_ack(self):
        self.ack_over_cap(manual=True)

    def test_SR_I_16_D4_ack_replays_after_risk_and_revocation(self):
        command = "ack-rules"
        self.commit("rule revision", "REVIEW.md")
        risk = self.fingerprint("accept-risk", self.round(count=2))
        self.write_rules(command, "accept-risk")
        self.authorize("accept-risk", risk, self.dossier("accept-risk", risk))
        remaining = self.fingerprint("accept-risk", self.cr("diagnose", "--base", "main"))
        self.authorize("accept-risk", remaining, self.dossier("accept-risk", remaining, classes=("C2",)))
        fp = self.fingerprint(command, self.cr("next", "--base", "main"))
        audit = self.authorize(command, fp, self.dossier(command, fp))
        self.revoke(command)
        self.replay(command, fp, audit)
        for script in (CR, self.baseline):
            for token in ("", audit):
                self.refuse(lambda: self.legacy(command, fp, session=token, script=script))

    def replay_guards(self, command, decision=""):
        fp = self.pending(command)
        self.write_rules(command)
        audit = self.authorize(command, fp, self.dossier(command, fp, decision))
        self.replay(command, fp, audit, decision)
        self.refuse(lambda: self.standing(command, fp, base="HEAD"))
        self.env["CR_LOOP_SKIP_P3"] = "0"
        self.refuse(lambda: self.standing(command, fp))
        self.env.pop("CR_LOOP_SKIP_P3")
        dirty = self.repo / "app.txt"
        original = dirty.read_bytes()
        dirty.write_bytes(original + b"working tree change\n")
        self.refuse(lambda: self.standing(command, fp))
        dirty.write_bytes(original)
        self.replay(command, fp, audit, decision)
        self.prepare("full")
        self.refuse(lambda: self.standing(command, fp))

    def head_and_new_round(self, command, decision=""):
        fp = self.pending(command)
        self.write_rules(command)
        audit = self.authorize(command, fp, self.dossier(command, fp, decision))
        self.replay(command, fp, audit, decision)
        self.round(count=0)
        self.refuse(lambda: self.standing(command, fp))

    def head_move(self, command, decision=""):
        fp = self.pending(command)
        self.write_rules(command)
        audit = self.authorize(command, fp, self.dossier(command, fp, decision))
        self.replay(command, fp, audit, decision)
        self.git("switch", "--detach", "main")
        self.git("switch", "feature")
        self.refuse(lambda: self.standing(command, fp))

    def reopen_reset(self, command, decision=""):
        self.env["CR_LOOP_MAX_CLASS_REOPENS"] = "2"
        self.round(count=2)
        for index in (1, 2):
            prior = self.git("rev-parse", "HEAD")
            self.commit(f"retry {index}")
            out = self.round(count=2, since=prior, reopens="C1")
        self.assertIn("C1(2)", out.get("REOPEN_BREACHED", ""))
        fp = self.fingerprint(command, out)
        self.write_rules(command)
        self.authorize(command, fp, self.dossier(command, fp, decision))
        self.assertNotIn("C1(", self.cr("next", "--base", "main").get("REOPEN_BREACHED", ""))

    def test_SR_I_6_enable_serializes_with_cr_authorization(self):
        command = "accept-risk"
        fp = self.pending(command)
        dossier = self.dossier(command, fp)
        self.write_rules(command)
        self.write_json(self.file, dossier)
        selector = ("--coordinator", "fixture-owner")
        slot_lock = Path(self.auto("path", *selector)["LOCK_FILE"])
        slot_lock.parent.mkdir(mode=0o700, exist_ok=True)
        slot_lock.touch(mode=0o600)
        branch_lock = Path(self.paths["STATE_DIR"] + ".lock")
        before = self.snapshot()
        with slot_lock.open("r+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            enable = self.start("bash", AUTO, "enable", *selector, "--target-branch", "main")
            self.wait_for_lock(self.repo / ".git", enable)
            ruling = self.start("bash", CR, command, "--standing-decision", self.file, fp,
                                "--base", "main")
            self.wait_for_lock(branch_lock, ruling)
            fcntl.flock(held, fcntl.LOCK_UN)
        stdout, stderr = enable.communicate(timeout=10)
        self.assertEqual(enable.returncode, 0, stdout + stderr)
        ruling.communicate(timeout=10)
        self.assertEqual(ruling.returncode, 1, "standing authorization must observe active session")
        self.assertEqual({p: v for p, v in self.snapshot().items() if slot_lock.parent not in p.parents},
                         {p: v for p, v in before.items() if slot_lock.parent not in p.parents})
        self.auto("disable", "--session", fields(stdout)["SESSION_ID"], "--schedule-cleanup-status", "none")
        self.authorize(command, fp, dossier)

    def start(self, *args):
        process = subprocess.Popen([str(arg) for arg in args], cwd=self.repo, env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def clean_up():
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)

        self.addCleanup(clean_up)
        return process

    def wait_for_lock(self, path, process):
        deadline = time.monotonic() + 3
        fd = os.open(path, os.O_RDONLY)
        try:
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return
                fcntl.flock(fd, fcntl.LOCK_UN)
            self.fail(f"{path.name} must be held before the later lock is released")
        finally:
            os.close(fd)

    def test_SR_I_6_grouped_worker_uses_matching_rule(self):
        out = self.check(self.run_command("python3", "-B", WORKFLOW / "t3-flow.py", "group",
                                         "bootstrap", "--target", "main", "--lead", "fixture-lead",
                                         "--project", "fixture-project"), "group bootstrap")
        group = json.loads(out)
        self.write_json(self.repo / ".git/t3-workflow-state.json", {"taskMeta": {
            "targetBranch": "main", "coordinatorThreadId": "fixture-lead",
            "modelConfig": {"_routing": {"version": 1, "groupId": group["groupId"],
                                         "thread": group["groupScopeId"], "task": "fixture-task"}},
        }})
        command = "accept-risk"
        fp = self.pending(command)
        dossier = self.dossier(command, fp)
        self.write_rules(command)
        self.write_json(self.file, dossier)
        raw = self.rules.read_bytes()
        self.authorize(command, fp, dossier)
        self.revoke(command)
        fp = self.fingerprint(command, self.round())
        # The accepted C1 stays closed, so the next round opens its finding as C2.
        dossier = self.dossier(command, fp, classes=("C2",))
        self.write_json(self.file, dossier)
        self.refuse(lambda: self.standing(command, fp))
        self.rules.write_bytes(raw)
        self.authorize(command, fp, dossier)

    def test_SR_I_6_active_session_refuses(self):
        command = "accept-risk"
        fp = self.pending(command)
        dossier = self.dossier(command, fp)
        self.write_rules(command)
        self.write_json(self.file, dossier)
        enabled = self.auto("enable", "--coordinator", "fixture-owner", "--target-branch", "main")
        self.refuse(lambda: self.standing(command, fp))
        self.auto("disable", "--session", enabled["SESSION_ID"], "--schedule-cleanup-status", "none")
        self.authorize(command, fp, dossier)

    def test_SR_I_2_ack_refuses_trailing_standing_flag(self):
        command = "ack-rules"
        fp = self.pending(command)
        dossier = self.dossier(command, fp)
        self.write_rules(command)
        self.write_json(self.file, dossier)
        self.refuse(lambda: self.run_command("bash", CR, command, fp, "--base", "main",
                                             "--standing-decision", self.file))
        self.authorize(command, fp, dossier)

    def test_K6_retained_baseline_ack_refuses_flag_first(self):
        command = "ack-rules"
        fp = self.pending(command)
        self.write_rules(command)
        self.write_json(self.file, self.dossier(command, fp))
        self.refuse(lambda: self.standing(command, fp, script=self.baseline))
        self.check(self.legacy(command, fp, script=self.baseline), "baseline manual acknowledgement")


def a11_case(command, decision):
    return lambda self: self.a11(command, decision)


for command, decision in VARIANTS:
    name = "test_A11_" + (decision or command).replace("-", "_")
    setattr(StandingCR, name, a11_case(command, decision))

def command_case(method, command, decision):
    return lambda self: getattr(self, method)(command, decision)


for command, decision in VARIANTS[:4]:
    suffix = command.replace("-", "_")
    setattr(StandingCR, f"test_SR_I_3_D16_choice_receipt_{suffix}",
            command_case("choice_receipt", command, decision))
    for method, label in (("replay_guards", "replay_guards"), ("head_and_new_round", "head_and_new_round"),
                          ("head_move", "head_move"), ("partial_replay", "D4_partial_replay")):
        if method != "partial_replay" or command != "ack-rules":
            setattr(StandingCR, f"test_SR_I_16_{label}_{suffix}", command_case(method, command, decision))

for command, decision in (VARIANTS[0], VARIANTS[3]):
    setattr(StandingCR, "test_SR_I_16_reopen_reset_" + command.replace("-", "_"),
            command_case("reopen_reset", command, decision))


def retained_case(command, decision, token, isolated):
    def test(self):
        fp = self.pending(command)
        script = self.isolated / "scripts/t3-cr-state.sh" if isolated else CR
        if isolated:
            self.write_rules(command)
            self.write_json(self.file, self.dossier(command, fp, decision))
            self.refuse(lambda: self.standing(command, fp, script=script))
        out = fields(self.check(self.legacy(command, fp, decision, token, script),
                                "retained legacy ruling"))
        if token:
            self.assertEqual(out.get("AUTONOMOUS_SESSION"), token)
            self.assertIn(f"autonomous-mode session {token}", self.ledger.read_text())
        elif decision:
            self.assertEqual(out.get("DECISION"), decision)
            self.assertEqual(out.get("ADJUDICATED_CLASSES"), "C1")
        else:
            key, expected = {
                "ack-rules": ("ACKED", fp),
                "accept-risk": ("ACCEPTED_RISK", "C1"),
                "downgrade-p1": ("DOWNGRADED_P1", "C1"),
            }[command]
            self.assertEqual(out.get(key), expected)
    return test


for command, decision in VARIANTS[:4]:
    for isolated in (False, True):
        for token in (SESSION_TOKEN, "") if isolated or command in ("ack-rules", "adjudicate-scope") else (SESSION_TOKEN,):
            guard = "K6" if isolated else "K5"
            mode = "session" if token else "manual"
            name = f"test_{guard}_retained_{command.replace('-', '_')}_{mode}"
            setattr(StandingCR, name, retained_case(command, decision, token, isolated))


class CaseResult(unittest.TextTestResult):
    def addSuccess(self, test):
        super().addSuccess(test)
        self.stream.writeln(f"PASS {test._testMethodName}")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.stream.writeln(f"FAIL {test._testMethodName}: {err[1]}")

    def addError(self, test, err):
        super().addError(test, err)
        self.stream.writeln(f"ERROR {test}: {err[1]}")


def run_case(test):
    output = io.StringIO()
    result = unittest.TextTestRunner(stream=output, verbosity=0, resultclass=CaseResult).run(test)
    return result.wasSuccessful(), output.getvalue()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        unittest.main(testRunner=unittest.TextTestRunner(verbosity=0, resultclass=CaseResult))
    StandingCR.setUpClass()
    try:
        tests = unittest.defaultTestLoader.loadTestsFromTestCase(StandingCR)
        passed = 0
        with ThreadPoolExecutor(max_workers=4) as workers:
            for ok, output in workers.map(run_case, tests):
                sys.stderr.write(output.splitlines()[0] + "\n" if ok else output)
                passed += int(ok)
        print(f"{passed} passed, {tests.countTestCases() - passed} failed")
        sys.exit(passed != tests.countTestCases())
    finally:
        StandingCR.doClassCleanups()
PY
