"""Standing rules store: digests, scopes, durability and safe locations. Test names carry the SR-I-n invariant."""
from contextlib import contextmanager
import errno
import fcntl
import json
import os
from pathlib import Path
import select
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from home_isolation import isolate_home
from standing import authority, context, dossier, location, registry, schema, store

AUTO_STATE = ROOT / "scripts/t3-autonomous-state.sh"
CLI = ROOT / "scripts/t3-standing.py"
SESSION = "auto-example-0001"


class StandingCase(unittest.TestCase):
    """Temporary HOME, state root and repository. Nothing here touches real state."""

    def setUp(self):
        isolate_home(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.base = self.tmp / "state"
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and not k.startswith("T3_")}
        env.update(HOME=str(self.tmp / "home"), T3_AUTONOMOUS_STATE_DIR=str(self.base))
        (self.tmp / "home").mkdir()
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = self.make_repo("repo")
        self.ctx = context.resolve(self.repo)

    def run_cmd(self, *cmd, cwd=None, code=0, **kwargs):
        proc = subprocess.run([str(item) for item in cmd], cwd=cwd or self.repo, capture_output=True, text=True,
                              timeout=60, **kwargs)
        self.assertEqual(proc.returncode, code, f"{cmd}\n{proc.stdout}\n{proc.stderr}")
        return proc.stdout

    def make_repo(self, name):
        repo = self.tmp / name
        repo.mkdir()
        self.run_cmd("git", "init", "-q", "-b", "main", ".", cwd=repo)
        self.run_cmd("git", "config", "user.email", "test@example.invalid", cwd=repo)
        self.run_cmd("git", "config", "user.name", "Test", cwd=repo)
        self.run_cmd("git", "commit", "-q", "--allow-empty", "-m", "base", cwd=repo)
        return repo

    def cli(self, *args, code=0, cwd=None):
        return json.loads(self.run_cmd(sys.executable, "-I", "-B", CLI, *args, cwd=cwd, code=code))

    def auto(self, *args, code=0, cwd=None):
        out = self.run_cmd("bash", AUTO_STATE, *args, cwd=cwd, code=code)
        return dict(line.split("=", 1) for line in out.splitlines())

    def rule(self, category="product-fork", scope="project", ctx=None):
        ctx = ctx or self.ctx
        rules = store.create_rule(ctx, category, scope, store.read_rules(ctx).digest, session_id=SESSION)
        return rules.scoped(ctx.project_key, scope)[category]

    def dossier(self, category="product-fork", action=None, **fields):
        action = action or {"kind": "choice", "outcome": "Export CSV files."}
        data = {
            "schemaVersion": 1, "category": category, "threadId": "thread-1", "threadLink": "",
            "summary": "Choose the export format.",
            "availableOptions": [{"label": "CSV", "action": action},
                                 {"label": "JSON", "action": {"kind": "choice", "outcome": "Export JSON files."}}],
            "recommendedChoice": "CSV", "rationale": "Existing consumers read CSV.",
            "evidence": {"consumer": "import.py:12"}, "effects": [], **fields}
        return data

    def parsed(self, *args, **kwargs):
        return dossier.parse(json.dumps(self.dossier(*args, **kwargs)).encode())

    def authorize(self, value=None, key="key-1", risk="medium"):
        """The store part of an ungrouped authorization, without the evaluator."""
        identity = {"projectKey": self.ctx.project_key, "threadId": "thread-1", "dedupeKey": key}
        with authority.release_guard(self.ctx) as guard:
            return guard.authorize(value or self.parsed(), path="ungrouped", identity=identity, risk_level=risk,
                                   kinds=("choice",))

    def disabled_session(self, name="default", **fields):
        """The identity fields that every release writes into a disabled session file."""
        return json.dumps({"schemaVersion": 1, "enabled": False, "status": "disabled", "sessionId": SESSION,
                           "projectKey": self.ctx.project_key, "coordinatorKey": name, **fields})

    def receipts(self):
        folder = self.base / self.ctx.project_key / "standing-audit"
        return sorted(item.name for item in folder.glob("SA-*.json")) if folder.is_dir() else []

    def mode(self, path):
        return stat.S_IMODE(path.stat().st_mode)


