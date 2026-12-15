"""The selection helper only reads an inventory. It never runs a test or grants a lease."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from policy.test_scope import select


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.modules = {
            "store": {"unit": ["encode"], "integration": ["reopen"]},
            "card": {
                "dependsOn": ["store"], "unit": ["geometry"],
                "integration": ["new-undo", "old-drag"], "static": ["mount"],
            },
            "editor": {
                "dependsOn": ["card"], "integration": ["old-drag", "cursor"],
                "special": ["ime"],
            },
            "capture": {"integration": ["handoff", "other"], "unit": ["state"]},
            "calendar": {"integration": ["events"], "special": ["accessibility"]},
        }
        self.scope = {"modules": self.modules, "expectedTestIds": ["new-undo", "ime", "handoff"]}

    def test_repair_includes_preserved_and_adjacent_behaviors_not_just_last_failure(self):
        result = select(self.scope, "focused", ["card"], ["handoff"])
        self.assertEqual(result["affected"], ["card", "editor"])
        self.assertEqual(result["tests"], {
            "unit": ["geometry"], "integration": ["cursor", "handoff", "new-undo", "old-drag"],
            "special": ["ime"], "static": ["mount"],
        })

    def test_task_final_includes_all_red_and_transitive_callers(self):
        result = select(self.scope, "task-full", ["store"])
        self.assertEqual(result["affected"], ["card", "editor", "store"])
        self.assertEqual(result["tests"]["integration"],
                         ["cursor", "handoff", "new-undo", "old-drag", "reopen"])
        self.assertEqual(result["tests"]["unit"], ["encode", "geometry"])
        self.assertEqual(result["tests"]["special"], ["ime"])
        self.assertEqual(result["tests"]["static"], ["mount"])

    def test_release_reuses_business_inventory_without_requiring_task_or_running_unit_suite(self):
        result = select({"modules": self.modules}, "release")
        self.assertEqual(result["affected"], sorted(self.modules))
        self.assertEqual(result["tests"]["integration"],
                         ["cursor", "events", "handoff", "new-undo", "old-drag", "other", "reopen"])
        self.assertEqual(result["tests"]["special"], ["accessibility", "ime"])
        self.assertEqual(result["tests"]["unit"], [])
        self.assertEqual(result["tests"]["static"], ["mount"])
        with self.assertRaisesRegex(ValueError, "omit"):
            select(self.scope, "release", failed=["geometry"])

    def test_patch_includes_rename_sides_and_uncommitted_retry_files(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            def git(*args):
                subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=t@example.invalid",
                                "-c", "commit.gpgsign=false", *args], cwd=work, check=True)
            git("init", "-q")
            (root / "Card").mkdir()
            (root / "Card/old").write_text("old")
            git("add", ".")
            git("commit", "-qm", "base")
            git("mv", "Card/old", "Capture")
            (root / "Store").write_text("staged")
            git("add", "Store")
            (root / "Store").unlink()
            (root / "CardExtra").write_text("untracked")
            from policy.test_scope import changed_files
            files = changed_files(work, "HEAD")
            self.assertEqual(files, {"Card/old", "Capture", "CardExtra", "Store"})
            self.modules["store"]["paths"] = ["Store"]
            self.modules["card"]["paths"] = ["Card"]
            self.modules["capture"]["paths"] = ["Capture"]
            with self.assertRaisesRegex(ValueError, "unmapped changed"):
                select(self.scope, "focused", files=files)
            self.modules["calendar"]["paths"] = ["CardExtra"]
            result = select(self.scope, "focused", files=files)
            self.assertEqual(result["affected"], ["calendar", "capture", "card", "editor", "store"])

    def test_cycles_and_shared_cases_do_not_duplicate_runs(self):
        self.modules["card"]["dependsOn"].append("editor")
        result = select(self.scope, "focused", ["editor", "editor"], ["old-drag"])
        self.assertEqual(result["affected"], ["card", "editor"])
        self.assertEqual(result["tests"]["integration"].count("old-drag"), 1)

    def test_unmapped_inputs_cannot_silently_reduce_coverage(self):
        for changed, failed in [([], []), (["missing"], []), (["store"], ["unknown"])]:
            with self.subTest(changed=changed, failed=failed), self.assertRaises(ValueError):
                select(self.scope, "focused", changed, failed)
        for ids in [["stale"], ["encode"], ["mount"], "ime", None]:
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                select(dict(self.scope, expectedTestIds=ids), "task-full", ["store"])
        with self.assertRaises(ValueError):
            select({"modules": self.modules}, "task-full", ["store"])
        with self.assertRaises(ValueError):
            select({"modules": {"a": {"integration": [], "unit": ["one"]}}}, "release")

    def test_malformed_inventory_never_yields_an_empty_success(self):
        for module in [
            {"unit": ["a"]}, {"integration": [], "dependsOn": ["absent"]},
            {"integration": ["x"], "unit": ["x"]}, {"integration": [""]},
            {"integration": ["a"], "unt": []}, {"integration": "typo"},
            {"integration": ["x\n"]}, {"integration": [False]}, {"integration": []},
        ]:
            with self.subTest(module=module), self.assertRaises(ValueError):
                select({"modules": {"one": module}}, "focused", ["one"])

    def test_cli_reads_only_the_supplied_inventory_and_rejects_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "scope.json"
            path.write_text(json.dumps(self.scope))
            cmd = [sys.executable, "-B", str(ROOT / "scripts/t3-test-scope.py"), "focused",
                   "--input", str(path), "--changed", "card", "--failed", "events"]
            result = subprocess.run(cmd, cwd=work, text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(result.stdout), select(self.scope, "focused", ["card"], ["events"]))
            self.assertEqual(list(Path(work).iterdir()), [path])
            path.write_text('{"modules": {}, "modules": {}}')
            result = subprocess.run(cmd, cwd=work, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
            self.assertIn("duplicate JSON key", result.stderr)
