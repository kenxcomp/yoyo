"""Private repositories and public entry points for Coordinator Hub scenarios."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
import select
import subprocess
from urllib.parse import urlsplit

from sidebar_support import (
    CLEANUP, DISPATCHER, ROOT, TASK, WORKER, SidebarFixture, group_commands, group_receipts, group_store,
)
from communication import continuation


SCRIPT = ROOT / "scripts/t3-coordinator-hub.py"
FALLBACK = "有一项决定等你答复"
OLD_MESSAGE = "有一条消息长时间没有送达"


def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


class HubFixture(SidebarFixture):
    def group(self, gid, repo=None):
        return group_store.find_group(repo or self.repo, group_id=gid, strict=True)

    def group_file(self, gid, repo=None):
        repo = repo or self.repo
        record = self.group(gid, repo)
        return group_store.group_path(repo, record["targetRef"], record.get("stream"))

    @contextmanager
    def changed(self, path, edit):
        before = path.read_bytes()
        value = json.loads(before)
        edit(value)
        path.write_text(json.dumps(value), encoding="utf-8")
        try:
            yield value
        finally:
            path.write_bytes(before)

    def question(self, gid, name="pick", *, repo=None, task=TASK, summary=None, **fields):
        record = self.group(gid, repo)
        note = {
            "version": 1, "groupId": gid, "epoch": record["epoch"], "taskId": task,
            "notificationId": "note-" + name, "kind": "decision.required", "terminal": False,
            "decisionId": name, "summary": summary or ("Choose " + name),
            "options": ["First", "Second"], "recommendation": "First", **fields,
        }
        group_commands.notify(repo or self.repo, note, dispatcher_thread=record["activeDispatcherThreadId"])
        written = self.group(gid, repo)
        self.assertEqual(written["decisions"][name]["status"], "open")
        self.assertEqual(written["notifications"][note["notificationId"]], note)
        return note

    def live_flow(self, gid, *, stage=2, event=None):
        head = self.run_process(["git", "rev-parse", "HEAD"], self.repo).strip()
        request = "sample-request"
        return self.launch_v2_record(
            gid, run="initial-run", event=event,
            command={"v": 1, "task": TASK, "op": "task.start", "stage": stage,
                     "channel": "message", "request": request, "head": head, "tier": "standard"},
        )

    def receipt(self, gid, path, op_key, *, stage=2, event="blocked"):
        record = json.loads(path.read_text())
        command = record["command"]
        payload = {"v": 1, "stage": stage, "task": TASK, "request": command["request"],
                   "head": command["head"], "event": event, "evidenceRef": "incident",
                   "summary": "Check " + op_key}
        if event == "decision.required":
            payload.update(options=["First", "Second"], recommendation="First")
        return continuation.publish_human_direct_event(
            self.repo, group_id=gid, group_scope_id=record["groupScopeId"], task_id=TASK,
            request_id=command["request"], worker_thread=WORKER, op_key=op_key,
            event=payload, record=record,
        )

    def start_cleanup(self, gid):
        self.submit(gid, CLEANUP, "task.settle", workerThreadId=WORKER,
                    payload={"worktreePath": str(self.worktree)})
        self.claim(gid, CLEANUP)
        self.freeze(gid)
        run = "sample-cleanup-run"
        self.flow("group", "bind-cleanup", "--group", gid, "--command", CLEANUP, "--task", TASK,
                  "--dispatcher", DISPATCHER, "--epoch", 1, "--run", run)
        return run

    def cleanup_receipt(self, gid, run, *, from_dispatcher=True):
        return group_receipts.write_cleanup_receipt(
            self.repo, group_id=gid, command_id=CLEANUP, worker_thread=WORKER,
            from_dispatcher=from_dispatcher, dispatcher_thread=DISPATCHER, epoch=1,
            receipt_data={"worktreePath": str(self.worktree), "cleanupRunId": run,
                          "gitStatusClean": True, "removedWorktrees": [], "deletedBranches": [],
                          "diskFreeSummary": "80 GiB free"},
        )

    def forget_launch(self, gid, name="launch"):
        """Without its launch command, a task is named by its verified workflow state."""
        group_store.command_file_path(self.repo, gid, name).unlink()

    def input(self, roots=None, texts=()):
        return {"version": 1, "roots": list(map(str, [self.repo] if roots is None else roots)),
                "texts": list(texts)}

    def invoke(self, *args, payload=None, expected=0, env=None):
        argv = ["python3", "-B", SCRIPT, *args]
        process = subprocess.run(list(map(str, argv)), cwd=self.repo, text=True,
                                 input=payload, capture_output=True, timeout=25, env=env)
        self.assertEqual(process.returncode, expected,
                         f"{args[0]} must exit {expected} and emit its contracted result: {process.stderr.strip()}")
        return process

    def hub(self, mode, *args, body=None, expected=0):
        return self.invoke(mode, "--input", "-", *args,
                           payload=json.dumps(self.input() if body is None else body), expected=expected).stdout

    def pending(self, *args, body=None):
        return json.loads(self.hub("pending", *args, body=body))

    @contextmanager
    def server(self, body=None, idle=60):
        with subprocess.Popen(
            ["python3", "-I", "-B", str(SCRIPT), "serve", "--idle", str(idle)],
            cwd=self.repo, text=True, start_new_session=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            # A fake Git must stop only the Hub and never the writers of a test.
            env={**os.environ, "HUB_TEST_READER": "yes"},
        ) as process:
            try:
                process.stdin.write(json.dumps(self.input() if body is None else body))
                process.stdin.close()
                self.assertTrue(select.select([process.stdout], [], [], 5)[0],
                                "serve must bind and announce a URL before scanning")
                url = process.stdout.readline().strip()
                self.assertRegex(url, r"^http://127\.0\.0\.1:[0-9]+/#\S+$",
                                 "serve must announce a tokenized loopback URL")
                yield Panel(url, process)
            finally:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


class Panel:
    def __init__(self, url, process):
        self.url = urlsplit(url)
        self.process = process

    def request(self, path="/api/state", *, method="GET", token=True, headers=(), body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.url.port, timeout=16)
        try:
            connection.putrequest(method, path, skip_host=True)
            if all(key.lower() != "host" for key, _ in headers):
                connection.putheader("Host", self.url.netloc)
            if token:
                connection.putheader("X-Panel-Token", self.url.fragment if token is True else token)
            for key, value in headers:
                connection.putheader(key, value)
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode()
        finally:
            connection.close()

    def state(self, test):
        status, _, body = self.request()
        test.assertEqual(status, 200, "authenticated GET must return the Hub view")
        result = json.loads(body)
        test.assertEqual(result["schemaVersion"], 1)
        test.assertNotIn(self.url.fragment, body)
        return result
