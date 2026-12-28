"""Public clients and isolated fixtures for the native bridge."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from home_isolation import isolate_home


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts/t3-native-bridge.py"
ORIGIN = "t3code://app"
THREAD = "sample-thread"
CONSUMER = "sample-consumer"
UNSET = object()


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def inventory(root):
    result = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            value = os.readlink(path)
        elif stat.S_ISREG(info.st_mode):
            value = path.read_bytes()
        else:
            value = None
        result[str(path.relative_to(root))] = (info.st_mode, info.st_mtime_ns, value)
    return result


@contextmanager
def isolated_fixture(cls):
    fixture = cls()
    try:
        fixture.setUp()
        yield fixture
    finally:
        if not fixture.doCleanups():
            raise AssertionError("An isolated fixture failed to clean up")


class BridgeCase(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.configure_bridge(Path(tmp.name).resolve())

    def configure_bridge(self, root):
        self.sandbox = root
        root.mkdir(parents=True, exist_ok=True)
        self.home = root / "home"
        self.t3home = root / "t3"
        self.home.mkdir()
        self.t3home.mkdir()
        self.bridge_env = dict(
            os.environ, HOME=str(self.home), T3CODE_HOME=str(self.t3home),
            XDG_CONFIG_HOME=str(self.home / ".config"),
            T3_KERRIGAN_STATE_DIR=str(root / "hub"),
            T3_AUTONOMOUS_STATE_DIR=str(root / "audit"),
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
            GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
        )
        self.cli_path = CLI
        self.discovery = None
        self.lease = None
        self.runtime_process = None
        self.addCleanup(self.stop_bridge)

    @property
    def runtime_directory(self):
        key = hashlib.sha256(os.fsencode(self.t3home.resolve())).hexdigest()[:16]
        return self.home / ".config/t3-workflow/native-bridge" / key

    @property
    def discovery_file(self):
        return self.runtime_directory / "discovery.json"

    def bridge_run(self, *args, payload=None, timeout=75):
        return subprocess.run(
            [sys.executable, "-B", str(self.cli_path), *map(str, args)],
            input=None if payload is None else json.dumps(payload), text=True,
            capture_output=True, cwd=self.sandbox, env=self.bridge_env, timeout=timeout,
        )

    def bridge_command(self, *args, outcome, code=0, payload=None, timeout=75):
        result = self.bridge_run(*args, payload=payload, timeout=timeout)
        try:
            obj = json.loads(result.stdout)
        except ValueError:
            self.fail(f"{args[0]} must return one JSON object (exit {result.returncode})")
        self.assertNotEqual(obj.get("outcome"), "not_implemented",
                            f"{args[0]} must report {outcome}, but the bridge is a stub")
        self.assertEqual(result.returncode, code)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertEqual(obj["outcome"], outcome)
        return obj

    def stop_bridge(self):
        if self.discovery_file.is_file() and not self.discovery_file.is_symlink():
            result = self.bridge_run("stop")
            self.assertEqual(result.returncode, 0, "Could not stop the isolated bridge")

    def start_bridge(self, *args, outcome="started"):
        response = self.bridge_command("start", *args, outcome=outcome)
        self.discovery = json.loads(self.discovery_file.read_text())
        self.lease = None
        self.assertEqual(self.discovery["instanceId"], response["service"]["instanceId"])
        return response["service"]

    def control(self, op, **fields):
        request = json.dumps(dict(op=op, version=1, **fields)).encode() + b"\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(120)
            connection.connect(self.discovery["controlSocket"])
            connection.sendall(request)
            with connection.makefile("rb") as stream:
                return json.loads(stream.readline())

    def frontend(self, settings=None):
        if settings is None:
            directory = self.sandbox / "frontend"
            write_json(directory / "yoyo-frontend.json", {"appId": "yoyo-t3-frontend"})
            settings = {"directory": str(directory)}
        write_json(self.t3home / "userdata/desktop-settings.json", {"customFrontend": settings})
        self.frontend_digest = hashlib.sha256(json.dumps(
            settings, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode()).hexdigest()
        return settings

    def issue(self, consumer=CONSUMER, version=1, **overrides):
        fields = dict(instanceId=self.discovery["instanceId"], consumerId=consumer,
                      frontendDigest=self.frontend_digest, contractVersion=version)
        return self.control("lease.issue", **{**fields, **overrides})

    def pair(self, consumer=CONSUMER):
        self.frontend()
        reply = self.issue(consumer)
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["expiresInSeconds"], 45)
        self.lease = reply["lease"]
        return self.lease

    def runtime(self, version="0.1.17", *, pid=None, started=None):
        if pid is None:
            if self.runtime_process is None:
                self.runtime_process = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                                                        stdin=subprocess.PIPE, env=self.bridge_env)
                self.addCleanup(self.runtime_process.communicate, timeout=5)
            pid = self.runtime_process.pid
        if started is None:
            started = datetime.now(timezone.utc).isoformat()
        path = self.t3home / "userdata/server-runtime.json"
        write_json(path, {"serverVersion": version, "pid": pid, "startedAt": started})
        return path

    def install_shim(self, source):
        shim = self.sandbox / "shim"
        shim.mkdir(exist_ok=True)
        with (shim / "sitecustomize.py").open("a") as stream:
            stream.write(source.rstrip() + "\n")
        self.bridge_env["PYTHONPATH"] = str(shim)
        return shim

    def clock(self):
        shim = self.install_shim("""
