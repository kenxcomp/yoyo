import json
import re
import subprocess
import sys

from lead_rotate_support import LEAD, LeadFixture, SCRIPTS


class Count(LeadFixture):
    def board(self, gid=None):
        board = self.flow("group", "board", "--json")
        rows = board if isinstance(board, list) else board.get("groups", [board])
        row = next((row for row in rows if row.get("groupId") == (gid or self.gid)), None)
        self.assertIsNotNone(row, board)
        return row

    def assert_count(self, row, count, threshold=20):
        for key, value in dict(leadTurnsSinceRotate=count, leadRefreshThreshold=threshold,
                               leadRefreshDue=count >= threshold).items():
            self.assertIn(key, row, f"turn count must expose {key}")
            self.assertEqual(row[key], value, key)

    def test_new_and_legacy_groups_read_zero_and_stay_identical(self):
        self.start()
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                if legacy:
                    self.edit_group(lambda row: row.pop("leadRefreshThreshold", None))
                before = self.snapshot()
                self.assert_count(self.board(), 0)
                self.assertEqual(self.snapshot(), before)

    def test_twenty_runs_make_the_refresh_due(self):
        self.start()
        self.assert_count(self.turn(), 1)
        self.assert_count(self.turn(), 1)
        self.host.skip_ordinals(LEAD, 17)
        self.host.wake(LEAD, "Patrol")
        self.assert_count(self.turn(), 19)
        self.host.wake(LEAD, "Milestone")
        self.assert_count(self.turn(), 20)
        self.assert_count(self.board(), 20)

    def test_threshold_is_configured_and_validated(self):
        self.start()
        args = ("group", "bootstrap", "--target", "main", "--lead", LEAD, "--project", "project-1", "--no-send",
                "--lead-refresh-threshold")
        self.json_output(self.command(*args, "2"))
        self.assert_count(self.board(), 0, 2)
        for bad in ("0", "-1", "1.5", "true"):
            with self.subTest(bad=bad):
                before = self.snapshot()
                self.assertNotEqual(self.command(*args, bad).returncode, 0)
                self.assertEqual(self.snapshot(), before)
        self.edit_group(lambda row: row.update(leadRefreshThreshold=True))
        self.assert_count(self.board(), 0)

    def test_only_rotation_takeover_and_reset_restart(self):
        self.start()
        self.assert_count(self.turn(), 1)
        self.prepare_rotation()
        self.assert_count(self.board(), 1)
        self.outcome(self.rotation("cancel"), "cancelled")
        self.assert_count(self.board(), 1)
        self.bootstrap(dispatcher=None)
        self.assert_count(self.board(), 1)
        self.assert_count(self.turn(reset=True), 0)
        self.host.wake(LEAD, "Next")
        self.assert_count(self.turn(), 1)
        self.rotate(confirmation="message:second")
        self.assert_count(self.board(), 0)
        self.host.wake(self.lead, "Next")
        self.assert_count(self.turn(), 1)
        self.takeover("third")
        self.assert_count(self.board(), 0)
        self.assertEqual(self.turn(lead=LEAD)["reason"], "not_lead")

    def test_queued_request_counts_once_when_it_runs(self):
        self.start()
        for operation in ("reset", "accept"):
            with self.subTest(operation=operation):
                if operation == "reset":
                    self.host.say("Queued", LEAD, pending=True)
                    self.assert_count(self.turn(reset=True), 0)
                else:
                    pending = self.prepare_rotation()
                    child = self.launch_rotation(pending)
                    self.host.say("Queued", child, pending=True)
                    self.accept_rotation(pending, child)
                self.assert_count(self.turn(), 0)
                self.host.start_next(self.lead)
                self.assert_count(self.turn(), 1)
                self.assert_count(self.turn(), 1)

    def test_skipped_reports_after_accept_are_counted_later(self):
        self.start()
        self.rotate()
        self.outcome(self.rotation("finish", "--waive", "Confirmed"), "finished")
        self.host.wake(self.lead, "Next")
        self.prepare_rotation(confirmation="message:second")
        self.host.wake(self.lead, "Cancel")
        self.outcome(self.rotation("cancel"), "cancelled")
        self.host.wake(self.lead, "Report")
        self.assert_count(self.turn(), 3)

    def test_unusable_evidence_is_never_recorded(self):
        self.start()
        old = self.host.read(LEAD)
        for evidence in ("invalid JSON", '{"thread":{"threadId":"foreign","activeRunId":"run:1"}}',
                         json.dumps({"thread": {**old["thread"], "activeRunId": None}}),
                         json.dumps({"thread": {**old["thread"], "activeRunId": "no-ordinal"}})):
            with self.subTest(evidence=evidence):
                before = self.snapshot()
                answer = self.turn(evidence=evidence)
                self.assertEqual((answer["recorded"], answer["reason"], answer["remind"]),
                                 (False, "evidence_unusable", False))
                self.assertEqual(self.snapshot(), before)
        self.assert_count(self.turn(), 1)
        self.sidecar().write_text("damaged")
        self.assertEqual(self.turn()["reason"], "sidecar_damaged")
        self.assertEqual(self.sidecar().read_text(), "damaged")
        self.assert_count(self.turn(reset=True), 0)


