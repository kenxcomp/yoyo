"""Retry adoption and owner cleanup preserve checkout and candidate evidence."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
import http.client
import json
import shutil
import signal
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
from uuid import uuid4

from native_bridge_support import LockCase, ROOT, RetryCase, THREAD, isolated_fixture


class Adopting(RetryCase):
    def prepare(self, target, session, keep=True):
        params = {"kind": "adopt", "sessionId": session["id"], "winnerId": "c1", "keepOthers": keep}
        code, _, body = self.action("retry", "adopt.prepare", target, params)
        self.assertEqual(code, 200, body)
        data = body["data"]
        self.assertEqual(data["preview"]["keepOthers"], keep)
        return data, params

    def confirm(self, target, prepared, params, operation_id=None):
        return self.write_action("retry", "adopt.confirm", target, prepared["expected"], params,
                                 confirmation=prepared["confirmation"]["id"],
                                 operationId=operation_id or str(uuid4()))

    def test_two_steps_and_both_keep_choices(self):
        target = self.retry_target()
        for keep in (True, False):
            with self.subTest(keep=keep):
                _, session = self.retry_fixture()
                staged = self.checkout / "staged.txt"
                staged.write_text("staged value\n")
                self.git(self.checkout, "add", staged.name)
                staged.write_text("working value\n")
                before = self.store.load()
                prepared, params = self.prepare(target, session, keep)
                self.assertEqual(self.store.load(), before)
                result = self.confirm(target, prepared, params)
                self.assertEqual(result[0], 200, result[2])
                self.assertEqual(result[2]["data"]["operation"]["state"], "completed")
                live = self.session(session["id"])
                self.assertEqual(live["winnerId"], "c1")
                self.assertEqual((self.checkout / "sample.txt").read_text(), "change for c1\n")
                sibling = Path(session["candidates"][1]["worktreePath"])
                self.assertEqual(sibling.exists(), keep)
                backup = live["preAdoptRef"]
                self.assertEqual(self.git(self.checkout, "show", f"{backup}:sample.txt"), "baseline")
                self.assertEqual(self.git(self.checkout, "show", f"{backup}:staged.txt"), "working value")
                self.assertEqual(self.git(self.checkout, "show", f"{live['preAdoptIndexCommitSha']}:staged.txt"),
                                 "staged value")
                self.assertEqual(self.git(self.checkout, "show", ":staged.txt"), "staged value")
                self.assertEqual(staged.read_text(), "working value\n")
                with isolated_fixture(RetryCase) as owner:
                    _, parallel = owner.retry_fixture()
                    path = owner.checkout / staged.name
                    path.write_text("staged value\n")
                    owner.git(owner.checkout, "add", path.name)
                    path.write_text("working value\n")
                    owner.store.resolve_session(parallel["id"], outcome="selected", winner_id="c1",
                                                adopt=True, cleanup=False, record_metrics=False)
                    if not keep:
                        owner.store.cleanup_session_worktrees(parallel["id"])
                    reference = owner.session(parallel["id"])
                    for key in ("outcome", "winnerId", "status"):
                        self.assertEqual(live[key], reference[key])
                    self.assertEqual(self.git(self.checkout, "diff", "HEAD"),
                                     owner.git(owner.checkout, "diff", "HEAD"))
                    self.assertEqual(bool(live["candidates"][1]["worktreePath"]),
                                     bool(reference["candidates"][1]["worktreePath"]))
                self.git(self.checkout, "reset", "--hard", "HEAD")
                (self.checkout / "binary.dat").unlink()

    def test_changed_candidate_checkout_or_index_is_refused(self):
        target = self.retry_target()
        for change in ("candidate", "checkout", "index"):
            with self.subTest(change=change):
                _, session = self.retry_fixture()
                prepared, params = self.prepare(target, session)
                worktree = Path(session["candidates"][0]["worktreePath"])
                changed = worktree if change == "candidate" else self.checkout
                (changed / "sample.txt").write_text("new edit\n")
                if change == "index":
                    self.git(changed, "add", "sample.txt")
                    (changed / "sample.txt").write_text("baseline\n")
                before = self.store.load()
                index = (self.checkout / ".git/index").read_bytes()
                self.assert_http_error(self.confirm(target, prepared, params), 409, "state_changed")
                self.assertEqual(self.store.load(), before)
                self.assertEqual((self.checkout / ".git/index").read_bytes(), index)
                self.assertTrue(worktree.is_dir())
                self.git(self.checkout, "reset", "--hard", "HEAD")

    def test_parallel_attempts_adopt_once(self):
        _, session = self.retry_fixture()
        target = self.retry_target()
        first, params = self.prepare(target, session)
        second, _ = self.prepare(target, session)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda prepared: self.confirm(target, prepared, params), (first, second)))
        self.assertCountEqual([result[0] for result in results], [200, 409])
        conflict = next(result for result in results if result[0] == 409)
        self.assert_http_error(conflict, 409, "state_changed")
        self.assertEqual(self.session(session["id"])["winnerId"], "c1")


class Cleaning(RetryCase):
    def changed_candidate(self):
        _, session = self.retry_fixture(resolved=True)
        candidate = session["candidates"][0]
        worktree = Path(candidate["worktreePath"])
        (worktree / "sample.txt").write_text("work saved after adoption\n")
        return session, worktree

    def test_saved_result_survives_an_interrupted_cleanup(self):
        session, worktree = self.changed_candidate()
        index = (self.checkout / ".git/index").read_bytes()
        checkout_diff = self.git(self.checkout, "diff", "HEAD")
        script = """