import os, time
_monotonic = time.monotonic
def shifted():
    with open(os.environ['SAMPLE_CLOCK']) as source:
        return _monotonic() + float(source.read())
time.monotonic = shifted
""")
        self.clock_file = shim / "offset"
        self.clock_file.write_text("0")
        self.bridge_env["SAMPLE_CLOCK"] = str(self.clock_file)

    def replace_barrier(self, destination, *, after=False, record=None, process_args=("serve",), directory=False):
        shim = self.install_shim("""
import json, os, sys, time
from pathlib import Path
_real_replace = os.replace
def gated_replace(source, destination, *args, **kwargs):
    fd = kwargs.get('dst_dir_fd')
    path = Path(os.fsdecode(destination))
    if fd is not None and not path.is_absolute():
        try:
            same = os.path.samestat(os.fstat(fd), target.parent.stat())
        except OSError:
            same = False
        matches = same and path == Path(target.name)
    else:
        matches = path.absolute() == target
    if directory:
        if fd is not None and not path.is_absolute():
            matches = path.suffix == '.json' and target.exists() and os.path.samestat(os.fstat(fd), target.stat())
        else:
            matches = path.suffix == '.json' and path.absolute().parent == target
    if all(arg in sys.argv[1:] for arg in process_args) and matches and arm.exists():
        if record:
            state = json.loads(Path(source).read_text())
            session = next((s for s in state.get('sessions', []) if s['id'] == record[0]), {})
            pending = session.get('pendingResolution')
            conditions = {
                'pending': bool(pending) and pending.get('writeStarted') is False,
                'writeStarted': bool(pending) and pending.get('writeStarted') is True,
                'resolved': bool(session.get('outcome')) and not pending,
                'cleanup': any(c.get('postCleanupRef') for c in session.get('candidates', [])),
            }
            if not conditions[record[1]]:
                return _real_replace(source, destination, *args, **kwargs)
        if when == 'after':
            _real_replace(source, destination, *args, **kwargs)
        sample_pause()
        if when == 'after':
            return
    return _real_replace(source, destination, *args, **kwargs)
target, marker, release, arm, when, record, process_args, directory = json.loads(os.environ['SAMPLE_BARRIER'])
target, marker, release, arm = map(Path, (target, marker, release, arm))
os.replace = gated_replace
""")
        marker, release, arm = self.barrier_files(shim)
        self.bridge_env["SAMPLE_BARRIER"] = json.dumps([
            str(destination), str(marker), str(release), str(arm), "after" if after else "before",
            record, list(process_args), directory,
        ])
        return marker, release

    def barrier_files(self, shim):
        marker, release, arm = (shim / name for name in ("reached", "release", "armed"))
        self.install_shim("""
def sample_pause():
    import os, time
    arm.unlink()
    with marker.open('x') as output:
        output.write(str(os.getpid()))
    deadline = time.time() + 120
    while not release.exists() and time.time() < deadline:
        time.sleep(0.02)
