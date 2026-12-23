"""Standing rules in Project Groups: worker facts, submit, permit and permit storage (SR-I-n in the test names)."""
from copy import deepcopy
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import standing_group_support as support
from test_standing_authority import SHA, OwnerCase, group_command
from test_standing_store import ROOT

from communication import cards, continuation, group_commands, group_store, groups
from communication import store as flow_store
from communication.contracts import digest, validate
from standing import authority, context, dossier, group_engine, location, store, worker_facts

FLOW = ROOT / "scripts/t3-flow.py"
MAIN, TASK, REQUEST = "refs/heads/main", "T1", "req-1"
FACTS = {"decisionCategory": "product-fork", "decisionEffects": [], "optionActions": ["other", "other"]}
PLAN_FACTS = {"decisionCategory": "planning-only-approval", "decisionEffects": [],
              "optionActions": ["approve-plan", "other"]}


class GroupCase(OwnerCase):
    """One group with one task whose worker has paused, written through the real receipt writers."""

    def setUp(self):
        super().setUp()
        self.gid = self.group()
        with group_store.group_transaction(self.repo, MAIN) as group:
            group["tasks"] = {TASK: {"taskId": TASK, "transportMode": "local-v2", "status": "running"}}
            self.scope = group["groupScopeId"]
        with self.flow() as flow:
            flow.update(version=2, task=TASK, coordinator=self.scope, groupId=self.gid, groupScopeId=self.scope,
                        writerRole="dispatcher", thread="W1", run="R1", history=[],
                        command={"request": REQUEST, "stage": 1, "channel": "message"})
        self.dispatcher, self.epoch = "disp-1", 1

    def flow(self, **kwargs):
        return flow_store.transaction(self.repo, self.scope, TASK, **kwargs)

    def event(self, **fields):
        return {"v": 1, "task": TASK, "request": REQUEST, "stage": 1, "head": SHA, "evidenceRef": "incident",
                "event": "decision.required", "summary": "Pick one", "options": ["CSV", "JSON"],
                "recommendation": "CSV", **fields}

    def publish(self, facts=FACTS, key=None, **fields):
        with self.flow(write=False) as flow:
            common = dict(group_id=self.gid, group_scope_id=self.scope, task_id=TASK, request_id=REQUEST,
                          worker_thread="W1", event=self.event(**fields), record=flow, standing_facts=facts)
            if key:
                return continuation.publish_human_direct_event(self.repo, op_key=key, **common)
            return continuation.publish_normal_result(self.repo, **common)

    def pause(self, facts=FACTS, kind="product-decision", **fields):
        """The state after the Dispatcher consumed the worker's result and notified the coordinator."""
        sent = self.publish(facts, **fields)
        with self.flow() as flow:
            flow.update(event="decision.required", receivedHead=SHA, pauseKind=kind, receipt="token",
                        sidecarReceiptId=sent["receiptId"], receiptPayloadDigest=sent["payloadDigest"])
            if kind == "plan-approval":
                flow["planGuard"] = "guard-1"
        group_commands.notify(self.repo, {
            "version": 1, "groupId": self.gid, "notificationId": "n1", "kind": "decision.required", "terminal": False,
            "epoch": 1, "taskId": TASK, "decisionId": "d1", "originKind": "worker-pause", "pauseKind": kind,
            "originReceiptId": sent["receiptId"], "summary": "Pick one", "options": ["CSV", "JSON"],
            "recommendation": "CSV"}, dispatcher_thread="disp-1")
        self.receipt_file = Path(sent["path"])
        return sent

    def pause_plan(self):
        return self.pause(PLAN_FACTS, "plan-approval")

    def decision(self, category="product-fork", op="task.resolve", cid="c1", payload=None, command=None, **fields):
        action = group_command(op, groupId=self.gid, commandId=cid, **(command or {}))
        return self.parsed(category, {**action, "payload": payload}, **fields)

    def submit(self, value=None, **kwargs):
        value = value or self.decision(**kwargs)
        return group_commands.submit_decision(self.repo, value)["command"]

    def claim(self, cid="c1"):
        group_commands.claim(self.repo, group_id=self.gid, dispatcher_thread=self.dispatcher, epoch=self.epoch,
                             command_id=cid)

    def admit(self, value=None, cid="c1", **kwargs):
        self.submit(value, cid=cid, **kwargs)
        self.claim(cid)

    def permit(self, cid="c1", **kwargs):
        return group_commands.permit(self.repo, group_id=self.gid, command_id=cid, dispatcher_thread=self.dispatcher,
                                     epoch=self.epoch, **kwargs)

    def rejected(self, cid="c1"):
        result = self.permit(cid)
        self.assertEqual((result["permitted"], result["status"]), (False, "rejected"), result)
        entry = self.entry(cid)
        self.assertEqual((entry["status"], entry.get("standingPermit")), ("rejected", None))
        self.assertEqual(entry["rejectedReason"], result["reason"])

    def entry(self, cid="c1"):
        return self.record()["commands"][cid]

    def record(self):
        return groups.find_group(self.repo, group_id=self.gid)

    def change_decision(self, **fields):
        with group_store.group_transaction(self.repo, MAIN) as group:
            group["decisions"]["d1"].update(fields)

    def edit_receipt(self, change, path=None):
        path = path or self.receipt_file
        saved = path.read_bytes()
        data = json.loads(saved)
        change(data)
        path.write_text(json.dumps(data))
        return saved

    def snapshot(self):
        roots = (self.base, self.repo / ".git" / group_store.GROUPS_DIR_NAME)
        return {str(p): p.read_bytes() for root in roots for p in root.rglob("*")
                if p.is_file() and p.suffix != ".lock"}

    def refused_submit(self, value=None, exc=ValueError, **kwargs):
        before = self.snapshot()
        with self.assertRaises(exc):
            self.submit(value, **kwargs)
        self.assertEqual(self.snapshot(), before)


