"""Disposable Git, host evidence and subprocess fixtures for cleanup contracts."""

from contextlib import contextmanager
from copy import deepcopy
from http.client import HTTPConnection
import json
import selectors
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

from retirement_support import LEAD, LOCAL, ROOT, SHAPES, TASK, WORKER, RetirementFixture
from settlement_support import SettlementSupport
from sidebar_support import SidebarFixture
from communication.contracts import digest
from communication.state import project_key

TARGETS = ("worktree", "localBranch", "remoteBranch")
PROFILES = ("taskCleanup", "coordinatorCleanup")
SCRIPTS = ROOT / "scripts"
HOSTED = "ssh://git@github.com/sample/repo.git"
BRANCH = f"feat/{TASK}"
REF = f"refs/heads/{BRANCH}"


def profile(*selected, remember=True):
    return {**{name: name in selected for name in TARGETS}, "dontAskAgain": remember}


def strategy_document(**fields):
    return {"v": 1, "metrics": False, "global_layer": {}, "project": {}, "thread": {}, "task": {}, **fields}


class PreferenceFixture(SidebarFixture):
    def setUp(self):
        super().setUp()
        self.strategy = Path(os.environ["XDG_CONFIG_HOME"]) / "t3-workflow/strategy.json"

    def policy(self, *args, cwd=None):
        return subprocess.run(["python3", "-B", SCRIPTS / "t3-policy.py", *map(str, args)],
                              cwd=cwd or self.repo, capture_output=True, text=True, timeout=15)

    def policy_json(self, *args, cwd=None):
        result = self.policy(*args, cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def read_cleanup(self, *args, cwd=None):
        view = self.policy_json("cleanup", "read", *args, cwd=cwd)
        self.assertEqual(view.get("status"), "ok", view)
        return view

    def save_cleanup(self, value, rev, *, name=PROFILES[0], scope="global", cwd=None):
        return self.policy("cleanup", "set", "--scope", scope, "--profile", name, "--value",
                           json.dumps(value), "--revision", rev, cwd=cwd)

    def store(self, value):
        self.strategy.parent.mkdir(parents=True, exist_ok=True)
        document = strategy_document(**value)
        self.strategy.write_text(json.dumps(document))
        return document


class TargetFixture(SettlementSupport, RetirementFixture):
    def setUp(self):
        super().setUp()
        self.real_git = shutil.which("git")
        self.real_ps = shutil.which("ps")
        self.bare = self.tmp / "origin.git"
        self.git("init", "-q", "--bare", "-b", "main", self.bare)
        self.git("remote", "set-url", "origin", self.bare)
        self.transport_log = self.tmp / "transport.log"
        self.mutation_log = self.tmp / "git-mutations.log"
        self.cwd_map = self.tmp / "process-cwds.json"
        self.cwd_map.write_text("{}")
        self.install_process_wrappers()
        self.pr_pages = None
        self.invoker = WORKER

    def install_process_wrappers(self):
        self.shim("ps", f'exec {shlex.quote(self.real_ps)} "$@"')
        wrapper = rf"""
import json, os, subprocess, sys
with open({str(self.cwd_map)!r}) as stream:
    overrides = json.load(stream)
if "-d" not in sys.argv or "cwd" not in sys.argv:
    sys.exit(1)
listed = subprocess.check_output([{self.real_ps!r}, "-A", "-o", "pid=,uid="], text=True)
for line in listed.splitlines():
    pid, uid = line.split()
    if int(uid) == os.getuid():
        print(f"p{{pid}}\nfcwd\nn{{overrides.get(pid, {str(self.tmp)!r})}}")
"""
        self.shim("lsof", f'exec {shlex.quote(sys.executable)} -B -c {shlex.quote(wrapper)} "$@"')

    def set_cwds(self, rows):
        self.cwd_map.write_text(json.dumps({str(pid): str(path) for pid, path in rows.items()}))

    def configure_hosted(self):
        ssh = self.bin / "fixture-ssh"
        ssh.write_text(f"""#!/bin/sh
printf '%s\t%s\n' "${{GIT_DIR-unset}}" "$*" >> {shlex.quote(str(self.transport_log))}
for command do :; done
case "$command" in
  "git-upload-pack "*) exec {shlex.quote(self.real_git)} upload-pack {shlex.quote(str(self.bare))} ;;
  "git-receive-pack "*) exec {shlex.quote(self.real_git)} receive-pack {shlex.quote(str(self.bare))} ;;
  *) exit 97 ;;
esac
""")
        ssh.chmod(0o700)
        os.environ.update(GIT_SSH_COMMAND=shlex.quote(str(ssh)), GIT_SSH_VARIANT="ssh")
        self.git("remote", "set-url", "origin", HOSTED)

    def publish(self, name=TASK):
        args = ["+refs/heads/main:refs/heads/main", f"+refs/heads/feat/{name}:refs/heads/feat/{name}"]
        self.git("fetch", "-q", "--no-tags", "--no-write-fetch-head", self.repo, *args, at=self.bare)
        self.git("fetch", "-q", "--no-tags", self.bare,
                 f"+refs/heads/feat/{name}:refs/remotes/origin/feat/{name}")

    def clone_origin(self):
        clone = self.tmp / "clone"
        self.git("clone", "-q", self.bare, clone)
        self.git("config", "user.name", "Test", at=clone)
        self.git("config", "user.email", "test@example.invalid", at=clone)
        self.git("config", "commit.gpgsign", "false", at=clone)
        return clone

    def standalone(self, *, merged=True, cleaned=False):
        path = self.tree(TASK, merged=merged)
        self.publish()
        self.host.add(WORKER, worktreePath=str(path), branch=BRANCH)
        if not cleaned:
            self.host.say("Clean up this task", thread=WORKER)
        self.workflow(path, stage="cleaned-up" if cleaned else "completed")
        return path

    def finish_standalone(self, path):
        """The end of the internal cleanup, with the audit of every prepared operation."""
        self.workflow_state("patch", "--json", json.dumps({"stage": "cleaned-up"}), at=path)
        for record in sorted((self.repo / ".git/t3-cleanup-targets-v1/operations").glob("*.json")):
            operation = json.loads(record.read_text())
            if (operation["entry"], operation["state"], operation["identity"]["worktreePath"]) == (
                    "standalone", "open", str(path)):
                self.target("audited", "--operation", operation["operationId"], status="audited")
        self.host.finish(self.invoker)

    def saved_choice(self, *selected, workflow=PROFILES[0]):
        value = profile(*selected)
        path = Path(os.environ["XDG_CONFIG_HOME"]) / "t3-workflow/strategy.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text()) if path.exists() else strategy_document()
        data["global_layer"][workflow] = value
        path.write_text(json.dumps(data))
        return {"version": 1, "workflow": workflow, "targets": {name: value[name] for name in TARGETS},
                "source": "saved", "profile": {"scope": "global", "digest": digest(value)}, "selection": None}

    def payload(self, path, *selected, choice=None):
        choice = choice if choice is not None else self.saved_choice(*selected)
        identity = None
        if any(choice["targets"].values()):
            identity = {"worktreePath": str(path), "taskBranch": BRANCH,
                        "expectedHeadSha": self.git("rev-parse", "HEAD", at=path),
                        "targetRef": "refs/heads/main", "ignored": {"copies": [], "unknown": []}}
        return {"worktreePath": str(path), "cleanupTargets": {**choice, "identity": identity}}

    def target_process(self, *args, cwd=None, env=None):
        return subprocess.run(["python3", "-B", SCRIPTS / "t3-cleanup-targets.py", *map(str, args)],
                              cwd=cwd or self.repo, env=env, capture_output=True, text=True, timeout=55)

    def target(self, *args, status=None, cwd=None, env=None):
        result = self.target_process(*args, cwd=cwd, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1, result.stdout)
        answer = json.loads(result.stdout)
        if status is not None:
            self.assertEqual(answer.get("status"), status, answer)
        return answer

    def entry(self, path, *, fallback=None):
        override = () if fallback is None else ("--target-branch", fallback)
        return ("--worktree", path, "--thread", self.invoker, *override)

    def host_answer(self, request):
        kind = request["kind"]
        if kind == "target_pr_pages":
            return (deepcopy(self.pr_pages) if self.pr_pages is not None else
                    [{"pullRequests": [self.mcp_pr(row) for row in self.host.prs],
                      "nextCursor": None, "truncated": False}])
        if kind == "target_pr":
            return next((self.mcp_pr(row) for row in self.host.prs if row["url"] == request["subject"]), None)
        if kind in ("target_origin", "target_pr_head", "target_pr_base"):
            return None
        if kind == "active_children":
            rows = [row for row in self.host.list(request["environmentId"]) if not row.get("archived")]
            if request["args"].get("statuses"):
                rows = [row for row in rows if row["status"] in request["args"]["statuses"]]
            return {"projectId": None, "currentThreadId": self.invoker, "threads": rows,
                    "nextCursor": None, "total": len(rows)}
        return self.answer(request)

    @staticmethod
    def mcp_pr(row):
        return {**SHAPES["mcpPr"], "number": int(row["url"].rsplit("/", 1)[1]), "url": row["url"],
                "state": row["state"].lower(), "headBranch": row["headRefName"],
                "baseBranch": row["baseRefName"], "headSha": row["headRefOid"],
                **({"headRepository": row["headRepository"]} if "headRepository" in row else {})}

    def gh_results(self, rows=None):
        feed = self.file(self.host.prs if rows is None else rows)
        script = f"""
import json, sys
args = sys.argv[1:]
rows = json.load(open({str(feed)!r}))
kind = "--head" if "--head" in args else "--base"
field = "headRefName" if kind == "--head" else "baseRefName"
print(json.dumps([{{"isCrossRepository": False, **row}}
    for row in rows if row[field] == args[args.index(kind) + 1]
    and (kind == "--head" or row["state"] == "OPEN")]))
"""
        self.shim("gh", f'exec {shlex.quote(sys.executable)} -B -c {shlex.quote(script)} "$@"')

    def t3_results(self):
        data = self.file({thread: self.host.read(thread) for env, thread in self.host.threads if env == LOCAL})
        script = f"""
import json, sys
rows = json.load(open({str(data)!r}))
if sys.argv[1:3] != ["thread", "show"] or sys.argv[3] not in rows:
    sys.exit(1)
print(json.dumps(rows[sys.argv[3]]))
"""
        self.shim("t3", f'exec {shlex.quote(sys.executable)} -B -c {shlex.quote(script)} "$@"')

    def new_evidence(self):
        self.outputs += 1
        directory = self.tmp / f"target-evidence-{self.outputs}"
        directory.mkdir(mode=0o700)
        return directory

    def write_raw(self, directory, request):
        value = self.host_answer(request)
        if value is None:
            return False
        (directory / "raw").mkdir(exist_ok=True)
        path = directory / "raw" / f"{request['id']}.json"
        if path.exists() and json.loads(path.read_text()) == value:
            return False
        path.write_text(json.dumps(value))
        return True

    def observe(self, *entry, directory=None, drop=(), fill=True):
        directory = directory or self.new_evidence()
        for _ in range(6):
            answer = self.target("observe", *entry, "--evidence", directory)
            self.assertIn("collection", answer, answer)
            if not fill:
                break
            written = [self.write_raw(directory, request) for request in answer["missing"]
                       if request["kind"] not in drop]
            if not any(written):
                break
        else:
            self.fail(f"Evidence did not converge: {answer}")
        return directory, answer

    def prepare(self, path, *selected, choice=None, evidence=None):
        choice_file = self.file(choice if choice is not None else self.saved_choice(*selected))
        evidence = evidence or self.observe(*self.entry(path))[0]
        return self.target("prepare", *self.entry(path), "--choice", choice_file, "--evidence", evidence,
                           status="prepared", cwd=path)

    def execute(self, operation, *, command="run", status="finished", evidence=None):
        evidence = evidence or self.observe("--operation", operation)[0]
        return self.target(command, "--operation", operation, "--evidence", evidence, status=status)

    def git_state(self, path, ref=REF):
        def tip(root):
            result = subprocess.run([self.real_git, "show-ref", "--verify", "--hash", ref], cwd=root,
                                    capture_output=True, text=True, timeout=10)
            self.assertIn(result.returncode, (0, 1, 128), result.stderr)
            return result.stdout.strip() or None

        registrations = self.git("worktree", "list", "--porcelain").splitlines()
        return path.exists(), f"worktree {path}" in registrations, tip(self.repo), tip(self.bare)

    def assert_targets(self, path, before, removed=(), *, ref=REF):
        expected = list(before)
        for name in removed:
            for index in {"worktree": (0, 1), "localBranch": (2,), "remoteBranch": (3,)}[name]:
                expected[index] = False if index < 2 else None
        self.assertEqual(self.git_state(path, ref), tuple(expected))

    def assert_rows(self, answer, expected):
        self.assertEqual([row.get("target") for row in answer["rows"]], list(TARGETS), answer)
        self.assertEqual({row["target"]: (row.get("status"), row.get("reason")) for row in answer["rows"]},
                         expected, answer)

    def assert_reason(self, answer, target, reason, *, status="retained"):
        row = next(row for row in answer["rows"] if row["target"] == target)
        self.assertEqual((row.get("status"), row.get("reason")), (status, reason), row)
        return row

    def operation(self, operation):
        return json.loads((self.repo / ".git/t3-cleanup-targets-v1/operations" / f"{operation}.json").read_text())

    def install_git_hook(self, body):
        script = f"""
import json, os, subprocess, sys
from pathlib import Path
git = {self.real_git!r}
args = sys.argv[1:]
run = lambda *argv: subprocess.run([git, *argv], check=True)
kind = None
if "worktree" in args and "remove" in args:
    kind = "worktree"
if "update-ref" in args and "--no-deref" in args and "-d" in args:
    kind = "localBranch"
if "push" in args and any(arg.startswith("--force-with-lease=") for arg in args):
    kind = "remoteBranch"
if kind:
    with open({str(self.mutation_log)!r}, "a") as log:
        print(kind, file=log)
{body}
os.execv(git, [git, *args])
"""
        self.shim("git", f'exec {shlex.quote(sys.executable)} -B -c {shlex.quote(script)} "$@"')

    def mutations(self):
        return self.mutation_log.read_text().splitlines() if self.mutation_log.exists() else []

    @contextmanager
    def python_hook(self, source):
        hooks = self.tmp / "hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "sitecustomize.py").write_text(source)
        previous = os.environ.get("PYTHONPATH")
        os.environ["PYTHONPATH"] = str(hooks)
        try:
            yield
        finally:
            if previous is None:
                del os.environ["PYTHONPATH"]
            else:
                os.environ["PYTHONPATH"] = previous

    def replace_hook(self, body):
        return self.python_hook(f"""
import json, os
from pathlib import Path
replace = os.replace
def intercepted(source, destination, *args, **kwargs):
    target = Path(destination)
{body}
    return replace(source, destination, *args, **kwargs)
os.replace = intercepted
""")

    def clock_shift(self, minutes):
        return self.python_hook(f"""
import datetime, time
base = datetime.datetime
current = time.time
class OffsetDatetime(base):
    @classmethod
    def now(cls, tz=None):
        return base.now(tz) + datetime.timedelta(minutes={minutes})
datetime.datetime = OffsetDatetime
time.time = lambda: current() + {minutes} * 60
""")

    def submit_target_payload(self, gid, command, payload, **fields):
        body = self.file({"version": 1, "groupId": gid, "targetRef": "refs/heads/main",
                          "commandId": command, "op": "task.settle", "authSource": "user-confirmed",
                          "evidenceRef": "fixture", "taskId": TASK, "workerThreadId": WORKER, **fields})
        return self.flow_process("group", "submit", "--file", body, "--payload", self.file(payload), "--no-send")

    def assert_submit_refused(self, gid, command, payload, reason, **fields):
        group = self.group_file(gid)
        before = group.read_bytes()
        frozen = self.repo / ".git/t3-project-groups-v1/commands" / f"{gid}-{command}.json"
        answer = self.submit_target_payload(gid, command, payload, **fields)
        self.assertNotEqual(answer.returncode, 0, answer.stdout)
        self.assertIn(reason, answer.stderr)
        self.assertEqual(group.read_bytes(), before)
        self.assertFalse(frozen.exists())

    def admit_settle(self, gid, path, *targets, command="settle", payload=None, **fields):
        if payload is None:
            payload = self.payload(path, *targets)
        payload.setdefault("inputDigest", self.retire("check-inputs", "--expect", "0" * 64, at=path)["digest"])
        result = self.submit_target_payload(gid, command, payload, **fields)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def settle_without_completing(self, gid, command="settle"):
        job = self.start_settle(gid, command)
        self.assertTrue(self.clean_worker(job)["gitStatusClean"], job)
        args = ("--task", job["task"], "--run", job["run"], "--status", "completed", "--idle")
        self.group_flow(gid, "settle-cleanup", command, *args)
        self.host.call("t3_thread_organize", {"action": "settle", "threadId": job["worker"]},
                       self.record(gid)["activeDispatcherThreadId"])
        settled = self.group_flow(gid, "settle-cleanup", command, *args, "--confirm-organized")
        self.assertIn(settled["action"], ("settled", "already_settled"), settled)
        return job

    def archive_worker(self, worker=WORKER):
        self.host.call("t3_thread_organize", {"action": "archive", "threadId": worker},
                       self.host.thread(worker).get("creatorThreadId") or LEAD)

    def settle_executor(self, gid, command="settle", *, status="finished", evidence=None):
        entry = ("--group", gid, "--command", command)
        directory = evidence or self.observe(*entry)[0]
        return self.target("run", *entry, "--evidence", directory, status=status)


class PanelHTTP:
    def __init__(self, url):
        self.url = urlsplit(url)

    def request(self, path, body=None, *, authenticated=True, language="en"):
        conn = HTTPConnection(self.url.netloc, timeout=6)
        headers = {"Content-Type": "application/json", "Accept-Language": language,
                   "Origin": f"http://{self.url.netloc}"}
        if authenticated:
            headers["X-Panel-Token"] = self.url.fragment
        try:
            conn.request("GET" if body is None else "POST", path,
                         None if body is None else json.dumps(body), headers)
            reply = conn.getresponse()
            return reply.status, reply.getheader("Content-Type"), reply.read()
        finally:
            conn.close()

    def json(self, body=None, **kwargs):
        code, _, content = self.request("/api/state", body, **kwargs)
        return code, json.loads(content)


@contextmanager
def panel(repo):
    with subprocess.Popen(["python3", "-B", ROOT / "model-settings/panel.py", "serve", "--repo", repo,
                           "--capabilities", "-"], cwd=repo, text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            proc.stdin.write(json.dumps({"providers": [{"providerInstanceId": "fixture",
                                                        "canRunChildTask": True, "models": [{"id": "model"}]}]}))
            proc.stdin.close()
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                if not selector.select(timeout=10):
                    raise AssertionError("Panel did not announce its URL")
                line = proc.stdout.readline().strip()
            if not line.startswith("http://127.0.0.1:") and not line.startswith("http://localhost:"):
                raise AssertionError(f"Panel did not start: {line!r} {proc.stderr.read()}")
            yield PanelHTTP(line)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


@contextmanager
def fixture(case_type=TargetFixture):
    isolated = case_type()
    try:
        isolated.setUp()
        yield isolated
    finally:
        isolated.doCleanups()
