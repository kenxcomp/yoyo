"""Standing authority: eligibility, operation identity, owner resolution and locks (SR-I-n in the test names)."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_standing_store import ROOT, SESSION, StandingCase

from communication import groups, state
from communication import store as flow_store
from communication.contracts import digest
from communication.group_store import file_lock, group_transaction, repo_groups_lock
from standing import audit, authority, context, dossier, location, registry, store
from standing.workflow_subject import advance_subject

SHA, FP = "a" * 40, "0123456789abcdef"


def group_command(op, **fields):
    needs = {"stage.advance": {"stage": 2}, "plan.approve": {"decisionId": "d1", "expectedHeadSha": SHA},
             "task.resolve": {"decisionId": "d1", "choice": "CSV"},
             "pr.merge": {"expectedHeadSha": SHA, "prUrl": "https://example.invalid/1"},
             "task.launch": {"transportMode": "local-v2"}, "task.steer": {"summary": "go"},
             "dispatcher.refresh": {"freshContext": True},
             "reconcile.confirm": {"confirmDecisionId": "d1", "receiptId": "r1", "payloadDigest": "0" * 64,
                                   "observedRunId": "run-1", "expectedHeadSha": SHA}}
    command = {"version": 1, "groupId": "g1", "targetRef": "refs/heads/main", "commandId": "c1", "op": op,
               "authSource": "standing-rule", "evidenceRef": "incident", "taskId": "T1", **needs.get(op, {}), **fields}
    return {"kind": "group.command", "command": command, "payload": None}


def cr_command(command, **fields):
    needs = {"accept-risk": {"classes": ["C1"], "reason": "Rare."}, "downgrade-p1": {"classes": "all", "reason": "No."},
             "adjudicate-scope": {"classes": ["C1"], "decision": "must-fix", "reason": "In scope.", "evidence": "a:1"},
             "ack-rules": {}}
    return {"kind": "cr.command", "command": command, "fingerprint": FP, **needs[command], **fields}


def advance(transition):
    return {"kind": "workflow.advance", "transition": transition, "worktree": "/repo", "targetRef": "refs/heads/main",
            "headSha": SHA, "subjectDigest": "0" * 64}


# Written out from the contract, not derived from the registry.
ACTIONS = {
    "choice": {"kind": "choice", "outcome": "Do it."},
    "accept-risk": cr_command("accept-risk"), "downgrade-p1": cr_command("downgrade-p1"),
    "adjudicate-scope": cr_command("adjudicate-scope"), "ack-rules": cr_command("ack-rules"),
    "stage 2": group_command("stage.advance", stage=2), "stage 3": group_command("stage.advance", stage=3),
    "approve": group_command("plan.approve"), "resolve": group_command("task.resolve"),
    "merge": group_command("pr.merge"), "launch": group_command("task.launch"), "steer": group_command("task.steer"),
    "settle": group_command("task.settle"), "refresh": group_command("dispatcher.refresh"),
    "confirm": group_command("reconcile.confirm"),
    "advance plan": advance("plan-approval"), "advance 2": advance("stage-1-to-2"), "advance 3": advance("stage-2-to-3"),
}
ALLOWED = {
    "cr-4r-known-risk": {"accept-risk", "choice"}, "cr-4d-scope-adjudication": {"adjudicate-scope", "choice"},
    "rule-file-edit-4h": {"ack-rules", "choice"}, "p1-dispute-or-downgrade": {"downgrade-p1", "choice"},
    "stage-advance-1-to-2": {"stage 2", "advance 2"}, "stage-advance-2-to-3": {"stage 3", "advance 3"},
    "planning-only-approval": {"approve", "advance plan"},
    **dict.fromkeys(("ui-design-signoff", "ux-interaction-5a", "business-flow-change", "plan-replan-required",
                     "step-back-cross-contract", "cr-circuit-breaker-4c", "product-fork", "p0-defect",
                     "pr-merge-blocked-or-unlisted-target", "low-risk-tech-confirm"), {"resolve", "choice"}),
    **dict.fromkeys(("general-decision", "uncertain-risk", "destructive-git-or-push", "production-release",
                     "pr-auto-merge", "external-blocker-requires-human", "my-custom-category", "Product-Fork",
                     "product-fork ", "product_fork"), set()),
}
KINDS = ("choice", "group.command", "cr.command", "workflow.advance")


class EligibilityTest(StandingCase):
    def test_sr_i_3_every_category_and_action_pair(self):
        self.assertLessEqual(set(registry.CATEGORIES), set(ALLOWED))
        for category, allowed in ALLOWED.items():
            self.assertEqual(registry.eligible(category), bool(allowed), category)
            for name, action in ACTIONS.items():
                value = self.parsed(category, action)
                with self.subTest(category=category, action=name):
                    if name in allowed:
                        self.assertEqual(dossier.select_action(value, KINDS), action)
                    else:
                        with self.assertRaises(dossier.Refused):
                            dossier.select_action(value, KINDS)

    def test_sr_i_8_every_effect_is_refused_before_a_receipt(self):
        self.rule()
        for effect in ("human-credential", "separate-task", "pr-merge", "destructive", "production-release"):
            with self.subTest(effect), self.assertRaises(dossier.Refused):
                self.authorize(self.parsed(effects=[effect]))
        self.assertEqual(self.receipts(), [])

    def test_sr_i_8_flags_that_restate_an_effect_are_refused_at_every_level(self):
        nested = group_command("task.resolve")
        for flag in ("isDestructive", "isProductionRelease"):
            for value in (True, False):
                cases = {
                    "facts": {"facts": {flag: value}}, "nested facts": {"facts": {"preconditions": {flag: value}}},
                    "top level": {flag: value}, "evidence": {"evidence": {flag: value}},
                    "payload": {"action": {**nested, "payload": {"deep": [{flag: value}]}}},
                }
                for name, fields in cases.items():
                    with self.subTest(flag=flag, value=value, place=name), self.assertRaises(dossier.DossierError):
                        self.parsed(**fields)
        payload = self.parsed(facts={"riskConfidence": "clear-low"}).evaluator_payload()
        self.assertEqual((payload["isDestructive"], payload["isProductionRelease"]), (False, False))

    def test_dossier_is_strict(self):
        choice = {"kind": "choice", "outcome": "x"}
        option = {"label": "CSV", "action": choice}
        scope = cr_command("adjudicate-scope", decision="out-of-scope")
        bad = {
            "unknown key": {"ruleId": "SR-1"}, "pr fact": {"facts": {"prState": "open"}},
            "preconditions": {"facts": {"preconditions": {}}}, "version": {"schemaVersion": True},
            "duplicate label": {"availableOptions": [option, option]}, "no option": {"availableOptions": []},
            "unlisted choice": {"recommendedChoice": "XML"}, "unknown effect": {"effects": ["other"]},
            "empty evidence": {"evidence": {}}, "blank": {"summary": "  "}, "surrogate": {"summary": "\ud800"},
            "incomplete alternative": {"availableOptions": [option, {"label": "B", "action": {"kind": "choice"}}]},
            "action extra": {"action": {**choice, "reason": "x"}}, "missing boundary": {"action": scope},
            "newline fingerprint": {"action": cr_command("ack-rules", fingerprint=FP + "\n")},
            "session command": {"action": group_command("task.resolve", autonomousSessionId="auto-1")},
            "user command": {"action": group_command("task.resolve", authSource="user-confirmed")},
        }
        for name, fields in bad.items():
            with self.subTest(name), self.assertRaises(dossier.DossierError):
                self.parsed(**fields)
        without_decision = group_command("plan.approve")
        del without_decision["command"]["decisionId"]
        good = json.dumps(self.dossier())
        raws = (json.dumps(self.dossier(action=without_decision)), good[:-1] + ', "effects": []}', good + " " * 262144,
                "[" * 100000, "[]", good.replace('"import.py:12"', "NaN"))
        for raw in raws:
            with self.subTest(raw[-20:]), self.assertRaises(dossier.DossierError):
                dossier.parse(raw.encode())
        with self.assertRaises(dossier.DossierError):
            dossier.parse(good.encode("utf-16"))
        self.parsed(action=cr_command("adjudicate-scope", decision="out-of-scope", scopeBoundary="UI only"))


class IdentityTest(StandingCase):
    def test_sr_i_15_a_changed_rule_never_yields_a_second_receipt(self):
        def digest_now():
            return store.read_rules(self.ctx).digest

        def replace():
            store.revoke_rule(self.ctx, "product-fork", "project", digest_now())
            self.rule()

        def move():
            store.move_rule(self.ctx, "product-fork", "project", "global", digest_now())

        def revise():
            move()
            store.move_rule(self.ctx, "product-fork", "global", "project", digest_now())

        def shadow():
            move()
            self.rule(scope="project")

        self.rule()
        for index, change in enumerate((replace, revise, shadow, move)):
            key = f"key-{index}"
            first = self.authorize(key=key)
            self.assertTrue(self.authorize(key=key).deduplicated)
            if change is move:
                store.revoke_rule(self.ctx, "product-fork", "global", digest_now())
            change()
            with self.subTest(change.__name__), self.assertRaises(dossier.Refused):
                self.authorize(key=key)
            self.assertEqual(len(self.receipts()), index + 1)
            self.assertNotEqual(self.authorize(key="probe").audit_id, first.audit_id)
            (self.base / self.ctx.project_key / "standing-audit"
             / f"{self.authorize(key='probe').audit_id}.json").unlink()

    def test_reuse_needs_the_same_decision_and_keeps_the_first_rationale(self):
        self.rule()
        self.rule("ux-interaction-5a")
        first = self.authorize(risk="high")
        again = self.authorize(self.parsed(rationale="Reworded.", evidence={"other": True}), risk="medium")
        self.assertEqual((again.audit_id, again.deduplicated, again.risk_level, again.note),
                         (first.audit_id, True, "high", first.note))
        self.assertEqual(store.read_receipt(self.ctx, first.audit_id)["rationale"], "Existing consumers read CSV.")
        base = self.dossier()
        renamed = [base["availableOptions"][0], {**base["availableOptions"][1], "label": "XML"}]
        others = (self.parsed("ux-interaction-5a"), self.parsed(action={"kind": "choice", "outcome": "Other."}),
                  self.parsed(availableOptions=renamed), self.parsed(recommendedChoice="JSON"))
        for value in others:
            with self.assertRaises(dossier.Refused):
                self.authorize(value)
        self.assertEqual(len(self.receipts()), 1)

    def test_audit_id_and_note_follow_the_contract(self):
        self.rule(scope="global")
        result = self.authorize()
        identity = {"projectKey": self.ctx.project_key, "threadId": "thread-1", "dedupeKey": "key-1"}
        self.assertEqual(result.audit_id, "SA-" + digest({"identity": identity, "path": "ungrouped"})[:32])
        self.assertEqual(result.note, f"已按全局长期授权采用推荐方案（产品方案选择，记录 {result.audit_id}）")

    def test_revoked_rule_and_unproven_low_risk_refuse(self):
        self.rule()
        self.rule("low-risk-tech-confirm")
        self.authorize()
        store.revoke_rule(self.ctx, "product-fork", "project", store.read_rules(self.ctx).digest)
        with self.assertRaises(dossier.Refused):
            self.authorize()
        low = self.parsed("low-risk-tech-confirm")
        for level in ("medium", "high", None):
            with self.assertRaises(dossier.Refused):
                self.authorize(low, key="low", risk=level)
        self.assertEqual(self.authorize(low, key="low", risk="low").risk_level, "low")


class OwnerCase(StandingCase):
    """Uses the full authorization with a fixed risk level; the evaluator has its own tests."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(authority, "evaluate_risk", return_value="medium")
        patcher.start()
        self.addCleanup(patcher.stop)

    def full(self, *args, key="key-1", repo=None, group=None, target=None, **kwargs):
        return authority.authorize_ungrouped(repo or self.repo, self.parsed(*args, **kwargs), dedupe_key=key,
                                             group_id=group, target_ref=target)

    def refused(self, *args, **kwargs):
        before = self.receipts()
        with self.assertRaises((ValueError, OSError)):
            self.full(*args, **kwargs)
        self.assertEqual(self.receipts(), before)

    def group(self, target="main", lead="lead-1", dispatcher="disp-1"):
        made = groups.bootstrap(self.repo, target_ref=target, lead_thread=lead, project="p1", lead_link="l")
        groups.bind_dispatcher(self.repo, group_id=made["groupId"], dispatcher_thread=dispatcher, dispatcher_link="d")
        return made["groupId"]

    def worktree(self, branch="task", **meta):
        path = self.tmp / branch
        self.run_cmd("git", "worktree", "add", "-q", "-b", branch, path)
        (path / "plan.md").write_text("Plan v1\n")
        self.run_cmd("git", "add", ".", cwd=path)
        self.run_cmd("git", "commit", "-qm", "plan", cwd=path)
        body = {"stage": "stage1-planning", "taskMeta": {
            "taskTitle": "T", "targetBranch": "main", "baseRef": "main", "hasTrellis": False, "planDocRef": "plan.md",
            "workflowTier": "tdd", "implementationAuthorized": True, "publishAuthorized": False,
            "modelConfig": {"HOST": {"provider": "demo", "model": "a"}}, **meta}}
        (self.tmp / "init.json").write_text(json.dumps(body))
        state.workflow(path, "init", "--file", str(self.tmp / "init.json"))
        return path

    def flow_task(self, group_id, task, **record):
        """Bind a task the way the engine stores it: a group entry plus the task's flow record."""
        with group_transaction(self.repo, "refs/heads/other") as group:
            group.setdefault("tasks", {})[task] = {"taskId": task, "transportMode": "local-v2", "status": "running"}
            scope = group["groupScopeId"]
            with flow_store.transaction(self.repo, scope, task) as flow:
                flow.update(version=2, task=task, coordinator=scope, groupId=group_id, groupScopeId=scope,
                            writerRole="dispatcher", **record)
        return self.ctx.common_dir / "t3-flow-v1" / (digest([scope, task]) + ".json")