class RulesTest(StandingCase):
    def test_reading_without_a_store_creates_nothing(self):
        rules = store.read_rules(self.ctx)
        self.assertEqual((rules.digest, rules.rows(self.ctx.project_key)), ("absent", []))
        self.assertIsNone(authority.match(self.ctx, "product-fork"))
        self.assertEqual(store.list_receipts(self.ctx), (0, [], 0))
        with self.assertRaises(store.RuleNotFound):
            store.revoke_rule(self.ctx, "product-fork", "project", "absent")
        self.assertFalse(self.base.exists())

    def test_registry_matches_the_frozen_schemas(self):
        eligible = {name for name in registry.CATEGORIES if registry.eligible(name)}
        rules = schema.load("standing-rules.schema.json")["$defs"]["ruleset"]["properties"]
        receipts = schema.load("standing-audit.schema.json")["properties"]["category"]["enum"]
        self.assertEqual(eligible, set(rules))
        self.assertEqual(eligible, set(receipts))

    def test_create_move_and_revoke_keep_identity_and_modes(self):
        first = self.rule()
        self.assertEqual((self.mode(self.base / "standing"), self.mode(self.base / "standing/rules.json")),
                         (0o700, 0o600))
        digest = store.read_rules(self.ctx).digest
        moved = store.move_rule(self.ctx, "product-fork", "project", "global", digest)
        rule = moved.data["global"]["product-fork"]
        self.assertEqual((rule["ruleId"], rule["revision"], moved.data["projects"]), (first["ruleId"], 2, {}))
        gone = store.revoke_rule(self.ctx, "product-fork", "global", moved.digest)
        self.assertIsNone(gone.effective)
        self.assertIsNone(authority.match(self.ctx, "product-fork"))
        self.assertNotEqual(self.rule()["ruleId"], first["ruleId"])

    def test_project_rule_wins_and_stays_in_its_project(self):
        shared, own = self.rule(scope="global"), self.rule(scope="project")
        other = context.resolve(self.make_repo("other"))
        self.assertEqual(authority.match(self.ctx, "product-fork").rule_id, own["ruleId"])
        self.assertEqual(authority.match(other, "product-fork").rule_id, shared["ruleId"])
        rows = store.read_rules(self.ctx).rows(self.ctx.project_key)
        self.assertEqual([(row["scope"], row["hidden"]) for row in rows], [("project", False), ("global", True)])
        result = store.revoke_rule(self.ctx, "product-fork", "project", store.read_rules(self.ctx).digest)
        self.assertEqual(result.effective, "global")

    def test_refused_writes_change_nothing(self):
        self.rule()
        self.rule(scope="global")
        before = (self.base / "standing/rules.json").read_bytes()
        digest = store.read_rules(self.ctx).digest
        cases = (
            (store.StaleRules, lambda: store.revoke_rule(self.ctx, "product-fork", "project", "absent")),
            (store.StaleRules, lambda: store.create_rule(self.ctx, "p0-defect", "project", "0" * 64,
                                                         session_id=SESSION)),
            (store.ScopeConflict, lambda: store.create_rule(self.ctx, "product-fork", "project", digest,
                                                            session_id=SESSION)),
            (store.ScopeConflict, lambda: store.move_rule(self.ctx, "product-fork", "project", "global", digest)),
            (store.RuleNotFound, lambda: store.move_rule(self.ctx, "p0-defect", "project", "global", digest)),
            (store.IneligibleCategory, lambda: store.create_rule(self.ctx, "pr-auto-merge", "global", digest,
                                                                 session_id=SESSION)),
        )
        for error, call in cases:
            with self.subTest(error=error.__name__), self.assertRaises(error):
                call()
        self.assertEqual((self.base / "standing/rules.json").read_bytes(), before)

    def test_two_processes_never_lose_an_update(self):
        code = """
import sys
sys.path.insert(0, sys.argv[1])
from standing import context, store
ctx = context.resolve(sys.argv[2])
sys.stdin.readline()
for category in sys.argv[3:]:
    while True:
        try:
            store.create_rule(ctx, category, "project", store.read_rules(ctx).digest, session_id="auto-example-0001")
            break
        except store.StaleRules:
            pass
"""
        names = [name for name in registry.CATEGORIES if registry.eligible(name)]
        halves = (names[::2], names[1::2])
        procs = [subprocess.Popen([sys.executable, "-B", "-c", code, ROOT, self.repo, *half], stdin=subprocess.PIPE)
                 for half in halves]
        for proc in procs:
            proc.stdin.write(b"go\n")
            proc.stdin.close()
        self.assertEqual([proc.wait(60) for proc in procs], [0, 0])
        rules = store.read_rules(self.ctx).data["projects"][self.ctx.project_key]
        self.assertEqual(set(rules), set(names))

    def test_damaged_or_unsafe_rules_refuse_and_are_never_reset(self):
        self.rule()
        path = self.base / "standing/rules.json"
        good = path.read_text()
        hand_written = json.loads(good)
        hand_written["global"]["pr-auto-merge"] = dict(hand_written["projects"][self.ctx.project_key]["product-fork"])
        broken = {
            "truncated": good[:-20], "other version": good.replace('"schemaVersion":1', '"schemaVersion":2'),
            "duplicate key": good.replace('{"global"', '{"global":{},"global"'), "merge rule": json.dumps(hand_written),
            "boolean version": good.replace('"schemaVersion":1', '"schemaVersion":true'),
        }
        for name, text in broken.items():
            self.assertNotEqual(text, good, name)
            path.write_text(text)
            for call in (lambda: authority.match(self.ctx, "product-fork"), self.authorize, self.rule):
                with self.subTest(name), self.assertRaises(store.CorruptStore):
                    call()
            self.assertEqual(path.read_text(), text)
        path.write_text(good)
        path.chmod(0o644)
        with self.assertRaises(location.UnsafeLocation):
            authority.match(self.ctx, "product-fork")
        path.unlink()
        (self.tmp / "elsewhere.json").write_text(good)
        path.symlink_to(self.tmp / "elsewhere.json")
        with self.assertRaises(location.UnsafeLocation):
            authority.match(self.ctx, "product-fork")
        self.assertEqual(self.receipts(), [])


