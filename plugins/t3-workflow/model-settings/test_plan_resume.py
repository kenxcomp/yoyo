"""Exercise the preflight command documented for resuming tri-plan tasks."""
import json
from pathlib import Path
import shlex
import subprocess
import sys

from test_bridge import NativeFixture, PLUGINS, native


class PlanResumeTests(NativeFixture):
    def test_preflight_and_batch_share_persisted_project_choice(self):
        plugin = PLUGINS / "t3-tri-plan"
        script = str(plugin / "scripts/t3-tri-plan-state.sh")
        panel = str(Path(__file__).resolve().with_name("panel.py"))
        task = self.repo / ".trellis/tasks/example task"
        plans = task / "research/plans"
        plans.mkdir(parents=True)
        (plans / "planning-state.json").write_text('{"ignore_project_config":true}')
        self.project["plan"].write_text(json.dumps(dict(defaultReviewer=native("b"))))

        # The skill supplies the CLI arguments, so test the shipped example itself.
        doc = (plugin / "references/plan-protocol.md").read_text()
        example = doc.split("### 0d.", 1)[1].split("```bash", 1)[1].split("```", 1)[0]
        tokens = shlex.split(example.replace("\\\n", " ").split("[--", 1)[0])
        values = {"python3": sys.executable, "$PANEL": panel, "$TRI_STATE": script,
                  "$TASK": str(task), "$REPO_ROOT": str(self.repo), "$CAPS_JSON": str(self.caps)}
        adapter = [values.get(arg, arg) for arg in tokens]
        self.assertEqual(adapter[:3], [sys.executable, panel, "config-show"])
        fallback = ["bash", script, "config-show", "--repo", str(self.repo),
                    *adapter[adapter.index("--") + 1:]]
        batch = [sys.executable, panel, "batch", "--thread", "coord", "--task", "job",
                 "--roles", "PLAN_REVIEWER", "--id", "resume", "--script", script,
                 "--capabilities", str(self.caps), "--", "--task", str(task)]
        selected = json.loads(subprocess.check_output(batch, cwd=self.repo, text=True))
        self.assertEqual(selected["targets"][0]["model"], "a")
        for name, command in (("adapter", adapter), ("native", fallback)):
            with self.subTest(path=name):
                output = subprocess.check_output(command, cwd=self.repo, text=True)
                self.assertIn("DEFAULT_REVIEWER_MODEL=a", output.splitlines())
                self.assertIn("PROJECT_CONFIG_IGNORED=1", output.splitlines())
                explicit = subprocess.check_output([*command, "--use-project-config"],
                                                   cwd=self.repo, text=True)
                self.assertIn("DEFAULT_REVIEWER_MODEL=b", explicit.splitlines())
