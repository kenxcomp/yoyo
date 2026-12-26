"""Isolated real repositories and saved host pages for the peer inquiry contract."""

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from cross_repo_support import (
    DISPATCHER, FLOW, LEAD, LEAD_B, PROJECT_A, PROJECT_B,
    ROOT, SHAPES, WORKER, CrossRepoFixture, SidebarFixture, link, run_id,
)

INQUIRY = ROOT / "scripts/t3-peer-inquiry.py"
WORKFLOW = ROOT / "scripts/t3-workflow-state.sh"
TASK = "task-b"
EVENT = "block-1"
FACT = {"question": "What is the format?", "references": ["format.txt"]}
PORT_SERVER = """
import signal, socket, sys
sock = socket.socket()
sock.bind(('127.0.0.1', 0))
sock.listen()
print(sock.getsockname()[1], flush=True)
signal.pause()
"""


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def seconds(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


class PeerFixture(CrossRepoFixture):
    def setUp(self):
        SidebarFixture.setUp(self)
        os.environ["T3_FLOW_AUTO_DELIVER"] = "0"
        os.environ["TMPDIR"] = str(self.tmp)
        self.other = self.new_repo("repo-b")
        self.source_gid = self.source()
        self.target_gid = None
        self.projects = self.saved(self.listing(self.rows()))
        self.clock = self.tmp / "clock"
        self.clock.mkdir()
        (self.clock / "sitecustomize.py").write_text(
            "import os, pathlib, time\n"
            "_actual = time.time\n"
            "def shifted():\n"
            "    path = os.environ.get('PEER_TEST_SHIFT_FILE')\n"
            "    offset = pathlib.Path(path).read_text() if path else os.environ.get('PEER_TEST_SHIFT', '0')\n"
            "    return _actual() + float(offset)\n"
            "time.time = shifted\n"
        )

    def target(self, **fields):
        self.target_gid = self.coordinator(**fields)
        return self.target_gid

    def active(self, owner=False):
        return ["--lead", LEAD_B if owner else LEAD, "--group",
                self.target_gid if owner else self.source_gid]

    def invoke(self, *args, at=None, shift=0, env=None, background=False):
        argv = [sys.executable, "-B", str(INQUIRY), *map(str, args)]
        options = dict(cwd=at or self.repo, capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(self.clock),
                            "PEER_TEST_SHIFT": str(shift), **(env or {})})
        if background:
            child = subprocess.Popen(argv, cwd=options["cwd"], env=options["env"], text=True,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(self.stop, child)
            return child
        return subprocess.run(argv, timeout=20, **options)

    def result(self, process, outcome):
        if isinstance(process, subprocess.Popen):
            stdout, stderr = process.communicate(timeout=15)
        else:
            stdout, stderr = process.stdout, process.stderr
        if outcome == "error":
            # The baseline returns JSON even for inputs that must eventually fail closed.
            if stdout:
                self.assertEqual(json.loads(stdout.splitlines()[0]).get("outcome"), outcome)
            self.assertEqual(process.returncode, 2, stderr)
            self.assertEqual(stdout, "")
            self.assertRegex(stderr, r"^t3-peer-inquiry:[^\n]+\n?$")
            return
        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(len(stdout.splitlines()), 1, stdout)
        result = json.loads(stdout)
        self.assertEqual(result.get("outcome"), outcome, stdout)
        if outcome != "ready":
            self.assertNotIn("hostCall", result)
        self.assertNotIn("t3_thread_send", [call["tool"] for call in result.get("calls", [])])
        return result

    def discover(self, outcome, *args, projects=None):
        return self.result(self.invoke("discover", *self.active(), "--projects",
                                       projects or self.projects, *args), outcome)

    def candidate(self, *, group=None, thread=LEAD_B, project=PROJECT_B, stream=""):
        return {"projectId": project, "groupId": group or self.target_gid, "threadId": thread,
                "targetRef": "refs/heads/main", "stream": stream, "link": link(thread)}

    def issue(self, outcome="ready", *, subject=None, resource=None, event=EVENT, decision=False,
              candidate=None, read=None, extra=(), **options):
        subject_args = ("--resource", self.saved(resource)) if resource is not None else (
            "--question", self.saved(subject or FACT))
        candidate = candidate or self.candidate()
        thread = candidate["threadId"]
        return self.result(self.invoke(
            "ask", *self.active(), "--projects", self.projects, "--candidate", self.saved(candidate),
            "--read", f"{thread}={read or self.saved(self.thread(thread, candidate['projectId']))}",
            "--decision" if decision else "--event", event, *subject_args, *extra, **options), outcome)

    def collect(self, outcome, *args, event=EVENT, page=None, age=0, **options):
        # A page that is fresh for the shifted clock of the CLI has a shifted modification time.
        age -= options.get("shift", 0)
        evidence = ("--read", f"{LEAD_B}={self.saved(page, age)}") if page is not None else ()
        result = self.result(self.invoke("collect", *self.active(), "--event", event,
                                         *evidence, *args, **options), outcome)
        if outcome not in ("waiting", "evidence_required"):
            self.assertIs(result["terminal"], True)
        return result

    def envelope(self, *, resource=None, event=EVENT, subject=None, created=None, source=None, target=None):
        subject = resource if resource is not None else subject or FACT
        kind = "resource-occupancy" if resource is not None else "readonly-fact"
        source = source or {"projectId": PROJECT_A, "groupId": self.source_gid, "leadThreadId": LEAD}
        target = target or {"projectId": PROJECT_B, "groupId": self.target_gid, "leadThreadId": LEAD_B}
        identity = [1, source["groupId"], event, target["groupId"], target["leadThreadId"], kind, subject]
        encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        now = time.time() if created is None else created
        return {"version": 1, "inquiryId": "pi-" + sha256(encoded.encode()).hexdigest()[:32],
                "eventId": event, "kind": kind, "hop": 1, "maxHops": 1, "source": source,
                "target": target, **({"resource": subject} if resource is not None else subject),
                "createdAt": iso(now), "deadline": iso(now + 90)}

    @staticmethod
    def inquiry_text(envelope):
        return f"T3_COORDINATOR_INQUIRY_V1 {envelope['inquiryId']}\nKeep the reply in this run.\n" + json.dumps(envelope)

    def reply_text(self, envelope, status="fact_answered", *, at=None, evidence=None, **fields):
        value = {"version": 1, "inquiryId": envelope["inquiryId"], "terminal": True,
                 "status": status, "reason": None, "answeredBy": envelope["target"],
                 "evidence": evidence if evidence is not None else {
                     "answer": "JSON", "references": ["format.txt"], "ref": "refs/heads/main",
                     "commit": self.git(self.other, "rev-parse", "HEAD")},
                 "answeredAt": iso(time.time() if at is None else at), **fields}
        return f"T3_COORDINATOR_INQUIRY_REPLY_V1 {value['inquiryId']}\n" + json.dumps(value)

    def host_page(self, envelope, *, text=None, replies=(), sender=LEAD, state="running",
                  ordinal=2, earlier=(), later=(), extra=(), at=None, incomplete=False):
        stamp = iso(time.time() if at is None else at)
        thread = LEAD_B
        message = text if text is not None else self.inquiry_text(envelope)
        started = envelope["createdAt"]
        incoming = self.message(message, thread=thread, ordinal=ordinal, position=10,
                                sender=sender, updatedAt=started)
        items = [*earlier, incoming]
        for index, reply in enumerate(replies, 11):
            if isinstance(reply, str):
                reply = {"text": reply}
            items.append({**SHAPES["assistantMessage"], "position": index,
                          "sourceThreadId": thread, "runId": run_id(thread, ordinal),
                          "itemId": f"turn-item:provider:{index}", "messageId": f"message:provider:{index}",
                          "updatedAt": stamp, **reply})
        items.extend(later)
        run = {**SHAPES["run"], "runId": run_id(thread, ordinal), "ordinal": ordinal,
               "status": state, "requestedAt": started, "startedAt": started,
               "completedAt": stamp if state in ("completed", "failed") else None}
        page = self.thread(thread, envelope["target"]["projectId"],
                           activeRunId=run["runId"] if state == "running" else None,
                           status=state, latestRunId=run["runId"], runCount=ordinal,
                           itemCount=len(items))
        return {**page, "items": items, "recentRuns": [*extra, run], "hasMore": False,
                "earlierPosition": items[0]["position"] if incomplete else None,
                "nextPosition": items[-1]["position"]}

    def answer_args(self, envelope, *, page=None, source_read=None, age=0, extra=()):
        source = envelope["source"]
        source_read = source_read or self.thread(source["leadThreadId"], source["projectId"])
        return ["answer", *self.active(owner=True), "--projects", self.projects,
                "--own-read", self.saved(page or self.host_page(envelope), age),
                "--read", f"{source['leadThreadId']}={self.saved(source_read)}", *extra]

    def answer(self, outcome, envelope, *, status=None, reason=None, shift=0, **fields):
        result = self.result(self.invoke(*self.answer_args(envelope, **fields), at=self.other, shift=shift), outcome)
        if outcome == "reply":
            self.assertEqual(result["status"], status)
            self.assertEqual(result["reply"]["reason"], reason)
            self.assertEqual(result["reply"]["inquiryId"], envelope["inquiryId"])
            marker, payload = result["text"].splitlines()
            self.assertEqual(marker, f"T3_COORDINATOR_INQUIRY_REPLY_V1 {envelope['inquiryId']}")
            self.assertEqual(json.loads(payload), result["reply"])
        return result

    def submit_in(self, gid, command, op, *, at=None, expected=0, task=TASK, **fields):
        body = self.command(gid, op, command, task=task, **fields)
        result = self.run_process([sys.executable, "-B", FLOW, "group", "submit",
                                   "--file", self.file(body), "--no-send"], at or self.repo, expected=expected)
        return json.loads(result) if expected == 0 else result

    def open_task(self, gid, *, at, worktree=None, worker=WORKER, task=TASK, dispatcher=DISPATCHER,
                  status="running"):
        self.worktree = worktree or self.task_worktree(at, task)
        command = f"launch-{task}"
        self.submit_in(gid, command, "task.launch", at=at, task=task, transportMode="local-direct-legacy")
        self.claim(gid, command, repo=at, dispatcher=dispatcher)
        self.bind_worker(gid, task=task, worker=worker, repo=at, dispatcher=dispatcher, status=status)
        self.complete(gid, command, repo=at, dispatcher=dispatcher)
        return self.worktree

    def pause(self, choice="Use CSV", *, decision=EVENT, **fields):
        body = self.question(self.source_gid, decision)
        body.update(options=[choice, "Choose another format"], recommendation=choice, **fields)
        return self.flow("group", *self.notify_args(body))

    def session_select(self, gid=None, *, owner=False):
        return (["--group", gid, "--target-ref", "refs/heads/main"] if gid else
                ["--coordinator", LEAD_B if owner else LEAD])

    def session(self, gid=None, *, owner=False):
        return self.autonomous("enable", *self.session_select(gid, owner=owner), "--target-branch",
                               "main", repo=self.other if owner else self.repo)["SESSION_ID"]

    @staticmethod
    def stop(child):
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=5)

    def child(self, code, *, at, args=(), env=None):
        child = subprocess.Popen([sys.executable, "-B", "-c", code, *map(str, args)],
                                 cwd=at, env=env, text=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.addCleanup(self.stop, child)
        return child

    def await_file(self, path, child=None, timeout=8):
        stop = time.monotonic() + timeout
        while not path.exists() and time.monotonic() < stop:
            if child is not None and child.poll() is not None:
                self.fail(f"Child exited before barrier {path.name}: {child.communicate()}")
            time.sleep(0.01)
        self.assertTrue(path.exists(), f"Barrier {path.name} was not reached")

    def listener(self, at, *, code=PORT_SERVER):
        ready = self.tmp / f"port-{time.monotonic_ns()}"
        child = self.child("import sys\nsys.stdout = open(sys.argv[1], 'w')\n" + code, at=at, args=[ready])
        stop = time.monotonic() + 5
        while time.monotonic() < stop:
            if ready.exists():
                line = ready.read_text().strip()
                if line:
                    return child, {"kind": "tcp-port", "id": line, "details": {}}
            if child.poll() is not None:
                self.fail(f"Listener exited: {child.communicate()}")
            time.sleep(0.01)
        self.fail("Listener did not publish its ephemeral port")

    def register(self, at, resource, lifetime="task", outcome="registered", resource_id=None):
        return self.result(self.invoke("register", "--kind", resource["kind"], "--id",
                                       resource_id or resource["id"], "--lifetime", lifetime, at=at), outcome)

    def owner_task(self):
        if self.target_gid is None:
            self.target(dispatcher=DISPATCHER)
        worktree = self.open_task(self.target_gid, at=self.other)
        meta = {**self.launch_payload()["meta"], "coordinatorThreadId": LEAD_B, "taskThreadId": WORKER,
                "modelConfig": {"HOST": {"providerInstanceId": "test", "model": "fixture"}}}
        self.run_process(["bash", WORKFLOW, "init", "--file",
                          self.file({"stage": "completed", "taskMeta": meta})], worktree)
        return worktree

    def close_owner_task(self, worktree, *, settle=True, during_cleanup=None):
        self.bind_worker(self.target_gid, task=TASK, repo=self.other, status="completed")
        if settle:
            original = self.repo
            try:
                self.repo = self.other
                if during_cleanup is None:
                    self.settled(self.target_gid, worktree)
                else:
                    self.settle_with_callback(worktree, during_cleanup)
            finally:
                self.repo = original

    def settle_with_callback(self, worktree, callback):
        gid = self.target_gid
        command = self.settle_command(gid, worktree)
        self.flow("group", *self.freeze_args(gid, worktree, command=command))
        owner = self.owner(gid, command)
        run = run_id(WORKER, 9)
        self.flow("group", "bind-cleanup", *owner, "--task", TASK, "--run", run)
        callback()
        receipt = {"worktreePath": str(worktree), "cleanupRunId": run, "gitStatusClean": True,
                   "removedWorktrees": [], "deletedBranches": [], "diskFreeSummary": "80 GiB free"}
        self.flow("group", "cleanup-receipt", "--group", gid, "--command", command,
                  "--thread", WORKER, "--file", self.file(receipt), "--from-dispatcher",
                  "--dispatcher", DISPATCHER, "--epoch", "1", "--no-send")
        args = ("settle-cleanup", *owner, "--task", TASK, "--run", run, "--status", "completed", "--idle")
        self.assertEqual(self.flow("group", *args)["action"], "organize_once")
        self.flow("group", *args, "--confirm-organized")
        self.finish(gid, command)

    def owner_evidence(self, worktree, *, worker=None, others=(), omit_worker=False, project=PROJECT_B,
                       already_read=()):
        worker = worker or self.thread(WORKER, project, status="completed", settled=True,
                                       activeRunId=None, latestRunId=run_id(WORKER, 9), runCount=9,
                                       pendingRequestCount=0, worktreePath=str(worktree))
        owner = self.thread(LEAD_B, project, status="running", activeRunId=run_id(LEAD_B, 2))
        dispatcher = self.thread(DISPATCHER, project)
        # The host lists two fields that a thread read does not have.
        rows = [{**row["thread"], "waitingForInput": row["thread"]["pendingRequestCount"] > 0,
                 "pendingBackgroundTasks": []} for row in (owner, dispatcher, worker, *others)]
        listing = {"threads": rows, "nextCursor": None, "total": len(rows)}
        args = ["--listing", f"{project}={self.saved(listing)}"]
        for row in [owner, dispatcher, *([] if omit_worker else [worker]), *others]:
            thread = row["thread"]["threadId"]
            if thread not in already_read:
                args += ["--read", f"{thread}={self.saved(row)}"]
        return args

    def task_worktree(self, at, task):
        path = self.tmp / f"worktree-{task}"
        self.git(at, "worktree", "add", "-q", "-b", f"feat/{task}", path, "main")
        return path

    def release_case(self, kind="lockfile", *, register=True, lifetime="task", settle=True, finish=True):
        worktree = self.owner_task()
        if kind == "tcp-port":
            holder, resource = self.listener(worktree)
        elif kind == "lockfile":
            holder = self.child("import signal; signal.pause()", at=worktree)
            path = worktree / "tool.lock"
            path.write_text(f"{holder.pid}\n")
            resource = {"kind": kind, "id": str(path), "details": {}}
            # Lockfile remains untracked, while the actual cleanup can truthfully report a clean worktree.
            exclude = Path(self.git(worktree, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
            with exclude.open("a") as file:
                file.write("\n/tool.lock\n")
        else:
            holder = None
            resource = {"kind": kind, "id": "synthetic-exclusive-handle", "details": {}}
        if register:
            entry = self.register(worktree, resource, lifetime, resource_id="tool.lock" if kind == "lockfile" else None)
            self.assertEqual(entry["taskId"], TASK)
            self.assertEqual(entry["groupId"], self.target_gid)
            self.assertEqual({"details": {}, **entry["resource"]}, resource)     # `details` is optional
            if holder is not None:
                self.assertEqual(entry["holder"]["pid"], holder.pid)
        if kind == "lockfile":
            self.stop(holder)
        if finish:
            self.close_owner_task(worktree, settle=settle)
        return worktree, holder, resource

    def journal(self, envelope):
        return self.other / ".git/t3-peer-inquiry-v1/received" / f"{envelope['inquiryId']}.json"

    def barriers(self, envelope, *stages):
        """Wrap real commands. Each named barrier stops only its first matching probe."""
        bin_path = self.tmp / f"shim-{time.monotonic_ns()}"
        bin_path.mkdir()
        for name in ("git", "lsof", "ps"):
            real = shutil.which(name)
            self.assertIsNotNone(real)
            wrapper = bin_path / name
            wrapper.write_text(f"""#!{sys.executable}
import json, os, pathlib, sys, time
journal = pathlib.Path({str(self.journal(envelope))!r})
try:
    releasing = json.loads(journal.read_bytes()).get("state") == "releasing"
except (OSError, ValueError):
    releasing = False
args = sys.argv[1:]
name = {name!r}
stages = {stages!r}
prelock = pathlib.Path({str(bin_path / 'seen-prelock')!r})
stage = None
if releasing:
    if name == "git" and not prelock.exists():
        prelock.touch()
        if "prelock" in stages:
            stage = "prelock"
    elif name == "git" and "ls-files" in args and "index" in stages:
        stage = "index"
    elif name in ("lsof", "ps") and prelock.exists() and name in stages:
        stage = name
if stage:
    directory = pathlib.Path(__file__).parent
    ready = directory / (stage + ".ready")
    try:
        ready.touch(exist_ok=False)
    except FileExistsError:
        pass
    else:
        deadline = time.monotonic() + 8
        while not (directory / (stage + ".go")).exists() and time.monotonic() < deadline:
            time.sleep(.01)
os.execv({real!r}, [{real!r}, *args])
""")
            wrapper.chmod(0o700)
        return bin_path, {"PATH": f"{bin_path}{os.pathsep}{os.environ['PATH']}"}