import os
import sys
from retry import store
original = store.remove_worktree
def remove(repo, path, **kwargs):
    original(repo, path, **kwargs)
    os._exit(87)
store.remove_worktree = remove
store.RetryStore(sys.argv[1], sys.argv[2]).cleanup_session_worktrees(sys.argv[3])
"""
        result = subprocess.run([sys.executable, "-B", "-c", script, str(self.checkout), THREAD, session["id"]],
                                cwd=ROOT, env=self.bridge_env, timeout=15)
        self.assertEqual(result.returncode, 87, "Fixture must end directly after real removal")
        self.assertFalse(worktree.exists())
        candidate = self.session(session["id"])["candidates"][0]
        self.assertTrue(candidate.get("postCleanupRef"), "Save the post-cleanup ref before removing its worktree")
        self.assertEqual(self.git(self.checkout, "rev-parse", candidate["postCleanupRef"]), candidate["postCleanupSha"])
        self.assertEqual(self.git(self.checkout, "show", candidate["postCleanupRef"] + ":sample.txt"),
                         "work saved after adoption")
        self.assertIn("c2", self.store.cleanup_session_worktrees(session["id"])["cleanedWorktrees"])
        self.assertEqual((self.checkout / ".git/index").read_bytes(), index)
        self.assertEqual(self.git(self.checkout, "diff", "HEAD"), checkout_diff)
        with isolated_fixture(Recovering) as bridge:
            bridge.check_cleanup_cut("removal", "c1")

    def test_interrupted_removal_is_retained(self):
        from retry import store

        for missing_git in (False, True):
            with self.subTest(missing_git=missing_git):
                session, worktree = self.changed_candidate()
                real_remove = store.remove_worktree

                def partial_remove(repo, path, **fields):
                    if Path(path) != worktree:
                        return real_remove(repo, path, **fields)
                    (worktree / "sample.txt").unlink()
                    if missing_git:
                        (worktree / ".git").unlink()
                    raise OSError("Sample interrupted removal")

                with patch.object(store, "remove_worktree", side_effect=partial_remove):
                    interrupted = self.store.cleanup_session_worktrees(session["id"])
                self.assertIn("c1", interrupted["retainedWorktrees"])
                saved = self.session(session["id"])["candidates"][0]
                repeated = self.store.cleanup_session_worktrees(session["id"])
                self.assertIn("c1", repeated["retainedWorktrees"],
                              "Retain the partial directory when it no longer matches the saved result")
                self.assertTrue(worktree.is_dir())
                self.assertEqual(self.git(self.checkout, "rev-parse", saved["postCleanupRef"]),
                                 saved["postCleanupSha"])
                self.git(self.checkout, "reset", "--hard", "HEAD")
                (self.checkout / "binary.dat").unlink()


    def test_bridge_cleanup_keeps_foreign_registrations(self):
        _, session = self.retry_fixture()
        foreign = self.sandbox / "foreign-worktree"
        self.git(self.checkout, "worktree", "add", "-b", "sample-foreign", str(foreign), "HEAD")
        shutil.rmtree(foreign)
        registrations = self.git(self.checkout, "worktree", "list", "--porcelain")
        self.assertIn(f"worktree {foreign}", registrations)
        target = self.retry_target()
        prepared, params = Adopting.prepare(self, target, session, keep=False)
        result = Adopting.confirm(self, target, prepared, params)
        self.assertEqual(result[0], 200, result[2])
        cleanup = result[2]["data"]["operation"]["result"]["cleanup"]
        self.assertEqual(cleanup["state"], "complete")
        self.assertIn(f"worktree {foreign}", self.git(self.checkout, "worktree", "list", "--porcelain"))
        self.assertEqual((self.checkout / "sample.txt").read_text(), "change for c1\n")


class Recovering(LockCase):
    prepare = Adopting.prepare
    confirm = Adopting.confirm

    def interrupted(self, boundary, *, keep=True, session=None, legacy_marker=False, before_restart=None):
        if session is None:
            _, session = self.retry_fixture()
        shim = self.sandbox / "shim"
        if shim.exists():
            shutil.rmtree(shim)
        if boundary in ("pending", "writeStarted", "resolved", "final record"):
            point = "resolved" if boundary == "final record" else boundary
            marker, release = self.replace_barrier(self.store.path, after=boundary != "final record",
                                                  record=(session["id"], point))
        else:
            argv, after = {
                "candidate pin": (("update-ref", f"refs/t3-snapshots/{session['id']}-c1"), True),
                # The owner merges in a temporary index first. This one writes to the checkout.
                "apply": (("apply", "--index"), False),
                "worktree removal": (("worktree", "remove"), True),
            }[boundary]
            marker, release = self.git_barrier(argv, after=after)
        target = self.retry_target()
        prepared, params = self.prepare(target, session, keep)
        operation_id = str(uuid4())
        with ThreadPoolExecutor(max_workers=1) as pool:
            call = pool.submit(self.confirm, target, prepared, params, operation_id)
            try:
                self.wait(lambda: marker.exists() and marker.stat().st_size > 0,
                          f"Adoption must reach {boundary}")
                os_pid = int(marker.read_text())
                os.kill(os_pid, signal.SIGKILL)
                with self.assertRaises((http.client.RemoteDisconnected, ConnectionResetError)):
                    call.result(timeout=45)
            finally:
                release.touch()
        if legacy_marker:
            data = self.store.load()
            owner = next(row for row in data["sessions"] if row["id"] == session["id"])
            self.assertIs(owner["pendingResolution"].pop("writeStarted"), True)
            self.store.path.write_text(json.dumps(data))
            self.assertNotIn("writeStarted", self.session(session["id"])["pendingResolution"])
        if before_restart is not None:
            before_restart(self)
        self.start_bridge()
        self.pair()
        target["checkoutId"] = self.registered_checkout(self.checkout)
        return target, session, operation_id

    @contextmanager
    def fresh_cut(self, boundary, **kwargs):
        with isolated_fixture(Recovering) as sample:
            yield sample, *sample.interrupted(boundary, **kwargs)

    def test_every_row_of_the_table_and_its_offers(self):
        rows = (
            ("candidate pin", "error", "failed", "unchanged", ["adopt"], "adopt", False, True),
            ("pending", "uncertain", "interrupted", "resumable", ["resume", "cancel"], "resume", False, True),
            ("pending", "uncertain", "interrupted", "resumable", ["resume", "cancel"], "cancel", False, True),
            ("final record", "uncertain", "uncertain", "uncertain", ["finalize", "abandon"], "finalize", False, True),
            ("writeStarted", "uncertain", "uncertain", "uncertain", ["finalize", "abandon"], "abandon", True, True),
            ("final record", "uncertain", "uncertain", "uncertain", ["finalize", "abandon"], "abandon", False, True),
            ("resolved", "ok", "completed", "adopted", ["cleanup"], "cleanup", False, False),
        )
        for boundary, envelope, state, disposition, offers, action, legacy, keep in rows:
            with self.subTest(boundary=boundary, action=action, legacy=legacy), self.fresh_cut(
                    boundary, keep=keep, legacy_marker=legacy) as cut:
                sample, target, session, operation_id = cut
                operation = sample.get(f"operations/{operation_id}", envelope)["data"]["operation"]
                self.assertEqual(operation["state"], state)
                self.assertEqual(operation["result"]["state"], disposition)
                self.assertEqual(operation["offers"], offers)
                params = {"kind": action, "sessionId": session["id"]}
                if action == "adopt":
                    params.update(winnerId="c1", keepOthers=True)
                code, _, prepare = sample.action("retry", "adopt.prepare", target, params)
                self.assertEqual(code, 200, prepare)
                before = sample.session(session["id"])
                before_diff = sample.git(sample.checkout, "diff", "HEAD")
                result = sample.confirm(target, prepare["data"], params)
                if action == "abandon" and boundary == "final record":
                    sample.assert_http_error(result, 409, "owner_refused")
                    self.assertEqual(sample.session(session["id"]), before)
                    self.assertEqual(sample.git(sample.checkout, "diff", "HEAD"), before_diff)
                    continue
                self.assertEqual(result[0], 200, result[2])
                owner = sample.session(session["id"])
                self.assertFalse(owner.get("pendingResolution"))
                if action in ("abandon", "cancel"):
                    self.assertEqual(owner["outcome"], "cancelled")
                    self.assertEqual(sample.git(sample.checkout, "diff", "HEAD"), before_diff)
                else:
                    self.assertEqual(owner["winnerId"], "c1")
                    self.assertEqual((sample.checkout / "sample.txt").read_text(), "change for c1\n")
                if action == "cleanup":
                    self.assertFalse(any(Path(row["worktreePath"]).exists() for row in session["candidates"]))

    def test_process_ends_at_each_durable_boundary(self):
        rows = (
            ("candidate pin", "error", "failed", "unchanged"),
            ("pending", "uncertain", "interrupted", "resumable"),
            ("writeStarted", "uncertain", "uncertain", "uncertain"),
            ("apply", "uncertain", "uncertain", "uncertain"),
            ("resolved", "ok", "completed", "adopted"),
            ("worktree removal", "ok", "completed", "adopted"),
        )
        for boundary, envelope, state, disposition in rows:
            with self.subTest(boundary=boundary), self.fresh_cut(boundary, keep=boundary != "worktree removal") as cut:
                sample, _, _, operation_id = cut
                result = sample.get(f"operations/{operation_id}", envelope)["data"]["operation"]
                self.assertEqual((result["state"], result["result"]["state"]), (state, disposition))

        for stage in ("pin", "record", "removal", "inside removal"):
            for candidate_id in ("c1", "c2"):
                with self.subTest(cleanup=stage, candidate=candidate_id), isolated_fixture(Recovering) as sample:
                    sample.check_cleanup_cut(stage, candidate_id)

    def check_cleanup_cut(self, stage, candidate_id):
        _, session = self.retry_fixture()
        worktrees = {row["id"]: row["worktreePath"] for row in session["candidates"]}
        foreign = self.sandbox / "stale-unrelated"
        self.git(self.checkout, "worktree", "add", "-b", "unrelated-cleanup", str(foreign), "HEAD")
        registration = Path(self.git(foreign, "rev-parse", "--absolute-git-dir")) / "gitdir"
        os.utime(registration, (1, 1))
        shutil.rmtree(foreign)
        prune = subprocess.run(
            ["git", "-C", self.checkout, "worktree", "prune", "--dry-run", "--verbose"],
            env=self.bridge_env, capture_output=True, text=True, timeout=45,
        )
        self.assertEqual(prune.returncode, 0, prune.stderr)
        self.assertIn(registration.parent.name, prune.stdout + prune.stderr)
        marker = self.sandbox / "cleanup-cut"
        self.bridge_env["SAMPLE_CLEANUP_CUT"] = json.dumps([
            stage, candidate_id, str(marker), str(self.store.path), session["id"], worktrees,
        ])
        self.install_shim("""
