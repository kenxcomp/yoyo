"""Read-only projections, strict scans and public operating instructions."""
import json
import re

from observation_support import ROOT, inventory
from wip_support import CodingFixture, MarkedFixture, QUEUED


class Projection(CodingFixture):
    def test_board_and_inspect_show_the_same_state(self):
        self.fill()
        for name in ("first", "second"):
            self.request(name)
        first = self.queued(self.start("first"), 1)
        second = self.queued(self.start("second"), 2)
        with self.request_context("second"):
            board = self.flow("group", "board", "--group", self.group_id, "--page-size", 1, "--json")
            view = self.inspect()
            self.assertEqual(board["wip"]["ceilings"], view["ceilings"])
            full = {row["ticketId"]: row for row in view["tickets"]}
            for row in board["wip"]["tickets"]:
                self.assertEqual(row, full[row["ticketId"]])
            self.assertEqual(full[first["ticketId"]]["position"], 1)
            self.assertEqual(full[second["ticketId"]]["position"], 2)
            self.assertIn(dict(outcome=QUEUED, position=2, ticketId=second["ticketId"], reason=second["reason"]),
                          [item["scheduling"] for item in board["group"]["tasks"].values()
                           if item.get("scheduling")])
            encoded = json.dumps(board["wip"])
            self.assertNotIn(str(self.tmp), encoded, "scheduler view must omit absolute paths")
            self.assertNotIn("Measure delivery", encoded, "scheduler view must redact launch text")

    def test_readers_create_nothing(self):
        name = self.request("board")
        with self.request_context(name):
            before = (inventory(self.home), inventory(self.repo / ".git"))
            board = self.flow("group", "board", "--group", self.group_id, "--json")
            self.flow("group", "watchdog", "--json")
            projection = self.flow("wip", "inspect", "--json")
            self.assertEqual((inventory(self.home), inventory(self.repo / ".git")), before,
                             "board, watchdog and inspection must leave both inventories unchanged")
            self.assertEqual(projection.get("state"), "fresh", "inspect must report a fresh store without writing")
            self.assertEqual(board["wip"], projection)


class Documents(CodingFixture):
    def test_documents_name_the_limits_and_steps(self):
        for path in (
            "README.md", "README_CN.md", "references/policy.md", "references/communication.md",
            "references/cross-repo.md", "references/legacy-coordinator.md",
            "skills/t3-branch-dispatcher/SKILL.md", "skills/t3-branch-coordinator/SKILL.md",
            "../../docs/agent-architecture.md", "../../docs/execution-policy.md",
        ):
            with self.subTest(document=path):
                words = (ROOT / path).read_text(encoding="utf-8")
                self.assertTrue(re.search(r"(?i)wip.cap|queued_for_wip_slot|coding.{0,25}(?:cap|ceiling)|编码.{0,25}上限", words),
                                 f"{path} must describe or link to the coding cap")
                if path.endswith("legacy-coordinator.md"):
                    self.assertIn("T3_WIP_WAKE_V1", words)
                if path.endswith("t3-branch-coordinator/SKILL.md"):
                    self.assertIn("T3_WIP_ATTENTION_V1", words)
                if path.endswith("t3-branch-dispatcher/SKILL.md"):
                    for token in ("queued_for_wip_slot", "schedule_task", "T3_WIP_WAKE_V1", "wip observe"):
                        self.assertIn(token, words)

        for filename in ("README.md", "README_CN.md"):
            with self.subTest(default_and_scopes=filename):
                words = (ROOT / filename).read_text(encoding="utf-8")
                self.assertIn("t3-policy.py wip", words, "README must name the ceiling command")
                self.assertTrue(re.search(r"(?is)(?:default|默认|缺省).{0,120}(?:\b3\b|三)", words),
                                "README must name the default limit of three")
                self.assertTrue(re.search(r"(?i)global|全局|机器", words), "README must name the machine scope")
                self.assertTrue(re.search(r"(?i)project|项目", words), "README must name the project scope")
        for filename in ("policy.md", "communication.md"):
            with self.subTest(reference=filename):
                words = (ROOT / "references" / filename).read_text(encoding="utf-8")
                self.assertTrue(re.search(r"\]\([^)]*wip-cap\.md(?:#[^)]*)?\)", words),
                                "policy and protocol must link the cap reference")
        reference = "\n".join((ROOT / "references" / filename).read_text(encoding="utf-8")
                              for filename in ("cross-repo.md", "wip-cap.md"))
        skill = (ROOT / "skills/t3-branch-dispatcher/SKILL.md").read_text(encoding="utf-8")
        for name, words in (("references", reference), ("Dispatcher", skill)):
            with self.subTest(scope_limit=name):
                legacy = r"(?:undeclared|未声明|未申报).{0,120}remote-legacy"
                exempt = r"exempt|outside|not counted|not enforced|neither refused nor counted|不.{0,12}(?:计数|限制|执行)"
                self.assertTrue(re.search(rf"(?is)(?:{legacy}).{{0,180}}(?:{exempt})|(?:{exempt}).{{0,180}}(?:{legacy})", words),
                                "undeclared remote-legacy must be named as outside enforcement")
                self.assertTrue(re.search(r"(?is)(?:declared|声明).{0,150}crossRepo|crossRepo.{0,150}(?:declared|声明)", words),
                                "documentation must point to the declared crossRepo route")


class Preserved(MarkedFixture):
    def test_strict_scans_stay_clean(self):
        gid = self.source()
        launch = self.declared(gid)
        self.intent(gid, launch)
        support = self.flow("wip", "inspect", "--json")
        if support.get("outcome") != "not_implemented":
            self.cap(1)
            waiter = self.declared(gid, task="waiting", request="waiting")
            before = self.records()
            self.queued(self.intent(gid, waiter), stage=None)
            self.assertEqual(self.records(), before, "queueing must not add or modify origin records")
        sidebar = self.idle(gid)
        self.assertNotIn("unreadable", {row["kind"] for row in sidebar["openWork"]})
        self.outcome(self.worker("worker-launch", gid, launch), "ready")

    def test_unset_cap_keeps_the_preferences_answer(self):
        answer = self.answer(self.raw("t3-policy.py", "preferences", "--repo", self.repo,
                                      "--coordinator", "coordinator", "--task", "fixture"),
                             "existing preference reader")
        self.assertEqual(set(answer), {"tier", "shadow", "uiDesign", "uiDesignPrompt"},
                         "unset cap must preserve the existing preference answer")
