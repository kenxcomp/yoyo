"""Preview, protection and crash recovery for synthetic test observations."""
import json
import os
import shutil
import sys

from observation_support import ObservationFixture, ProcessBarrier, ROOT, SCRIPTS, age, digest, inventory


T_COORD, T_TASK = "t-coord", "t-worker"
FEEDBACK = {"v": 1, "kind": "feedback", "event_id": "operator:incident", "outcome": "clean"}


class PhantomCleanup(ObservationFixture):
    def synthetic(self):
        directory = self.tmp / "ac8"
        directory.mkdir()
        # Run the existing AC8 repository initializer as a bounded child.
        env = dict(self.env, PYTHONPATH=str(ROOT / "tests"))
        result = self.run_command([sys.executable, "-B", "-c",
                                   "import json,sys; from test_invocation_error import _init_repo; "
                                   "print(json.dumps(str(_init_repo(sys.argv[1])[0])))", directory], env=env)
        repo = self.tmp / "ac8/repo"
        self.assertEqual(self.json_ok(result), str(repo))
        def gate(*args):
            return self.script("t3-test-gate.py", *args, cwd=repo)
        self.assertEqual(gate("unlock-final", "--purpose", "direct-final", "--reason", "invocation").returncode, 0)
        failed = gate("run", "--final-check", "--", "nonexistent-lint-tool-xyz-99999", "--check")
        self.assertEqual(failed.returncode, 127, failed.stderr)
        corrected = gate("record-failure-cause", "--category", "invocation-error",
                         "--corrected-command", "python3 -B -m unittest discover -s .",
                         "--summary", "tool name typo", "--prevention", "use the repo test runner")
        self.assertEqual(corrected.returncode, 0, corrected.stderr)
        folder = self.task_path(repo, T_COORD, T_TASK)
        rows = self.rows(path=folder, kind="test")
        self.assertTrue(rows and len(rows) <= 11, "the real gate must create signature-sized records")
        self.assertTrue(any(row["data"]["outcome"] == "failed" for row in rows))
        self.assertTrue(any(row["data"].get("failure_cause") == "invocation-error"
                            and row["data"]["outcome"] == "diagnosed" for row in rows))
        age(folder, 240)
        return repo, folder

    def clone(self, original, name):
        repo = self.repository(name)
        folder = self.task_path(repo, T_COORD, T_TASK)
        shutil.copytree(original, folder)
        for parent in (folder.parent, folder.parents[1]):
            parent.chmod(0o700)
        for path in folder.iterdir():
            row = json.loads(path.read_text())
            path.write_text(json.dumps(dict(row, project=folder.parents[1].name)))
        age(folder, 240)
        return repo, folder

    def cleanup(self, *args, repo=None):
        return self.quality("cleanup-phantoms", *args, repo=repo)

    def cleanup_report(self, *args, repo=None):
        return self.json_ok(self.cleanup(*args, repo=repo),
                            "cleanup-phantoms must expose the preview and apply contract")

    def assert_refused(self, code, *args, repo=None):
        before = inventory(self.store)
        result = self.cleanup(*args, repo=repo)
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn(f"t3-quality: {code}:", result.stderr)
        self.assertEqual(inventory(self.store), before)

    def test_preview_changes_nothing(self):
        empty = self.cleanup_report()
        self.assertEqual((empty["candidates"], empty["kept"], empty["leftovers"]), ([], [], []))
        self.assertFalse(self.store.exists())
        _, folder = self.synthetic()
        before = inventory(self.store)
        report = self.cleanup_report()
        self.assertFalse(report["applied"])
        self.assertTrue(report["protection_complete"])
        self.assertRegex(report["prerequisite"].lower(), r"version|session|writer")
        self.assertTrue(report["limits"])
        self.assertEqual(report["candidates"], [{
            "project": folder.parents[1].name, "basis": "signature", "tasks": 1,
            "rows": {"quality/test": len(self.rows(path=folder))}, "waived": [],
        }])
        self.assertEqual(report["counts"], {"removed": 0, "finished": 0, "kept": 0, "remaining": 0})
        self.assertEqual(inventory(self.store), before)
        self.assertNotIn(str(self.tmp), json.dumps(report))
        self.assertNotIn(T_TASK, json.dumps(report))

    def test_signature_and_protections(self):
        original_repo, original = self.synthetic()
        protected = []
        for name in ("explicit", "strategy", "models", "linked"):
            protected.append(self.clone(original, name))
        (explicit, _), (strategy, _), (models, _), (linked, _) = protected
        checkout = self.tmp / "linked-protection"
        self.git(linked, "worktree", "add", "--detach", str(checkout))
        self.preferences(project={self.project_key(strategy): {}})
        model_prefs = self.prefs.with_name("model-settings.json")
        model_prefs.write_text(json.dumps({"version": 1, "global": {}, "projects": {self.project_key(models): {}},
                                               "threads": {}, "tasks": {}, "presets": {}}))
        model_prefs.chmod(0o600)
        cases = {}
        for reason in ("not-idle", "future", "empty", "pending", "malformed", "unknown-entry",
                       "signature-mismatch", "conflict", "orphan", "recent-mtime"):
            repo, folder = self.clone(original, reason)
            cases[reason] = folder
            row = sorted(folder.glob("*.json"))[0]
            if reason == "not-idle":
                age(folder, 23)
            elif reason == "future":
                age(folder, -2)
            elif reason == "recent-mtime":
                os.utime(row, None)
            elif reason == "empty":
                for file in folder.iterdir():
                    file.unlink()
            elif reason == "pending":
                (folder / "writer.pending").touch(mode=0o600)
            elif reason == "malformed":
                row.write_text("{")
            elif reason == "unknown-entry":
                (folder / "extra.txt").touch(mode=0o600)
            elif reason == "signature-mismatch":
                self.json_ok(self.import_quality(FEEDBACK, repo=repo, scope=T_COORD, task=T_TASK))
                age(folder, 25)
            else:
                event = {"v": 1, "kind": "test", "event_id": "audit-check", "stage": 2,
                         "outcome": "failed", "scope": "task-full"}
                self.json_ok(self.import_quality(event, repo=repo, scope=T_COORD, task=T_TASK))
                if reason == "conflict":
                    conflict = self.import_quality(dict(event, scope="repo-wide"), repo=repo, scope=T_COORD, task=T_TASK)
                    self.assertEqual(json.loads(conflict.stdout), {"accepted": 0, "rejected": 1})
                    self.assertEqual(len(list(folder.glob("*.conflict"))), 1)
                else:
                    self.json_ok(self.import_quality(event, repo=repo, scope=T_COORD, task=T_TASK))
                    replay, = folder.glob("*.replay")
                    replay.with_suffix(".json").unlink()
                age(folder, 25)
        before = inventory(self.store)
        report = self.cleanup_report("--protect-repo", explicit, "--protect-repo", checkout)
        self.assertEqual(inventory(self.store), before)
        self.assertEqual([row["project"] for row in report["candidates"]], [original.parents[1].name])
        kept = {row["project"]: row["reason"] for row in report["kept"]}
        for reason, folder in cases.items():
            with self.subTest(reason):
                want = {"future": "not-idle", "recent-mtime": "not-idle", "orphan": "malformed"}.get(reason, reason)
                self.assertEqual(kept[folder.parents[1].name], want)
        for _, folder in protected:
            self.assertEqual(kept[folder.parents[1].name], "protected")
        current = self.cleanup_report(repo=original_repo)
        self.assertIn({"project": original.parents[1].name, "reason": "protected"}, current["kept"])
        applied = self.cleanup_report("--apply", "--protect-repo", explicit, "--protect-repo", checkout)
        self.assertEqual(applied["counts"]["removed"], 1)
        self.assertFalse(original.exists())
        self.assertTrue(all(folder.is_dir() for folder in [*cases.values(), *(p[1] for p in protected)]))
        model_prefs.write_text("{")
        self.assertFalse(self.cleanup_report()["protection_complete"])
        self.assert_refused("protection-unavailable", "--apply")
        self.assert_refused("protection-unavailable", "--apply", "--protect-repo", self.tmp / "missing")

    def test_named_project(self):
        repo, signature = self.synthetic()
        self.cleanup_report()
        other, copy = self.clone(signature, "named-content-only")
        self.json_ok(self.import_quality(FEEDBACK, repo=other, scope=T_COORD, task=T_TASK))
        age(copy, 25)
        for protected_repo, folder, waived in (
            (repo, signature, ["known-repository"]),
            (self.repo, copy, ["content-signature"]),
        ):
            with self.subTest(waived=waived[0]):
                report = self.cleanup_report("--project", folder.parents[1].name, repo=protected_repo)
                self.assertEqual(report["candidates"][0]["waived"], waived)
        self.json_ok(self.import_quality(FEEDBACK, repo=repo))
        project = signature.parents[1]
        age(project, 25)
        before = inventory(self.store)
        report = self.cleanup_report("--project", project.name, repo=repo)
        candidate, = report["candidates"]
        self.assertEqual(set(candidate["waived"]), {"content-signature", "known-repository"})
        self.assertEqual({key: val for key, val in candidate.items() if key != "waived"}, {
            "project": project.name, "basis": "named", "tasks": 2,
            "rows": {"quality/feedback": 1, "quality/test": len(self.rows(path=signature))},
        })
        self.assertEqual(inventory(self.store), before)
        self.assert_refused("protected-project", "--project", project.name, "--protect-repo", repo, "--apply")
        self.assertEqual(self.cleanup("--project", "bad-digest", "--apply").returncode, 2)
        missing = "a" * 64
        self.assertEqual(self.cleanup_report("--project", missing)["kept"], [{"project": missing, "reason": "missing"}])
        fresh = self.task_path(repo)
        age(fresh, 23)
        self.assertEqual(self.cleanup_report("--project", project.name, "--apply")["kept"][0]["reason"], "not-idle")
        self.assertEqual(len(self.rows(path=project)), len(self.rows(path=signature)) + 1)
        age(fresh, 25)
        unknown = fresh / "unexpected"
        unknown.touch(mode=0o600)
        self.assertEqual(self.cleanup_report("--project", project.name, "--apply")["kept"][0]["reason"], "unknown-entry")
        unknown.unlink()
        self.assertEqual(self.cleanup_report("--project", project.name, "--apply")["counts"]["removed"], 2)
        self.assertFalse(project.exists())

    def test_unsafe_paths_are_kept(self):
        _, original = self.synthetic()
        self.cleanup_report()
        for level in ("file", "task", "coordinator", "project", "hardlink", "public", "root"):
            with self.subTest(level):
                _, folder = self.clone(original, f"unsafe-{level}")
                project = folder.parents[1].name
                row = sorted(folder.glob("*.json"))[0]
                path = {"file": row, "task": folder, "coordinator": folder.parent,
                        "project": folder.parents[1], "root": self.store}.get(level, row)
                outside = self.tmp / f"outside-{level}"
                if level == "public":
                    path.chmod(0o644)
                    outside = path
                elif level == "hardlink":
                    os.link(path, outside)
                else:
                    path.rename(outside)
                    path.symlink_to(outside, target_is_directory=outside.is_dir())
                before = inventory(outside)
                result = self.cleanup_report("--project", project, "--apply")
                self.assertIn("unsafe-path", [row["reason"] for row in result["kept"]])
                self.assertEqual(result["counts"]["removed"], 0)
                self.assertEqual(inventory(outside), before)
                if level == "root":
                    path.unlink()
                    outside.rename(path)

        _, folder = self.clone(original, "replaced-by-link")
        project = folder.parents[1].name
        child = self.barrier(folder, "before-lock")
        child.ready()
        outside = self.tmp / "outside-replacement"
        folder.rename(outside)
        folder.symlink_to(outside, target_is_directory=True)
        before = inventory(outside)
        result = self.json_ok(child.finish())
        self.assertEqual(result["counts"]["removed"], 0)
        self.assertIn(result["kept"][0]["reason"], ("changed", "unsafe-path"))
        self.assertEqual(inventory(outside), before)

    def barrier(self, folder, phase, needle=None):
        if needle is None:
            needle = folder.stat().st_ino if phase.endswith("-lock") else folder.name
        return ProcessBarrier(self, SCRIPTS / "t3-quality.py", phase, needle,
                              ("cleanup-phantoms", "--repo", self.repo, "--project",
                               folder.parents[1].name, "--apply"))

    def test_cleanup_keeps_concurrent_writers(self):
        _, original = self.synthetic()
        self.cleanup_report()
        for phase in ("before-lock", "before-rename", "after-rename"):
            for scope, task in ((T_COORD, T_TASK), (T_COORD, "sibling-task"), ("sibling-coord", T_TASK)):
                with self.subTest(phase=phase, scope=scope, task=task):
                    repo, folder = self.clone(original, f"race-{phase}-{scope}-{task}")
                    child = self.barrier(folder, phase)
                    child.ready()
                    if phase == "before-rename" and (scope, task) == (T_COORD, T_TASK):
                        writer = ProcessBarrier(
                            self, SCRIPTS / "t3-quality.py", "busy-lock", folder.stat().st_ino,
                            ("import", "--repo", repo, "--coordinator", scope, "--task", task),
                            payload=(json.dumps(FEEDBACK) + "\n").encode())
                        writer.ready()
                        child.release_child()
                        self.json_ok(child.finish(released=True))
                        self.assertEqual(self.json_ok(writer.finish()), {"accepted": 1, "rejected": 0})
                    else:
                        self.assertEqual(self.json_ok(self.import_quality(FEEDBACK, repo=repo, scope=scope, task=task)),
                                         {"accepted": 1, "rejected": 0})
                        result = self.json_ok(child.finish())
                        if phase == "before-lock":
                            self.assertIn("changed", [row["reason"] for row in result["kept"]])
                    observed = self.task_path(repo, scope, task)
                    self.assertEqual([row["data"]["outcome"] for row in self.rows(path=observed, kind="feedback")],
                                     ["clean"], "an accepted writer must remain visible in the live directory")

        repo, folder = self.clone(original, "reverse-publisher")
        writer = ProcessBarrier(self, SCRIPTS / "t3-quality.py", "after-lock", folder.stat().st_ino,
                                ("import", "--repo", repo, "--coordinator", T_COORD, "--task", T_TASK),
                                payload=(json.dumps(FEEDBACK) + "\n").encode())
        writer.ready()
        result = self.cleanup_report("--project", folder.parents[1].name, "--apply")
        self.assertIn("busy", [row["reason"] for row in result["kept"]])
        self.assertEqual(self.json_ok(writer.finish()), {"accepted": 1, "rejected": 0})

        age(folder, 25)
        cleanup = self.barrier(folder, "before-rename")
        cleanup.ready()
        self.assertEqual(cleanup.finish(proceed=False).returncode, 86)
        replay = self.import_quality(FEEDBACK, repo=repo, scope=T_COORD, task=T_TASK)
        self.assertEqual(self.json_ok(replay), {"accepted": 1, "rejected": 0})
        self.assertEqual(len(list(folder.glob("*.replay"))), 1)
        self.assertEqual(len(self.rows(path=folder, kind="feedback")), 1)
        self.writer_operations()
        self.busy_batch(original)
        self.verified_replay_after_interruption()

    def verified_replay_after_interruption(self):
        self.boot()
        self.launch()
        self.prepare()
        self.bind(initialize=False)
        selector = ("--group", self.group_id, "--task", self.task)
        original = self.quality("delivery-feedback", *selector, "--outcome", "clean")
        self.assertEqual(self.json_ok(original)["result"], "created")
        folder = self.task_path()
        age(folder, 25)
        child = self.barrier(folder, "before-rename")
        child.ready()
        self.assertEqual(child.finish(proceed=False).returncode, 86)
        replay = self.quality("delivery-feedback", *selector, "--outcome", "clean")
        self.assertEqual(self.json_ok(replay)["result"], "replayed")
        conflict = self.quality("delivery-feedback", *selector, "--outcome", "rollback")
        self.assertEqual(conflict.returncode, 1)
        self.assertEqual(json.loads(conflict.stdout)["result"], "conflict")
        self.assertEqual([row["data"]["outcome"] for row in self.rows(path=folder, kind="feedback")], ["clean"])

    def busy_batch(self, original):
        repo, folder = self.clone(original, "busy-batch")
        cleaner = self.barrier(folder, "before-rename")
        cleaner.ready()
        runner = r"""
import runpy, sys, time
script, *args = sys.argv[1:]
sys.argv = [script, *args]
start = time.monotonic()
try:
    runpy.run_path(script, run_name="__main__")
finally:
    print(time.monotonic() - start, file=sys.stderr)
"""
        payload = "".join(json.dumps(dict(FEEDBACK, event_id=f"busy:{i}")) + "\n" for i in range(3))
        result = self.run_command([sys.executable, "-B", "-c", runner, SCRIPTS / "t3-quality.py",
                                   "import", "--repo", repo, "--coordinator", T_COORD, "--task", T_TASK],
                                  payload=payload)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), {"accepted": 0, "rejected": 3})
        self.assertGreaterEqual(float(result.stderr.splitlines()[-1]), 1.7)
        self.assertLess(float(result.stderr.splitlines()[-1]), 5.5,
                        "three rejected publications must share one process retry budget")
        self.assertEqual(self.rows(path=folder, kind="feedback"), [])
        self.assertEqual(self.json_ok(cleaner.finish())["counts"]["removed"], 1)

    def record_contribution(self, repo):
        ids = dict(case="review-case", round="1")
        start = dict(ids, kind="cr_start", purpose="initial-full", slots=["reviewer"],
                     base="a" * 40, head="b" * 40)
        capture = self.script("t3-contribution.py", "capture", "--repo", repo,
                              payload=json.dumps(start) + "\n")
        self.assertEqual(self.json_ok(capture), {"accepted": 1, "rejected": 0})
        annotation = dict(ids, kind="context", problem="design", risk="high", verified=True,
                          proof="approved", base=start["base"], head=start["head"])
        folder = self.task_path(repo, "native-contributions-v1", ids["case"])
        return folder, json.dumps(annotation) + "\n"

    def operation(self, name, repo, folder, payload=None, *, phase=None):
        if name == "annotate":
            script = SCRIPTS / "t3-contribution.py"
            args = ("annotate", "--repo", repo)
        elif name == "prune":
            script = SCRIPTS / "t3-quality.py"
            args = ("prune", "--repo", repo, "--keep-days", "1", "--apply")
        else:
            script = "@observability"
            args = ("clear", "--project", self.project_key(repo), "--coordinator", T_COORD, "--task", T_TASK)
        if phase:
            return ProcessBarrier(self, script, phase, folder.stat().st_ino, args,
                                  payload=payload.encode() if payload else None)
        if script == "@observability":
            env = dict(self.env, PYTHONPATH=str(ROOT))
            return self.run_command([sys.executable, "-B", "-m", "observability", *args], env=env)
        return self.script(script.name, *args, payload=payload)

    def writer_operations(self):
        for operation in ("annotate", "prune", "clear"):
            for phase in ("before-lock", "before-rename", "after-rename", "reverse"):
                with self.subTest(operation=operation, phase=phase):
                    repo = self.repository(f"{operation}-{phase}")
                    if operation == "annotate":
                        folder, payload = self.record_contribution(repo)
                    else:
                        folder = self.task_path(repo, T_COORD, T_TASK)
                        self.json_ok(self.import_quality(FEEDBACK, repo=repo, scope=T_COORD, task=T_TASK))
                        payload = None
                    self.assertTrue(folder.is_dir())
                    age(folder, 25)
                    project = folder.parents[1]
                    if phase == "reverse":
                        writer = self.operation(operation, repo, folder, payload, phase="after-lock")
                        writer.ready()
                        response = self.cleanup_report("--project", project.name, "--apply")
                        self.assertIn("busy", [entry["reason"] for entry in response["kept"]])
                        self.assertEqual(writer.finish().returncode, 0)
                    else:
                        cleaner = self.barrier(folder, phase)
                        cleaner.ready()
                        if phase == "before-rename" and operation == "clear":
                            writer = self.operation(operation, repo, folder, phase="before-lock")
                            writer.ready()
                            self.json_ok(cleaner.finish())
                            # Clear must take a fresh inode or report that it
                            # cannot clear the old scope. No live rows may be lost.
                            result = writer.finish()
                            self.assertIn(result.returncode, (0, 2))
                            continue
                        result = self.operation(operation, repo, folder, payload)
                        if phase == "before-lock":
                            self.assertEqual(result.returncode, 0, result.stderr)
                            response = self.json_ok(cleaner.finish())
                            self.assertEqual(response["counts"]["removed"], 0)
                            self.assertIn("changed", [entry["reason"] for entry in response["kept"]])
                            if operation == "annotate":
                                self.assertEqual(len(self.rows(path=folder)), 2)
                        else:
                            if operation == "annotate":
                                self.assertEqual(self.json_ok_rejected(result), 1)
                            elif operation == "prune" and phase == "before-rename":
                                self.assertEqual(result.returncode, 1)
                                self.assertEqual(json.loads(result.stdout)["scan"]["unreadable_or_busy_tasks"], 1)
                            else:
                                self.assertEqual(result.returncode, 0, result.stderr)
                            self.assertEqual(self.json_ok(cleaner.finish())["counts"]["removed"], 1)

    def json_ok_rejected(self, result):
        self.assertEqual(result.returncode, 1, result.stderr)
        return json.loads(result.stdout)["rejected"]

    def test_interrupted_cleanup_is_finished(self):
        _, original = self.synthetic()
        self.cleanup_report()
        for phase, edge in (("before-lock", "changed"), ("before-rename", "unchanged"),
                            ("after-rename", "renamed"), ("unlink", "unlink"),
                            ("rmdir", "coordinator"), ("rmdir", "project"), ("rmdir", ".cleanup")):
            with self.subTest(phase=phase, edge=edge):
                repo, folder = self.clone(original, f"interrupt-{edge}")
                project, coord = folder.parents[1], folder.parent
                child = self.barrier(folder, phase, {"coordinator": coord.name,
                                     "project": project.name, ".cleanup": ".cleanup"}.get(edge))
                child.ready()
                if edge == "changed":
                    self.json_ok(self.import_quality(FEEDBACK, repo=repo, scope=T_COORD, task=T_TASK))
                if edge == "renamed":
                    self.json_ok(self.import_quality(FEEDBACK, repo=repo, scope=T_COORD, task="new-task"))
                before = inventory(folder)
                self.assertEqual(child.finish(proceed=False).returncode, 86)
                self.assertEqual(inventory(folder), before)
                preview = self.cleanup("--project", project.name)
                report = json.loads(preview.stdout)
                self.assertFalse(report["applied"])
                if phase in ("before-lock", "before-rename"):
                    self.assertEqual(report["leftovers"], [])
                    self.assertTrue(folder.is_dir())
                else:
                    self.assertIn("interrupted", [row["reason"] for row in report["leftovers"]])
                    self.assertFalse(folder.exists())
                    finished = self.cleanup_report("--project", project.name, "--apply")
                    self.assertEqual(finished["counts"]["finished"], 1)
                    self.assertEqual(finished["leftovers"], [])
                    if edge == "renamed":
                        self.assertEqual(len(self.rows(path=project, kind="feedback")), 1)
                    else:
                        self.assertFalse(project.exists())

        _, folder = self.clone(original, "two-applies")
        project = folder.parents[1].name
        child = self.barrier(folder, "after-rename")
        child.ready()
        busy = self.cleanup_report("--project", project, "--apply")
        self.assertEqual(busy["counts"]["finished"], 0)
        self.assertEqual([row["reason"] for row in busy["leftovers"]], ["busy"])
        self.assertEqual(self.json_ok(child.finish())["counts"]["remaining"], 0)

        _, folder = self.clone(original, "inode-mismatch")
        project = folder.parents[1].name
        child = self.barrier(folder, "after-rename")
        child.ready()
        self.assertEqual(child.finish(proceed=False).returncode, 86)
        entry, = (self.store / ".cleanup").iterdir()
        saved = self.tmp / "moved-cleanup-entry"
        entry.rename(saved)
        entry.mkdir(mode=0o700)
        (entry / "retain").write_text("replacement")
        (entry / "retain").chmod(0o600)
        inventory_before = inventory(entry)
        response = self.cleanup("--project", project, "--apply")
        self.assertEqual(response.returncode, 1)
        self.assertEqual(json.loads(response.stdout)["leftovers"],
                         [{"entry": entry.name, "reason": "inode-mismatch"}])
        self.assertEqual(inventory(entry), inventory_before)