class WorkerFactsTest(GroupCase):
    def test_facts_are_closed_and_complete(self):
        good = {"event": "decision.required", "options": ["a", "b"], **FACTS}
        incident = dict(good)
        self.assertEqual(worker_facts.take_facts(incident), FACTS)
        self.assertEqual(set(incident), {"event", "options"})
        self.assertIsNone(worker_facts.take_facts({"event": "blocked", "summary": "x"}))
        bad = [{"decisionCategory": value} for value in ("custom", "Product-Fork", "", None, ["product-fork"])]
        bad += [{"decisionEffects": value} for value in (None, "pr-merge", ["other"], ["pr-merge", "pr-merge"], [[]])]
        bad += [{"optionActions": value} for value in (
            None, [], ["other"], ["other"] * 3, ["other", "merge"], ["other", {}])]
        bad += [{"event": "blocked"}, {"options": None}]
        for changes in bad:
            with self.subTest(changes), self.assertRaises(ValueError):
                worker_facts.take_facts({**good, **changes})
        for missing in FACTS:
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                worker_facts.take_facts({k: v for k, v in good.items() if k != missing})
        # An ineligible category or a listed effect is still a truthful statement. It only rules out a standing rule.
        for changes in ({"decisionCategory": "uncertain-risk"}, {"decisionEffects": ["destructive"]}):
            worker_facts.take_facts({**good, **changes})

    def test_sr_i_2_replay_compares_the_facts_in_both_writers(self):
        for n, stored in enumerate((FACTS, None)):
            for key in (None, "op-1"):
                for path in group_store.receipts_dir(self.repo).glob("*.json"):
                    path.unlink()
                first = self.publish(stored, key)
                self.assertEqual("standingFacts" in first["record"], stored is not None)
                self.assertNotIn("decisionCategory", first["event"])
                self.assertEqual(first["payloadDigest"], digest(self.event()))
                before = self.snapshot()
                others = [{**FACTS, "decisionEffects": ["destructive"]}, None if stored else FACTS]
                for other in others:
                    with self.subTest(stored=n, key=key, other=other), self.assertRaisesRegex(ValueError, "conflict"):
                        self.publish(other, key)
                self.assertEqual(self.snapshot(), before)
                self.assertTrue(self.publish(stored, key)["replayed"])

    def load(self):
        with self.flow(write=False) as flow:
            return worker_facts.load_decision_facts(self.repo, flow, self.record()["decisions"]["d1"])

    def test_sr_i_2_the_reader_needs_the_tasks_current_receipt(self):
        self.pause()
        facts = self.load()
        self.assertEqual((facts.category, facts.effects, facts.selected, facts.action, facts.pause_kind),
                         ("product-fork", [], "CSV", "other", "product-decision"))
        original = self.record()["decisions"]["d1"]
        for changes in ({"originKind": "dispatcher-gate"}, {"originKind": None}, {"originReceiptId": None},
                        {"originReceiptId": "token"}, {"originReceiptId": "result-missing"},
                        {"pauseKind": None}, {"pauseKind": "plan-approval"}, {"recommendation": "JSON"},
                        {"options": ["JSON", "CSV"]}, {"options": ["CSV"]}):
            self.change_decision(**changes)
            with self.subTest(changes), self.assertRaises(dossier.Refused):
                self.load()
            self.change_decision(**{key: original[key] for key in changes})
        self.load()
        with self.flow() as flow:
            saved = dict(flow)
        for changes in ({"sidecarReceiptId": "result-newer"}, {"pauseKind": None}, {"receiptPayloadDigest": "0" * 64},
                        {"rejectedReceipts": [{"receiptId": original["originReceiptId"]}]}):
            with self.flow() as flow:
                flow.update(changes)
            with self.subTest(changes), self.assertRaises(dossier.Refused):
                self.load()
            with self.flow() as flow:
                flow.clear()
                flow.update(saved)
        self.load()

    def test_sr_i_2_the_reader_refuses_a_damaged_or_incomplete_receipt(self):
        self.pause()

        def event(field, value):
            return lambda data: data["event"].__setitem__(field, value)

        def fact(field, value):
            return lambda data: data["standingFacts"].__setitem__(field, value)
        for name, change in {
                "no facts": lambda data: data.pop("standingFacts"), "null facts": lambda data: data.update(standingFacts=None),
                "partial facts": lambda data: data["standingFacts"].pop("optionActions"),
                "extra fact": fact("note", "x"), "wrong length": fact("optionActions", ["other"]),
                "other task": lambda data: data.update(taskId="T2"), "other group": lambda data: data.update(groupId="g2"),
                "other id": lambda data: data.update(receiptId="result-x"), "event task": event("task", "T2"),
                "event text": event("summary", "Changed"),
        }.items():
            saved = self.edit_receipt(change)
            with self.subTest(name), self.assertRaises(dossier.Refused):
                self.load()
            self.receipt_file.write_bytes(saved)
        self.load()

    def test_a_receipt_that_is_no_decision_refuses(self):
        self.pause()
        blocked = {k: v for k, v in self.event(event="blocked").items() if k not in ("options", "recommendation")}
        self.edit_receipt(lambda data: data.update(event=blocked, payloadDigest=digest(blocked)))
        with self.flow() as flow:
            flow["receiptPayloadDigest"] = digest(blocked)
        with self.assertRaises(dossier.Refused):
            self.load()

    def test_sr_i_2_ambiguous_recommendation_has_no_selected_option(self):
        for options, chosen in ((["CSV", "CSV"], "CSV"), (["CSV", "JSON"], "XML")):
            self.assertIsNone(worker_facts.selected_index(options, chosen))
        self.assertEqual(worker_facts.selected_index(["CSV", "JSON"], "JSON"), 1)

    def test_sr_i_2_any_disagreeing_or_unreadable_receipt_refuses(self):
        self.pause()
        self.publish(FACTS, "same")
        self.load()
        # The same facts for another event say nothing about this pause.
        self.publish(None, "unrelated", summary="Another question")
        self.load()
        for facts in (None, {**FACTS, "decisionCategory": "p0-defect"}):
            path = Path(self.publish(facts, "other")["path"])
            with self.subTest(facts=facts), self.assertRaises(dossier.Refused):
                self.load()
            path.unlink()
        # One name sorts before the origin and one after it, so an early stop cannot hide the damage.
        direct = Path(self.publish(FACTS, "other")["path"])
        names = (direct.stem[:-16] + "0" * 16, self.receipt_file.stem.replace(REQUEST, "zzz"))
        for source, stem in zip((direct, self.receipt_file), names):
            path = source.with_name(stem + ".json")
            for name, damage in {
                    "corrupt": lambda path: path.write_text("{"), "mode": lambda path: path.chmod(0o644),
                    "symlink": lambda path: (path.unlink(), path.symlink_to(self.receipt_file)),
                    "directory": lambda path: (path.unlink(), path.mkdir())}.items():
                path.write_bytes(source.read_bytes().replace(source.stem.encode(), stem.encode()))
                path.chmod(0o600)
                self.load()
                damage(path)
                with self.subTest(name, stem=stem), self.assertRaises(dossier.Refused):
                    self.load()
                path.rmdir() if name == "directory" else path.unlink()
        self.load()

    def test_worker_instructions_reach_new_grouped_dispatches_only(self):
        command = {"channel": "message", "request": "r", "task": "t", "op": "decision.resolved", "tier": "standard"}
        shown = cards.receipt(command, group_id="g", render_version=3, standing_facts=True)
        for word in (*FACTS, "approve-plan", "human-credential", "all three or none"):
            self.assertIn(word, shown)
        self.assertEqual([name for name in worker_facts.EFFECTS if name not in shown], [])
        for version in (1, 2, 3):
            self.assertNotIn("decisionCategory", cards.receipt(command, group_id="g", render_version=version))
            self.assertEqual("decisionCategory" in cards.receipt(command, group_id="g", render_version=version,
                                                                 standing_facts=True), version == 3)
        self.assertNotIn("decisionCategory", cards.receipt(command, standing_facts=True))


