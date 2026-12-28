"""Private stores and real CLI fixtures for observation integration tests."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from home_isolation import isolate_home
from test_reconcile import CAPS

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
STORE_NAME = ".t3-workflow-observations"
LOW = dict(v=1, complexity="low", impact="low", uncertainty="low",
           exposure="low", recoverability="high", signals=[])
LIMIT = 120


def digest(value):
    return sha256(value.encode()).hexdigest()


def policy_name(event_id="initial-strategy"):
    return digest("quality/" + digest(event_id))


def inventory(root):
    """Compare paths, permissions, inode identities, contents and modification times."""
    return {
        str(path.relative_to(root)): (
            path.lstat().st_mode, path.lstat().st_ino, path.lstat().st_mtime_ns,
            os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None,
        )
        for path in [root, *root.rglob("*")] if path.exists() or path.is_symlink()
    }


class ObservationFixture(unittest.TestCase):
    def setUp(self):
        self.home = isolate_home(self, metrics=True)
        temp = tempfile.TemporaryDirectory(prefix="t3-observation-tests-")
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.store = self.home / STORE_NAME
        self.env = {key: val for key, val in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(T3_FLOW_AUTO_DELIVER="0", GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.invalid",
                        GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.invalid",
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.repo = self.repository("repo")
        self.worker = self.tmp / "worker"
        self.git(self.repo, "worktree", "add", "-qb", "feat/observation", str(self.worker), "main")
        self.head = self.git(self.repo, "rev-parse", "HEAD")
        self.capabilities = self.file("caps", CAPS)
        self.task = "task-observed"
        self.group_id = None
        self.scope = "group-standalone"
        self.dispatcher = "dispatcher-A"
        self.batch_id = "initial-batch"
        self.launch_id = "launch"
        self.prefs = self.home / ".config/t3-workflow/strategy.json"

    def run_command(self, command, *, cwd=None, payload=None, env=None):
        return subprocess.run(list(map(str, command)), cwd=cwd or self.repo,
                              text=True, capture_output=True, input=payload,
                              env=self.env if env is None else env, timeout=LIMIT)

    def json_ok(self, result, message="fixture command must succeed"):
        self.assertEqual(result.returncode, 0, f"{message}\n{result.stderr}\n{result.stdout}")
        return json.loads(result.stdout)

    def git(self, repo, *args):
        result = self.run_command(["git", *args], cwd=repo)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def repository(self, name):
        path = self.tmp / name
        path.mkdir()
        self.git(path, "init", "-qb", "main")
        self.git(path, "commit", "-qm", "base", "--allow-empty")
        return path

    def file(self, name, data):
        path = self.tmp / f"{name}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def script(self, name, *args, **kwargs):
        return self.run_command([sys.executable, "-B", SCRIPTS / name, *args], **kwargs)

    def flow(self, *args, **kwargs):
        return self.json_ok(self.script("t3-flow.py", *args, **kwargs))

    def boot(self, stream=None, lead="lead-A"):
        extra = ["--stream", stream] if stream else []
        group = self.flow("group", "bootstrap", "--target", "main", "--lead", lead,
                          "--project", "demo-project", "--no-send", *extra)
        self.group_id, self.scope = group["groupId"], group["groupScopeId"]
        self.flow("group", "bind-dispatcher", "--group", self.group_id,
                  "--dispatcher", self.dispatcher, "--no-send")

    def group_flags(self, command=None):
        flags = ["--group", self.group_id, "--dispatcher", self.dispatcher, "--epoch", "1"]
        return [*flags, "--command", command] if command else flags

    def flow_flags(self):
        flags = ["--coordinator", self.scope, "--task", self.task, "--project", "demo-project"]
        if self.group_id:
            flags += ["--group", self.group_id, "--dispatcher-thread", self.dispatcher, "--epoch", "1"]
        return flags

    def submit(self, command, operation, payload=None, *, claim=True, **fields):
        data = dict(version=1, groupId=self.group_id, targetRef="refs/heads/main",
                    commandId=command, op=operation, taskId=self.task,
                    authSource="user-confirmed", evidenceRef="user:approved", **fields)
        extra = ["--payload", self.file("group-payload", payload)] if payload is not None else []
        self.flow("group", "submit", "--file", self.file("group-command", data), "--no-send", *extra)
        if claim:
            self.flow("group", "claim", *self.group_flags(command))

    def batch(self, name):
        panel = ROOT / "model-settings/panel.py"
        extra = ["--group", self.group_id] if self.group_id else []
        return self.json_ok(self.run_command([
            sys.executable, "-B", panel, "batch", "--repo", self.repo, "--thread", self.scope,
            "--task", self.task, "--id", name, "--roles", "HOST",
            "--capabilities", self.capabilities, *extra]))

    def preferences(self, tier=None, *, shadow=False, metrics=True, **extra):
        self.prefs.parent.mkdir(parents=True, exist_ok=True)
        # Many launches of one HOME are never consumed, so the coding cap is off here.
        layer = {"shadow": shadow, "wipCap": 0}
        if tier is not None:
            layer["tier"] = tier
        body = dict(v=1, metrics=metrics, global_layer=layer, project={}, thread={}, task={})
        self.prefs.write_text(json.dumps(dict(body, **extra)), encoding="utf-8")
        self.prefs.chmod(0o600)

    def launch(self, *, workflow="small-direct", trellis=False, cr="ui-light",
               publish_authorized=False, **brief):
        result = self.batch(self.batch_id)
        self.selection = result["modelSelection"]
        meta = dict(taskTitle="Observation coverage", targetBranch="main", baseRef="main",
                    expectedBaseSha=self.head, completionEvidence=["focused tests"],
                    workflowTier=workflow, tddExemptReason="test fixture", hasTrellis=trellis,
                    publishAuthorized=publish_authorized, implementationAuthorized=True,
                    coordinatorThreadId=self.dispatcher if self.group_id else self.scope,
                    modelConfig=result["modelConfig"])
        self.brief = dict(goal="Measure delivery", dirty="clean", branch="feat/observation",
                          workspace={"type": "existing_worktree", "worktreePath": str(self.worker)},
                          meta=meta, **brief)
        path = self.file("launch", self.brief)
        if self.group_id:
            self.submit(self.launch_id, "task.launch", self.brief, transportMode="local-v2")
        self.initial_args = ["prepare", *self.flow_flags(), "--stage", "1", "--batch", self.batch_id,
                             "--launch", path]
        if cr is not None:
            self.initial_args += ["--tier", cr]
        if self.group_id:
            self.initial_args += ["--command-id", self.launch_id]

    def prepare(self, *, env=None):
        result = self.script("t3-flow.py", *self.initial_args, env=env)
        self.payload = self.json_ok(result, "real flow prepare must succeed")
        return self.payload

    def bind(self, *, initialize=True):
        self.flow("bind", *self.flow_flags(), "--thread", "worker-A", "--run", "run-A",
                  "--worker", self.worker, "--request", self.payload["clientRequestId"],
                  "--selection", self.file("selection", self.selection))
        if initialize:
            meta = dict(self.brief["meta"], taskThreadId="worker-A", planDocRef="approved")
            stage = "stage2-implementing" if meta["workflowTier"] == "small-direct" else "stage1-planning"
            proc = self.run_command(["bash", SCRIPTS / "t3-workflow-state.sh", "init"],
                                    cwd=self.worker, payload=json.dumps(dict(stage=stage, taskMeta=meta)))
            self.assertEqual(proc.returncode, 0, proc.stderr)
        if self.group_id:
            self.flow("group", "complete", *self.group_flags(self.launch_id))

    def worker_result(self, incident=None):
        extra = ["--incident", self.file("incident", incident)] if incident else []
        return self.flow("result", "--request", self.payload["clientRequestId"], "--thread", "worker-A",
                         "--no-send", *extra, cwd=self.worker)

    def consume(self, event, *, env=None, publication=None):
        extra = ["--publication", self.file("publication", publication)] if publication else []
        return self.flow("consume", *self.flow_flags(), "--thread", "worker-A", "--run", "run-A",
                         "--channel", "message", "--result", self.file("result", event),
                         "--status", "completed", "--idle", *extra, env=env)

    def status(self):
        return self.flow("status", "--coordinator", self.scope, "--task", self.task)

    def flow_path(self):
        folder = self.repo / ".git/t3-flow-v1"
        files = list(folder.glob("*.json"))
        self.assertEqual(len(files), 1, "fixture must have one persisted flow record")
        return files[0]

    def project_key(self, repo=None):
        path = self.git(repo or self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        return digest(json.dumps(str(Path(path).resolve())))

    def task_path(self, repo=None, scope=None, task=None):
        return self.store / digest(self.project_key(repo)) / digest(scope or self.scope) / digest(task or self.task)

    def rows(self, *, path=None, kind=None):
        folder = self.store if path is None else path
        rows = [json.loads(file.read_text()) for file in sorted(folder.rglob("*.json"))]
        if kind is not None:
            rows = [row for row in rows if row.get("data", {}).get("kind", row["kind"]) == kind]
        return rows

    def quality(self, operation, *args, repo=None, **kwargs):
        return self.script("t3-quality.py", operation, "--repo", repo or self.repo, *args, **kwargs)

    def import_quality(self, *events, repo=None, scope=None, task=None):
        return self.quality("import", "--coordinator", scope or self.scope, "--task", task or self.task,
                            repo=repo, payload="".join(json.dumps(event) + "\n" for event in events))

    def replay(self, events=None):
        if events is None:
            args = ["--repo", self.repo]
        else:
            path = self.tmp / "replay.jsonl"
            path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
            args = ["--file", path]
        return self.script("t3-policy.py", "replay", *args)

    def report(self, *, markdown=False):
        result = self.script("t3-insights.py", "quality", "--repo", self.repo,
                             "--format", "markdown" if markdown else "json")
        if markdown:
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout
        return self.json_ok(result)["quality"]


def age(folder, hours):
    seconds = time.time() - hours * 3600
    for path in folder.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix in {".json", ".replay", ".conflict"}:
            row = json.loads(path.read_text())
            row["timestamp_ms"] = int(seconds * 1000)
            path.write_text(json.dumps(row), encoding="utf-8")
        os.utime(path, (seconds, seconds))


# A child pauses at a documented operating-system seam. Stdout remains the
# CLI's protocol. A dedicated pipes carry readiness and release.
# Python 3.9 stores `os.unlink` and others in a class of pathlib, where a wrapper would become a method.
BARRIER = r"""
import fcntl, os, pathlib, runpy, select, sys
root, script, phase, needle, signal, release, *args = sys.argv[1:]
sys.path.insert(0, root)
signal, release = int(signal), int(release)
flock, rename, unlink, rmdir = fcntl.flock, os.rename, os.unlink, os.rmdir
paused = False
unlinked = 0
def pause():
    global paused
    if paused:
        return
    paused = True
    os.write(signal, b"1")
    if not select.select([release], [], [], 120)[0]:
        os._exit(87)
    if os.read(release, 1) != b"g":
        os._exit(86)