import json, os, subprocess, sys, time
from pathlib import Path
stage, candidate, marker, state_path, session_id, worktrees = json.loads(os.environ['SAMPLE_CLEANUP_CUT'])
marker = Path(marker)
replace = os.replace
run = subprocess.run
late_edits = False
def cut():
    marker.write_text(str(os.getpid()))
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        time.sleep(0.02)
def after_record(source, destination, *args, **kwargs):
    global late_edits
    result = replace(source, destination, *args, **kwargs)
    if sys.argv[-1:] == ['serve'] and os.fsdecode(destination) == state_path:
        records = json.loads(Path(state_path).read_text())['sessions']
        owner = next((row for row in records if row['id'] == session_id), None)
        if owner and owner.get('outcome') and not owner.get('pendingResolution'):
            if not late_edits and not marker.exists():
                for identity, path in worktrees.items():
                    Path(path, 'late-edit.txt').write_text('Late result for ' + identity)
                late_edits = True
            saved = next(row for row in owner['candidates'] if row['id'] == candidate)
            if stage == 'record' and saved.get('postCleanupRef') and not marker.exists():
                cut()
    return result
def around_git(*args, **kwargs):
    argv = args[0] if args else kwargs.get('args')
    active = sys.argv[-1:] == ['serve'] and late_edits and isinstance(argv, (list, tuple))
    command = list(map(str, argv)) if active else []
    remove = ('worktree' in command and 'remove' in command and worktrees[candidate] in command)
    if active and remove and stage == 'inside removal':
        Path(worktrees[candidate], 'late-edit.txt').unlink()
        cut()
    result = run(*args, **kwargs)
    if active and result.returncode == 0:
        if (stage == 'pin' and 'update-ref' in command
                and any(value.endswith('/' + session_id + '-' + candidate + '-post') for value in command)):
            cut()
        if stage == 'removal' and remove:
            cut()
    return result
