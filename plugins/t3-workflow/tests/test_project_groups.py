"""Project Group bootstrap when the strategy preferences to inherit are invalid or unsafe."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "model-settings"))

from communication import groups
from settings import Settings

FLOW = ROOT / "scripts/t3-flow.py"
LEAD = "W1"


class BootstrapStrategyInheritanceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "T3"))}
        env["HOME"] = str(self.tmp / "home")
        environ = patch.dict(os.environ, env, clear=True)
        environ.start()
        self.addCleanup(environ.stop)
        for args in (["init", "-q", "-b", "main"],
                     ["-c", "user.email=test@example.invalid", "-c", "user.name=Test",
                      "commit", "-q", "--allow-empty", "-m", "base"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, timeout=30)
        self.path = self.tmp / "home/.config/t3-workflow/strategy.json"
        self.path.parent.mkdir(mode=0o700, parents=True)

    def strategy(self, **changes):
        layer = {Settings(self.repo, LEAD).keys["thread"]: {"tier": "deep"}}
        data = dict(v=1, metrics=False, global_layer={}, project={}, thread=layer, task={})
        return json.dumps(dict(data, **changes)).encode()

    def test_invalid_metrics_skip_the_strategy_but_keep_model_choices(self):
        settings = Settings(self.repo, LEAD)
        host = {"provider": "codex", "model": "gpt-6.2-sol", "effort": "high", "effortKey": "reasoningEffort"}
        with settings.locked():
            data = settings.load()
            data["threads"][settings.keys["thread"]] = {"HOST": host}
            settings.write(data)
        raw = self.strategy(metrics="yes")
        self.path.write_bytes(raw)
        boot = groups.bootstrap(self.repo, target_ref="main", lead_thread=LEAD, project="p1")
        self.assertEqual(boot["action"], "created")
        self.assertTrue(boot["inheritedThreadPrefs"])
        self.assertEqual(Settings(self.repo, boot["groupScopeId"]).overrides()["HOST"], host)
        self.assertEqual(self.path.read_bytes(), raw)

    def test_command_creates_a_group_with_malformed_preferences(self):
        payloads = (self.strategy(metrics=None), self.strategy(thread=[]), b'{"v":1,', b"")
        for number, raw in enumerate(payloads):
            with self.subTest(raw=raw):
                self.path.write_bytes(raw)
                proc = subprocess.run(
                    [sys.executable, "-B", str(FLOW), "group", "bootstrap", "--target", "main",
                     "--stream", f"s{number}", "--lead", f"lead-{number}", "--project", "p1", "--no-send"],
                    cwd=self.repo, capture_output=True, text=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                boot = json.loads(proc.stdout)
                self.assertEqual(boot["action"], "created")
                self.assertFalse(boot["inheritedThreadPrefs"])
                self.assertEqual(self.path.read_bytes(), raw)

    def test_symlinked_strategy_still_blocks_creation(self):
        target = self.tmp / "elsewhere.json"
        self.path.symlink_to(target)
        for metrics in (False, "yes"):
            with self.subTest(metrics=metrics):
                raw = self.strategy(metrics=metrics)
                target.write_bytes(raw)
                with self.assertRaisesRegex(ValueError, "unsafe strategy path"):
                    groups.bootstrap(self.repo, target_ref="main", lead_thread=LEAD, project="p1")
                self.assertIsNone(groups.find_group(self.repo, lead_thread=LEAD))
                self.assertEqual(target.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