class DispatchTextTest(support.GroupFixture):
    def test_retry_repeats_the_text_that_was_sent(self):
        """A version 3 dispatch prepared by released code has no facts sentence; its retry must not gain one."""
        self.launch()

        def unbind(**changes):
            with flow_store.transaction(self.repo, self.scope, support.TASK) as flow:
                flow.pop("run", None)
                flow.update(changes)
                return dict(flow)

        def retry():
            return json.loads(self._flow(
                self.repo, "prepare", "--coordinator", self.scope, "--task", support.TASK, "--project", "proj-1",
                "--stage", "1", "--tier", "ui-light", "--launch", self.tmp / "launch-task-1.json", "--batch",
                "b-task-1-1", "--retry", self.request, "--group", self.gid, "--dispatcher-thread", "D1", "--epoch",
                "1").stdout)
        record = unbind()
        self.assertEqual((record["dispatchRenderVersion"], record["standingFactsCard"]), (3, True))
        sent = retry()
        self.assertEqual(digest(sent), record["payload"])
        self.assertIn(cards.STANDING_FACTS, sent["message"])
        released = {**sent, "message": sent["message"].replace(cards.STANDING_FACTS, "")}
        unbind(standingFactsCard=None, payload=digest(released))
        self.assertEqual(retry(), released)


