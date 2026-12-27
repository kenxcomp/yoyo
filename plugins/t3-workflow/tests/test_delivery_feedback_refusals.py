"""Feedback stays inside its repository, and every expected refusal has its documented code."""
import fcntl
from itertools import count
import json
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from communication import store as flow_store
from observability.scope import Refusal, verify
from observation_support import ObservationFixture, inventory


class DeliveryFeedbackRefusals(ObservationFixture):
    def feedback(self, *selector, repo=None, env=None):
        return self.quality("delivery-feedback", *selector, "--outcome", "clean", repo=repo, env=env)

    def refuse(self, code, *selector, **kwargs):
        before = inventory(self.store) if self.store.exists() else None
        result = self.feedback(*selector, **kwargs)
        self.assertEqual((result.returncode, result.stdout), (1, ""), result.stderr)
        self.assertTrue(result.stderr.startswith(f"t3-quality: {code}: "), result.stderr)
        self.assertEqual(inventory(self.store) if self.store.exists() else None, before)

    def test_a_copied_repository_does_not_inherit_the_launch_of_its_original(self):
        self.boot()
        self.submit("legacy", "task.launch", transportMode="local-direct-legacy")
        self.flow("group", "task-state", *self.group_flags(), "--task", self.task, "--environment", "local",
                  "--remote-thread", "legacy-worker", "--remote-run", "legacy-run", "--worktree", self.worker,
                  "--launch-request-id", "legacy-request")
        self.flow("group", "complete", *self.group_flags("legacy"))
        copy = self.tmp / "copy"
        shutil.copytree(self.repo, copy)
        selector = ("--group", self.group_id, "--task", self.task)
        self.refuse("contradictory-record", *selector, repo=copy)
        # A linked worktree is the same repository.
        self.assertEqual(self.json_ok(self.feedback(*selector, repo=self.worker))["evidence"], "group-task")
        self.assertEqual(self.json_ok(self.feedback(*selector))["result"], "replayed")

    def test_an_unusable_selector_is_refused_with_its_code(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        off = dict(self.env, T3_WORKFLOW_METRICS="0")
        selector = ("--coordinator", self.scope, "--task", self.task)
        for repo in (self.tmp / "absent", plain, "~no-such-account-of-this-test/repo"):
            with self.subTest(repo=str(repo)):
                self.refuse("unverified-scope", *selector, repo=repo)
                self.refuse("collection-disabled", *selector, repo=repo, env=off)
                self.assertEqual(self.feedback("--coordinator", self.scope, repo=repo).returncode, 2)
        for group in ("", "  "):
            self.refuse("unverified-scope", "--group", group, "--task", self.task)

    def test_a_busy_flow_record_can_be_tried_again(self):
        self.launch()
        self.prepare()
        self.bind()
        project, before = self.project_key(), inventory(self.store)
        with open(self.flow_path().with_suffix(".lock"), "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            clock = SimpleNamespace(monotonic=count(step=60).__next__, sleep=lambda seconds: None)
            with patch.object(flow_store, "time", clock), self.assertRaises(Refusal) as caught:
                verify(self.repo, project, self.scope, self.task)
        self.assertEqual(caught.exception.code, "storage-unavailable")
        self.assertIn("repeat", str(caught.exception))
        self.assertEqual(inventory(self.store), before)
        result = json.loads(self.feedback("--coordinator", self.scope, "--task", self.task).stdout)
        self.assertEqual((result["result"], result["evidence"]), ("created", "flow-record"))
