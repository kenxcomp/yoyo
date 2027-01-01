from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
from unittest.mock import patch

from cleanup_targets_support import PROFILES, PreferenceFixture, panel, profile, project_key

TASK, COORDINATOR = PROFILES


class CleanupPreferences(PreferenceFixture):
    def test_whole_profile_precedence_invalid_winner_and_unknown_fields(self):
        project = project_key(self.repo)
        global_value = profile("worktree", "remoteBranch")
        coordinator = profile("localBranch")
        document = self.store({"v": 1, "unknown": {"answer": 42}, "metrics": True,
                               "global_layer": {TASK: global_value, COORDINATOR: coordinator, "later": 7},
                               "project": {project: {TASK: {"worktree": False}, "later": [1]}}})
        view = self.read_cleanup()
        self.assertEqual(view["projectKey"], project)
        self.assertEqual(view["profiles"][TASK], {
            "configured": {"global": global_value, "project": None}, "invalid": ["project"],
            "effective": None, "source": "project", "status": "invalid", "diagnostic": "profile_invalid",
        })
        self.assertEqual(view["profiles"][COORDINATOR]["effective"], coordinator)
        override = profile("localBranch", remember=False)
        saved = self.save_cleanup(override, view["revision"], scope="project")
        self.assertEqual(saved.returncode, 0, saved.stderr)
        updated = json.loads(saved.stdout)
        self.assertEqual(updated["profiles"][TASK]["effective"], override)
        document["project"][project][TASK] = override
        self.assertEqual(json.loads(self.strategy.read_text()), document)

    def test_exact_booleans_and_exact_keys(self):
        self.store({"v": 1})
        view = self.read_cleanup()
        before = self.strategy.read_bytes()
        for invalid in ({**profile(), "worktree": 0}, {**profile(), "remoteBranch": "false"},
                        {**profile(), "extra": False}, {"worktree": True}, None, []):
            with self.subTest(invalid=invalid):
                result = self.save_cleanup(invalid, view["revision"])
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(self.strategy.read_bytes(), before)

    def test_damaged_document_never_gets_replaced(self):
        self.strategy.parent.mkdir(parents=True)
        self.strategy.write_bytes(b'{"global_layer":')
        view = self.policy_json("cleanup", "read")
        self.assertEqual(view.get("status"), "unavailable", view)
        self.assertEqual(view["diagnostic"], "strategy_damaged")
        self.assertIsNone(view["revision"])
        for name in PROFILES:
            self.assertEqual(view["profiles"][name], {
                "configured": {"global": None, "project": None}, "invalid": [], "effective": None,
                "source": None, "status": "unavailable", "diagnostic": "strategy_damaged",
            })
        for command in (("set", "--scope", "global", "--value", json.dumps(profile())),
                        ("clear", "--scope", "global"), ("reset",)):
            result = self.policy("cleanup", *command, "--profile", TASK, "--revision", "0" * 64)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(self.strategy.read_bytes(), b'{"global_layer":')

    def test_failed_atomic_replace_preserves_existing_document(self):
        self.store({"v": 1, "global_layer": {"later": 2}})
        view = self.read_cleanup()
        before = self.strategy.read_bytes()
        hook = self.tmp / "sitecustomize.py"
        hook.write_text(
            "import os\nfrom pathlib import Path\nreal_replace = os.replace\n"
            "def replace(src, dst, *args, **kwargs):\n"
            "    if Path(dst).name == 'strategy.json':\n        raise OSError('fixture replacement failure')\n"
            "    return real_replace(src, dst, *args, **kwargs)\nos.replace = replace\n"
        )
        with patch.dict(os.environ, PYTHONPATH=str(self.tmp)):
            result = self.save_cleanup(profile("worktree"), view["revision"])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.strategy.read_bytes(), before)

    def test_simultaneous_strategy_wip_and_cleanup_have_one_winner(self):
        self.store({"v": 1, "extra": ["preserve"]})
        view = self.read_cleanup()
        wip = self.policy_json("wip", "--scope", "global")
        with panel(self.repo) as http:
            code, state = http.json()
            self.assertEqual(code, 200, state)
            policy = {"action": "policy", "scope": "global", "tier": "direct",
                      "policyRevision": state["policy"]["revision"]}
            barrier = threading.Barrier(3, timeout=6)

            def launch(call):
                barrier.wait()
                return call()

            ops = (
                lambda: http.json(policy)[0],
                lambda: self.policy("wip", "--scope", "global", "--set", "5",
                                    "--revision", wip["revision"]).returncode,
                lambda: self.save_cleanup(profile("remoteBranch"), view["revision"]).returncode,
            )
            with ThreadPoolExecutor(max_workers=3) as pool:
                statuses = list(pool.map(launch, ops))
            self.assertIn(statuses[0], (200, 409))
            self.assertIn(statuses[1], (0, 1))
            self.assertIn(statuses[2], (0, 1))
            self.assertEqual(sum(code in (0, 200) for code in statuses), 1, statuses)
            stale = self.save_cleanup(profile("worktree"), view["revision"])
            self.assertEqual(stale.returncode, 1, stale.stderr)
            self.assertEqual(json.loads(self.strategy.read_text())["extra"], ["preserve"])

    def test_legacy_strategy_and_wip_views_ignore_cleanup_entries(self):
        initial = self.store({"v": 1, "metrics": True, "global_layer": {"tier": "direct", "wipCap": 5}})
        args = ("preferences", "--coordinator", "lead", "--task", "task")
        policy = self.policy_json(*args)
        wip = self.policy_json("wip", "--scope", "global")
        self.store({**initial, "global_layer": {**initial["global_layer"], TASK: profile("remoteBranch"),
                                                COORDINATOR: {"worktree": 1}}})
        self.assertEqual(self.policy_json(*args), policy)
        self.assertEqual(self.policy_json("wip", "--scope", "global")["effective"], wip["effective"])