class SubmitTest(GroupCase):
    def test_sr_i_2_the_dossier_is_the_only_source(self):
        self.pause()
        raw = self.decision().action["command"]
        validate("group-command", raw)
        with self.assertRaisesRegex(ValueError, "--decision"):
            group_commands.submit(self.repo, raw)
        with self.assertRaises(ValueError):
            group_commands.submit(self.repo, {**raw, "choice": "JSON"}, dossier=self.decision())
        with self.assertRaises(ValueError):
            group_commands.submit(self.repo, raw, payload={"x": 1}, dossier=self.decision())
        with self.assertRaises(ValueError):
            group_commands.submit(self.repo, {**raw, "authSource": "user-confirmed"}, dossier=self.decision())
        self.assertFalse(self.record().get("commands"))
        entry = self.submit()
        self.assertEqual((entry["authSource"], entry["authBasis"], entry["permitCommittedAt"]),
                         ("autonomous-policy", "standing-rule", None))
        frozen = group_store.load_frozen_command(self.repo, self.gid, "c1")
        self.assertEqual(set(frozen), {"command", "payload", "decision"})
        self.assertEqual(entry["digest"], digest(frozen))
        self.assertTrue(group_commands.submit_decision(self.repo, self.decision())["idempotent"])
        self.refused_submit(rationale="Another reason")

    def test_other_commands_keep_their_envelope_and_entry(self):
        command = {**group_command("task.steer", groupId=self.gid)["command"], "authSource": "user-confirmed"}
        entry = group_commands.submit(self.repo, command)["command"]
        self.assertEqual(entry["digest"], digest({"command": command, "payload": None}))
        self.assertNotIn("authBasis", entry)
        with self.assertRaises(ValueError):
            self.permit()

    def test_contract_closes_the_standing_form(self):
        for op in ("task.launch", "task.steer", "task.settle", "pr.merge", "dispatcher.refresh", "reconcile.confirm"):
            with self.subTest(op), self.assertRaisesRegex(ValueError, "never authorizes"):
                validate("group-command", group_command(op)["command"])
        good = group_command("task.resolve")["command"]
        for extra in ({"autonomousSessionId": "s"}, {"decisionAuditId": "AD-001"}):
            with self.subTest(extra), self.assertRaises(ValueError):
                validate("group-command", {**good, **extra})
        plan = group_command("plan.approve")["command"]
        plan.pop("decisionId")
        with self.assertRaises(ValueError):
            validate("group-command", plan)
        validate("group-command", {**plan, "authSource": "user-confirmed"})

    def test_sr_i_8_no_other_operation_is_admitted(self):
        for op in ("pr.merge", "task.launch", "task.steer", "task.settle", "dispatcher.refresh", "reconcile.confirm"):
            for category in ("pr-auto-merge", "pr-merge-blocked-or-unlisted-target", "product-fork"):
                with self.subTest(op=op, category=category):
                    self.refused_submit(category=category, op=op)

    def test_sr_i_2_every_stored_field_must_match(self):
        self.pause()
        original = self.record()["decisions"]["d1"]
        for changes in ({"status": "resolved"}, {"taskId": "T2"}, {"taskId": None}, {"pauseKind": "plan-approval"},
                        {"options": ["JSON", "CSV"]}, {"recommendation": "JSON"}, {"originReceiptId": None}):
            self.change_decision(**changes)
            with self.subTest(changes):
                self.refused_submit()
            self.change_decision(**{key: original[key] for key in changes})
        labels = [{"label": name, "action": {"kind": "choice", "outcome": "x"}} for name in ("JSON", "CSV")]
        action = self.decision().action
        for name, options in {"order": [labels[0], {"label": "CSV", "action": action}],
                              "missing": [{"label": "CSV", "action": action}]}.items():
            with self.subTest(name):
                self.refused_submit(self.decision(availableOptions=options))
        for command in ({"choice": "JSON"}, {"choice": "CSV "}, {"decisionId": "d2"}, {"taskId": "T2"},
                        {"originReceiptId": "result-x"}):
            with self.subTest(command):
                self.refused_submit(command=command)
        self.refused_submit(category="p0-defect")
        self.submit()

    def test_sr_i_2_worker_effects_and_option_actions_decide(self):
        self.pause()
        for field, value in (("decisionEffects", ["pr-merge"]), ("optionActions", ["approve-plan", "other"]),
                             ("decisionCategory", "uncertain-risk"), ("decisionCategory", "p0-defect")):
            saved = self.edit_receipt(lambda data: data["standingFacts"].__setitem__(field, value))
            with self.subTest(field=field, value=value):
                self.refused_submit()
            self.receipt_file.write_bytes(saved)
        self.submit()

    def test_sr_i_2_plan_approval_needs_a_plan_pause(self):
        self.pause_plan()
        plan = dict(category="planning-only-approval", op="plan.approve")
        self.refused_submit(category="planning-only-approval")
        self.refused_submit(op="plan.approve")
        saved = self.edit_receipt(lambda data: data["standingFacts"].update(optionActions=["other", "other"]))
        self.refused_submit(**plan)
        self.receipt_file.write_bytes(saved)
        for command in ({"expectedHeadSha": "b" * 40}, {"expectedPlanGuard": "guard-2"}):
            with self.subTest(command):
                self.refused_submit(command=command, **plan)
        self.submit(command={"expectedPlanGuard": "guard-1"}, **plan)

    def test_a_task_without_a_local_flow_record_stays_manual(self):
        self.pause()
        with group_store.group_transaction(self.repo, MAIN) as group:
            group["tasks"][TASK]["transportMode"] = "remote-legacy"
        self.refused_submit()

    def test_sr_i_2_submit_holds_the_task_until_the_group_commits(self):
        self.pause()
        real, seen = group_store.atomic_write_json, []

        def write(path, data):
            if path == group_store.group_path(self.repo, MAIN):
                seen.append(self.task_locked())
            real(path, data)
        with mock.patch.object(group_store, "atomic_write_json", write):
            self.submit()
        self.assertEqual(seen, [True])
        self.assertFalse(self.task_locked())

    def task_locked(self):
        path = self.ctx.common_dir / "t3-flow-v1" / (digest([self.scope, TASK]) + ".lock")
        with path.open("rb") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return False
            except BlockingIOError:
                return True

    def test_command_line_forms(self):
        self.pause()
        path = self.tmp / "dossier.json"
        path.write_text(json.dumps(self.decision().data))
        flow = (sys.executable, "-B", FLOW, "group", "submit")
        for args, code in ((("--file", path, "--decision", path), 2), ((), 2), (("--payload", path), 2),
                           (("--decision", path, "--payload", path), 1), (("--file", path), 1)):
            with self.subTest(args):
                self.run_cmd(*flow, *args, code=code)
        self.assertFalse(self.record().get("commands"))
        shown = json.loads(self.run_cmd(*flow, "--decision", path, "--no-send"))
        self.assertTrue(shown["submitted"])
        self.assertIn("delivery", shown)
        path.write_text(json.dumps({**self.decision(cid="c2").data, "effects": ["pr-merge"]}))
        proc = subprocess.run([str(item) for item in (*flow, "--decision", path)], cwd=self.repo, capture_output=True,
                              text=True)
        self.assertEqual((proc.returncode, proc.stderr.strip()),
                         (1, "t3-flow: a decision with a listed effect always needs the user"))


