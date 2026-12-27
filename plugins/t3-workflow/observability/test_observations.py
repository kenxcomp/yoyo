from concurrent.futures import ThreadPoolExecutor
import errno
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "tests"))

from home_isolation import isolate_home
from communication.state import git, project_key
from observability import cleanup, store
from observability.quality import record_quality
from observability.report import summarize
from observability.retention import prune
from observability.scope import Refusal
from observability.store import digest, directory, load, observation, read_existing, record


class Observations(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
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

    def phantom(self, project, *, coordinator="t-coord", task="t-worker", events=None):
        """Rows as the invocation-error tests write them."""
        for index, extra in enumerate(events or (dict(outcome="failed"),
                                                 dict(outcome="diagnosed", failure_cause="invocation-error"))):
            event = dict(dict(v=1, kind="test", stage=2, event_id=f"e{index}"), **extra)
            self.assertTrue(record_quality(project=project, coordinator=coordinator, task=task, event=event))
        return self.home / ".t3-workflow-observations" / digest(project)

    def preview(self, *, protect=(), named=(), hours=25, **kwargs):
        now = time.time_ns() // 1_000_000 + hours * 3_600_000
        return cleanup.run(self.repo, protect=protect, named=named, now=now, **kwargs)

    def make_repo(self, name):
        repo = self.home / name
        repo.mkdir()
        git(repo, "init", "-q")
        return repo

    def test_cleanup_signature_table(self):
        self.repo = self.make_repo("known")
        failed, diagnosed = dict(outcome="failed"), dict(outcome="diagnosed", failure_cause="invocation-error")
        many = [failed, diagnosed, *[dict(outcome="ran")] * 9]
        expected = {self.phantom("plain").name: None, self.phantom("eleven", events=many).name: None}
        for name, reason, kwargs in (
                ("twelve", "signature-mismatch", dict(events=[*many, failed])),
                ("no-failure", "signature-mismatch", dict(events=[diagnosed])),
                ("no-diagnosis", "signature-mismatch", dict(events=[failed])),
                ("other-cause", "signature-mismatch", dict(events=[failed, dict(diagnosed, failure_cause="flaky-or-env")])),
                ("stage", "signature-mismatch", dict(events=[failed, dict(diagnosed, stage=3)])),
                ("feedback", "signature-mismatch", dict(events=[failed, diagnosed, dict(kind="feedback", outcome="clean")])),
                ("coordinator", "signature-mismatch", dict(coordinator="real")), ("task", "signature-mismatch", dict(task="real"))):
            expected[self.phantom(name, **kwargs).name] = reason
        second = self.phantom("two-tasks")
        self.phantom("two-tasks", task="other")
        started = self.phantom("started")
        self.assertTrue(record(**dict(self.args, project="started", coordinator="t-coord", task="t-worker")))
        expected.update({second.name: "signature-mismatch", started.name: "signature-mismatch"})
        self.phantom(project_key(self.repo))
        expected[digest(project_key(self.repo))] = "protected"
        self.phantom("replayed")
        expected[self.phantom("replayed").name] = None
        expected[self.phantom("conflict").name] = "conflict"
        self.assertFalse(record_quality(project="conflict", coordinator="t-coord", task="t-worker",
                                        event=dict(v=1, kind="test", stage=2, event_id="e0", outcome="ran")))
        result = self.preview()
        self.assertEqual({c["project"] for c in result["candidates"]}, {k for k, v in expected.items() if v is None})
        self.assertEqual({k["project"]: k["reason"] for k in result["kept"]}, {k: v for k, v in expected.items() if v})
        self.assertEqual(result["counts"], dict(removed=0, finished=0, kept=len(result["kept"]), remaining=0))
        self.assertEqual({k["reason"] for k in self.preview(hours=23)["kept"]}
                         - {"signature-mismatch", "conflict", "protected"}, {"not-idle"})
        self.assertFalse(self.preview(hours=23)["candidates"])

    def test_cleanup_reports_the_first_flaw_and_keeps_unsafe_paths(self):
        self.repo = self.make_repo("known")

        def leaf(root):
            return root / digest("t-coord") / digest("t-worker")

        def original(root):
            return next(leaf(root).glob("*.json"))

        changes = dict(
            mode=("unsafe-path", lambda root: leaf(root).chmod(0o755)),
            file_mode=("unsafe-path", lambda root: original(root).chmod(0o644)),
            hard_link=("unsafe-path", lambda root: os.link(original(root), self.home / "linked")),
            file_link=("unsafe-path", lambda root: (leaf(root) / "note").symlink_to(self.repo)),
            owner_link=("unsafe-path", lambda root: (root / digest("x")).symlink_to(self.repo)),
            note=("unknown-entry", lambda root: (root / "note").write_text("x")),
            folder=("unknown-entry", lambda root: (leaf(root) / digest("x")).mkdir(mode=0o700)),
            pending=("pending", lambda root: os.close(os.open(leaf(root) / "a.pending", os.O_CREAT, 0o600))),
            stopped=("pending", lambda root: os.link(original(root), leaf(root) / "a.pending")),
            broken=("malformed", lambda root: original(root).write_text("{")),
            orphan=("malformed", lambda root: original(root).rename(original(root).with_suffix(".replay"))),
            empty=("empty", lambda root: (root / digest("x")).mkdir(mode=0o700)))
        expected = {}
        for name, (reason, change) in changes.items():
            root = self.phantom(name)
            change(root)
            expected[root.name] = reason
        both = self.phantom("both")
        (both / "note").write_text("x")
        original(both).write_text("{")
        expected[both.name] = "unknown-entry"
        result = self.preview()
        self.assertEqual({k["project"]: k["reason"] for k in result["kept"]}, expected)
        self.assertEqual(result["candidates"], [])
        named = self.preview(named=list(expected))
        self.assertEqual({k["project"]: k["reason"] for k in named["kept"]}, expected)

    def test_cleanup_protection_and_named_projects(self):
        self.repo, other = self.make_repo("known"), self.make_repo("other")
        project, listed = self.phantom(project_key(other)), self.phantom("a" * 64)
        self.assertEqual(len(self.preview()["candidates"]), 2)
        settings = self.home / ".config/t3-workflow"
        settings.mkdir(parents=True)
        maps = {"global": {}, "projects": {"a" * 64: {}}, "threads": {}, "tasks": {}}
        (settings / "model-settings.json").write_text(json.dumps(dict(version=1, **maps)))
        self.assertEqual([c["project"] for c in self.preview()["candidates"]], [project.name])
        self.assertEqual(self.preview(protect=[other])["candidates"], [])
        named = self.preview(named=[listed.name, digest("absent"), listed.name])
        self.assertEqual([(c["basis"], c["waived"]) for c in named["candidates"]], [("named", ["known-repository"])])
        self.assertEqual(named["kept"], [dict(project=digest("absent"), reason="missing")])
        with self.assertRaisesRegex(Refusal, "protected-project"):
            self.preview(protect=[other], named=[project.name])
        self.assertFalse(self.preview(protect=[self.home / "absent"])["protection_complete"])
        (settings / "strategy.json").write_text("{")
        result = self.preview()
        self.assertFalse(result["protection_complete"])
        # A readable source still protects when another one is damaged.
        self.assertEqual([c["project"] for c in result["candidates"]], [project.name])

    def before(self, name, change, call=1):
        """Run `change` in front of one call of a function that cleanup or the store reads from its module."""
        module, attribute = name.rsplit(".", 1)
        real, calls = getattr(sys.modules[module], attribute), []

        def wrapper(*args, **kwargs):
            calls.append(args)
            if len(calls) == call:
                change()
            return real(*args, **kwargs)
        return patch(name, wrapper)

    def test_cleanup_apply_keeps_a_task_that_changed_after_the_scan(self):
        self.repo = self.make_repo("known")
        event = dict(v=1, kind="test", stage=2, event_id="late", outcome="ran")

        def publish(coordinator="t-coord", task="t-worker"):
            self.assertTrue(record_quality(project="p", coordinator=coordinator, task=task, event=event))

        def replace():
            shutil.copytree(leaf, self.home / "copy", copy_function=shutil.copy2)
            shutil.rmtree(leaf)
            (self.home / "copy").rename(leaf)

        def touch():
            file = next(leaf.glob("*.json"))
            os.utime(file, ns=(1, 1))

        def widen():
            next(leaf.glob("*.json")).chmod(0o644)

        def link():
            backup = self.home / f"backup-{time.monotonic_ns()}"
            os.link(next(leaf.glob("*.json")), backup)

        for change in (publish, lambda: publish(task="new"), lambda: publish(coordinator="new"), replace, touch,
                       widen, link, lambda: shutil.rmtree(leaf)):
            root = self.phantom("p")
            leaf = root / digest("t-coord") / digest("t-worker")
            with self.before("fcntl.flock", change):
                result = self.preview(apply=True)
            self.assertEqual(result["kept"], [dict(project=root.name, task=leaf.name, reason="changed")])
            self.assertEqual((result["counts"]["removed"], result["leftovers"]), (0, []))
            shutil.rmtree(root)
        self.phantom("p")
        with directory("p", "t-coord", "t-worker"):
            busy = self.preview(apply=True)
        self.assertEqual([k["reason"] for k in busy["kept"]], ["busy"])
        self.assertEqual(self.preview(apply=True)["counts"], dict(removed=1, finished=0, kept=0, remaining=0))
        self.assertFalse(root.exists())

    def test_cleanup_keeps_paths_of_a_foreign_owner_or_filesystem(self):
        self.repo = self.make_repo("known")
        root = self.phantom("p")
        owner = root / digest("t-coord")
        leaf = owner / digest("t-worker")
        file = next(leaf.glob("*.json"))
        saved = {path: path.read_bytes() for path in leaf.iterdir()}

        def foreign(path, name, active):
            """Report another value of one stat field for one inode, as a mount or another user would cause."""
            inode = path.stat().st_ino

            def wrap(real):
                def call(*args, **kwargs):
                    info = real(*args, **kwargs)
                    if not active or info.st_ino != inode:
                        return info
                    fields = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
                    return SimpleNamespace(**dict(fields, **{name: fields[name] + 1}))
                return call
            return patch.multiple(os, stat=wrap(os.stat), fstat=wrap(os.fstat))

        for path, name in ((root, "st_uid"), (owner, "st_uid"), (leaf, "st_uid"), (file, "st_uid"),
                           (root, "st_dev"), (owner, "st_dev"), (leaf, "st_dev")):
            for apply in (False, True):
                for named in ((), (root.name,)):
                    with self.subTest(path=path.name[:8], name=name, apply=apply, named=bool(named)):
                        with foreign(path, name, [True]):
                            result = self.preview(named=named, apply=apply)
                        self.assertEqual(result["kept"], [dict(project=root.name, reason="unsafe-path")])
                        self.assertEqual((result["candidates"], result["counts"]["removed"]), ([], 0))
            if path != file:
                with self.subTest("after the scan", path=path.name[:8], name=name):
                    active = []
                    # The first directory that --apply creates is `.cleanup`, after the scan.
                    with foreign(path, name, active), self.before("os.mkdir", lambda: active.append(True)):
                        result = self.preview(apply=True)
                    self.assertTrue(active)
                    self.assertEqual(result["kept"], [dict(project=root.name, task=leaf.name, reason="unsafe-path")])
                    self.assertEqual((result["counts"]["removed"], result["leftovers"]), (0, []))
        self.assertEqual({path: path.read_bytes() for path in leaf.iterdir()}, saved)
        store_root = root.parent
        with foreign(store_root, "st_uid", [True]):
            for apply in (False, True):
                self.assertEqual(self.preview(named=[root.name], apply=apply)["kept"],
                                 [dict(project=root.name, reason="unsafe-path")])
                with self.assertRaisesRegex(Refusal, "storage-unavailable"):
                    self.preview(apply=apply)
        self.assertEqual({path: path.read_bytes() for path in leaf.iterdir()}, saved)

    def test_cleanup_apply_removes_named_tasks_and_names_its_entry(self):
        self.repo = self.make_repo("known")
        root, other = self.phantom("p", coordinator="real"), self.phantom("q", coordinator="real")
        self.phantom("p", coordinator="real", task="second")
        self.phantom("p", coordinator="more")
        inodes = {task.stat().st_ino for task in root.glob("*/*")}
        entries, rename = [], os.rename

        def moved(source, target, **handles):
            entries.append(cleanup.ENTRY.fullmatch(target))
            return rename(source, target, **handles)

        with patch("os.rename", moved):
            result = self.preview(named=[root.name], apply=True)
        self.assertEqual((result["applied"], result["counts"]), (True, dict(removed=3, finished=0, kept=0, remaining=0)))
        self.assertEqual({entry[1] for entry in entries}, {root.name})
        self.assertEqual({entry[2] for entry in entries}, {digest("real"), digest("more")})
        self.assertEqual({int(entry[3]) for entry in entries}, inodes)
        self.assertEqual((root.exists(), other.exists()), (False, True))
        self.assertEqual(self.preview(apply=True)["counts"]["removed"], 0)
        self.assertTrue(other.exists())

    def test_cleanup_finishes_an_interrupted_entry(self):
        self.repo = self.make_repo("known")

        class Stop(BaseException):
            pass

        def stop():
            raise Stop

        def fail():
            raise OSError("no space")

        for name, call in (("os.unlink", 1), ("os.unlink", 2), *(("os.rmdir", step) for step in (1, 2, 3))):
            for new_content in (False, True):
                root = self.phantom("p")
                with self.assertRaises(Stop), self.before(name, stop, call):
                    self.preview(apply=True)
                self.assertEqual([e["reason"] for e in self.preview()["leftovers"]], ["interrupted"])
                if new_content:
                    self.phantom("p", coordinator="t-coord", task="new")
                self.assertEqual(self.preview(apply=True)["counts"],
                                 dict(removed=0, finished=1, kept=int(new_content), remaining=0))
                self.assertEqual(root.exists(), new_content)
                shutil.rmtree(root, ignore_errors=True)
        self.phantom("p")
        with self.before("os.unlink", fail):
            result = self.preview(apply=True)
        self.assertEqual((result["counts"]["removed"], [e["reason"] for e in result["leftovers"]]), (0, ["interrupted"]))
        folder = self.home / ".t3-workflow-observations/.cleanup"
        entry, = folder.iterdir()
        handle = os.open(entry, os.O_RDONLY)
        fcntl.flock(handle, fcntl.LOCK_EX)
        self.assertEqual([e["reason"] for e in self.preview(apply=True)["leftovers"]], ["busy"])
        os.close(handle)

    def test_cleanup_keeps_entries_that_it_cannot_identify(self):
        self.repo = self.make_repo("known")
        folder = self.home / ".t3-workflow-observations/.cleanup"
        self.phantom("p")
        folder.mkdir(mode=0o700)
        wrong, nested = (folder / f"{'a' * 64}.{'b' * 64}.{inode}.0" for inode in (1, 2))
        wrong.mkdir(mode=0o700)
        nested.mkdir(mode=0o700)
        nested = nested.rename(folder / f"{'a' * 64}.{'b' * 64}.{nested.stat().st_ino}.1")
        (nested / "folder").mkdir()
        (folder / "note").write_text("x")
        reasons = {wrong.name: "inode-mismatch", nested.name: "unsafe-path", "note": "unsafe-path"}
        for apply in (False, True):
            result = self.preview(apply=apply)
            self.assertEqual({e["entry"]: e["reason"] for e in result["leftovers"]}, reasons)
        self.assertEqual(result["counts"], dict(removed=1, finished=0, kept=0, remaining=3))
        root = self.phantom("p")
        folder.chmod(0o755)
        result = self.preview(apply=True)
        self.assertEqual(result["leftovers"], [dict(entry=".cleanup", reason="unsafe-path")])
        self.assertEqual((result["counts"]["removed"], root.exists()), (0, True))

        def command(*args):
            return subprocess.run([sys.executable, "-B", ROOT / "scripts/t3-quality.py", "cleanup-phantoms", *args],
                                  text=True, capture_output=True, timeout=60)

        for args, code in ((("--repo", self.repo), 0), (("--repo", self.repo, "--apply"), 1)):
            run = command(*args)
            self.assertEqual((run.returncode, json.loads(run.stdout)["applied"]), (code, bool(code)))
        run = command("--repo", self.repo, "--protect-repo", self.home / "absent", "--apply")
        self.assertEqual((run.returncode, run.stdout), (1, ""))
        self.assertTrue(run.stderr.startswith("t3-quality: protection-unavailable: "), run.stderr)
        self.assertIn("stop every session", " ".join(command("--help").stdout.split()))

    def test_a_lock_belongs_to_the_live_directory_and_retries_share_one_budget(self):
        self.assertTrue(record(**self.args))
        folder = self.home / ".t3-workflow-observations" / "/".join(map(digest, self.scope))

        def move():
            folder.rename(self.home / f"moved-{time.monotonic_ns()}")

        for wait in (False, True):
            with patch.object(store, "_waited", 0.0), self.before("fcntl.flock", move):
                with directory(*self.scope, exclusive=True, wait=wait):
                    self.assertTrue(folder.is_dir())

        # macOS reports EINVAL for a new directory in a parent that is being removed.
        def removed():
            raise OSError(errno.EINVAL, "parent is being removed")

        with patch.object(store, "_waited", 0.0), self.before("os.mkdir", removed, call=3):
            self.assertTrue(record(**self.args))
        with self.before("fcntl.flock", move):
            later = time.time_ns() // 1_000_000 + 9 * 86_400_000
            self.assertEqual(prune(self.args["project"], 1, now=later)["scan"]["unreadable_or_busy_tasks"], 1)
        self.assertTrue(record(**self.args))

        def replaced():
            move()
            self.assertTrue(record(**self.args))

        with self.before("fcntl.flock", replaced), self.assertRaises(BlockingIOError):
            read_existing(folder)
        move()
        with self.assertRaises(FileNotFoundError):
            with directory(*self.scope, create=False):
                pass
        with patch.object(store, "_waited", 0.0), patch.object(store, "RETRY_SECONDS", 0.3), \
                directory("held", "c", "t", exclusive=True):
            started = time.monotonic()
            self.assertEqual([record(**dict(self.args, project="held", coordinator="c", task="t", event_id=str(i)))
                              for i in range(3)], [False] * 3)
            self.assertGreaterEqual(time.monotonic() - started, 0.3)
            self.assertGreaterEqual(store._waited, 0.3)
            attempts = []
            with patch("time.sleep", attempts.append):
                self.assertFalse(record(**dict(self.args, project="held", coordinator="c", task="t")))
            self.assertEqual(attempts, [])
