"""The saved cleanup profiles: decoder, precedence, revision and what a failed write leaves behind."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from home_isolation import isolate_home
from communication.contracts import digest
from platform_compat import ensure_anchor_dir, ensure_private_dir
from policy import cleanup_preferences as cleanup, preferences

PROJECT, OTHER = "a" * 64, "b" * 64
NONE = dict.fromkeys((*cleanup.TARGETS, "dontAskAgain"), False)
ALL = {name: True for name in NONE}
EMPTY = {"v": 1, "metrics": False, "global_layer": {}, "project": {}, "thread": {}, "task": {}}


class Profiles(unittest.TestCase):
    def setUp(self):
        home = isolate_home(self)
        self.assertEqual(Path.home(), home)
        anchor = ensure_anchor_dir(home / ".config", parent_must_not_be_reparse=True)
        strategy_dir = ensure_private_dir(anchor / "t3-workflow", create=True, anchor=anchor)
        self.path = strategy_dir / "strategy.json"

    def store(self, **changes):
        self.path.write_text(json.dumps({**EMPTY, **changes}))

    def saved(self):
        return json.loads(self.path.read_text())

    def revision(self, project=PROJECT):
        return cleanup.read(project)["revision"]

    def test_only_four_real_booleans_are_a_profile(self):
        self.assertTrue(cleanup.is_profile(NONE))
        for value in (None, [], "yes", {}, {**NONE, "worktree": 1}, {**NONE, "worktree": None}, {**NONE, "more": True},
                      {name: NONE[name] for name in cleanup.TARGETS}):
            with self.subTest(value=value):
                self.assertFalse(cleanup.is_profile(value))

    def test_the_project_entry_wins_as_a_whole(self):
        for project, expected in (
            ({}, ("global", "configured", ALL, None)),
            ({PROJECT: {"taskCleanup": NONE}}, ("project", "configured", NONE, None)),
            ({PROJECT: {"taskCleanup": {"worktree": True}}}, ("project", "invalid", None, "profile_invalid")),
            ({PROJECT: {"taskCleanup": None}}, ("project", "invalid", None, "profile_invalid")),
            ({OTHER: {"taskCleanup": NONE}}, ("global", "configured", ALL, None)),
        ):
            with self.subTest(project=project):
                self.store(global_layer={"taskCleanup": ALL}, project=project)
                found = cleanup.read(PROJECT)["profiles"]
                row = found["taskCleanup"]
                self.assertEqual((row["source"], row["status"], row["effective"], row["diagnostic"]), expected)
                self.assertEqual(row["configured"]["global"], ALL)
                self.assertEqual(row["invalid"], ["project"] if expected[1] == "invalid" else [])
                self.assertEqual(found["coordinatorCleanup"]["status"], "not_configured")

    def test_automatic_needs_a_valid_profile_that_does_not_ask(self):
        for value, expected in ((ALL, ALL), ({**ALL, "dontAskAgain": False}, None), ("broken", None)):
            self.store(global_layer={"taskCleanup": value})
            self.assertEqual(cleanup.automatic(cleanup.read("")["profiles"]["taskCleanup"]), expected)

    def test_the_revision_covers_the_document_and_the_project(self):
        self.assertEqual(self.revision(), digest([PROJECT, EMPTY]))
        self.store(later=1)
        self.assertEqual(self.revision(), digest([PROJECT, {**EMPTY, "later": 1}]))
        self.assertNotEqual(self.revision(), self.revision(""))

    def test_a_write_keeps_everything_else(self):
        before = {"later": {"x": 1}, "global_layer": {"wipCap": 2, "taskCleanup": ALL}, "project": {OTHER: {"shadow": True}}}
        self.store(**before)
        cleanup.change(PROJECT, "coordinatorCleanup", ["project"], NONE, self.revision())
        self.assertEqual(self.saved(), {**EMPTY, **before, "project": {
            OTHER: {"shadow": True}, PROJECT: {"coordinatorCleanup": NONE}}})
        cleanup.change(PROJECT, "coordinatorCleanup", ["global", "project"], None, self.revision())
        self.assertEqual(self.saved(), {**EMPTY, **before})

    def test_a_clear_removes_an_invalid_entry_and_accepts_a_missing_one(self):
        self.store(project={PROJECT: {"taskCleanup": None, "tier": "deep"}})
        for _ in range(2):
            cleanup.change(PROJECT, "taskCleanup", ["project"], None, self.revision())
            self.assertEqual(self.saved()["project"], {PROJECT: {"tier": "deep"}})

    def test_a_refused_write_changes_nothing(self):
        self.store(global_layer={"tier": "deep"})
        before, good = self.path.read_bytes(), self.revision()
        for project, workflow, scopes, value, revision, text in (
            (PROJECT, "taskCleanup", ["global"], ALL, "0" * 64, cleanup.STALE),
            (PROJECT, "taskCleanup", ["global"], ALL, self.revision(""), cleanup.STALE),
            (PROJECT, "taskCleanup", ["thread"], ALL, good, "scope"),
            (PROJECT, "wipCap", ["global"], ALL, good, "unknown"),
            (PROJECT, "taskCleanup", ["global"], {**ALL, "worktree": 1}, good, "four"),
            ("", "taskCleanup", ["project"], ALL, self.revision(""), "Git repository"),
        ):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, text):
                cleanup.change(project, workflow, scopes, value, revision)
            self.assertEqual(self.path.read_bytes(), before)

    def test_a_failed_replacement_leaves_the_old_file_alone(self):
        self.store(global_layer={"taskCleanup": NONE})
        before = self.path.read_bytes()
        with patch.object(preferences.os, "replace", side_effect=OSError("full")), self.assertRaises(OSError):
            cleanup.change("", "taskCleanup", ["global"], ALL, self.revision(""))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual({p.name for p in self.path.parent.iterdir()}, {"strategy.json", "strategy.lock"})

    def test_a_damaged_document_is_unavailable_and_never_overwritten(self):
        for raw in (b"{", b"[]", b'{"v": 2}', json.dumps({**EMPTY, "thread": []}).encode(), b"\xff"):
            with self.subTest(raw=raw):
                self.path.write_bytes(raw)
                found = cleanup.read(PROJECT)
                self.assertEqual((found["status"], found["diagnostic"], found["revision"]),
                                 ("unavailable", "strategy_damaged", None))
                self.assertEqual(found["profiles"]["taskCleanup"], {
                    "configured": {"global": None, "project": None}, "invalid": [], "effective": None, "source": None,
                    "status": "unavailable", "diagnostic": "strategy_damaged"})
                with self.assertRaises(ValueError):
                    cleanup.change(PROJECT, "taskCleanup", ["global"], ALL, None)
                self.assertEqual(self.path.read_bytes(), raw)

    def test_a_linked_file_is_unavailable(self):
        os.symlink(self.path.parent / "elsewhere", self.path)
        self.assertEqual(cleanup.read("")["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