""")
        arm.touch()
        self.addCleanup(release.touch, exist_ok=True)
        return marker, release, arm

    def git_barrier(self, args, *, after=False, parallel=False, armed=True):
        shim = self.install_shim("""
import json, os, subprocess, sys, threading, time
from pathlib import Path
_run = subprocess.run
def gated_run(*args, **kwargs):
    command = args[0] if args else kwargs.get('args')
    if (sys.argv[-1:] != ['serve'] or not isinstance(command, (list, tuple)) or not command
            or Path(command[0]).name != 'git' or not arm.exists()):
        return _run(*args, **kwargs)
    command = list(map(str, command))
    matches = any(command[i:i+len(search)] == search for i in range(1, len(command)))
    if not matches:
        return _run(*args, **kwargs)
    if parallel:
        marker.mkdir(exist_ok=True)
        (marker / str(threading.get_ident())).touch()
        deadline = time.monotonic() + 120
        while not release.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        return _run(*args, **kwargs)
    if after:
        result = _run(*args, **kwargs)
        if result.returncode == 0:
            sample_pause()
        return result
    sample_pause()
    return _run(*args, **kwargs)
search, marker, release, arm, after, parallel = json.loads(os.environ['SAMPLE_GIT_BARRIER'])
marker, release, arm = map(Path, (marker, release, arm))
subprocess.run = gated_run
""")
        marker, release, arm = self.barrier_files(shim)
        self.bridge_env["SAMPLE_GIT_BARRIER"] = json.dumps([
            list(args), str(marker), str(release), str(arm), after, parallel,
        ])
        if not armed:
            arm.unlink()
        return marker, release

    def jump(self, seconds):
        staging = self.clock_file.with_suffix(".tmp")
        staging.write_text(str(seconds))
        staging.replace(self.clock_file)

    def wait(self, predicate, description, timeout=45):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            value = predicate()
            if value:
                return value
            time.sleep(0.025)
        self.fail(description)

    def headers(self, *, bearer=UNSET, lease=UNSET, origin=ORIGIN):
        headers = {"Host": f"127.0.0.1:{self.discovery['port']}"}
        if origin is not None:
            headers["Origin"] = origin
        bearer = self.discovery["bearer"] if bearer is UNSET else bearer
        lease = self.lease if lease is UNSET else lease
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        if lease is not None:
            headers["X-Yoyo-Lease"] = lease
        return headers

    def http(self, method, path, *, payload=None, raw=None, headers=None, query=None):
        if query:
            path += "?" + urlencode(query)
        if headers is None:
            headers = self.headers()
        if payload is not None:
            headers = {"Content-Type": "application/json", **headers}
            raw = json.dumps(payload).encode()
        conn = http.client.HTTPConnection("127.0.0.1", self.discovery["port"], timeout=120)
        try:
            conn.request(method, path, body=raw, headers=headers)
            with conn.getresponse() as response:
                data = response.read()
                return response.status, dict(response.getheaders()), json.loads(data) if data else None
        finally:
            conn.close()

    def get(self, path, status="ok", **query):
        code, _, body = self.http("GET", "/v1/" + path, query=query)
        self.assertEqual(code, 200, body)
        self.assertEqual(body["status"], status, body)
        self.assertEqual(body["instanceId"], self.discovery["instanceId"])
        return body

    def assert_http_error(self, response, status, code, *, before_route=False):
        http_status, _, body = response
        self.assertEqual(http_status, status, body)
        self.assertEqual(body["error"]["code"], code, body)
        if before_route:
            self.assertNotIn("instanceId", body)
        return body

    def git(self, repo, *args):
        result = subprocess.run(["git", "-C", str(repo), *args], cwd=self.sandbox,
                                env=self.bridge_env, capture_output=True, text=True, timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def repo(self, name="sample-repo"):
        repo = self.sandbox / name
        repo.mkdir()
        self.git(repo, "init", "-b", "main")
        self.git(repo, "config", "user.name", "Sample User")
        self.git(repo, "config", "user.email", "sample@example.invalid")
        (repo / "sample.txt").write_text("baseline\n")
        self.git(repo, "add", "sample.txt")
        self.git(repo, "commit", "--no-gpg-sign", "-m", "Initial sample")
        return repo

    def register(self, repo, thread=THREAD):
        return self.bridge_command("register-context", outcome="registered", payload={
            "version": 1, "threads": [{"threadId": thread, "projectId": None, "checkout": str(repo)}],
        })

    def owner_command(self, repo, script, *args):
        argv = [sys.executable, "-B", ROOT / "scripts" / script, *map(str, args)]
        result = subprocess.run(argv, cwd=repo, env=self.bridge_env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def registered_checkout(self, repo, thread=THREAD):
        self.register(repo, thread)
        repositories = self.get("contexts")["data"]["repositories"]
        checkout, = [item for record in repositories for item in record["checkouts"]
                     if thread in item["threads"]]
        return checkout["checkoutId"]

    def action(self, module, action, target, params=None, **fields):
        body = {
            "version": 1, "instanceId": self.discovery["instanceId"],
            "action": action, "target": target, "params": params or {}, **fields,
        }
        return self.http("POST", f"/v1/{module}/action", payload=body)

    def write_action(self, module, action, target, expected, params, **fields):
        fields.setdefault("operationId", str(uuid4()))
        return self.action(module, action, target, params, expected=expected, **fields)


class RetryCase(BridgeCase):
    candidates = [
        {"provider": "codex", "model": "gpt-6.2-sol", "effort": "high"},
        {"provider": "claudeAgent", "model": "claude-opus-5-5", "effort": "high"},
    ]

    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, self.bridge_env)
        env.start()
        self.addCleanup(env.stop)
        sys.path.insert(0, str(ROOT))
        self.addCleanup(sys.path.remove, str(ROOT))
        from retry.store import RetryStore

        self.checkout = self.repo()
        self.store = RetryStore(self.checkout, THREAD)

    def retry_fixture(self, *, blind=False, resolved=False):
        snapshot = self.store.create_snapshot(label="Before changes", prompt="Edit the sample.",
                                              source_point={"type": "run", "runId": "sample-run"})
        session = self.store.plan_session(snapshot_id=snapshot["id"], candidates=self.candidates,
                                          role="HOST", mode="worktree", blind=blind)
        for candidate in session["candidates"]:
            path = Path(candidate["worktreePath"])
            (path / "sample.txt").write_text(f"change for {candidate['id']}\n")
            (path / "binary.dat").write_bytes(b"\x00\x01")
            self.store.bind_candidate(session["id"], candidate["id"], status="completed",
                                      thread_id=f"sample-{candidate['id']}", summary="Sample change")
        if resolved:
            self.store.resolve_session(session["id"], outcome="selected", winner_id="c1",
                                       adopt=True, cleanup=False, record_metrics=False)
        return snapshot, self.session(session["id"])

    def session(self, session_id):
        return next(row for row in self.store.load()["sessions"] if row["id"] == session_id)

    def retry_target(self):
        self.start_bridge()
        self.pair()
        return {"checkoutId": self.registered_checkout(self.checkout), "threadId": THREAD}


def sample_catalog(candidates):
    return {"providers": [
        {"providerInstanceId": route["provider"], "canRunChildTask": True,
         "canRunCrossProviderChildTask": True,
         "models": [{"id": route["model"], "options": [
             {"id": {"codex": "reasoningEffort", "claudeAgent": "effort"}[route["provider"]],
              "values": [route["effort"]], "default": route["effort"]}]}]}
        for route in candidates
    ]}


class OwnerBridge:
    """Attach a bridge without using or replacing an owner's temporary fixture."""
    def connect_owner(self):
        self.start_bridge()
        self.pair()