class DurabilityTest(StandingCase):
    """SR-I-4: nothing is authorized or acknowledged before every directory up to the root is synced."""

    def setUp(self):
        super().setUp()
        self.base = self.tmp / "a/b/state"
        os.environ["T3_AUTONOMOUS_STATE_DIR"] = str(self.base)
        self.ctx = context.resolve(self.repo)
        self.rule()

    def directory_syncs(self, call, fail_at=None):
        """Run call and return the inodes of the directories it synced; optionally fail the n-th one."""
        seen, real = [], os.fsync

        def fsync(fd):
            info = os.fstat(fd)
            if stat.S_ISDIR(info.st_mode):
                seen.append((info.st_dev, info.st_ino))
                if len(seen) - 1 == fail_at:
                    raise OSError(5, "sync failed")
            real(fd)
        with mock.patch.object(location.os, "fsync", fsync):
            result = call()
        return seen, result

    def chain(self, path):
        return [(item.stat().st_dev, item.stat().st_ino) for item in (path, *path.parents)]

    def interrupt_after_link(self):
        """Kill a real process between the link and its first directory sync."""
        code = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
from standing import authority, context, dossier, location
real = os.link
def link(*args, **kwargs):
    real(*args, **kwargs)
    os._exit(9)
location.os.link = link
ctx = context.resolve(sys.argv[2])
identity = {"projectKey": ctx.project_key, "threadId": "thread-1", "dedupeKey": "key-1"}
with authority.release_guard(ctx) as guard:
    guard.authorize(dossier.parse(sys.argv[3].encode()), path="ungrouped", identity=identity, risk_level="medium",
                    kinds=("choice",))
