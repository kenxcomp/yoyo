from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from observability.report import summarize
from observability.store import directory, load, observation, record


class Observations(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        env = patch.dict(os.environ, HOME=home.name, T3_WORKFLOW_METRICS="1")
        env.start()
        self.addCleanup(env.stop)
        self.args = dict(project="project-private", coordinator="coord-private",
                         task="task-private", event_id="request-private",
                         run="run-private", batch="batch-private", stage=2, role="host", direction="in",
                         kind="command", payload={"secret": "private-token", "body": "测试"})
        self.scope = self.args["project"], self.args["coordinator"], self.args["task"]

    def test_redaction_replay_and_conflict(self):
        self.assertTrue(record(**self.args))
        self.assertTrue(record(**self.args))
        self.assertFalse(record(**dict(self.args, payload="different")))
        rows, flags = load(*self.scope)
        self.assertEqual(len(rows), 1)
        self.assertEqual((flags["conflicts"], flags["replayed_events"]), (1, 1))
        self.assertEqual(rows[0]["bytes"], len('{"secret":"private-token","body":"测试"}'.encode()))
        for file in self.home.rglob("*"):
            self.assertNotIn("private", file.name)
            self.assertEqual(file.stat().st_mode & 0o077, 0)
            if file.is_file():
                self.assertNotIn("private", file.read_text())

    def test_parallel_writers_isolation_and_clear(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertTrue(all(pool.map(lambda i: record(**dict(self.args, event_id=str(i % 12))), range(24))))
        rows, status = load(*self.scope)
        self.assertEqual(len(rows), 12)
        self.assertEqual(status["replayed_events"], 12)
        self.assertTrue(record(**dict(self.args, task="other")))
        self.assertTrue(record(**dict(self.args, coordinator="other")))
        load(*self.scope, clear=True)
        self.assertEqual(load(*self.scope)[0], [])
        project, coordinator, task = self.scope
        self.assertEqual(len(load(project, coordinator, "other")[0]), 1)
        self.assertEqual(len(load(project, "other", task)[0]), 1)
        self.assertEqual(load("different", coordinator, "other")[0], [])

    def test_disabled_corrupt_and_interrupted(self):
        with patch.dict(os.environ, T3_WORKFLOW_METRICS="0"):
            self.assertFalse(record(**self.args))
        self.assertEqual(list(self.home.iterdir()), [])
        with directory(*self.scope) as folder:
            (folder / "unfinished.pending").touch()
            (folder / "broken.json").write_text("{")
        rows, flags = load(*self.scope)
        self.assertFalse(rows)
        self.assertEqual((flags["interrupted"], flags["malformed"]), (1, 1))
        self.assertFalse(record(**dict(self.args, role="private-path")))
        self.assertFalse(record(**dict(self.args, attempt=True)))
        self.assertFalse(record(**dict(self.args, payload=object())))
        folder.chmod(0o755)
        self.assertFalse(record(**self.args))

    def test_unknown_usage_and_clock(self):
        data = summarize([observation(**self.args)])
        self.assertEqual(data["usage"], {"actual": [], "estimate": []})
        self.assertEqual(data["coverage"]["actual_runs"], 0)
        self.assertIsNone(data["wall_ms"])
        self.assertEqual(data["final_gate"], "unknown")

    def usage(self, identifier, count, **extra):
        args = dict(self.args, kind="usage", source="actual", model="sample", provider="demo",
                    mode="cumulative", payload=None, event_id=identifier, counters=dict(input=count))
        return observation(**dict(args, **extra))

    def test_usage_snapshots_and_models_are_never_added_together(self):
        rows = [self.usage("2", 15), self.usage("1", 9), self.usage("3", 15),
                self.usage("4", 12, model="second", run="other"),
                self.usage("5", 100, source="estimate", tokenizer="fixture@1")]
        stats = summarize(rows)
        self.assertEqual(stats["coverage"]["actual_runs"], 2)
        self.assertEqual(sorted(x["tokens"]["input"] for x in stats["usage"]["actual"]), [12, 15])
        self.assertIsNone(stats["usage"]["actual"][0]["tokens"]["total"])
        self.assertEqual(stats["usage"]["estimate"][0]["tokens"]["input"], 100)
        self.assertIsNone(stats["bytes"])

    def test_reject_mixed_or_incomparable_usage(self):
        samples = [self.usage("1", 12), self.usage("2", 3, mode="delta"),
                   self.usage("3", 20, run="r2"), self.usage("4", 1, run="r2", counters={"output": 10}),
                   self.usage("5", 20, run="r3"), self.usage("6", 21, run="r3", batch="other")]
        stats = summarize(samples)
        self.assertEqual(stats["coverage"]["rejected_usage"], 3)
        self.assertFalse(stats["usage"]["actual"])

    def test_delta_identity_is_independent_of_dispatch_labels(self):
        delta = dict(self.args, kind="usage", source="actual", payload=None, model="sample",
                     provider="demo", counters=dict(input=20))
        self.assertTrue(record(**delta))
        self.assertFalse(record(**dict(delta, attempt=2)))
        self.assertFalse(record(**dict(delta, tokenizer="unexpected")))
        rows, flags = load(*self.scope)
        self.assertEqual(flags["conflicts"], 1)
        self.assertEqual(summarize(rows)["usage"]["actual"][0]["tokens"]["input"], 20)

    def test_local_install_import_and_report(self):
        installed = self.home / "local-only"
        shutil.copytree(ROOT / "observability", installed / "observability")
        export = dict(kind="usage", source="actual", event_id="r1", role="shared", stage=0,
                      direction="in", run="r", provider="demo", model="isolated",
                      counters=dict(input=44, cache_read=12, output=3, reasoning=1, total=47),
                      cache_in_input="yes", reasoning_in_output="yes")

        def call(action, data=""):
            return subprocess.check_output([sys.executable, "-B", "-m", "observability", action,
                                            "--project", "p", "--coordinator", "c",
                                            "--task", "t"], text=True, cwd=installed,
                                           input=data, timeout=15)

        line = json.dumps(export) + "\n"
        self.assertEqual(json.loads(call("import", line * 2))["accepted"], 2)
        gate = dict(event_id="fake", stage=1, kind="gate", direction="in")
        invalid = line.replace('"input": 44', '"input": 1, "input": 44') + json.dumps(gate)
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            call("import", invalid)
        self.assertEqual(json.loads(failure.exception.output)["rejected"], 2)
        report = json.loads(call("report"))
        self.assertEqual(report["final_gate"], "unknown")
        row = report["usage"]["actual"][0]
        self.assertEqual(row["role"], "shared")
        self.assertEqual(row["tokens"]["total"], 47)
        self.assertNotIn("isolated", str(report))
        call("clear")
        self.assertEqual(json.loads(call("report"))["coverage"]["runs"], 0)