class ModelsCase(RetryCase):
    def setUp(self):
        super().setUp()
        model_path = str(ROOT / "model-settings")
        sys.path.insert(0, model_path)
        self.addCleanup(sys.path.remove, model_path)
        from settings import Settings, catalog

        self.catalog = sample_catalog(self.candidates)
        self.settings = Settings(self.checkout, THREAD, models=catalog(self.catalog))

    def model_target(self):
        return {**self.retry_target(), "threadScope": THREAD, "taskId": None}

    def post_catalog(self, checkout_id):
        result = self.http("POST", "/v1/contexts", payload={
            "version": 1, "instanceId": self.discovery["instanceId"],
            "checkoutId": checkout_id, "catalog": self.catalog,
        })
        self.assertEqual(result[0], 200, result[2])


    def install_followed_profile(self):
        self.settings.change({"action": "save", "scope": "thread", "roles": {"HOST": self.candidates[0]},
                              "revision": self.settings.state()["revision"]})
        from settings import Settings, SettingsError

        data = self.settings.load()
        data["profiles"] = {self.settings.keys["thread"]: {
            "roles": ["HOST"], "follow": True, "tracking": ["HOST"], "problem": "routine",
            "mode": "best", "version": "sample-profile",
        }}
        with self.settings.locked():
            self.settings.write(data)
        with self.assertRaises(SettingsError):
            Settings(self.checkout, THREAD).state()
        self.assertTrue(self.settings.load()["profiles"][self.settings.keys["thread"]]["follow"])


