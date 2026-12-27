"""Isolated repositories and saved host responses for the public Kerrigan commands."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from cross_repo_support import CrossRepoFixture, FLOW, LEAD, LEAD_B, PROJECT_A, PROJECT_B, ROOT, SHAPES, run_id

CLI = ROOT / "scripts/t3-kerrigan.py"
HUB = "mcp:launch:kerrigan"
NEXT = "mcp:launch:next-hub"
SCRATCH = "no-project"
SUMMARY = "Choose the export format.\nThe consumers need a stable format."
OPTIONS = ["Use JSON", "Use CSV"]
WORDING = "Add support for export."


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def numbered(label):
    return label.lstrip("#").split()[0]


def envelope(kind="interview", **fields):
    return {"version": 1, "kind": kind, "summary": SUMMARY, **fields}


class KerriganFixture(CrossRepoFixture):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "kerrigan"
        self.state_file = self.state / "state.json"
        self.scratch = self.tmp / SCRATCH
        self.scratch.mkdir()
        os.environ.update(T3_KERRIGAN_STATE_DIR=str(self.state), T3_FLOW_AUTO_DELIVER="0", TMPDIR=str(self.tmp),
                          T3_AUTONOMOUS_STATE_DIR=str(self.tmp / "autonomous"))
        self.projects = self.saved(self.listing(self.rows(self.project(SCRATCH, self.scratch, "No project"))))
        self.gid = self.source()
        self.epoch = None

    def invoke(self, *args, at=None, cli=CLI, background=False, env=None):
        argv = [sys.executable, "-B", cli, *map(str, args)]
        kwargs = dict(cwd=at or self.scratch, text=True, env={**os.environ, **(env or {})})
        if background:
            process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
            self.addCleanup(self.stop_process, process)
            return process
        return subprocess.run(argv, capture_output=True, timeout=20, **kwargs)

    @staticmethod
    def stop_process(process):
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)

    def collect_process(self, process):
        out, err = process.communicate(timeout=20)
        return subprocess.CompletedProcess(process.args, process.returncode, out, err)

    def result(self, process, outcome):
        self.assertEqual(process.returncode, 0, (process.args, process.stdout, process.stderr))
        self.assertEqual(len(process.stdout.splitlines()), 1, process.stdout)
        result = json.loads(process.stdout)
        self.assertEqual(result.get("outcome"), outcome, result)
        return result

    def error(self, process, phrase=None):
        if process.returncode == 0:
            self.fail(f"Expected exit 2, received {process.stdout.strip()}")
        self.assertEqual(process.returncode, 2, process.stderr)
        self.assertEqual(process.stdout, "")
        self.assertEqual(len(process.stderr.splitlines()), 1, process.stderr)
        self.assertTrue(process.stderr.startswith("t3-kerrigan:"), process.stderr)
        if phrase:
            self.assertIn(phrase, process.stderr)

    def hub(self, outcome, *args, **kwargs):
        return self.result(self.invoke(*args, **kwargs), outcome)

    def snapshot(self):
        return {path.name: path.read_bytes() for path in self.state.glob("*") if path.is_file()}

    @contextmanager
    def unchanged(self):
        before = self.snapshot()
        yield
        self.assertEqual(self.snapshot(), before)

    def start_args(self, thread=HUB, *, own=True, project=SCRATCH, projects=None, **fields):
        return ("start", "--thread", thread, "--projects", projects or self.projects,
                *(self.read(thread, project, **fields) if own else []))

    def start(self, outcome="registered", *args, thread=HUB, at=None, **fields):
        result = self.hub(outcome, *self.start_args(thread, **fields), *args, at=at)
        if "registration" in result:
            self.epoch = result["registration"]["epoch"]
        return result

    def hub_args(self, thread=HUB, epoch=None):
        return ("--thread", thread, "--epoch", epoch or self.epoch)

    def turn(self, *args, outcome="turn", thread=HUB):
        return self.hub(outcome, "turn", *self.hub_args(thread), *args)

    def coord_args(self, lead=LEAD, group=None):
        return ("--lead", lead, "--group", group or self.gid)

    def route(self, outcome="evidence_required", *, lead=LEAD, group=None, at=None):
        return self.hub(outcome, "route", *self.coord_args(lead, group), at=at or self.repo)

    def publish_args(self, source="question", *, body=None, read=True, lead=LEAD, group=None, hub=HUB):
        body = envelope(options=OPTIONS) if body is None else body
        return ("publish", *self.coord_args(lead, group),
                *(("--source-id", source) if source is not None else ()), "--envelope", self.file(body),
                *(self.read(hub, SCRATCH) if read is True else read or ()))

    def publish(self, outcome="ready", *args, at=None, **kwargs):
        return self.hub(outcome, *self.publish_args(**kwargs), *args, at=at or self.repo)

    def accept(self, outcome, *args, at=None, lead=LEAD, group=None):
        owner = ("--lead", lead) if group is False else self.coord_args(lead, group)
        return self.hub(outcome, "accept", *owner, *args, at=at or self.repo)

    def local(self, label, words=OPTIONS[0]):
        """The arguments for an answer that the user typed in the coordinator thread."""
        path = self.tmp / f"answer-{time.monotonic_ns()}.txt"
        path.write_text(words)
        return ("--local", f"{numbered(label)}:1", "--answer", path)

    def takeover(self, lead=LEAD_B):
        gid = self.bootstrap(lead=lead, project=PROJECT_A, dispatcher=None, extra=("--takeover",))
        self.assertEqual(gid, self.gid)
        return gid

    def transcript(self, thread, entries, *, active, project=SCRATCH, root=None, base=None):
        """Entries in timeline order are (ordinal, author, text[, overrides])."""
        base = time.time() + 1 if base is None else base
        items = []
        for position, (ordinal, author, content, *overrides) in enumerate(entries):
            at = iso(base + ordinal * 3)
            if author == "assistant":
                item = dict(SHAPES["assistantMessage"], updatedAt=iso(base + ordinal * 3 + 1))
            else:
                item = dict(SHAPES["agentMessage"], updatedAt=at)
                if author == "human":
                    item.pop("senderThreadId")
                    item.update(createdBy="user", creationSource="web")
                else:
                    item["senderThreadId"] = author
            item.update(position=position, sourceThreadId=thread, runId=run_id(thread, ordinal),
                        messageId=f"message:fixture:{ordinal}:{position}", text=content,
                        itemId=f"turn-item:message:{ordinal}:{position}")
            if overrides:
                item.update(overrides[0])
            items.append(item)
        recent = [dict(SHAPES["run"], runId=run_id(thread, n), ordinal=n, requestedAt=iso(base + n * 3),
                       startedAt=iso(base + n * 3), completedAt=None if n == active else iso(base + n * 3 + 2),
                       status="running" if n == active else "completed")
                  for n in sorted({active} | {entry[0] for entry in entries}, reverse=True)]
        page = self.thread(thread, project, worktreePath=str(root) if root else None, status="running",
                           activeRunId=run_id(thread, active), latestRunId=run_id(thread, active),
                           itemCount=len(items), runCount=len(recent))
        page.pop("earlierPosition", None)
        return dict(page, items=items, recentRuns=recent)

    def proof(self, entries, *, active, positions=None, base=None):
        page = self.transcript(HUB, entries, active=active, base=base)
        if positions is None:
            positions = [len(entries) - 1]
        quotes = [{key: page["items"][index][key] for key in ("messageId", "text")} for index in positions]
        return ("--quotes", self.file(quotes), "--own-read", self.file(page))

    def received(self, message, *, lead=LEAD, sender=HUB, project=PROJECT_A, root=None, entries=()):
        page = self.transcript(lead, [(1, sender, message), *entries], active=1, project=project,
                               root=root or self.repo)
        return ("--own-read", self.file(page))

    def displayed(self, label):
        return self.turn("--item", label, outcome="item")["text"]

    def send(self, result, target, marker):
        call = result["hostCall"]
        self.assertEqual(call["tool"], "t3_thread_send")
        args = call["args"]
        self.assertEqual((args["threadId"], args["mode"]), (target, "queue"))
        self.assertTrue(args["clientRequestId"])
        self.assertTrue(args["message"].startswith(marker), args["message"])
        return args["message"]

    def shim(self, source):
        path = self.tmp / f"shim-{time.monotonic_ns()}"
        path.mkdir()
        (path / "sitecustomize.py").write_text(source)
        return {"PYTHONPATH": str(path)}

    def clock_shift(self, seconds):
        return self.shim(f"import time\n_clock = time.time\ntime.time = lambda: _clock() + {seconds!r}\n")

    @contextmanager
    def paused(self, *args, destination, at=None, cli=CLI, occurrence=1, lock=False):
        """Pause before the selected rename or flock and expose a bounded file barrier."""
        token = self.tmp / f"barrier-{time.monotonic_ns()}"
        release = token.with_suffix(".release")
        env = self.shim(f"""