def lock(fd, how):
    matches = str(os.fstat(fd).st_ino) == needle
    if matches and phase == "before-lock":
        pause()
    try:
        value = flock(fd, how)
    except BlockingIOError:
        if matches and phase == "busy-lock":
            pause()
        raise
    if matches and phase == "after-lock":
        pause()
    return value
def move(src, dst, *args, **kwargs):
    matches = os.path.basename(os.fsdecode(src)) == needle
    if matches and phase == "before-rename":
        pause()
    value = rename(src, dst, *args, **kwargs)
    if matches and phase == "after-rename":
        pause()
    return value
def remove_file(path, *args, **kwargs):
    global unlinked
    if phase == "unlink" and os.path.basename(os.fsdecode(path)).endswith(".json"):
        if unlinked == 1:
            pause()
        unlinked += 1
    return unlink(path, *args, **kwargs)
def remove_dir(path, *args, **kwargs):
    name = os.path.basename(os.fsdecode(path))
    if phase == "rmdir" and (name == needle or (needle == ".cleanup" and len(name.split(".")) == 4)):
        pause()
    return rmdir(path, *args, **kwargs)
fcntl.flock, os.rename, os.unlink, os.rmdir = lock, move, remove_file, remove_dir
sys.argv = [script, *args]
if script.startswith("@"):
    runpy.run_module(script[1:], run_name="__main__", alter_sys=True)
