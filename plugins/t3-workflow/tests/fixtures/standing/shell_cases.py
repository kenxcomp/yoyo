"""Ungrouped standing guards, invoked by the autonomous-state shell suite."""
import copy
import fcntl
import hashlib
import json
import os
import signal
import subprocess
import time
from pathlib import Path
import unittest

from support import BASELINE, CATEGORY, SCRIPTS, Sandbox, dossier, fields, rule, tree

INELIGIBLE = ("general-decision", "uncertain-risk", "destructive-git-or-push",
              "production-release", "pr-auto-merge", "external-blocker-requires-human",
              "fixture-custom-category", "Product-Fork")
EFFECTS = ("human-credential", "separate-task", "pr-merge", "destructive", "production-release")


class ShellCases(Sandbox):
    def baseline(self):
        target = self.tmp / "baseline-auto.sh"
        target.write_bytes(self.good(self.run_command(
            "git", "show", BASELINE + ":plugins/t3-workflow/scripts/t3-autonomous-state.sh",
            cwd=SCRIPTS)).stdout)
        return target

    def baseline_auto(self, *args, **kwargs):
        return self.run_command("bash", str(self.baseline()), *args, **kwargs)

    def allowed(self, *args, **kwargs):
        output = fields(self.good(self.authorize(*args, **kwargs)))
        self.assertEqual((output["ACTIVE"], output["ALLOWED"], output["DECISION"]),
                         ("0", "1", "standing-allow"))
        self.assertRegex(output["STANDING_AUDIT_ID"], r"^SA-[0-9a-f]{32}$")
        return output

    def refusal(self, operation, *, path=None):
        path = self.base if path is None else path
        cr = self.repo / ".git" / "t3-cr-loop"
        groups = self.repo / ".git" / "t3-project-groups-v1"
        before = [tree(directory) for directory in (path, cr, groups)]
        result = operation()
        self.assertEqual([tree(directory) for directory in (path, cr, groups)], before)
        return result

    def manual(self, result):
        self.assertEqual(result.returncode, 1)
        values = fields(result)
        self.assertEqual((values["ALLOWED"], values["DECISION"]), ("0", "manual-required"))

    def test_retained_K1_no_rules_is_baseline_and_never_starts_python(self):
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        called = self.tmp / "python-called"
        for executable in ("python", "python3"):
            probe = bin_dir / executable
            probe.write_text('#!/bin/sh\n: > "$STANDING_PYTHON_PROBE"\nexit 99\n')
            probe.chmod(0o700)
        env = dict(self.env, PATH=str(bin_dir) + os.pathsep + self.env["PATH"],
                   STANDING_PYTHON_PROBE=str(called))
        args = ("evaluate-risk", "--json", json.dumps({"category": CATEGORY}))
        expected = self.baseline_auto(*args, env=env)
        current = self.auto(*args, env=env)
        self.assertEqual((current.returncode, current.stdout, current.stderr),
                         (1, expected.stdout, expected.stderr))
        self.assertTrue(expected.stdout)
        self.assertFalse(called.exists())
        self.assertFalse(self.base.exists())

    def test_SR_I_9_D3_match_is_not_authorization(self):
        self.install_rules({CATEGORY: rule()})
        args = ("evaluate-risk", "--json", json.dumps({"category": CATEGORY}))
        plain = self.refusal(lambda: self.auto(*args))
        explicit = self.refusal(lambda: self.auto(*args, "--session", "auto-fixture-0001"))
        for result in (plain, explicit):
            self.manual(result)
            self.assertEqual(fields(result)["ACTIVE"], "0")
        self.assertEqual(fields(plain).get("STANDING_MATCH"), "1")
        self.assertEqual(fields(plain)["STANDING_RULE_SCOPE"], "project")
        self.assertIn("record-standing-decision", fields(plain)["STANDING_NEXT"])
        self.assertFalse(any(key.startswith("STANDING_") for key in fields(explicit)))
        self.allowed()

    def test_A5_A6_A7_scope_retries_and_cli_audit(self):
        other = self.new_repo("another repository")
        linked = self.tmp / "关联 checkout"
        self.good(self.run_command("git", "worktree", "add", "-qb", "linked", linked))
        self.install_rules({CATEGORY: rule()})
        isolated = self.refusal(lambda: self.authorize(cwd=other))
        primary = self.allowed()
        self.manual(isolated)
        repeated = self.allowed(cwd=linked)
        self.assertEqual((primary["DEDUPLICATED"], repeated["DEDUPLICATED"]), ("0", "1"))
        self.assertEqual(primary["STANDING_AUDIT_ID"], repeated["STANDING_AUDIT_ID"])
        self.assertEqual(primary["STANDING_NOTE"], repeated["STANDING_NOTE"])
        self.assertRegex(primary["STANDING_NOTE"], r"^已按项目长期授权.*产品方案选择")
        identity = {"projectKey": self.project_key, "threadId": dossier()["threadId"],
                    "dedupeKey": "export"}
        canonical = json.dumps({"identity": identity, "path": "ungrouped"},
                               sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        self.assertEqual(primary["STANDING_AUDIT_ID"],
                         "SA-" + hashlib.sha256(canonical.encode()).hexdigest()[:32])
        self.assertEqual(len(list((self.project / "standing-audit").glob("SA-*.json"))), 1)

        global_rule = rule("fedcba9876543210")
        self.install_rules({CATEGORY: rule()}, {CATEGORY: global_rule})
        local_match = self.read_json(self.cli("match", "--category", CATEGORY, "--repo", str(linked)))
        other_match = self.read_json(self.cli("match", "--category", CATEGORY, "--repo", str(other)))
        self.assertEqual((local_match["ruleScope"], other_match["ruleScope"]), ("project", "global"))
        global_auth = self.allowed(cwd=other)
        self.assertEqual(global_auth["STANDING_RULE_SCOPE"], "global")
        self.assertRegex(global_auth["STANDING_NOTE"], r"^已按全局长期授权.*产品方案选择")
        self.assertEqual(self.allowed(key="with-both")["STANDING_RULE_SCOPE"], "project")

        listed = self.read_json(self.cli("rules", "list"))
        self.assertEqual(listed["projectKey"], self.project_key)
        self.assertEqual(listed["digest"], hashlib.sha256(self.rules_file.read_bytes()).hexdigest())
        self.assertCountEqual([(row["scope"], row["hidden"]) for row in listed["rules"]],
                              [("project", False), ("global", True)])
        stale = self.refusal(lambda: self.cli("rules", "revoke", "--scope", "project", "--category",
                                              CATEGORY, "--digest", "absent"))
        self.assertEqual(stale.returncode, 1)
        revoked = self.read_json(self.cli("rules", "revoke", "--scope", "project", "--category",
                                          CATEGORY, "--digest", listed["digest"]))
        self.assertEqual(revoked["effective"], "global")
        self.assertEqual(self.allowed(key="after-revoke")["STANDING_RULE_SCOPE"], "global")
        audit = self.read_json(self.cli("audit", "list", "--limit", "1", "--offset", "0"))
        self.assertEqual((audit["total"], len(audit["receipts"])), (3, 1))
        shown = self.read_json(self.cli("audit", "show", "--audit-id", primary["STANDING_AUDIT_ID"]))
        self.assertEqual((shown["category"], shown["kind"], shown["path"], shown["status"],
                          shown["actionSource"]),
                         (CATEGORY, "choice", "ungrouped", "authorized", "agent-declared"))
        self.assertEqual(shown["action"], dossier()["availableOptions"][0]["action"])

    def test_SR_I_4_A7_interrupted_authorization_then_retry(self):
        self.install_rules({CATEGORY: rule()})
        self.project.mkdir(mode=0o700)
        lock = self.rules_file.parent / "rules.lock"
        lock.touch(mode=0o600)
        before = tree(self.base)
        project_lock = os.open(self.repo / ".git", os.O_RDONLY)
        self.addCleanup(os.close, project_lock)
        with lock.open("rb") as rules_gate:
            fcntl.flock(rules_gate, fcntl.LOCK_EX)
            args = ("bash", str(SCRIPTS / "t3-autonomous-state.sh"), "record-standing-decision",
                    "--json", json.dumps(dossier()), "--dedupe-key", "interrupted")
            with subprocess.Popen(args, env=self.env, cwd=self.repo, start_new_session=True,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
                try:
                    acquired = False
                    deadline = time.monotonic() + 3
                    while proc.poll() is None and time.monotonic() < deadline:
                        try:
                            fcntl.flock(project_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            acquired = True
                            break
                        else:
                            fcntl.flock(project_lock, fcntl.LOCK_UN)
                    self.assertTrue(acquired, "authorization must hold project_enable while waiting for rules")
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)
        self.assertEqual(tree(self.base), before)
        first = self.allowed(key="interrupted")
        self.assertEqual(self.allowed(key="interrupted")["STANDING_NOTE"], first["STANDING_NOTE"])
        self.assertEqual(len(list((self.project / "standing-audit").glob("SA-*.json"))), 1)

    def test_SR_I_15_A8_rule_replacement_revision_and_revocation(self):
        original = rule()
        self.install_rules({CATEGORY: original})
        first = self.allowed()
        digest = hashlib.sha256(self.rules_file.read_bytes()).hexdigest()
        self.read_json(self.cli("rules", "revoke", "--scope", "project", "--category", CATEGORY,
                                "--digest", digest))
        self.manual(self.refusal(self.authorize))
        self.install_rules({CATEGORY: rule("fedcba9876543210")})
        self.manual(self.refusal(self.authorize))
        self.allowed(key="fresh-replacement")
        self.install_rules({CATEGORY: rule(revision=2)})
        self.manual(self.refusal(self.authorize))
        self.allowed(key="fresh-revision")
        self.install_rules({CATEGORY: original})
        self.assertEqual(self.allowed()["STANDING_AUDIT_ID"], first["STANDING_AUDIT_ID"])

    def test_SR_I_8_D7_every_ineligible_category(self):
        clean = dossier()
        for category in INELIGIBLE:
            with self.subTest(category=category):
                self.install_rules({CATEGORY: rule(), category: rule("fedcba9876543210")})
                body = dict(clean, category=category)
                if category == "pr-auto-merge":
                    body["evidence"] = {
                        "state": "open", "draft": False, "conflicts": False,
                        "base": "main", "expectedHeadSha": "a" * 40, "reviewedHeadSha": "a" * 40,
                        "cleanReview": True, "unresolvedThreads": 0, "blockingComments": 0,
                        "greenChecks": True,
                    }
                blocked = self.refusal(lambda: self.authorize(body, key=category))
                # A forbidden key makes a hand-written store invalid under the closed schema.
                self.install_rules({CATEGORY: rule()})
                category_fixed = self.refusal(lambda: self.authorize(body, key=category))
                self.allowed(dict(body, category=CATEGORY), key=category)
                self.manual(blocked)
                self.manual(category_fixed)

    def test_SR_I_8_A8_dossier_validation(self):
        self.install_rules({CATEGORY: rule()})
        clean = dossier()
        malformed = {effect: dict(clean, effects=[effect]) for effect in EFFECTS}
        malformed.update({
            "restated-destructive-effect": dict(clean, facts={"isDestructive": False}),
            "restated-release-effect": dict(clean, facts={"isProductionRelease": False}),
            "nested-preconditions": dict(clean, facts={"preconditions": {"stageReady": True}}),
            "unknown": dict(clean, extra=True),
            "unknown-option-action": copy.deepcopy(clean),
            "duplicate": json.dumps(clean).replace('"schemaVersion": 1', '"schemaVersion": 1, "schemaVersion": 1'),
            "duplicate-nested": json.dumps(dict(clean, facts={"stageReady": True})).replace(
                '"stageReady": true', '"stageReady": true, "stageReady": true'),
        })
        malformed["unknown-option-action"]["availableOptions"][0]["action"]["extra"] = True
        for key, body in malformed.items():
            with self.subTest(fault=key):
                blocked = self.refusal(lambda: self.authorize(body, key=key))
                self.allowed(clean, key=key)
                self.manual(blocked)

    def test_SR_I_3_A8_requires_computed_low_risk(self):
        category = "low-risk-tech-confirm"
        self.install_rules({category: rule()})
        safe = dict(dossier(category), facts={"riskConfidence": "clear-low",
                                             "affectsBusinessFlow": False,
                                             "affectsUxInteraction": False,
                                             "touchesRulesOrAuth": False})
        high = dict(safe, facts=dict(safe["facts"], affectsBusinessFlow=True))
        refused = self.refusal(lambda: self.authorize(high))
        self.assertEqual(self.allowed(safe)["RISK_LEVEL"], "low")
        self.manual(refused)

    def test_SR_I_3_D16_choice_receipt_cannot_authorize_a_gated_action(self):
        category = "cr-4r-known-risk"
        self.install_rules({category: rule()})
        valid = dossier(category, {"kind": "choice", "outcome": "Fix the findings."})
        change = dossier(category, {"kind": "cr.command", "command": "accept-risk",
                                    "fingerprint": "0123456789abcdef", "classes": "all",
                                    "reason": "Accept pending findings."})
        receipt = self.allowed(valid)["STANDING_AUDIT_ID"]
        self.manual(self.refusal(lambda: self.authorize(change)))
        self.assertEqual(self.allowed(valid)["STANDING_AUDIT_ID"], receipt)

    def test_SR_I_7_A8_store_and_audit_failures(self):
        for fault in ("missing", "corrupt", "unsupported", "symlink", "wrong-mode", "audit-unwritable"):
            with self.subTest(fault=fault):
                self.install_rules({CATEGORY: rule()}, version=2 if fault == "unsupported" else 1)
                audit_dir = self.project / "standing-audit"
                if fault == "missing":
                    self.rules_file.unlink()
                elif fault == "corrupt":
                    self.rules_file.write_bytes(b"{")
                elif fault == "symlink":
                    destination = self.base / "other-rules.json"
                    self.rules_file.rename(destination)
                    self.rules_file.symlink_to(destination)
                elif fault == "wrong-mode":
                    self.rules_file.chmod(0o644)
                elif fault == "audit-unwritable":
                    audit_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
                    audit_dir.chmod(0o500)
                    if os.access(audit_dir, os.W_OK):
                        audit_dir.rmdir()
                        audit_dir.touch()
                blocked = self.refusal(lambda: self.authorize(key=fault))
                if fault == "symlink":
                    self.rules_file.unlink()
                elif fault == "audit-unwritable":
                    if audit_dir.is_file():
                        audit_dir.unlink()
                    else:
                        audit_dir.chmod(0o700)
                self.install_rules({CATEGORY: rule()})
                self.allowed(key=fault)
                self.manual(blocked)

    def test_SR_I_6_A8_sessions_and_selectors(self):
        self.install_rules({CATEGORY: rule()})
        for flag, value in (("--session", "auto-fixture-0001"), ("--scope", "fixture")):
            with self.subTest(flag=flag):
                blocked = self.refusal(lambda: self.authorize(key=flag, extra=(flag, value)))
                self.allowed(key=flag)
                self.assertEqual(blocked.returncode, 2)
        group_args = self.group()
        for key, args in (("standalone", ()), ("group", group_args), ("corrupt", ())):
            with self.subTest(session=key):
                sid = self.enable(*args)
                state_file = Path(fields(self.good(self.auto("path", "--session", sid, *args)))["STATE_FILE"])
                if key == "corrupt":
                    original = state_file.read_bytes()
                    state_file.write_bytes(b"{")
                blocked = self.refusal(lambda: self.authorize(key=key))
                if key == "corrupt":
                    state_file.write_bytes(original)
                self.good(self.auto("disable", "--session", sid, *args))
                self.allowed(key=key)
                self.manual(blocked)

    def test_D22_released_project_permissions_and_project_symlink(self):
        self.base.mkdir(mode=0o700)
        baseline = str(self.baseline())
        enable = self.run_command("bash", "-c", 'umask 022; exec bash "$@"', "baseline",
                                  baseline, "enable", "--target-branch", "main")
        sid = fields(self.good(enable))["SESSION_ID"]
        self.good(self.run_command("bash", baseline, "disable", "--session", sid))
        self.assertEqual(self.project.stat().st_mode & 0o777, 0o755)
        self.install_rules({CATEGORY: rule()})
        self.allowed()
        self.assertEqual(self.project.stat().st_mode & 0o777, 0o700)
        destination = self.base / "redirected-project"
        self.project.rename(destination)
        self.project.symlink_to(destination, target_is_directory=True)
        blocked = self.refusal(lambda: self.authorize(key="directory-symlink"))
        self.project.unlink()
        destination.rename(self.project)
        self.allowed(key="directory-symlink")
        self.manual(blocked)

    def test_SR_I_17_D21_unsafe_new_destinations_preserve_enable_disable(self):
        linked = self.tmp / "linked"
        self.good(self.run_command("git", "worktree", "add", "-qb", "linked", linked))
        for label in ("inside", "base-symlink", "linked", "project", "standing", "standing-audit", "reports"):
            with self.subTest(location=label):
                outside = self.tmp / ("outside-" + label)
                inside = (linked if label == "linked" else self.repo) / ("state-" + label)
                if label in ("inside", "linked"):
                    base = inside
                elif label == "base-symlink":
                    inside.mkdir()
                    outside.symlink_to(inside, target_is_directory=True)
                    base = outside
                else:
                    base = outside
                base.mkdir(mode=0o700, exist_ok=True)
                env = dict(self.env, T3_AUTONOMOUS_STATE_DIR=str(base))
                project = base / self.project_key
                standing = base / "standing"
                project.mkdir(mode=0o700)
                standing.mkdir(mode=0o700)
                blocked_path = {
                    "project": project, "standing": standing,
                    "standing-audit": project / "standing-audit", "reports": project / "reports",
                }.get(label)
                if blocked_path:
                    inside.mkdir()
                    if blocked_path.exists():
                        blocked_path.rmdir()
                    blocked_path.symlink_to(inside, target_is_directory=True)
                config = standing / "rules.json"
                config.write_text(json.dumps({"schemaVersion": 1, "global": {CATEGORY: rule()}, "projects": {}}))
                config.chmod(0o600)
                watched = inside if inside.exists() else inside.parent
                before = tree(watched)
                if label != "reports":
                    blocked = self.refusal(lambda: self.authorize(key=label, env=env), path=base.resolve())
                    self.assertEqual(tree(watched), before)
                sid = fields(self.good(self.auto("enable", "--target-branch", "main", env=env)))["SESSION_ID"]
                done = fields(self.good(self.auto("disable", "--session", sid, env=env)))
                self.assertEqual(done["ACTIVE"], "0")
                if label in ("inside", "base-symlink", "linked", "project", "reports"):
                    self.assertNotIn("HTML_REPORT_FILE", done)
                self.assertFalse(list(watched.rglob("SA-*.json")))
                self.assertFalse(list(watched.rglob("*.html")))
                if label == "reports":
                    blocked_path.unlink()
                    blocked_path.mkdir(mode=0o700)
                    repaired = fields(self.good(self.auto("disable", "--session", sid, env=env)))
                    self.assertIn("HTML_REPORT_FILE", repaired)
                else:
                    self.install_rules({CATEGORY: rule()})
                    self.allowed(key=label)
                    self.manual(blocked)


if __name__ == "__main__":
    unittest.main(verbosity=2)