import fcntl
import os
from pathlib import Path
import time

count = 0
def barrier(path):
    global count
    if not str(path).endswith({str(destination)!r}):
        return
    count += 1
    if count == {occurrence}:
        Path({str(token)!r}).touch()
        deadline = time.monotonic() + 15
        while not Path({str(release)!r}).exists():
            if time.monotonic() >= deadline:
                os._exit(97)
            time.sleep(.01)

_replace = os.replace
_flock = fcntl.flock
def replace(src, dst, *args, **kwargs):
    barrier(dst)
    return _replace(src, dst, *args, **kwargs)

def flock(fd, op):
    if op & (fcntl.LOCK_SH | fcntl.LOCK_EX):
        import inspect
        for frame in inspect.stack():
            handle = frame.frame.f_locals.get("handle")
            if hasattr(handle, "fileno") and (handle is fd or handle.fileno() == fd):
                path = frame.frame.f_locals.get("lock_path") or frame.frame.f_locals.get("path")
                if path:
                    barrier(path)
                    break
    return _flock(fd, op)

if {lock!r}:
    fcntl.flock = flock
else:
    os.replace = replace
""")
        child = self.invoke(*args, at=at, cli=cli, background=True, env=env)
        try:
            deadline = time.monotonic() + 10
            while not token.exists() and child.poll() is None and time.monotonic() < deadline:
                time.sleep(.01)
            if child.poll() is not None:
                result = self.collect_process(child)
                self.fail(f"Command exited before its write barrier: {result.stdout.strip()} {result.stderr.strip()}")
            self.assertTrue(token.exists(), "Command did not reach its write barrier")
            yield child, release
        finally:
            release.touch()
            self.stop_process(child)