class LockCase(ModelsCase):
    def observe_lock(self, lock, *, count=False):
        shim = self.install_shim("""
import fcntl, os, sys, threading, time
from pathlib import Path
_real_flock = fcntl.flock
_observed_lock = Path(os.environ['SAMPLE_LOCK_PATH'])
_lock_marker = Path(os.environ['SAMPLE_LOCK_MARKER'])
def observed_flock(fd, operation):
    try:
        return _real_flock(fd, operation)
    except BlockingIOError:
        if sys.argv[-1:] == ['serve'] and _observed_lock.exists():
            number = fd if isinstance(fd, int) else fd.fileno()
            if os.path.samestat(os.fstat(number), _observed_lock.stat()):
                if os.environ.get('SAMPLE_LOCK_COUNT') == 'true':
                    (_lock_marker / str(threading.get_ident())).touch()
                    until = time.monotonic() + 120
                    while not _lock_marker.with_name('release-lock-observers').exists() and time.monotonic() < until:
                        time.sleep(0.02)
                else:
                    _lock_marker.touch()
        raise
fcntl.flock = observed_flock
""")
        marker = shim / "owner-lock-wait"
        if count:
            marker.mkdir()
        self.bridge_env.update(SAMPLE_LOCK_PATH=str(lock), SAMPLE_LOCK_MARKER=str(marker),
                               SAMPLE_LOCK_COUNT="true" if count else "false")
        return marker

    def hold_lock(self, lock):
        lock.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        ready = self.sandbox / "lock-ready"
        ready.unlink(missing_ok=True)
        source = """
import fcntl, os, sys
from pathlib import Path
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
Path(sys.argv[2]).touch()
sys.stdin.read()
"""
        process = subprocess.Popen([sys.executable, "-B", "-c", source, str(lock), str(ready)],
                                   stdin=subprocess.PIPE, env=self.bridge_env)
        def end_holder():
            if process.poll() is None:
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()

        self.addCleanup(end_holder)
        self.wait(ready.exists, "Lock holder must signal after acquiring the owner lock")
        return process

    owners = ("retry store", "checkout adoption", "model settings", "strategy", "repository groups",
              "standing rules", "audit receipts")

    def owner_write_fixture(self, owner):
        """Return a real lock and a write that requires that lock."""
        from communication.group_store import groups_root

        retry_target = {"threadId": THREAD}
        model_target = {"threadId": THREAD, "threadScope": THREAD, "taskId": None}
        if owner == "retry store":
            snapshot = self.store.create_snapshot(label="Sample", prompt="Sample",
                                                  source_point={"type": "run", "runId": "sample-run"})
            lock = self.store.path.with_suffix(".lock")
        elif owner == "checkout adoption":
            _, session = self.retry_fixture()
            key = hashlib.sha256(os.fsencode(self.checkout.resolve())).hexdigest()[:16]
            lock = self.store.common_dir / f"t3-retry-adopt-{key}.lock"
        elif owner == "model settings":
            lock = self.settings.path.with_suffix(".lock")
        elif owner == "strategy":
            lock = self.settings.path.with_name("strategy.lock")
        elif owner == "repository groups":
            lock = groups_root(self.checkout) / "groups.lock"
        else:
            from autonomous_audit.confirmations import DIRECTORY
            from fixtures.standing.support import CATEGORY, fields
            from standing.store import RULES_LOCK, STANDING_DIR

            def audit(*args):
                result = subprocess.run(["bash", ROOT / "scripts/t3-autonomous-state.sh", *args],
                                        cwd=self.checkout, env=self.bridge_env, capture_output=True, timeout=12)
                self.assertEqual(result.returncode, 0, result.stderr)
                return fields(result)

            session_id = audit("enable", "--target-branch", "main")["SESSION_ID"]
            category = CATEGORY
            audit("record-decision", "--session", session_id, "--json", json.dumps({
                "category": category, "threadId": THREAD, "threadLink": "https://example.invalid/review",
                "summary": "Choose sample",
                "availableOptions": ["First", "Second"], "recommendedChoice": "First",
                "rationale": "Test decision", "evidence": {"source": "sample"}, "dedupeKey": "sample",
            }))
            root = Path(self.bridge_env["T3_AUTONOMOUS_STATE_DIR"])
            if owner == "standing rules":
                lock = root / STANDING_DIR / RULES_LOCK
            else:
                project = audit("path")["PROJECT_KEY"]
                lock = root / project / DIRECTORY / f"{session_id}.lock"
        marker = self.observe_lock(lock)
        checkout = self.retry_target()["checkoutId"]
        retry_target["checkoutId"] = model_target["checkoutId"] = checkout
        if owner == "retry store":
            revision = self.get("retry", **retry_target)["revision"]
            write = ["retry", "snapshot.rename", retry_target, revision,
                     {"snapshotId": snapshot["id"], "label": "Lock sample"}]
            fields = {}
        elif owner == "checkout adoption":
            params = {"kind": "adopt", "sessionId": session["id"], "winnerId": "c1"}
            status, _, prepared = self.action("retry", "adopt.prepare", retry_target, params)
            self.assertEqual(status, 200, prepared)
            data = prepared["data"]
            write = ["retry", "adopt.confirm", retry_target, data["expected"], params]
            fields = {"confirmation": data["confirmation"]["id"]}
        elif owner in ("model settings", "strategy", "repository groups"):
            self.post_catalog(checkout)
            model = self.get("models", checkoutId=checkout, threadId=THREAD)
            if owner == "strategy":
                write = ["models", "uiDesign.save", model_target, model["data"]["policy"]["revision"],
                         {"scope": "thread", "mode": "external-handoff", "prompt": "Sample"}]
            else:
                write = ["models", "save", model_target, model["revision"],
                         {"scope": "thread", "roles": {"HOST": self.candidates[0]}}]
            fields = {}
        else:
            audit = self.get("audit", checkoutId=checkout)["data"]
            handle = next(row["session"] for row in audit["sessions"] if row["sessionId"] == session_id)
            audit = self.get("audit", checkoutId=checkout, session=handle)["data"]
            row = next(row for row in audit["selected"]["categories"] if row["category"] == category)
            audit_target = {k: v for k, v in model_target.items() if k != "taskId"}
            audit_target["session"] = handle
            params = {"category": category, "decisions": [{key: item[key] for key in ("id", "digest")}
                                                         for item in row["decisions"]]}
            if owner == "standing rules":
                params["scope"] = "project"
                write = ["audit", "rule.create", audit_target, audit["rules"]["digest"], params]
            else:
                write = ["audit", "confirm", audit_target, row["revision"], params]
            fields = {}
        return lock, marker, write, fields

    def owner_inventory(self):
        def json_records(root):
            return {str(path.relative_to(root)): path.read_bytes()
                    for path in root.rglob("*.json") if "native-bridge" not in path.relative_to(root).parts}

        return (
            self.git(self.checkout, "show-ref"),
            self.git(self.checkout, "worktree", "list", "--porcelain"),
            self.git(self.checkout, "status", "--porcelain"),
            (self.checkout / ".git/index").read_bytes(),
            json_records(self.home / ".config/t3-workflow"),
            json_records(Path(self.bridge_env["T3_AUTONOMOUS_STATE_DIR"])),
        )