class PermitTest(GroupCase):
    def test_a7_permit_and_recovery_return_the_same_facts(self):
        self.rule()
        self.pause()
        self.admit()
        first = self.permit()
        entry = self.entry()
        permit = entry["standingPermit"]
        self.assertEqual(set(permit), {"committedAt", "epoch", "auditId", "ruleId", "ruleScope", "ruleRevision"})
        self.assertEqual((entry["status"], entry["permitCommittedAt"], entry.get("permitEpoch")),
                         ("permit_committed", None, None))
        self.assertEqual(first, {"permitted": True, "idempotent": False, "status": "permit_committed",
                                 "commandId": "c1", "permitEpoch": 1, "auditId": permit["auditId"],
                                 "ruleScope": "project", "category": "product-fork"})
        receipt = store.read_receipt(self.ctx, first["auditId"])
        self.assertEqual(receipt["identity"], {"groupId": self.gid, "targetRef": MAIN, "commandId": "c1",
                                               "commandDigest": entry["digest"]})
        self.assertEqual(receipt["riskLevel"], "medium")
        before = self.snapshot()
        self.assertEqual(self.permit(), {**first, "idempotent": True})
        self.assertEqual(self.snapshot(), before)

    def test_sr_i_5_recovery_opens_no_slot_store_or_task(self):
        self.rule()
        self.pause()
        self.admit()
        first = self.permit()
        self.rotate()
        with self.assertRaisesRegex(ValueError, "epoch"):
            self.permit()
        self.claim()
        self.assertEqual(self.entry()["standingPermit"]["epoch"], 2)
        broken = mock.Mock(side_effect=AssertionError("opened"))
        with mock.patch.object(context, "resolve", broken), mock.patch.object(context, "session_slot_lock", broken), \
                mock.patch.object(authority, "release_guard", broken), \
                mock.patch.object(location, "open_directory", broken), \
                mock.patch.object(flow_store, "transaction", broken):
            again = self.permit()
        self.assertEqual(again, {**first, "idempotent": True, "permitEpoch": 2})

    def rotate(self):
        groups.bind_dispatcher(self.repo, group_id=self.gid, dispatcher_thread="disp-2", rotate=True,
                               old_dispatcher_dead_evidence="exited")
        self.dispatcher, self.epoch = "disp-2", 2

    def test_sr_i_6_only_a_verified_inactive_session_lets_a_rule_decide(self):
        self.rule()
        self.pause()
        slot, _lock = group_store.autonomous_group_paths(self.repo, self.gid, MAIN)
        for n, content in enumerate(('{"schemaVersion":1,"enabled":true}', "{", '{"schemaVersion":2,"enabled":false}',
                                     '{"schemaVersion":1,"enabled":false}')):
            cid = f"active-{n}"
            self.admit(cid=cid)
            slot.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            slot.write_text(content)
            slot.chmod(0o600)
            with self.subTest(content):
                self.rejected(cid)
        slot.write_text(self.disabled_session(slot.stem, groupId=self.gid, targetRef=MAIN))
        self.assertEqual(self.receipts(), [])
        self.admit(cid="inactive")
        self.assertTrue(self.permit("inactive")["permitted"])

    def test_a8_missing_or_revoked_rule_rejects_and_a_retry_repeats_the_answer(self):
        self.pause()
        self.admit()
        self.rejected()
        self.rejected()
        self.rule()
        store.revoke_rule(self.ctx, "product-fork", "project", store.read_rules(self.ctx).digest)
        self.admit(cid="c2")
        self.rejected("c2")
        self.assertEqual(self.receipts(), [])

    def test_sr_i_2_permit_repeats_every_submit_check(self):
        self.rule()
        self.pause()
        self.admit(cid="receipt")
        saved = self.edit_receipt(lambda data: data["standingFacts"].update(decisionEffects=["destructive"]))
        self.rejected("receipt")
        self.receipt_file.write_bytes(saved)
        original = self.record()["decisions"]["d1"]
        for n, changes in enumerate(({"status": "resolved"}, {"pauseKind": "plan-approval"}, {"taskId": "T2"},
                                     {"options": ["CSV", "XML"]}, {"recommendation": "JSON"},
                                     {"originReceiptId": "result-x"}, {"originKind": "dispatcher-gate"})):
            self.admit(cid=f"c{n}")
            self.change_decision(**changes)
            with self.subTest(changes):
                self.rejected(f"c{n}")
            self.change_decision(**{key: original[key] for key in changes})
        self.assertEqual(self.receipts(), [])
        self.admit(cid="good")
        self.assertTrue(self.permit("good")["permitted"])

    def test_undecided_failures_leave_the_command_claimed(self):
        self.rule()
        self.pause()
        self.admit()
        rules = self.base / "standing/rules.json"
        saved = rules.read_bytes()

        def error():
            before = self.record()
            with self.assertRaises((ValueError, OSError)) as caught:
                self.permit()
            self.assertNotIsInstance(caught.exception, dossier.Refused)
            self.assertEqual(self.record(), before)
        rules.write_text("{")
        error()
        rules.write_bytes(saved)
        with mock.patch.object(location, "LOCK_TIMEOUT", 0.1), store.rules_lock(self.ctx):
            with mock.patch.object(group_store._LOCK_STATE, "stack", []):
                error()
        with mock.patch.object(location.Directory, "sync_to_root", side_effect=OSError("disk")):
            error()
        with mock.patch.object(authority, "evaluate_risk", side_effect=FileNotFoundError("bash")):
            error()
        with self.assertRaisesRegex(ValueError, "--session"):
            self.permit(session_id="auto-1")
        self.assertEqual(self.entry()["status"], "claimed")
        self.assertTrue(self.permit()["permitted"])

    def test_a_command_must_be_claimed(self):
        self.rule()
        self.pause()
        self.submit()
        with self.assertRaisesRegex(ValueError, "claimed"):
            self.permit()
        self.assertEqual((self.entry()["status"], self.receipts()), ("queued", []))

    def test_low_risk_uses_the_evaluators_answer_from_before_the_locks(self):
        self.rule("low-risk-tech-confirm")
        self.pause({**FACTS, "decisionCategory": "low-risk-tech-confirm"})

        def evaluate(value):
            self.assertEqual(group_store._lock_stack(), [])
            return level
        with mock.patch.object(authority, "evaluate_risk", evaluate):
            for level in ("medium", "high"):
                self.admit(cid=level, category="low-risk-tech-confirm")
                self.rejected(level)
            level = "low"
            self.admit(cid=level, category="low-risk-tech-confirm")
            self.assertTrue(self.permit(level)["permitted"])

    def test_facts_that_the_evaluator_refuses_reject_every_category(self):
        self.rule()
        self.pause()
        self.admit()
        with mock.patch.object(authority, "evaluate_risk", side_effect=dossier.Refused("bad facts")):
            self.rejected()
        self.assertEqual(self.receipts(), [])

    def test_stage_advance_and_plan_approval(self):
        self.rule("stage-advance-1-to-2", "global")
        self.admit(category="stage-advance-1-to-2", op="stage.advance", cid="stage")
        self.assertEqual(self.permit("stage")["ruleScope"], "global")
        self.refused_submit(category="stage-advance-1-to-2", op="stage.advance", cid="s3", command={"stage": 3})
        self.rule("planning-only-approval")
        self.pause_plan()
        self.admit(category="planning-only-approval", op="plan.approve", cid="plan")
        self.assertEqual(self.permit("plan")["category"], "planning-only-approval")

    def test_sr_i_8_a_forged_merge_is_rejected_and_never_passes_the_gate(self):
        self.rule()
        self.pause()
        self.admit()
        value = self.decision("pr-merge-blocked-or-unlisted-target", "pr.merge", "merge")
        envelope = {**{k: value.action[k] for k in ("command", "payload")}, "decision": value.data}
        group_store.publish_immutable_json(group_store.command_file_path(self.repo, self.gid, "merge"), envelope)
        with group_store.group_transaction(self.repo, MAIN) as group:
            group["commands"]["merge"] = {**group["commands"]["c1"], "commandId": "merge", "op": "pr.merge",
                                          "expectedHeadSha": SHA, "digest": digest(envelope)}
        self.rejected("merge")
        with group_store.group_transaction(self.repo, MAIN) as group:
            group["commands"]["merge"].update(status="permit_committed", standingPermit={
                "committedAt": "now", "epoch": 1, "auditId": "SA-" + "0" * 32})
        with self.assertRaises(ValueError):
            self.permit("merge")
        gate = group_commands.verify_merge_gate(self.repo, group_id=self.gid, command_id="merge", pr_observation={},
                                                dispatcher_thread="disp-1", epoch=1)
        self.assertEqual(gate["reasons"], ["autonomous_permit_not_committed"])

    def test_sr_i_2_a_tampered_envelope_never_runs(self):
        self.rule()
        self.pause()
        value = self.decision()
        good = {**{k: value.action[k] for k in ("command", "payload")}, "decision": value.data}
        for name, change in {"command": {"command": {**good["command"], "choice": "JSON"}},
                             "payload": {"payload": {"x": True}}, "no dossier": {"decision": None}}.items():
            with self.subTest(name), self.assertRaises(ValueError):
                group_engine.checked_dossier({**deepcopy(good), **change})
        group_engine.checked_dossier(good)
        self.admit()
        path = group_store.command_file_path(self.repo, self.gid, "c1")
        path.write_text(json.dumps({**good, "command": {**good["command"], "choice": "JSON"}}))
        with self.assertRaisesRegex(ValueError, "digest"):
            self.permit()