os.replace = after_record
subprocess.run = around_git
""")
        target = self.retry_target()
        prepared, params = self.prepare(target, session, keep=False)
        operation_id = str(uuid4())
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.confirm, target, prepared, params, operation_id)
            self.wait(lambda: marker.exists() and marker.stat().st_size > 0, "Cleanup must reach the stated boundary")
            os.kill(int(marker.read_text()), signal.SIGKILL)
            with self.assertRaises((http.client.RemoteDisconnected, ConnectionResetError)):
                pending.result(timeout=45)
        before = self.owner_inventory()
        ref = f"refs/t3-snapshots/{session['id']}-{candidate_id}-post"
        tip = self.git(self.checkout, "rev-parse", ref)
        self.assertEqual(self.git(self.checkout, "show", f"{tip}:late-edit.txt"),
                         f"Late result for {candidate_id}")
        self.start_bridge()
        self.pair()
        target["checkoutId"] = self.registered_checkout(self.checkout)
        operation = self.get(f"operations/{operation_id}")["data"]["operation"]
        self.assertEqual(operation["state"], "completed")
        self.assertEqual(operation["result"]["cleanup"]["state"], "incomplete")
        self.assertEqual(operation["offers"], ["cleanup"])
        self.assertEqual(self.owner_inventory(), before)
        params = {"kind": "cleanup", "sessionId": session["id"]}
        status, _, data = self.action("retry", "adopt.prepare", target, params)
        self.assertEqual(status, 200, data)
        status, _, body = self.confirm(target, data["data"], params)
        self.assertEqual(status, 200, body)
        result = body["data"]["operation"]["result"]["cleanup"]
        self.assertEqual(result["state"], "incomplete" if stage == "inside removal" else "complete")
        if stage == "inside removal":
            self.assertIn(candidate_id, result["retained"])
        if stage != "pin":
            self.assertEqual(self.git(self.checkout, "rev-parse", ref), tip)
        for identity, path in worktrees.items():
            saved = f"refs/t3-snapshots/{session['id']}-{identity}-post"
            self.assertEqual(self.git(self.checkout, "show", f"{saved}:late-edit.txt"),
                             f"Late result for {identity}")
            self.assertEqual(Path(path).is_dir(), stage == "inside removal" and identity == candidate_id)
        self.assertIn(f"worktree {foreign}", self.git(self.checkout, "worktree", "list", "--porcelain"))
        self.assertEqual((self.checkout / ".git/index").read_bytes(), before[3])
        self.assertEqual((self.checkout / "sample.txt").read_text(), "change for c1\n")

    def test_interrupted_keep_others_never_removes_a_candidate(self):
        target, session, operation_id = self.interrupted("final record", keep=True)
        original = self.get(f"operations/{operation_id}", "uncertain")["data"]["operation"]
        self.assertEqual(original["state"], "uncertain")
        self.assertEqual((self.checkout / "sample.txt").read_text(), "change for c1\n")
        params = {"kind": "finalize", "sessionId": session["id"]}
        code, _, response = self.action("retry", "adopt.prepare", target, params)
        self.assertEqual(code, 200, response)
        before = self.git(self.checkout, "diff", "HEAD")
        result = self.confirm(target, response["data"], params)
        self.assertEqual(result[0], 200, result[2])
        operation = result[2]["data"]["operation"]
        self.assertEqual(operation["state"], "completed")
        self.assertEqual(operation["result"]["cleanup"]["state"], "not_requested")
        self.assertEqual(self.git(self.checkout, "diff", "HEAD"), before)
        self.assertTrue(all(Path(candidate["worktreePath"]).is_dir() for candidate in session["candidates"]))

    def test_resume_applies_the_pinned_result(self):
        target, session, _ = self.interrupted("pending")
        pending = self.session(session["id"])["pendingResolution"]
        path = Path(session["candidates"][0]["worktreePath"])
        (path / "sample.txt").write_text("Later candidate edit\n")
        params = {"kind": "resume", "sessionId": session["id"]}
        code, _, response = self.action("retry", "adopt.prepare", target, params)
        self.assertEqual(code, 200, response)
        prepared = response["data"]
        self.assertEqual(prepared["preview"]["resultSha"], pending["resultSha"])
        self.assertTrue(prepared["preview"]["candidateEdited"])
        result = self.confirm(target, prepared, params)
        self.assertEqual(result[0], 200, result[2])
        self.assertEqual(result[2]["data"]["operation"]["state"], "completed")
        self.assertEqual((self.checkout / "sample.txt").read_text(), "change for c1\n")

    def test_lost_journal_end_is_attributed_to_one_operation(self):
        _, session, earlier_id = self.interrupted("candidate pin")
        self.bridge_command("stop", outcome="stopped")
        _, _, operation_id = self.interrupted("resolved", session=session)
        owner = self.session(session["id"])
        reservations = []
        for identifier in (earlier_id, operation_id):
            journal, = self.runtime_directory.glob(f"operations/*/{identifier}.json")
            resources = json.loads(journal.read_text())["resources"]
            self.assertEqual(resources["sessionId"], session["id"])
            self.assertTrue(resources["backupId"])
            reservations.append(resources["backupId"])
        self.assertNotEqual(*reservations)
        self.assertTrue(owner["preAdoptRef"].endswith("/" + reservations[1]))
        operation = self.get(f"operations/{operation_id}")["data"]["operation"]
        self.assertEqual(operation["state"], "completed")
        self.assertEqual(operation["operationId"], operation_id)
        self.assertEqual(operation["result"]["preAdoptRef"], owner["preAdoptRef"])
        self.assertEqual(operation["result"]["winnerId"], owner["winnerId"])
        earlier = self.get(f"operations/{earlier_id}", "error")["data"]["operation"]
        self.assertEqual(earlier["state"], "failed")
        self.assertEqual(earlier["result"]["state"], "ended_otherwise")
        self.assertEqual(earlier["result"]["outcome"], owner["outcome"])

    def test_cancelled_or_other_winner_is_never_adopted(self):
        for outcome in ("cancelled", "selected"):
            boundary = "pending" if outcome == "cancelled" else "candidate pin"
            with self.subTest(outcome=outcome), self.fresh_cut(boundary) as cut:
                sample, _, session, operation_id = cut
                sample.store.resolve_session(session["id"], outcome=outcome, cleanup=False,
                                             winner_id="c2" if outcome == "selected" else "")
                result = sample.get(f"operations/{operation_id}", "error")["data"]["operation"]
                self.assertEqual(result["state"], "failed")
                self.assertEqual(result["result"]["state"], "ended_otherwise")
                self.assertEqual(result["result"]["outcome"], outcome)
                self.assertEqual(result["offers"], [])