"""
        self.run_cmd(sys.executable, "-B", "-c", code, ROOT, self.repo, json.dumps(self.dossier()), code=9)
        self.assertEqual(len(self.receipts()), 1)

    def test_sr_i_4_reused_receipt_passes_the_whole_barrier(self):
        self.interrupt_after_link()
        chain = self.chain(self.base / self.ctx.project_key / "standing-audit")
        for index in range(len(chain)):
            with self.subTest(failing=index), self.assertRaises(OSError):
                self.directory_syncs(self.authorize, fail_at=index)
        seen, result = self.directory_syncs(self.authorize)
        self.assertEqual((seen, result.deduplicated, len(self.receipts())), (chain, True, 1))

    def test_sr_i_4_new_receipt_passes_the_whole_barrier(self):
        self.authorize(key="other")
        chain = self.chain(self.base / self.ctx.project_key / "standing-audit")
        for index in range(len(chain)):
            with self.subTest(failing=index), self.assertRaises(OSError):
                self.directory_syncs(lambda: self.authorize(key=f"key-{index}"), fail_at=index)
        self.assertEqual(self.directory_syncs(self.authorize)[0], chain)

    def test_sr_i_4_parent_permissions_prove_nothing(self):
        self.interrupt_after_link()
        parent = self.base.parent
        self.addCleanup(parent.chmod, 0o700)
        parent.chmod(0o500)
        self.assertIn((parent.stat().st_dev, parent.stat().st_ino), self.directory_syncs(self.authorize)[0])
        parent.chmod(0o300)
        if os.geteuid():
            with self.assertRaises(OSError):
                self.authorize()

    def test_sr_i_4_revocation_is_acknowledged_only_after_the_barrier(self):
        path = self.base / "standing/rules.json"
        before = path.read_bytes()
        chain = self.chain(self.base / "standing")
        revoke = lambda: store.revoke_rule(self.ctx, "product-fork", "project",  # noqa: E731
                                           store.read_rules(self.ctx).digest)
        for index in range(2 * len(chain)):
            path.write_bytes(before)
            with self.subTest(failing=index), self.assertRaises(OSError):
                self.directory_syncs(revoke, fail_at=index)
            if index < len(chain):
                self.assertEqual(path.read_bytes(), before)
        path.write_bytes(before)
        self.assertEqual(self.directory_syncs(revoke)[0], chain * 2)

    def test_sr_i_4_unwritable_audit_directory_refuses(self):
        self.authorize(key="other")
        folder = self.base / self.ctx.project_key / "standing-audit"
        self.addCleanup(folder.chmod, 0o700)
        folder.chmod(0o500)
        if os.geteuid():
            with self.assertRaises(OSError):
                self.authorize()
        self.assertEqual(len(self.receipts()), 1)


class LocationTest(StandingCase):
    @contextmanager
    def track_opens(self, directory, target, *, prefix=False, before_open=None):
        """Record opens and returned descriptors for one target."""
        real_open = os.open
        calls, descriptors = [], []

        def tracked(name, flags, mode=0o777, *, dir_fd=None):
            matches = name == target or (prefix and isinstance(name, str) and name.startswith(target))
            if dir_fd == directory.fd and matches:
                calls.append((name, flags, mode, dir_fd))
                if before_open is not None:
                    before_open(len(calls))
                fd = real_open(name, flags, mode, dir_fd=dir_fd)
                descriptors.append(fd)
                return fd
            return real_open(name, flags, mode, dir_fd=dir_fd)

        with mock.patch.object(location.os, "open", tracked):
            yield calls, descriptors

    def assert_closed(self, fd):
        with self.assertRaises(OSError) as error:
            os.fstat(fd)
        self.assertEqual(error.exception.errno, errno.EBADF)

    def make_unsafe_file(self, path, shape):
        if shape == "fifo":
            os.mkfifo(path, 0o600)
            path.chmod(0o600)
        else:
            path.touch()
            path.chmod(0o644 if shape == "public" else 0o600)

    def test_lock_retries_one_missing_file_error(self):
        def miss_first(attempt):
            if attempt == 1:
                raise FileNotFoundError(errno.ENOENT, "injected missing lock")

        with location.open_directory(self.ctx, "standing", create=True) as directory:
            with self.track_opens(directory, "rules.lock", before_open=miss_first) as (calls, _):
                with directory.lock("rules.lock", "standing_rules"):
                    with (directory.path / "rules.lock").open("rb") as contender:
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0], calls[1])

    def test_lock_reports_a_persistent_missing_file_after_five_opens(self):
        def always_missing(attempt):
            self.assertLessEqual(attempt, 5, "retried after the fifth open")
            raise FileNotFoundError(errno.ENOENT, "injected missing lock")

        with location.open_directory(self.ctx, "standing", create=True) as directory:
            with self.track_opens(directory, "rules.lock", before_open=always_missing) as (calls, _):
                with self.assertRaises(FileNotFoundError):
                    with directory.lock("rules.lock", "standing_rules"):
                        self.fail("acquired a missing lock")
            with directory.lock("rules.lock", "standing_rules"):
                pass
            self.assertEqual(len(calls), 5)

    def test_lock_refuses_a_symlink_that_appears_between_attempts(self):
        target = self.tmp / "target"
        target.write_bytes(b"original")
        target.chmod(0o600)
        before = target.stat()
        with location.open_directory(self.ctx, "standing", create=True) as directory:
            link = directory.path / "rules.lock"

            def add_link(attempt):
                if attempt == 1:
                    link.symlink_to(target)
                    raise FileNotFoundError(errno.ENOENT, "injected missing lock")

            with self.track_opens(directory, link.name, before_open=add_link) as (calls, _):
                with self.assertRaises(location.UnsafeLocation):
                    with directory.lock(link.name, "standing_rules"):
                        self.fail("acquired a symlink lock")
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0], calls[1])
            self.assertEqual(link.readlink(), target)
            after = target.stat()
            self.assertEqual((after.st_ino, after.st_mode, after.st_mtime_ns),
                             (before.st_ino, before.st_mode, before.st_mtime_ns))
            self.assertEqual(target.read_bytes(), b"original")

    def test_lock_refuses_an_unsafe_file_that_appears_between_attempts(self):
        uid = os.getuid()
        with location.open_directory(self.ctx, "standing", create=True) as directory:
            for shape in ("public", "foreign", "fifo"):
                with self.subTest(shape=shape):
                    path = directory.path / f"{shape}.lock"

                    def add_file(attempt):
                        if attempt == 1:
                            self.make_unsafe_file(path, shape)
                            raise FileNotFoundError(errno.ENOENT, "injected missing lock")

                    with self.track_opens(directory, path.name, before_open=add_file) as (calls, descriptors), \
                            mock.patch.object(location.os, "getuid", return_value=uid + (shape == "foreign")), \
                            mock.patch.object(location, "wait_flock") as flock:
                        with self.assertRaises(location.UnsafeLocation):
                            with directory.lock(path.name, "standing_rules"):
                                self.fail("acquired an unsafe lock")
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(calls[0], calls[1])
                    self.assertEqual(len(descriptors), 1)
                    self.assert_closed(descriptors[0])
                    flock.assert_not_called()

    def test_lock_in_a_removed_directory_reports_the_missing_file(self):
        with location.open_directory(self.ctx, "standing", create=True) as directory:
            directory.path.rmdir()
            with self.assertRaises(FileNotFoundError):
                with directory.lock("rules.lock", "standing_rules"):
                    self.fail("acquired a lock in a removed directory")

    def test_reading_a_missing_file_opens_once(self):
        with location.open_directory(self.ctx, "standing", create=True) as directory:
            with self.track_opens(directory, "missing.json") as (calls, _):
                self.assertIsNone(directory.read("missing.json", 1024))
            self.assertEqual(len(calls), 1)

    def test_exclusive_creation_opens_once(self):
        def missing(_attempt):
            raise FileNotFoundError(errno.ENOENT, "injected missing temporary file")

        with location.open_directory(self.ctx, "standing", create=True) as directory:
            with self.track_opens(directory, ".tmp-", prefix=True, before_open=missing) as (calls, _):
                with self.assertRaises(FileNotFoundError):
                    directory.replace("rules.json", b"{}")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1] & (os.O_CREAT | os.O_EXCL), os.O_CREAT | os.O_EXCL)

    def test_lock_refuses_unsafe_files_on_the_first_attempt(self):
        uid = os.getuid()
        with location.open_directory(self.ctx, "standing", create=True) as directory:
            target = self.tmp / "target"
            target.touch()
            target.chmod(0o600)
            for shape in ("live", "dangling", "fifo", "public", "foreign"):
                with self.subTest(shape=shape):
                    path = directory.path / f"{shape}.lock"
                    symlink = shape in ("live", "dangling")
                    if symlink:
                        path.symlink_to(target if shape == "live" else self.tmp / "missing")
                    else:
                        self.make_unsafe_file(path, shape)
                    with self.track_opens(directory, path.name) as (calls, descriptors), \
                            mock.patch.object(location.os, "getuid", return_value=uid + (shape == "foreign")):
                        with self.assertRaises(location.UnsafeLocation):
                            with directory.lock(path.name, "standing_rules"):
                                self.fail("acquired an unsafe lock")
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(len(descriptors), 0 if symlink else 1)
                    for fd in descriptors:
                        self.assert_closed(fd)

    def test_processes_creating_one_lock_file_all_get_it(self):
        worker = """
