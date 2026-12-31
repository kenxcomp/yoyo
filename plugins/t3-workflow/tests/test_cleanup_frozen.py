"""Existing contracts that the cleanup targets must not change. They pass before and after that change."""
import json
import os
import unittest

from retirement_support import LEAD, LEDGER, RetirementFixture, WORKER
from home_isolation import isolate_home
from communication.contracts import digest
from policy import preferences
from retirement import gitfacts

PROJECT = "a" * 64
KEYS = {"project": PROJECT, "thread": "b" * 64, "task": "c" * 64}
OLD = {"v": 1, "metrics": True, "global_layer": {"tier": "deep", "wipCap": 2}, "project": {PROJECT: {"shadow": True}},
       "thread": {}, "task": {}}
PROFILE = {"worktree": True, "localBranch": False, "remoteBranch": False, "dontAskAgain": True}


class FrozenPreferences(unittest.TestCase):
    def setUp(self):
        self.path = isolate_home(self) / ".config/t3-workflow/strategy.json"
        self.path.parent.mkdir(parents=True)

    def store(self, data):
        self.path.write_text(json.dumps(data))
        return data

    def test_revisions_of_strategy_and_wip(self):
        for data in (OLD, {**OLD, "global_layer": {**OLD["global_layer"], "taskCleanup": PROFILE, "later": [1]}}):
            with self.subTest(data=data):
                self.store(data)
                self.assertEqual(preferences.read_preferences(KEYS)["revision"], digest([KEYS, data]))
                self.assertEqual(preferences.read_wip("global", PROJECT)["revision"], digest([PROJECT, data]))

    def test_cleanup_profiles_are_no_part_of_other_answers(self):
        self.store({**OLD, "global_layer": {**OLD["global_layer"], "taskCleanup": "broken"},
                    "project": {PROJECT: {"shadow": True, "coordinatorCleanup": {"worktree": 1}}}})
        found = preferences.read_preferences(KEYS)
        self.assertEqual(found["layers"], {"global": {"tier": "deep"}, "project": {"shadow": True}, "thread": {},
                                           "task": {}})
        self.assertEqual(found["effective"], {"tier": "deep", "shadow": True, "uiDesign": "dual-model",
                                              "uiDesignPrompt": ""})
        self.assertEqual(preferences.read_launch_preferences(KEYS)["effective"], found["effective"])
        self.assertTrue(preferences.metrics_enabled() or "T3_WORKFLOW_METRICS" in os.environ)
        self.assertEqual(preferences.read_wip_limits(), (2, {}))

    def test_other_writes_keep_unknown_fields(self):
        data = self.store({**OLD, "later": {"x": 1}, "global_layer": {**OLD["global_layer"], "taskCleanup": PROFILE}})
        revision = preferences.read_preferences(KEYS)["revision"]
        preferences.save_preferences(KEYS, revision=revision, scope="global", tier="direct")
        revision = preferences.read_wip("global", PROJECT)["revision"]
        preferences.save_wip("global", PROJECT, 5, revision)
        data["global_layer"].update(tier="direct", wipCap=5)
        self.assertEqual(json.loads(self.path.read_text()), data)


class FrozenRetirement(RetirementFixture):
    def ledger(self):
        return json.loads(next((self.repo / ".git" / LEDGER).glob("*.json")).read_text())

    def test_plan_digest_and_must_include_without_targets(self):
        gid = self.unit()
        path = self.member(gid)
        plan = self.approve()
        ledger = self.ledger()
        stored = ledger["plan"]
        self.assertEqual(set(stored), {"disclosed", "facts", "accepted", "retained", "open", "stays", "links"})
        self.assertEqual(plan["digest"], digest([
            1, LEAD, str((self.repo / ".git").resolve()), stored["facts"], sorted(stored["accepted"]), stored["open"],
            stored["retained"], []]))
        dry = plan["dryRun"]
        self.assertEqual(set(plan) - {"confirmed", "confirmationId"}, {
            "verdict", "reasons", "digest", "code", "blockers", "accepted", "mustInclude", "dryRun"})
        self.assertEqual(set(dry), {"threads", "actions", "stays", "notChecked"})
        self.assertEqual(plan["mustInclude"], list(dict.fromkeys([
            plan["code"], *(row["link"] or row["threadId"] for row in dry["threads"]),
            *(f"{number}. {row['step']} {row['subject']}" for number, row in enumerate(dry["actions"], 1)),
            *(row["subject"] for row in dry["stays"]), "idle_children"])))
        self.assertIn({"kind": "worktree", "subject": str(path), "reason": "a Worker keeps its own worktree"},
                      dry["stays"])
        self.assertIn({"kind": "branch", "subject": "feat/task", "reason": "a Worker keeps its task branch"},
                      dry["stays"])
        self.assertNotIn("reclaim-targets", [row["step"] for row in dry["actions"]])

    def test_input_digest_of_a_worker(self):
        self.unit()
        path = self.tree("task")
        head = self.git("rev-parse", "HEAD", at=path)
        expected = digest([head, [], None, []])
        self.assertEqual(self.retire("check-inputs", "--expect", expected, at=path),
                         {"unchanged": True, "digest": expected, "reason": None})
        self.assertEqual(gitfacts.input_digest(
            {"head": head, "changes": [], "ownership": None, "children": []}), expected)

    def test_settle_envelope_without_targets(self):
        gid = self.unit()
        path = self.member(gid)
        answer = self.submit(gid, "settle", "task.settle", payload={"worktreePath": str(path)}, workerThreadId=WORKER)
        frozen = json.loads((self.repo / f".git/t3-project-groups-v1/commands/{gid}-settle.json").read_text())
        self.assertEqual(set(frozen), {"command", "payload"})
        self.assertEqual(frozen["payload"], {"worktreePath": str(path)})
        self.assertEqual(self.record(gid)["commands"]["settle"]["digest"], digest(frozen))
        self.assertTrue(answer["submitted"])


if __name__ == "__main__":
    unittest.main()