class PermitFormTest(unittest.TestCase):
    STANDING = {"authSource": "autonomous-policy", "authBasis": "standing-rule",
                "standingPermit": {"committedAt": "now", "epoch": 1}}
    SESSION = {"authSource": "autonomous-policy", "permitCommittedAt": "now", "permitEpoch": 1}

    def test_a10_one_helper_reads_both_forms(self):
        for good in (self.STANDING, self.SESSION):
            self.assertTrue(group_store.permit_is_current(good, 1))
            self.assertFalse(group_store.permit_is_current(good, 2))
        for bad in ({}, {**self.STANDING, "standingPermit": None}, {**self.SESSION, "permitCommittedAt": None},
                    {**self.STANDING, "standingPermit": {"epoch": 1}},
                    # Each form counts only for its own kind of command.
                    {**self.SESSION, "authBasis": "standing-rule"},
                    {k: v for k, v in self.STANDING.items() if k != "authBasis"}):
            self.assertFalse(group_store.permit_is_current(bad, 1), bad)

    def test_a10_transfer_moves_a_permit_and_never_mints_one(self):
        for form in (self.STANDING, self.SESSION):
            command = deepcopy(form)
            group_store.transfer_permit(command, 3)
            self.assertTrue(group_store.permit_is_current(command, 3))
            group_store.transfer_permit(command, 2)
            self.assertTrue(group_store.permit_is_current(command, 3))
        for command in ({"authBasis": "standing-rule"}, {"authSource": "autonomous-policy", "permitCommittedAt": None}):
            before = deepcopy(command)
            group_store.transfer_permit(command, 2)
            self.assertEqual(command, before)


class ExecutionTest(GroupCase):
    def test_sr_i_4_only_a_current_permit_authorizes_execution(self):
        self.rule()
        self.pause()
        self.admit()

        def authorize():
            return group_store.authorize_command(self.repo, self.record(), self.gid, "c1", allowed_ops=("task.resolve",),
                                                 dispatcher_thread="disp-1", epoch=1, expected_task=TASK)
        with self.assertRaisesRegex(ValueError, "committed permit"):
            authorize()
        with self.assertRaisesRegex(ValueError, "committed permit"):
            group_commands.complete(self.repo, group_id=self.gid, command_id="c1", dispatcher_thread="disp-1", epoch=1)
        self.permit()
        _command, frozen = authorize()
        self.assertEqual(frozen["command"]["choice"], "CSV")
        group_commands.complete(self.repo, group_id=self.gid, command_id="c1", dispatcher_thread="disp-1", epoch=1)
        self.assertEqual(self.record()["decisions"]["d1"]["status"], "resolved")
        with self.assertRaises(ValueError):
            self.permit()


if __name__ == "__main__":
    unittest.main()