import json, os, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
from standing import location

def report(result):
    os.write(sys.stdout.fileno(), (json.dumps(result) + "\\n").encode())

ctx = SimpleNamespace(base=Path(sys.argv[2]), checkouts=(), project_key="unused")
with location.open_directory(ctx, "standing") as directory:
    report("ready")
    for line in sys.stdin:
        name = line.strip()
        try:
            with directory.lock(name, "standing_rules"):
                inode = os.stat(name, dir_fd=directory.fd).st_ino
        except (OSError, ValueError) as error:
            report({"error": repr(error)})
        else:
            report({"inode": inode})
"""

        def receive(process):
            ready, _, _ = select.select([process.stdout], [], [], 8)
            self.assertTrue(ready, f"worker {process.pid} did not respond")
            message = os.read(process.stdout.fileno(), 4096)
            self.assertTrue(message.endswith(b"\n"), f"invalid response from worker {process.pid}: {message!r}")
            return json.loads(message)

        def stop(process):
            try:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
            finally:
                process.stdin.close()
                process.stdout.close()

        with location.open_directory(self.ctx, "standing", create=True):
            pass
        children = []
        for _ in range(2):
            process = subprocess.Popen([sys.executable, "-B", "-c", worker, ROOT, self.base],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
            self.addCleanup(stop, process)
            os.set_blocking(process.stdin.fileno(), False)
            children.append(process)
        for process in children:
            self.assertEqual(receive(process), "ready")
        errors = []
        for index in range(40):
            request = f"race-{index}.lock\n".encode()
            for process in children:
                self.assertEqual(os.write(process.stdin.fileno(), request), len(request))
            first, second = (receive(process) for process in children)
            if "error" in first or "error" in second:
                errors.append((index, first, second))
            else:
                self.assertEqual(first["inode"], second["inode"], f"different inodes for {request!r}")
        self.assertEqual(len(errors), 0, f"lock names failed, first three: {errors[:3]}")

    def test_lock_raises_other_open_errors_at_once(self):
        with location.open_directory(self.ctx, "standing", create=True) as directory:
            for code in (errno.EACCES, errno.EIO):
                with self.subTest(errno=code):
                    injected = OSError(code, "injected open error")

                    def refuse(_attempt):
                        raise injected

                    with self.track_opens(directory, "rules.lock", before_open=refuse) as (calls, _):
                        with self.assertRaises(OSError) as error:
                            with directory.lock("rules.lock", "standing_rules"):
                                self.fail("acquired an inaccessible lock")
                    self.assertIs(error.exception, injected)
                    self.assertEqual(len(calls), 1)

    def test_lock_rank_and_timeout_release_everything(self):
        with location.open_directory(self.ctx, "standing", create=True) as directory:
            with directory.lock("rules.lock", "standing_rules"):
                with self.track_opens(directory, "other.lock") as (calls, _):
                    with self.assertRaisesRegex(ValueError, "lock order violation"):
                        with directory.lock("other.lock", "standing_rules"):
                            self.fail("acquired a lock at the same rank")
                self.assertEqual(calls, [])

            with (directory.path / "rules.lock").open("rb") as holder:
                fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.track_opens(directory, "rules.lock") as (calls, descriptors):
                    with self.assertRaisesRegex(ValueError, "lock busy"):
                        with directory.lock("rules.lock", "standing_rules", timeout=0.01):
                            self.fail("acquired an already held lock")
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(descriptors), 1)
                self.assert_closed(descriptors[0])
            with directory.lock("rules.lock", "standing_rules"):
                pass

    def tree(self, *roots):
        return sorted(str(item) for root in roots for item in root.rglob("*") if ".git" not in item.parts)

    def attempts(self, ctx):
        """Every kind of destination the later writers use."""
        def lock(parts, name, kind):
            with location.open_directory(ctx, *parts, create=True) as directory, directory.lock(name, kind):
                pass
        return {
            "standing": lambda: store.create_rule(ctx, "p0-defect", "global", store.read_rules(ctx).digest,
                                                  session_id=SESSION),
            "standing-audit": lambda: lock((ctx.project_key, "standing-audit"), "x.lock", "confirm_receipts"),
            "confirmations": lambda: lock((ctx.project_key, "confirmations"), "x.lock", "confirm_receipts"),
            "reports": lambda: lock((ctx.project_key, "reports"), "x.lock", "confirm_receipts"),
            "groups": lambda: context.session_slot_lock(ctx, "g1", "refs/heads/main").__enter__(),
        }

    def test_sr_i_17_state_root_inside_any_checkout_is_refused(self):
        linked = self.tmp / "linked"
        self.run_cmd("git", "worktree", "add", "-q", "-b", "task", linked)
        (self.tmp / "alias").symlink_to(self.repo)
        for base in (self.repo / "state", linked / "deep/state", self.tmp / "alias/state", self.repo / ".git/state"):
            os.environ["T3_AUTONOMOUS_STATE_DIR"] = str(base)
            before = self.tree(self.repo, linked)
            ctx = context.resolve(self.repo)
            for name, attempt in self.attempts(ctx).items():
                with self.subTest(base=str(base), name=name), self.assertRaises(location.UnsafeLocation):
                    attempt()
            self.assertEqual(self.tree(self.repo, linked), before)
            self.assertFalse(base.exists())

    def test_sr_i_17_symlink_below_the_root_is_refused(self):
        linked = self.tmp / "linked"
        self.run_cmd("git", "worktree", "add", "-q", "-b", "task", linked)
        target = linked / "target"
        target.mkdir()
        project = self.base / self.ctx.project_key
        attempts = self.attempts(self.ctx)
        places = [(self.base / "standing", ["standing"]), (project, [name for name in attempts if name != "standing"])]
        places += [(project / name, [name]) for name in attempts if name != "standing"]
        for link, names in places:
            link.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            link.symlink_to(target)
            for name in names:
                with self.subTest(link=link.name, name=name), self.assertRaises(location.UnsafeLocation):
                    attempts[name]()
            link.unlink()
        self.assertEqual(list(target.iterdir()), [])

    def test_sr_i_17_sessions_still_work_with_a_refused_root(self):
        os.environ["T3_AUTONOMOUS_STATE_DIR"] = str(self.repo / ".git/state")
        self.assertEqual(self.auto("enable")["ACTIVE"], "1")
        self.assertEqual(self.auto("disable")["ACTIVE"], "0")

    def test_released_project_directory_is_tightened_but_foreign_shapes_are_not(self):
        self.rule()
        project = self.base / self.ctx.project_key
        project.mkdir()
        project.chmod(0o755)
        self.assertEqual(store.list_receipts(self.ctx).total, 0)
        self.assertEqual(self.mode(project), 0o755, "reading must not change it")
        self.authorize()
        self.assertEqual((self.mode(project), len(self.receipts())), (0o700, 1))
        (self.base / "standing").chmod(0o755)
        with self.assertRaises(location.UnsafeLocation):
            self.authorize(key="key-2")
        self.assertEqual(len(self.receipts()), 1)
        (self.base / "standing").chmod(0o700)
        with mock.patch.object(location.os, "getuid", return_value=os.getuid() + 1), \
                self.assertRaises(location.UnsafeLocation):
            self.authorize(key="key-2")


class ReceiptTest(StandingCase):
    def test_damaged_or_foreign_receipt_never_authorizes(self):
        self.rule()
        self.authorize()
        path = self.base / self.ctx.project_key / "standing-audit" / self.receipts()[0]
        good = json.loads(path.read_text())
        changes = {
            "identity": {**good, "identity": {**good["identity"], "dedupeKey": "other"}},
            "path": {**good, "path": "cr"}, "extra field": {**good, "extra": 1},
            "effects": {**good, "effects": ["pr-merge"]},
        }
        for name, data in changes.items():
            path.write_text(json.dumps(data))
            with self.subTest(name), self.assertRaises(store.CorruptStore):
                self.authorize()
            self.assertEqual(store.list_receipts(self.ctx), (0, [], 1))

    def test_receipts_are_paged_newest_first(self):
        self.rule()
        ids = [self.authorize(key=f"key-{index}").audit_id for index in range(3)]
        page = store.list_receipts(self.ctx, limit=2, offset=1)
        self.assertEqual((page.total, [item["auditId"] for item in page.receipts]), (3, ids[::-1][1:]))


if __name__ == "__main__":
    unittest.main()
