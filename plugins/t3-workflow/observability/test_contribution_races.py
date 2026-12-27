"""Competing human feedback and native receipts in a disposable local store."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "tests"))

from home_isolation import isolate_home
from communication.state import git, project_key
from observability.contribution import annotate, record
from observability.contribution_report import report
from observability.test_contribution import PLAN, PROOF, revealed_task


class CaseWrites(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.repo = Path(home.name).resolve() / "repo"
        self.repo.mkdir()
        env = patch.dict(os.environ, HOME=home.name, T3_WORKFLOW_METRICS="1", T3_MODEL_WORKFLOW="")
        env.start()
        self.addCleanup(env.stop)
        git(self.repo, "init", "-q")
        self.key = project_key(self.repo)
        self.ids = revealed_task(self.repo)
        self.assertTrue(record(self.key, "standalone", dict(self.ids, **PLAN)))

    def adopt(self, status):
        return annotate(self.key, dict(self.ids, **PROOF, kind="plan_adoption", status=status, revision=1),
                        repo=self.repo)

    def test_competing_revision_rejected_without_conflict_marker(self):
        ready = Barrier(2, timeout=5)

        def submit(status):
            ready.wait()
            try:
                self.assertTrue(self.adopt(status))
                return status
            except BlockingIOError:
                # The other transaction is still committing. Retry after it releases.
                return None
            except ValueError as error:
                self.assertIn("conflicting annotation", str(error))
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = {"implemented", "discarded"}
            winner, = filter(None, pool.map(submit, statuses))
        with self.assertRaisesRegex(ValueError, "conflicting annotation"):
            self.adopt((statuses - {winner}).pop())
        self.assertTrue(self.adopt(winner))
        results = report(self.key, 30, repo=self.repo)
        self.assertEqual(results["scan"].get("excluded_cases", 0), 0)
        self.assertEqual(sum(m.get(winner, 0) for m in results["plans"]["models"]), 1)

    def test_supersession_retries_when_adoption_is_committing(self):
        def supersede():
            return subprocess.run(
                [sys.executable, "-B", ROOT / "scripts/t3-contribution.py", "capture", "--repo", self.repo],
                input=json.dumps(dict(self.ids, kind="plan_void", reason="superseded")) + "\n",
                text=True, capture_output=True, timeout=10)

        link = os.link

        def before_commit(*args):
            # The annotation has validated the plan but has not published yet.
            busy = supersede()
            self.assertNotEqual(busy.returncode, 0)
            self.assertEqual(json.loads(busy.stdout), dict(accepted=0, rejected=1))
            return link(*args)

        with patch("os.link", before_commit):
            self.assertTrue(self.adopt("implemented"))
        self.assertEqual(supersede().returncode, 0)
        with self.assertRaisesRegex(ValueError, "no longer current"):
            self.adopt("implemented")
        self.assertEqual(report(self.key, 30, repo=self.repo)["plans"]["coverage"]["current"], 0)