else:
    runpy.run_path(script, run_name="__main__")
"""


class ProcessBarrier:
    def __init__(self, case, script, phase, needle, args, *, payload=None):
        import select

        self.select = select
        self.case = case
        read, write = os.pipe()
        self.read = read
        release, self.release = os.pipe()
        try:
            self.process = subprocess.Popen(
                [sys.executable, "-B", "-c", BARRIER, str(ROOT), str(script), phase, str(needle),
                 str(write), str(release), *map(str, args)], cwd=case.repo, env=case.env, pass_fds=(write, release),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        except Exception:
            os.close(read)
            os.close(self.release)
            raise
        finally:
            os.close(write)
            os.close(release)
        if payload:
            self.process.stdin.write(payload)
        self.process.stdin.close()
        self.process.stdin = None
        case.addCleanup(self.close)

    def ready(self):
        ready, _, _ = self.select.select([self.read], [], [], LIMIT)
        self.case.assertTrue(ready, "child must reach the designated syscall within the timeout")
        self.case.assertEqual(os.read(self.read, 1), b"1",
                              "child must reach the designated syscall before exiting")

    def release_child(self, *, proceed=True):
        os.write(self.release, b"g" if proceed else b"x")

    def finish(self, *, proceed=True, released=False):
        if not released:
            self.release_child(proceed=proceed)
        out, err = self.process.communicate(timeout=LIMIT)
        return subprocess.CompletedProcess(self.process.args, self.process.returncode, out.decode(), err.decode())

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.communicate(timeout=LIMIT)
        os.close(self.read)
        os.close(self.release)