class Sidecar(LeadFixture):
    def test_sidecar_never_reaches_a_group_scan(self):
        self.start()
        other = self.bootstrap(lead="other", dispatcher=None, extra=("--stream", "second"))
        self.turn()
        self.sidecar().write_text("damaged")
        board = self.flow("group", "board", "--json")
        groups = board if isinstance(board, list) else board["groups"]
        self.assertEqual({group["groupId"] for group in groups}, {other, self.gid})
        row = next(group for group in groups if group["groupId"] == self.gid)
        self.assertEqual(row["leadTurnsSinceRotate"], 0)
        self.assertEqual(self.sidecar().read_text(), "damaged")
        self.assertEqual(self.bootstrap(dispatcher=None), self.gid)
        self.assertEqual(self.bootstrap(lead="other", dispatcher=None, extra=("--stream", "second")), other)
        command = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from communication.group_store import scan_groups
print(json.dumps(scan_groups(Path.cwd(), strict=True)))
"""
        result = subprocess.run([sys.executable, "-B", "-c", command, str(SCRIPTS.parent)],
                                cwd=self.repo, capture_output=True, text=True, timeout=20)
        self.assertEqual({group["groupId"] for group in self.json_output(result)}, {other, self.gid})

    def test_reminder_comes_once_per_threshold(self):
        self.start()
        self.bootstrap(dispatcher=None, extra=("--lead-refresh-threshold", "2"))
        for skip, wanted in ((0, False), (1, True), (0, False), (5, True)):
            with self.subTest(skip=skip, wanted=wanted):
                if skip:
                    self.host.skip_ordinals(LEAD, skip)
                    self.host.wake(LEAD, "Report")
                self.assertIs(self.turn()["remind"], wanted)
                self.assertIs(self.turn()["remind"], False)

    def test_documents_name_the_commands(self):
        root = SCRIPTS.parent
        docs = {
            "skills/t3-branch-coordinator/SKILL.md": ("group lead-turn", "leadRefreshDue", "T3_LEAD_HANDOFF_V1",
                                                     *(f"lead-rotate {verb}" for verb in
                                                       ("prepare", "accept", "cancel", "status", "finish"))),
            "skills/t3-autonomous-mode/SKILL.md": ("--lead",),
            "references/autonomous-mode-protocol.md": ("--lead", "enabled: false"),
            "references/communication.md": ("lead-rotate", "lead-turn", "leadContinuity"),
            "references/sidebar.md": ("lead-rotate",),
            "README.md": ("lead-rotate",),
            "README_CN.md": ("lead-rotate",),
        }
        for path, terms in docs.items():
            with self.subTest(path=path):
                document = (root / path).read_text()
                for term in terms:
                    self.assertTrue(term in document, f"{path} must name {term}")
        skill = (root / next(iter(docs))).read_text()
        self.assertTrue("lead-rotate accept" in skill)
        self.assertIn("group bootstrap", skill)
        bootstrap = re.search(r"(?m)^\s*python3 .*\bgroup bootstrap\b", skill)
        self.assertIsNotNone(bootstrap, "the skill must still contain its bootstrap command")
        self.assertLess(skill.index("lead-rotate accept"), bootstrap.start())
        step = re.search(r"(?ms)^## Step 4\b(.*?)(?=^## Step |\Z)", skill)
        self.assertIsNotNone(step, "the coordinator skill must still have its fourth step")
        text = step[1]
        self.assertIn("group lead-turn", text)
        route = re.search(r"(?m)^.*`[^`]*\broute\b[^`]*`", text)
        self.assertIsNotNone(route, "step 4 must still run the Kerrigan route")
        self.assertLessEqual(text.index("group lead-turn"), route.end())
        protocol = (root / "references/autonomous-mode-protocol.md").read_text()
        heading = re.search(r"(?m)^#+ .*3B", protocol)
        self.assertIsNotNone(heading, "the patrol prompt must still have its section 3B")
        blocks = re.findall(r"(?s)```text\n(.*?)```", protocol[heading.start():])
        self.assertTrue(blocks, "section 3B must contain a grouped patrol prompt")
        prompt = blocks[0]
        for writer in ("record-decision", "queue-pending", "record-patrol"):
            lines = [line for line in prompt.splitlines() if f"{writer}" in line]
            self.assertTrue(lines, f"the grouped patrol prompt must name {writer}")
            self.assertTrue(any("--lead" in line for line in lines), f"{writer} must pass the live --lead")