class OwnerTest(OwnerCase):
    def test_sr_i_6_any_session_in_the_repository_keeps_standalone_decisions_manual(self):
        self.rule()
        project = self.base / self.ctx.project_key
        for kind in ("sessions", "groups"):
            folder = project / kind
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = folder / "x.json"
            for text in ('{"schemaVersion": 1, "enabled": true}', "{", '{"schemaVersion": 2, "enabled": false}',
                         '{"schemaVersion": 1}', '{"schemaVersion": 1, "enabled": 0}', "[]"):
                path.write_text(text)
                path.chmod(0o600)
                with self.subTest(kind=kind, text=text):
                    self.refused()
            path.unlink()
            path.symlink_to(self.tmp / "missing")
            self.refused()
            path.unlink()
            path.write_text('{"schemaVersion": 1, "enabled": false}')
            path.chmod(0o600)
        self.assertFalse(self.full().deduplicated)

    def test_sr_i_6_group_context_accepts_only_local_cr_choices(self):
        for category in ("cr-4r-known-risk", "product-fork"):
            self.rule(category)
        group = self.group()
        choice = ("cr-4r-known-risk", {"kind": "choice", "outcome": "Fix all."})
        self.refused(group=group)
        self.refused(*choice, group="group-missing")
        self.refused(*choice, group=group, target="refs/heads/other")
        self.refused(*choice, target="refs/heads/main")
        self.full(*choice, group=group, target="main")
        path = self.worktree(modelConfig={"HOST": {"model": "a"}, "_routing": {"groupId": group}})
        self.refused(repo=path, key="key-2")
        self.full(*choice, repo=path, key="key-2")
        slot = self.base / self.ctx.project_key / "groups"
        slot.mkdir(mode=0o700)
        with context.session_slot_lock(self.ctx, group, "refs/heads/main"):
            name = next(slot.glob("*.lock")).with_suffix(".json")
        name.write_text('{"schemaVersion": 1, "enabled": true}')
        name.chmod(0o600)
        self.refused(*choice, group=group, key="key-3")
        name.write_text('{"schemaVersion": 1, "enabled": false}')
        self.full(*choice, group=group, key="key-3")
        with group_transaction(self.repo, "main") as record:
            record["status"] = "closed"
        self.refused(*choice, group=group, key="key-4")
        self.refused(*choice, repo=path, key="key-4")
        (Path(state.git(path, "rev-parse", "--absolute-git-dir")) / "t3-workflow-state.json").write_text("{")
        self.refused(*choice, repo=path, key="key-4")

    def test_sr_i_6_group_members_cannot_advance_an_ungrouped_task(self):
        self.rule("planning-only-approval")
        path = self.worktree()
        action = advance_subject(self.ctx, "plan-approval", path)
        approve = ("planning-only-approval", action)
        group = self.group(target="other")
        with self.subTest("coordinator"):
            self.refused(*approve, threadId="lead-1")
        with self.subTest("dispatcher"):
            self.refused(*approve, threadId="disp-1")
        flow = self.flow_task(group, "T1", thread="worker-1", worker=str(self.tmp / "else"))
        with self.subTest("bound thread"):
            self.refused(*approve, threadId="worker-1")
        self.flow_task(group, "T2", expectedRoot=str(path))
        with self.subTest("reserved worktree"):
            self.refused(*approve)
        self.flow_task(group, "T2", expectedRoot=str(self.tmp / "else"))
        good = flow.read_text()
        flow.write_text("{")
        with self.subTest("unreadable binding"):
            self.refused(*approve)
        flow.write_text(good)
        self.full(*approve)
        self.group(target="main", lead="lead-2", dispatcher="disp-2")
        with self.subTest("target branch"):
            self.refused(*approve, key="key-2")

    def test_projects_are_isolated_across_worktrees_and_non_ascii_paths(self):
        repo = self.make_repo("项目 é")
        linked = self.tmp / "链接"
        self.run_cmd("git", "worktree", "add", "-q", "-b", "task", linked, cwd=repo)
        own, other = context.resolve(repo), context.resolve(linked)
        self.assertEqual(own.project_key, other.project_key)
        self.assertEqual(self.auto("path", cwd=linked)["PROJECT_KEY"], own.project_key)
        plain = self.tmp / "目录"
        plain.mkdir()
        self.assertEqual(self.auto("path", cwd=plain)["PROJECT_KEY"], context.resolve(plain).project_key)
        self.rule(ctx=own)
        self.assertIsNotNone(authority.match(other, "product-fork"))
        self.assertIsNone(authority.match(self.ctx, "product-fork"))
        self.refused()
        self.full(repo=linked)

    def test_works_outside_git(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        self.rule(scope="global")
        ctx = context.resolve(plain)
        self.assertEqual((ctx.common_dir, ctx.lock_dir), (None, plain))
        self.full(repo=plain)
        self.assertEqual(store.list_receipts(ctx).total, 1)

    def test_cr_authorization_binds_the_round_and_the_whole_action(self):
        self.rule("cr-4r-known-risk")
        args = dict(command="accept-risk", fingerprint=FP, branch="task", review_nonce="n", round_number=2, head=SHA,
                    base=SHA)

        def run(reason="Rare.", **changes):
            value = self.parsed("cr-4r-known-risk", cr_command("accept-risk", reason=reason))
            return authority.authorize_cr(self.repo, value, **{**args, **changes})
        first = run()
        self.assertEqual(run("  Rare.\n").audit_id, first.audit_id)
        self.assertEqual(len({first.audit_id, run("Other.").audit_id, run(round_number=3).audit_id}), 3)
        for changes in ({"command": "ack-rules"}, {"fingerprint": "f" * 16}):
            with self.assertRaises(ValueError):
                run(**changes)
        with self.assertRaises(dossier.Refused):
            authority.authorize_cr(self.repo, self.parsed("cr-4r-known-risk"), **args)


class WorkflowSubjectTest(OwnerCase):
    def test_sr_i_2_receipt_covers_exactly_one_plan(self):
        self.rule("planning-only-approval")
        path = self.worktree()
        action = self.cli("advance-subject", "--transition", "plan-approval", "--worktree", str(path))
        self.assertEqual((action["targetRef"], action["worktree"]), ("refs/heads/main", str(path)))
        result = self.full("planning-only-approval", action)
        self.assertEqual(self.cli("advance-check", "--audit-id", result.audit_id),
                         {"ok": True, "auditId": result.audit_id, "transition": "plan-approval", "worktree": str(path)})
        (path / "plan.md").write_text("Plan v2\n")
        self.assertFalse(self.cli("advance-check", "--audit-id", result.audit_id, code=1)["ok"])
        self.refused("planning-only-approval", action)
        self.refused("planning-only-approval", advance_subject(self.ctx, "plan-approval", path))
        (path / "plan.md").write_text("Plan v1\n")
        self.assertTrue(self.full("planning-only-approval", action).deduplicated)
        self.run_cmd("git", "commit", "-q", "--allow-empty", "-m", "next", cwd=path)
        self.cli("advance-check", "--audit-id", result.audit_id, code=1)
        self.cli("advance-check", "--audit-id", "SA-" + "0" * 32, code=1)

    def test_sr_i_2_stage_advance_needs_readiness_and_a_readable_plan(self):
        path = self.worktree()
        self.assertEqual(advance_subject(self.ctx, "stage-1-to-2", path)["transition"], "stage-1-to-2")
        (path / "dirty").write_text("x")
        for transition in ("stage-1-to-2", "stage-2-to-3", "other"):
            with self.subTest(transition), self.assertRaises(ValueError):
                advance_subject(self.ctx, transition, path)
        (path / "plan.md").unlink()
        (path / "plan.md").symlink_to(self.tmp / "outside.md")
        (self.tmp / "outside.md").write_text("x")
        with self.assertRaises(ValueError):
            advance_subject(self.ctx, "plan-approval", path)
        for place in (self.repo, path / "sub", self.make_repo("foreign")):
            place.mkdir(exist_ok=True)
            with self.subTest(place.name), self.assertRaises(ValueError):
                advance_subject(self.ctx, "plan-approval", place)


class GuardTest(OwnerCase):
    def test_sr_i_5_locks_are_released_only_after_the_group_commit(self):
        self.rule("product-fork")
        group = self.group(target="other")
        flow = self.flow_task(group, "T1", thread="worker-1")
        value = self.parsed("product-fork", group_command("task.resolve", targetRef="refs/heads/other"))
        identity = {"groupId": group, "targetRef": "refs/heads/other", "commandId": "c1", "commandDigest": "0" * 64}
        rules_lock = self.base / "standing/rules.lock"
        group_file = groups.group_path(self.repo, "other")

        def free(path):
            with path.open("rb") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return True
                except BlockingIOError:
                    return False
        before = flow.read_bytes()
        with context.session_slot_lock(self.ctx, group, "refs/heads/other"), \
                authority.release_guard(self.ctx) as guard:
            with group_transaction(self.repo, "other") as record:
                guard.hold_task(record["groupScopeId"], "T1")["thread"] = "changed copy"
                result = guard.authorize(value, path="group", identity=identity, risk_level=None,
                                         kinds=("group.command",))
                self.assertEqual(audit.show(self.ctx, result.audit_id)["status"], "unconfirmed")
                record["commands"] = {"c1": {"digest": "0" * 64, "standingPermit": {
                    "committedAt": "now", "auditId": result.audit_id}}}
            self.assertIn(result.audit_id, group_file.read_text())
            self.assertTrue(free(group_file.with_suffix(".lock")))
            self.assertEqual((free(rules_lock), free(flow.with_suffix(".lock"))), (False, False))
        self.assertEqual((free(rules_lock), free(flow.with_suffix(".lock"))), (True, True))
        self.assertEqual(flow.read_bytes(), before)
        shown = self.cli("audit", "show", "--audit-id", result.audit_id)
        self.assertEqual((shown["status"], shown["statusLabel"]), ("authorized", "已授权"))
        for changes in ({"auditId": "SA-" + "0" * 32}, {"committedAt": None}):
            with group_transaction(self.repo, "other") as record:
                permit = record["commands"]["c1"]["standingPermit"]
                saved = dict(permit)
                permit.update(changes)
            self.assertEqual(self.cli("audit", "list")["receipts"][0]["status"], "unconfirmed")
            with group_transaction(self.repo, "other") as record:
                record["commands"]["c1"]["standingPermit"] = saved
        group_file.write_text("{")
        self.assertEqual(audit.show(self.ctx, result.audit_id)["statusLabel"], "已记录，授权未确认")

    def test_lock_order_is_enforced(self):
        self.rule()
        with store.rules_lock(self.ctx), self.assertRaisesRegex(ValueError, "lock order"):
            with context.project_enable(self.ctx):
                pass
        with repo_groups_lock(self.repo), self.assertRaisesRegex(ValueError, "lock order"):
            with context.session_slot_lock(self.ctx, "g1", "refs/heads/main"):
                pass
        with location.open_directory(self.ctx, self.ctx.project_key, "confirmations", create=True) as folder:
            with folder.lock("a.lock", "confirm_receipts"), self.assertRaisesRegex(ValueError, "lock order"):
                with store.rules_lock(self.ctx):
                    pass

    def test_no_subprocess_starts_under_the_rules_lock(self):
        self.rule("planning-only-approval")
        self.group(target="other")
        action = advance_subject(self.ctx, "plan-approval", self.worktree())
        real, held = subprocess.Popen.__init__, []

        def popen(process, *args, **kwargs):
            with (self.base / "standing/rules.lock").open("rb") as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held.append(args)
            real(process, *args, **kwargs)
        with store.rules_lock(self.ctx):
            pass
        with mock.patch.object(subprocess.Popen, "__init__", popen):
            self.full("planning-only-approval", action)
        self.assertEqual(held, [])

    def test_busy_locks_time_out_as_a_refusal(self):
        self.rule()
        with mock.patch.object(context, "LOCK_TIMEOUT", 0.1), mock.patch.object(location, "LOCK_TIMEOUT", 0.1):
            for path in (self.ctx.lock_dir, self.base / "standing/rules.lock"):
                if path != self.ctx.lock_dir:
                    path.touch(0o600)
                fd = os.open(path, os.O_RDONLY)
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.refused()
                os.close(fd)
            self.full()


class CommandLineTest(OwnerCase):
    def test_rules_and_match(self):
        self.assertEqual(self.cli("rules", "list"), {"projectKey": self.ctx.project_key, "digest": "absent", "rules": []})
        self.assertFalse(self.cli("match", "--category", "product-fork", code=1)["matched"])
        rule = self.rule()
        self.assertEqual(self.cli("match", "--category", "product-fork"),
                         {"matched": True, "category": "product-fork", "ruleId": rule["ruleId"],
                          "ruleScope": "project", "ruleRevision": 1})
        for category in ("pr-auto-merge", "general-decision", "Product-Fork", ""):
            self.assertFalse(self.cli("match", "--category", category, code=1)["matched"])
        self.rule(scope="global")
        revoke = ("rules", "revoke", "--scope", "project", "--category", "product-fork", "--digest")
        self.assertFalse(self.cli(*revoke, "absent", code=1)["ok"])
        listed = self.cli("rules", "list")
        self.assertEqual([row["hidden"] for row in listed["rules"]], [False, True])
        result = self.cli(*revoke, listed["digest"])
        self.assertEqual((result["effective"], result["digest"]), ("global", self.cli("rules", "list")["digest"]))

    def test_sr_i_11_no_command_creates_or_widens_a_rule(self):
        for args in (("rules", "create"), ("rules", "move"), ("rules", "set"), ("create",), ()):
            self.run_cmd(sys.executable, "-B", ROOT / "scripts/t3-standing.py", *args, code=2)

    def test_authorize_arguments_are_closed(self):
        script = ROOT / "scripts/t3-standing.py"
        path = self.tmp / "dossier.json"
        path.write_text(json.dumps(self.dossier("cr-4r-known-risk", cr_command("accept-risk", reason=" a\nb "))))
        base = (sys.executable, "-B", script, "authorize", "--file", path)
        cr = ("--path", "cr", "--command", "accept-risk", "--fingerprint", FP)
        for args in (("--path", "ungrouped"), ("--path", "ungrouped", "--dedupe-key", ""), cr,
                     ("--path", "ungrouped", "--dedupe-key", "k", "--branch", "b"),
                     (*cr, "--inspect", "--group", "g"), ("--path", "ungrouped", "--dedupe-key", "k", "--inspect")):
            with self.subTest(args):
                self.run_cmd(*base, *args, code=2)
        shown = json.loads(self.run_cmd(*base, *cr, "--inspect"))
        self.assertEqual((shown["action"]["reason"], shown["actionDigest"]),
                         ("a b", dossier.action_digest(self.parsed("cr-4r-known-risk", cr_command(
                             "accept-risk", reason="a b")).action)))
        self.assertFalse(self.base.exists())


if __name__ == "__main__":
    unittest.main()
