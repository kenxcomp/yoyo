"""The Native UI Bridge inside one process: the transport, the leases, the journal and each adapter."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "model-settings"), str(ROOT / "tests")]

from cross_repo_support import LEAD, link
from fixtures.standing.support import Sandbox
from kerrigan_support import OPTIONS, WORDING, KerriganFixture, envelope
from retirement_support import RetirementFixture
from sidebar_support import DISPATCHER, LEAD as LEAD_THREAD, TASK, WORKER, SidebarFixture

from nativebridge import Refused, capability, contexts, control, lifecycle, operations, paths, router, server
from communication.contracts import validate
from kerrigan import requests
from nativebridge import candidate_files, project_groups, retry_adapter
from retry import snapshots
from retry.store import RetryStore

FRONT = "0" * 64
THREAD = "sample-thread"
ROUTE = {"provider": "codex", "model": "m1", "effort": "low"}
CATALOG = {"inheritedProviderInstanceId": "codex", "providers": [{
    "providerInstanceId": "codex", "displayName": "Codex", "canRunChildTask": True, "models": [
        {"id": name, "label": name, "options": [{"id": "reasoningEffort", "values": ["low", "high"], "default": "high"}]}
        for name in ("m1", "m2")]}]}
RUNS = [{"runId": "R1", "ordinal": 1, "status": "completed", "providerInstanceId": "codex", "executedModel": "m1"}]


class Bridge:
    """One service object. Calls go straight to the route that a checked HTTP request reaches."""

    def open_bridge(self, repo=None, threads=(THREAD,)):
        home = self.tmp / "t3"
        (home / "userdata").mkdir(parents=True)
        changed = patch.dict(os.environ, T3CODE_HOME=str(home), GIT_OPTIONAL_LOCKS="0")
        changed.start()
        self.addCleanup(changed.stop)
        self.service = lifecycle.Service(paths.open_runtime(create=True), [])
        self.addCleanup(self.close_bridge)
        self.gate = self.service.gate
        self.lease = self.gate.find(self.gate.issue("consumer-1", 1, FRONT))
        self.project_id = "P1"
        repo = str(repo or self.repo)
        self.service.contexts.register({
            "projectPages": [{"requestedCursor": None, "page": {"nextCursor": None, "projects": [{
                "id": self.project_id, "title": "Sample", "workspaceRoot": repo, "archivedAt": None,
                "deletedAt": None}]}}],
            "threads": [{"threadId": name, "projectId": None, "checkout": repo} for name in threads]})
        row = self.service.contexts.view()[0]
        self.repository_id, self.checkout_id = row["repositoryId"], row["checkouts"][0]["checkoutId"]

    def close_bridge(self):
        for listener in (self.service.server, self.service.control):
            listener.socket.close()
        os.unlink(self.service.control.path)

    def call(self, method, path, body=None, lease=None):
        if lease is None and self.lease in self.gate.leases:
            # As its helper does. A test can last longer than one lease, and an ended lease stays ended.
            self.lease.expires = time.monotonic() + control.LEASE_SECONDS
        request = server.Request(method, path, {}, b"")
        return router.answer(self.service, lease or self.lease, request,
                             lambda: router.decode_body(json.dumps(body).encode()))

    def get(self, module, expected="ok", **query):
        from urllib.parse import urlencode
        status, reply = self.call("GET", f"/v1/{module}" + ("?" + urlencode(query) if query else ""))
        self.assertEqual((status, reply["status"]), (200, expected), reply)
        return reply

    def post(self, module, action, target=None, params=None, expected=None, *, operation=True, **fields):
        body = {"version": 1, "instanceId": self.service.instance, "action": action, "target": target or {},
                "params": params or {}, **fields}
        if operation:
            body["operationId"] = str(uuid4()) if operation is True else operation
        if expected is not None:
            body["expected"] = expected
        return self.call("POST", f"/v1/{module}/action", body)

    def done(self, answer, state="completed"):
        operation = answer[1]["data"]["operation"]
        self.assertEqual(operation["state"], state, answer)
        return operation

    def refused(self, answer, code, status=409):
        self.assertEqual((answer[0], answer[1].get("error", {}).get("code")), (status, code), answer)
        return answer[1]["data"]

    def facts(self, **fields):
        body = {"version": 1, "instanceId": self.service.instance, "checkoutId": self.checkout_id, "threadId": THREAD,
                "catalog": CATALOG, "runs": RUNS, **fields}
        return self.call("POST", "/v1/contexts", {key: value for key, value in body.items() if value is not None})


class Framing(unittest.TestCase):
    def test_a_request_head_is_strict(self):
        good = b"POST /v1/x HTTP/1.1\r\nHost: 127.0.0.1:1\r\nContent-Length: 2"
        self.assertEqual(server.parse_head(good, b"{}").headers["content-length"], "2")
        for head, rest in (
                (b"POST /v1/x", b""), (b"POST  /v1/x HTTP/1.1", b""), (b"POST http://x/ HTTP/1.1", b""),
                (good + b"\r\nhost: a", b"{}"), (good + b"\r\nTransfer-Encoding: chunked", b"{}"),
                (good + b"\r\nX : a", b"{}"), (good + b"\r\n folded", b"{}"), (good, b"{}{"),
                (good.replace(b"2", b"+2"), b"{}"), (b"GET /v1/x HTTP/1.1\r\nContent-Length: 1", b""),
                (b"GET /v1/x HTTP/1.1\r\nX: " + b"a" * server.HEADER_LIMIT, b"")):
            with self.subTest(head[:60]), self.assertRaises(Refused) as caught:
                server.parse_head(head, rest)
            self.assertEqual(caught.exception.code, "bad_request")

    def test_a_body_is_one_plain_object(self):
        deep = lambda levels: b'{"a":' * levels + b"1" + b"}" * levels
        self.assertTrue(router.decode_body(deep(32)))
        for raw in (deep(33), b"[]", b"{", b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":1e999}', b'{"a":"\\ud800"}', b"\xff"):
            with self.subTest(raw[:20]), self.assertRaises(Refused):
                router.decode_body(raw)

    def test_a_control_message_is_closed(self):
        self.assertEqual(control.parse(b'{"op":"status","version":1}')["op"], "status")
        for raw, code in ((b'{"op":"status"}', "invalid_request"), (b'{"op":"status","version":2}', "contract_unsupported"),
                          (b'{"op":"status","version":1,"x":1}', "invalid_request"), (b"[]", "invalid_request"),
                          (b'{"op":["status"],"version":1}', "invalid_request"),
                          (b'{"op":"lease.renew","version":1,"instanceId":"i","lease":1}', "invalid_request")):
            with self.subTest(raw), self.assertRaises(Refused) as caught:
                control.parse(raw)
            self.assertEqual(caught.exception.code, code)


class Leases(unittest.TestCase):
    def setUp(self):
        self.gate = control.Gate()

    def test_a_consumer_has_one_lease_and_eight_are_live(self):
        first = self.gate.issue("consumer-1", 1, FRONT)
        self.gate.issue("consumer-1", 1, FRONT)
        with self.assertRaises(Refused):
            self.gate.find(first)
        for number in range(2, 9):
            self.gate.issue(f"consumer-{number}", 1, FRONT)
        with self.assertRaises(Refused) as caught:
            self.gate.issue("consumer-9", 1, FRONT)
        self.assertEqual(caught.exception.code, "capacity")

    def test_the_start_of_a_write_comes_before_or_after_the_end_of_a_lease(self):
        secret = self.gate.issue("consumer-1", 1, FRONT)
        lease = self.gate.find(secret)
        writing = operations.Writing(self.gate, lease)
        writing.start()()
        self.gate.revoke(secret)
        self.assertEqual(self.gate.writes, 1)
        writing.end()
        self.assertEqual(self.gate.writes, 0)
        with self.assertRaises(Refused) as caught:
            writing.start()()
        self.assertEqual(caught.exception.code, "lease_revoked")
        lease = self.gate.find(self.gate.issue("consumer-1", 1, FRONT))
        self.gate.drain()
        with self.assertRaises(Refused) as caught:
            self.gate.begin(lease)
        self.assertEqual(caught.exception.code, "draining")

    def test_a_clock_jump_ends_a_lease_at_once(self):
        lease = self.gate.find(self.gate.issue("consumer-1", 1, FRONT))
        self.gate.greet(lease)
        self.assertTrue(self.gate.connection(FRONT)["connected"])
        now = time.monotonic()
        with patch.object(control.time, "monotonic", lambda: now + 60):
            self.assertEqual(self.gate.connection(FRONT), {
                "lease": False, "hello": False, "connected": False, "mismatch": False, "expired": True})
            with self.assertRaises(Refused):
                self.gate.begin(lease)


class Detection(unittest.TestCase):
    def test_versions_follow_semver(self):
        for version, expected in (("0.1.17", True), ("0.1.17+build.1", True), ("0.2.0-beta.1", True), ("1.0.0", True),
                                  ("0.1.17-beta.1", False), ("0.1.16", False), ("0.1.9", False), ("0.1", None),
                                  ("v0.1.17", None), ("0.01.17", None), ("0.1.18-01", None), ("", None), (None, None)):
            with self.subTest(version):
                self.assertIs(capability.supported(version), expected)

    def test_the_first_matching_reason_wins(self):
        value, gate = {"directory": str(ROOT / "nowhere")}, control.Gate()
        digest = capability.frontend_digest(value)

        def reason(version="0.1.17", front=("directory", value), gate=gate, other=False):
            with patch.object(capability, "runtime", return_value=version), \
                    patch.object(capability, "frontend", **(
                        {"side_effect": front} if isinstance(front, Exception) else {"return_value": front})), \
                    patch.object(capability, "_is_other", return_value=other):
                found = capability.detect(gate)
            self.assertEqual(found["mode"], "embedded" if found["reason"] == "connected" else "fallback")
            return found["reason"]

        self.assertEqual(reason(None), "runtime_unknown")
        self.assertEqual(reason("next"), "version_unknown")
        self.assertEqual(reason("0.1.16", ValueError()), "version_unsupported")
        self.assertEqual(reason(front=ValueError()), "frontend_unknown")
        self.assertEqual(reason(front=(None, None)), "frontend_not_configured")
        self.assertEqual(reason(other=True, gate=None), "other_frontend")
        self.assertEqual(reason(gate=None), "service_unavailable")
        self.assertEqual(reason(), "consumer_not_connected")
        old = gate.issue("consumer-1", 2, digest)
        self.assertEqual(reason(other=True), "contract_mismatch")
        gate.greet(gate.find(gate.issue("consumer-2", 1, digest)))
        self.assertEqual(reason(), "connected")
        gate.revoke(old)
        gate.leases.clear()
        self.assertEqual(reason(), "connection_expired")


class Confirming(unittest.TestCase):
    def setUp(self):
        self.lease = SimpleNamespace(confirmations={})
        call = SimpleNamespace(module="retry", action="adopt.prepare", target={"threadId": "T1"},
                               params={"kind": "adopt"}, expected=None)
        given = operations.confirm(self.lease, call, "state", "facts")
        self.fields = {**vars(call), "action": "adopt.confirm", "expected": "state", "confirmation": given["id"]}

    def consume(self, **changes):
        try:
            return operations.consume(self.lease, SimpleNamespace(**{**self.fields, **changes}))
        except Refused as exc:
            return exc.code

    def test_only_a_fitting_attempt_uses_it_up(self):
        for changes in ({"action": "settle.instruction"}, {"target": {"threadId": "T2"}}, {"params": {"kind": "resume"}},
                        {"expected": "other"}, {"module": "groups"}):
            with self.subTest(changes):
                self.assertEqual(self.consume(**changes), "confirmation_invalid")
        self.assertEqual([self.consume(), self.consume()], ["facts", "confirmation_invalid"])

    def test_an_expired_one_stays_invalid(self):
        now = time.monotonic()
        with patch.object(operations.time, "monotonic", lambda: now + operations.CONFIRM_SECONDS + 1):
            self.assertEqual(self.consume(), "confirmation_invalid")

    def test_two_fitting_attempts_at_once_have_one_winner(self):
        both, bound, found = threading.Barrier(2, timeout=5), operations._bound, []

        def meet(*args):
            # Both attempts have read the confirmation before one of them can remove it.
            both.wait()
            return bound(*args)

        with patch.object(operations, "_bound", meet):
            threads = [threading.Thread(target=lambda: found.append(self.consume())) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(sorted(found), ["confirmation_invalid", "facts"])


class Location(SidebarFixture):
    def test_an_unsafe_folder_is_refused_before_anything_is_written(self):
        base = Path.home() / ".config/t3-workflow/native-bridge"
        folder = base / paths.home_key()
        base.mkdir(parents=True, mode=0o700)
        folder.symlink_to(self.tmp)
        self.assertEqual(lifecycle.start([])["reason"], "runtime_directory_unsafe")
        self.assertEqual(lifecycle.status()["outcome"], "not_running")
        folder.unlink()
        folder.mkdir()
        folder.chmod(0o755)
        self.assertEqual(lifecycle.start([])["reason"], "runtime_directory_unsafe")
        folder.chmod(0o700)
        (Path.home() / ".git").mkdir()
        self.assertEqual(lifecycle.start([])["reason"], "runtime_directory_unsafe")
        self.assertEqual(list(folder.iterdir()), [])

    def test_a_start_closes_its_folder(self):
        opened, original = [], paths.open_runtime
        with patch.object(paths, "open_runtime", lambda **fields: opened.append(original(**fields)) or opened[-1]), \
                patch.object(paths, "close", side_effect=paths.close) as closed, \
                patch.object(lifecycle, "_spawn", side_effect=OSError):
            self.assertEqual(lifecycle.start([])["reason"], "start_failed")
        closed.assert_called_once_with(opened[0])

    def test_the_socket_path_can_be_bound(self):
        directory = paths.open_runtime(create=True)
        self.addCleanup(paths.close, directory)
        path = paths.socket_path(directory)
        self.assertLessEqual(len(os.fsencode(path)), paths.SOCKET_LIMIT)


class Journal(Bridge, SidebarFixture):
    def setUp(self):
        super().setUp()
        self.open_bridge()
        self.target = {"checkoutId": self.checkout_id, "threadId": THREAD}

    def save(self, name="Pair", operation=True, **fields):
        expected = self.get("retry", self.state, checkoutId=self.checkout_id, threadId=THREAD)["revision"]
        return self.post("retry", "combo.save", self.target, {"name": name, "routes": [ROUTE]}, expected,
                         operation=operation, **fields)

    state = "empty"

    def test_one_id_has_one_effect(self):
        name = str(uuid4())
        first = self.save(operation=name)
        self.done(first)
        self.state = "ok"
        body = {"name": "Pair", "routes": [ROUTE]}
        revision = first[1]["revision"]
        again = self.post("retry", "combo.save", self.target, body, revision, operation=name)
        self.refused(again, "operation_conflict")
        self.assertEqual(self.done(self.call("GET", f"/v1/operations/{name}")), first[1]["data"]["operation"])

        other = operations.Journal(self.service.directory, "f" * 32, router.MODULES)
        self.assertEqual(other.lookup(self.service, name)[1]["data"]["operation"]["state"], "completed")
        with patch.object(self.service, "operations", other):
            self.refused(self.save("Other", operation=name), "operation_expired")

    def test_a_refusal_before_the_record_leaves_the_id_unused(self):
        name = str(uuid4())
        self.refused(self.save(operation=name, instanceId="another"), "operation_expired")
        self.refused(self.post("retry", "combo.save", {**self.target, "threadId": "unknown"},
                               {"name": "Pair", "routes": [ROUTE]}, "x", operation=name), "unknown_context", 404)
        self.done(self.save(operation=name))

    def test_an_ended_lease_changes_nothing(self):
        self.gate.leases.clear()
        operation = self.done(self.save(), "refused")
        self.assertEqual(operation["error"]["code"], "lease_revoked")
        self.assertEqual(self.gate.writes, 0)
        self.get("retry", "empty", **self.target)

    def test_a_long_test_keeps_its_lease(self):
        self.lease.expires = time.monotonic() - 1
        self.done(self.save())

    def test_the_checkout_registered_last_stays(self):
        names = ["main", *(f"tree-{number}" for number in range(50)), "main",
                 *(f"tree-{number}" for number in range(50, contexts.MAX_CHECKOUTS))]
        with patch.object(contexts, "locate", lambda path: (path, "/sample/.git")):
            self.service.contexts.register({"threads": [
                {"threadId": f"thread-{number}", "projectId": None, "checkout": f"/sample/{name}"}
                for number, name in enumerate(names)]})
        found = {item["path"]: item["threads"] for row in self.service.contexts.rows if row["common"] == "/sample/.git"
                 for item in row["checkouts"]}
        self.assertEqual(len(found), contexts.MAX_CHECKOUTS)
        self.assertEqual(found.get("/sample/main"), ["thread-0", "thread-51"])
        self.assertNotIn("/sample/tree-0", found)

    def test_a_held_lock_ends_as_busy(self):
        store = RetryStore(self.repo, THREAD)
        entered, leave = threading.Event(), threading.Event()

        def hold():
            with store.locked():
                entered.set()
                leave.wait(10)

        holder = threading.Thread(target=hold)
        holder.start()
        entered.wait(5)
        try:
            with patch.object(retry_adapter, "LOCK_WAIT", 0.1):
                self.refused(self.save(), "busy", 503)
        finally:
            leave.set()
            holder.join()

    def test_an_unfinished_entry_of_an_earlier_instance_is_classified(self):
        for name, state in (("Pair", "completed"), ("Missing", "failed")):
            operation = str(uuid4())
            if state == "completed":
                self.done(self.save(name))
            entry = {"operationId": operation, "instanceId": "e" * 32, "digest": "", "module": "retry",
                     "action": "combo.save", "state": "pending", "resources": {}, "params": {
                         "name": name, "routes": [ROUTE]}, "owner": {"repository": str(self.repo), "threadId": THREAD}}
            folder = paths.open_folder(self.service.operations.root, "e" * 32, create=True)
            paths.write_json(folder, f"{operation}.json", entry)
            paths.close(folder)
            found = self.done(self.call("GET", f"/v1/operations/{operation}"), state)
            self.assertEqual(found["error"] and found["error"]["code"], None if state == "completed" else "interrupted")

    def test_a_missing_backup_wanted_no_cleanup(self):
        self.done(self.save())
        self.assertFalse(self.service.operations.wants_cleanup(None))

    def test_a_checkout_with_a_separate_git_directory_is_usable(self):
        folder, git = self.tmp / "apart", self.tmp / "apart-git"
        self.run_process(["git", "init", "-q", "--separate-git-dir", str(git), str(folder)], self.tmp)
        self.service.contexts.register({"threads": [
            {"threadId": "apart", "projectId": None, "checkout": str(folder)}]})
        for service in (self.service.contexts, contexts.Contexts(self.service.directory, b"other")):
            row = next(row for row in service.view() if row["repositoryId"] != self.repository_id
                       and any(item["threads"] == ["apart"] for item in row["checkouts"]))
            self.assertEqual(row["status"], "ok")
            found = service.checkout(row["checkouts"][0]["checkoutId"])
            self.assertEqual(found.path, os.path.realpath(folder))
        # The same file in a folder of another repository proves nothing.
        self.assertIsNone(contexts.gitfacts.git_directory(str(folder), Path(self.repo, ".git").resolve()))

    def test_only_a_null_frontend_counts_as_none(self):
        settings = Path(os.environ["T3CODE_HOME"], "userdata/desktop-settings.json")
        for value, code in ((None, "frontend_not_configured"), (False, "frontend_changed"), ({}, "frontend_changed")):
            with self.subTest(value):
                settings.write_text(json.dumps({"customFrontend": value}))
                with self.assertRaises(Refused) as caught:
                    self.service._issue({"consumerId": "consumer-1",
                                         "contractVersion": 1, "frontendDigest": FRONT})
                self.assertEqual(caught.exception.code, code)
                with patch.object(capability, "runtime", return_value="0.1.17"):
                    self.assertEqual(capability.detect(self.gate)["reason"], (
                        "frontend_unknown" if value is not None else code))

    def test_no_secret_reaches_a_file(self):
        self.done(self.save())
        for path in self.service.directory.path.rglob("*"):
            if path.is_file():
                text = path.read_text()
                self.assertNotIn(self.lease.secret, text)
                self.assertNotIn(self.service.bearer, text)

    def test_pages_and_cursors(self):
        store = RetryStore(self.repo, THREAD)
        for number in range(3):
            store.create_snapshot(label=f"S{number}", source_point={"type": "run", "runId": "R1"})
        first = self.get("retry", limit=2, **self.target)
        self.assertEqual(len(first["data"]["snapshots"]), 2)
        last = self.get("retry", limit=2, cursor=first["nextCursor"], **self.target)
        self.assertEqual((len(last["data"]["snapshots"]), last["nextCursor"]), (1, None))
        for cursor in ("0.x", "2.x", first["nextCursor"].replace("2.", "1.", 1)):
            answer = self.call("GET", f"/v1/retry?checkoutId={self.checkout_id}&threadId={THREAD}&cursor={cursor}")
            self.refused(answer, "invalid_cursor", 400)


class Retry(Bridge, SidebarFixture):
    def setUp(self):
        super().setUp()
        (self.repo / "a.txt").write_text("one\n")
        for args in (("config", "user.name", "Test"), ("config", "user.email", "test@example.invalid"),
                     ("add", "."), ("commit", "-qm", "content")):
            self.git(*args)
        self.open_bridge()
        self.target = {"checkoutId": self.checkout_id, "threadId": THREAD}
        self.store = RetryStore(self.repo, THREAD)

    def git(self, *args):
        return self.run_process(["git", *args], self.repo)

    def shown(self, expected="ok", **query):
        return self.get("retry", expected, **self.target, **query)

    def write(self, action, params, expected=None, **fields):
        return self.post("retry", action, self.target, params, expected or self.shown()["revision"], **fields)

    def session(self, **params):
        """A session whose two candidates have a different result."""
        self.facts()
        answer = self.write("session.plan", {"anchor": {"type": "latest_stable"}, "prompt": "Try again", "candidates": [
            ROUTE, {**ROUTE, "model": "m2"}], **params}, self.get("retry", "ok" if self.store.load()["snapshots"] else
                                                               "empty", **self.target)["revision"])
        name = self.done(answer)["result"]["sessionId"]
        for number, row in enumerate(self.record(name)["candidates"]):
            Path(row["worktreePath"], "a.txt").write_text(f"one\nresult {number}\n")
            self.store.bind_candidate(name, row["id"], status="running", thread_id=f"worker-{number}")
            self.store.bind_candidate(name, row["id"], status="completed", summary=f"Done by {row['model']}")
        return name

    def record(self, name):
        return next(row for row in self.store.load()["sessions"] if row["id"] == name)

    def pend(self, name, **fields):
        """What a crash inside an adoption leaves."""
        self.store.resolve_session(name, outcome="selected", winner_id="c1", adopt=True, cleanup=False,
                                   backup_id="preadopt-one")
        data = self.store.load()
        row = next(row for row in data["sessions"] if row["id"] == name)
        pending = {"outcome": "selected", "winnerId": "c1", "adopt": True, "backupRef": row["preAdoptRef"],
                   "backupId": "preadopt-one", "resultSha": row["candidates"][0]["resultSha"], **fields}
        for key in ("outcome", "winnerId", "adoptedAt", "preAdoptRef"):
            row[key] = None if key == "outcome" else ""
        row["pendingResolution"] = pending
        self.store._write(data)

    def prepare(self, name, kind="adopt", **fields):
        params = {"kind": kind, "sessionId": name, **({"winnerId": "c1"} if kind == "adopt" else {}), **fields}
        status, reply = self.post("retry", "adopt.prepare", self.target, params, operation=False)
        self.assertEqual(status, 200, reply)
        return params, reply["data"]

    def adopt(self, name, kind="adopt", **fields):
        params, given = self.prepare(name, kind, **fields)
        return self.write("adopt.confirm", params, given["expected"], confirmation=given["confirmation"]["id"])

    def test_a_blind_session_hides_every_identity_until_it_ends(self):
        name = self.session(blind=True)
        hidden = json.dumps([self.shown()["data"]["sessions"], self.prepare(name)[1],
                             self.shown(sessionId=name, candidateId="c1")["data"]["sessions"]])
        for word in ("codex", "m1", "m2", "worker-0"):
            self.assertNotIn(word, hidden)
        self.done(self.write("session.close", {"sessionId": name, "outcome": "all_rejected"}))
        shown = self.shown()["data"]["sessions"][0]
        self.assertTrue(shown["revealed"])
        self.assertEqual({row["model"] for row in shown["candidates"]}, {"m1", "m2"})

    def test_reading_writes_nothing_into_the_repository(self):
        name = self.session()
        os.utime(self.repo / "a.txt", (1, 1))
        with patch.dict(os.environ, {"GIT_EXTERNAL_DIFF": "/usr/bin/false"}):
            before = self.tree_of(self.repo / ".git")
            files = self.shown(sessionId=name, candidateId="c2")["data"]["files"]
            self.prepare(name)
        self.assertEqual(files, [{"path": "a.txt", "change": "modified", "added": 1, "removed": 0}])
        self.assertEqual(self.tree_of(self.repo / ".git"), before)

    @staticmethod
    def tree_of(folder):
        return {str(path): (path.stat().st_mtime_ns, path.stat().st_size) for path in folder.rglob("*")}

    def folder(self, name, number=0):
        return Path(self.record(name)["candidates"][number]["worktreePath"])

    def confirm(self, params, given):
        return self.write("adopt.confirm", params, given["expected"], confirmation=given["confirmation"]["id"])

    def rows(self, name):
        return [(row["path"], row["change"], row["added"], row["removed"])
                for row in self.shown(sessionId=name, candidateId="c1")["data"]["files"]]

    def test_an_assume_unchanged_edit_of_the_candidate_is_shown_and_bound(self):
        name = self.session()
        worktree = self.folder(name)
        self.run_process(["git", "update-index", "--assume-unchanged", "a.txt"], worktree)
        self.assertEqual(self.rows(name), [("a.txt", "modified", 1, 0)])
        params, given = self.prepare(name)
        self.assertEqual([given["preview"][key] for key in ("files", "added", "removed")], [1, 1, 0])
        (worktree / "a.txt").write_text("one\nlate\nedit\n")
        self.refused(self.confirm(params, given), "state_changed")
        self.assertEqual((self.repo / "a.txt").read_text(), "one\n")
        params, given = self.prepare(name)
        self.assertEqual(given["preview"]["added"], 2)
        self.done(self.confirm(params, given))
        self.assertEqual((self.repo / "a.txt").read_text(), "one\nlate\nedit\n")

    def test_an_assume_unchanged_edit_of_the_checkout_is_shown_and_bound(self):
        name = self.session()
        self.git("update-index", "--assume-unchanged", "a.txt")
        params, given = self.prepare(name)
        self.assertEqual(given["preview"]["destination"]["dirtyCount"], 0)
        (self.repo / "a.txt").write_text("late\n")
        self.refused(self.confirm(params, given), "state_changed")
        self.assertEqual((self.repo / "a.txt").read_text(), "late\n")
        self.assertIsNone(self.record(name).get("pendingResolution"))
        self.assertEqual(self.prepare(name)[1]["preview"]["destination"]["dirtyCount"], 1)

    def test_the_preview_has_the_files_that_the_owner_captures(self):
        for name in ("kept", "sparse", "left", "same", "folder/file"):
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text("one\n")
        self.git("add", ".")
        self.git("commit", "-qm", "more")
        # Git marks every file that it writes into a new worktree.
        self.git("config", "core.ignoreStat", "true")
        name = self.session()
        worktree = self.folder(name)

        def git(*args):
            return self.run_process(["git", *args], worktree)

        self.assertIn("h kept", git("ls-files", "-v"))
        git("update-index", "--no-assume-unchanged", "sparse")
        git("update-index", "--skip-worktree", "sparse")
        (worktree / "kept").write_text("one\ntwo\n")
        self.assertEqual(self.rows(name), [("a.txt", "modified", 1, 0), ("kept", "modified", 1, 0)])
        git("rm", "-q", "--cached", "left", "same")
        (worktree / "folder/file").unlink()
        (worktree / "folder").rmdir()
        for path in ("kept", "sparse", "left", "folder", "new"):
            (worktree / path).write_text("one\ntwo\n")
        index = Path(git("rev-parse", "--absolute-git-dir").strip(), "index")
        before = index.read_bytes(), self.git("count-objects", "-v"), self.git("for-each-ref")
        shown = self.rows(name)
        # The owner leaves out the marked file, so its edit must be gone before the adoption.
        body = {"kind": "adopt", "sessionId": name, "winnerId": "c1"}
        self.assertIn("skip-worktree", self.refused(self.post(
            "retry", "adopt.prepare", self.target, body, operation=False), "owner_refused")["reason"])
        (worktree / "sparse").write_text("one\n")
        self.prepare(name)
        self.assertEqual((index.read_bytes(), self.git("count-objects", "-v"), self.git("for-each-ref")), before)
        self.assertEqual(shown, [
            ("a.txt", "modified", 1, 0), ("folder", "added", 2, 0), ("folder/file", "deleted", 0, 1),
            ("kept", "modified", 1, 0), ("left", "modified", 1, 0), ("new", "added", 2, 0)])
        owner = snapshots.candidate_diff(worktree, self.record(name)["snapshotSha"])["files"]
        self.assertEqual([(row["path"], row["status"]) for row in owner], [
            (path, change[0].upper()) for path, change, _added, _removed in shown])

    def sparse_session(self):
        """(session, worktree, file outside) of a sparse candidate that has only an edit inside its patterns."""
        (self.repo / "out").mkdir()
        (self.repo / "out/file").write_text("one\n")
        self.git("add", ".")
        self.git("commit", "-qm", "more")
        name = self.session()
        worktree = self.folder(name)
        self.run_process(["git", "sparse-checkout", "set", "--no-cone", "/a.txt"], worktree)
        self.assertFalse((worktree / "out").exists())
        return name, worktree, worktree / "out/file"

    def test_an_edit_outside_the_sparse_checkout_stops_the_adoption(self):
        name, worktree, outside = self.sparse_session()
        outside.parent.mkdir()
        outside.write_text("the only copy\n")
        raw = ["git", "-c", "sparse.expectFilesOutsideOfPatterns=true", "ls-files", "-v", "out/file"]
        body = {"kind": "adopt", "sessionId": name, "winnerId": "c1", "keepOthers": False}

        def refuse():
            answer = self.post("retry", "adopt.prepare", self.target, body, operation=False)
            self.assertIn("outside its sparse checkout", self.refused(answer, "owner_refused")["reason"])

        self.assertEqual(self.run_process(raw, worktree), "S out/file\n")
        refuse()
        # A `git status` can write the index without the mark too, and the owner still leaves the file out.
        self.run_process(["git", "update-index", "--no-skip-worktree", "out/file"], worktree)
        self.assertEqual(self.run_process(raw, worktree), "H out/file\n")
        refuse()
        outside.write_text("one\n")
        (outside.parent / "new").write_text("new\n")
        refuse()
        self.assertEqual((self.repo / "a.txt").read_text(), "one\n")
        self.assertEqual((outside.parent / "new").read_text(), "new\n")
        self.assertIsNone(self.record(name).get("pendingResolution"))

    def test_a_sparse_candidate_can_be_adopted(self):
        name, worktree, outside = self.sparse_session()
        params, given = self.prepare(name)
        owner = snapshots.candidate_diff(worktree, self.record(name)["snapshotSha"])["files"]
        self.assertEqual([(row["path"], row["status"]) for row in owner], [("a.txt", "M")])
        self.assertEqual(self.rows(name), [("a.txt", "modified", 1, 0)])
        self.assertEqual([given["preview"][key] for key in ("files", "added", "removed")], [1, 1, 0])
        outside.parent.mkdir()
        outside.write_text("late\n")
        self.assertIn("sparse checkout", self.refused(self.confirm(params, given), "owner_refused")["reason"])
        self.assertEqual((self.repo / "a.txt").read_text(), "one\n")
        # A present file without an edit loses nothing.
        outside.write_text("one\n")
        self.done(self.adopt(name))
        self.assertEqual((self.repo / "a.txt").read_text(), "one\nresult 0\n")
        self.assertEqual((self.repo / "out/file").read_text(), "one\n")

    def test_patterns_that_exclude_an_edit_after_the_preview_stop_the_adoption(self):
        name, worktree, outside = self.sparse_session()

        def sparse(*args):
            self.run_process(["git", "sparse-checkout", *args], worktree)

        for mode, pattern in (("--no-cone", "/other"), ("--cone", "other")):
            with self.subTest(mode):
                sparse("disable")
                outside.write_text("the only copy\n")
                params, given = self.prepare(name, keepOthers=False)
                self.assertEqual(given["preview"]["files"], 2)
                sparse("set", mode, pattern)
                answer = self.confirm(params, given)
                self.assertIn("outside its sparse checkout", self.refused(answer, "owner_refused")["reason"])
                self.assertEqual(answer[1]["data"]["operation"]["state"], "refused")
                self.assertEqual(outside.read_text(), "the only copy\n")
                self.assertEqual([(self.repo / path).read_text() for path in ("a.txt", "out/file")], ["one\n"] * 2)
                self.assertIsNone(self.record(name).get("pendingResolution"))
                self.assertNotIn("preadopt-", self.git("for-each-ref"))

    def test_patterns_that_exclude_no_edit_do_not_stop_the_adoption(self):
        for before, after in ((("/a.txt",), ("/a.txt", "/out/")), (("/*",), ("/a.txt",))):
            with self.subTest(after=after):
                (self.repo / "out").mkdir(exist_ok=True)
                (self.repo / "out/file").write_text(f"{after}\n")
                self.git("add", "out")
                self.git("commit", "-qm", "more")
                name = self.session()
                worktree = self.folder(name)
                self.run_process(["git", "sparse-checkout", "set", "--no-cone", *before], worktree)
                params, given = self.prepare(name, keepOthers=False)
                self.run_process(["git", "sparse-checkout", "set", "--no-cone", *after], worktree)
                self.done(self.confirm(params, given))
                self.assertEqual((self.repo / "a.txt").read_text(), "one\nresult 0\n")
                self.assertEqual((self.repo / "out/file").read_text(), f"{after}\n")
                self.git("checkout", "-q", "--", "a.txt")

    def test_an_edit_behind_a_skip_worktree_mark_stops_the_adoption(self):
        for marks in (("--skip-worktree",), ("--assume-unchanged", "--skip-worktree")):
            with self.subTest(marks):
                name = self.session()
                worktree = self.folder(name)
                (worktree / "a.txt").write_text("one\n")
                for mark in marks:
                    self.run_process(["git", "update-index", mark, "a.txt"], worktree)
                params, given = self.prepare(name, keepOthers=False)
                (worktree / "a.txt").write_text("the only copy\n")
                self.assertIn("skip-worktree", self.refused(self.confirm(params, given), "owner_refused")["reason"])
                self.assertEqual((worktree / "a.txt").read_text(), "the only copy\n")
                self.assertIsNone(self.record(name).get("pendingResolution"))

    def test_a_setting_that_changes_the_capture_stops_the_adoption(self):
        name = self.session()
        worktree, attributes = self.folder(name), self.repo / ".git/info/attributes"
        (worktree / "a.txt").write_bytes(b"one\r\nedit\r\n")
        (worktree / "a.txt").chmod(0o755)
        attributes.parent.mkdir(exist_ok=True)
        for change in (lambda: self.git("config", "core.fileMode", "false"),
                       lambda: self.git("config", "core.autocrlf", "input"),
                       lambda: attributes.write_text("a.txt text\n")):
            params, given = self.prepare(name, keepOthers=False)
            change()
            self.refused(self.confirm(params, given), "state_changed")
            self.assertEqual((worktree / "a.txt").read_bytes(), b"one\r\nedit\r\n")
        self.assertEqual((self.repo / "a.txt").read_text(), "one\n")

    def test_a_rule_that_changes_the_saved_content_stops_the_adoption(self):
        """The settings and the files stay the same. Only what Git makes of them changes."""
        name, rules = self.session(), self.repo.parent / "rules"
        rules.mkdir()
        worktree, info = self.folder(name), self.repo / ".git/info/attributes"
        outside, target, program = rules / "attributes", rules / "target", rules / "clean"
        outside.write_text("")
        target.write_text("")
        program.write_text("cat\n")
        info.parent.mkdir(exist_ok=True)
        info.unlink(missing_ok=True)
        info.symlink_to(target)
        self.git("config", "core.attributesFile", str(outside))
        self.git("config", "filter.wrong.clean", "echo WRONG")
        self.git("config", "filter.program.clean", f"sh '{program}'")
        (self.repo / "own.txt").write_text("own\n")
        # Git reads a file again if it is as new as the index, and would notice some of the changes by accident.
        os.utime(self.repo / "a.txt", (1, 1))
        self.git("update-index", "--refresh")
        # The file in info/attributes comes before the one of core.attributesFile.
        for before, change in (("", lambda: outside.write_text("a.txt filter=wrong\n")),
                               ("", lambda: outside.write_text("own.txt filter=wrong\n")),
                               ("", lambda: target.write_text("a.txt filter=wrong\n")),
                               ("a.txt filter=program\n", lambda: program.write_text("echo WRONG\n"))):
            outside.write_text("")
            target.write_text(before)
            params, given = self.prepare(name, keepOthers=False)
            change()
            self.refused(self.confirm(params, given), "state_changed")
            self.assertEqual((worktree / "a.txt").read_text(), "one\nresult 0\n")
            self.assertEqual((self.repo / "a.txt").read_text(), "one\n")
        program.write_text("cat\n")
        self.done(self.adopt(name, keepOthers=False))
        self.assertEqual((self.repo / "a.txt").read_text(), "one\nresult 0\n")

    def test_a_checkout_with_a_nested_repository_can_be_prepared(self):
        name, nested = self.session(), self.repo / "nested"
        subprocess.run(["git", "init", "-q", str(nested)], check=True)
        subprocess.run(["git", "-C", str(nested), "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit",
                        "-q", "--allow-empty", "-m", "one"], check=True)
        self.assertEqual(self.prepare(name)[1]["preview"]["destination"]["dirtyCount"], 1)

    def test_a_recovery_reports_an_edit_outside_the_sparse_checkout(self):
        name, _worktree, outside = self.sparse_session()
        self.pend(name, writeStarted=True)
        self.assertIs(self.prepare(name, "finalize")[1]["preview"]["candidateEdited"], False)
        outside.parent.mkdir()
        outside.write_text("later\n")
        self.assertIs(self.prepare(name, "finalize")[1]["preview"]["candidateEdited"], True)
        self.done(self.adopt(name, "finalize"))

    def test_a_cleanup_reads_no_file_of_the_checkout(self):
        name, other = self.session(), self.session()
        with patch.object(RetryStore, "cleanup_session_worktrees", side_effect=OSError):
            self.done(self.adopt(name, keepOthers=False))
        changed, folders = self.repo / "a.txt", [self.folder(name, number) for number in (0, 1)]
        changed.chmod(0)
        self.addCleanup(changed.chmod, 0o644)
        params, given = self.prepare(name, "cleanup")
        self.assertEqual(given["preview"]["destination"], {
            "branch": "main", "head": self.git("rev-parse", "HEAD").strip(), "dirtyCount": 1})
        self.refused(self.post("retry", "adopt.prepare", self.target, {
            "kind": "adopt", "sessionId": other, "winnerId": "c1"}, operation=False), "owner_refused")
        with patch.object(candidate_files, "tree", side_effect=AssertionError):
            result = self.done(self.confirm(params, given))["result"]
        self.assertEqual(result["cleanup"]["state"], "complete")
        self.assertEqual([path.exists() for path in folders], [False, False])
        self.assertEqual(changed.stat().st_mode & 0o777, 0)
        changed.chmod(0o644)
        self.assertEqual(changed.read_text(), "one\nresult 0\n")

    def test_a_missing_index_reads_like_the_head(self):
        name = self.session()
        worktree = self.folder(name)
        Path(self.run_process(["git", "rev-parse", "--absolute-git-dir"], worktree).strip(), "index").unlink()
        self.assertEqual(self.rows(name), [("a.txt", "modified", 1, 0)])
        (self.repo / ".git/index").unlink()
        self.assertEqual(self.prepare(name)[1]["preview"]["destination"]["dirtyCount"], 0)
        self.assertFalse((self.repo / ".git/index").exists())

    def test_a_folder_that_became_a_file_can_be_adopted(self):
        for place in ("candidate", "checkout"):
            with self.subTest(place):
                (self.repo / place).mkdir()
                (self.repo / place / "file").write_text("one\n")
                self.git("add", ".")
                self.git("commit", "-qm", place)
                name = self.session()
                root = self.folder(name) if place == "candidate" else self.repo
                (root / place / "file").unlink()
                (root / place).rmdir()
                (root / place).write_text("a file now\n")
                params, given = self.prepare(name)
                self.assertEqual(given["preview"]["files"], 3 if place == "candidate" else 1)
                self.assertEqual(given["preview"]["destination"]["dirtyCount"], 0 if place == "candidate" else 2)
                self.done(self.confirm(params, given))
                self.assertEqual((self.repo / place).read_text(), "a file now\n")
                self.assertEqual((self.repo / "a.txt").read_text(), "one\nresult 0\n")
                (self.repo / "a.txt").write_text("one\n")
                self.git("add", "-A")
                self.git("commit", "-qm", f"{place} adopted")

    def drop_backups(self):
        self.git("checkout", "-q", "--", "a.txt")
        for ref in self.git("for-each-ref", "--format=%(refname)", snapshots.REF_PREFIX + "preadopt-*").split():
            self.git("update-ref", "-d", ref)

    def test_a_damaged_winner_folder_stops_only_what_the_owner_refuses(self):
        # The last kind of each row is confirmed too.
        for started, *kinds in ((False, "cancel"), (True, "abandon", "finalize"),
                                (True, "finalize", "abandon")):
            with self.subTest(kinds):
                name = self.session()
                self.pend(name, writeStarted=started)
                (self.folder(name) / ".git").unlink()
                if not started:
                    self.refused(self.post("retry", "adopt.prepare", self.target, {
                        "kind": "resume", "sessionId": name}, operation=False), "owner_refused")
                if kinds[-1] == "abandon":
                    # The owner refuses to abandon a change that has landed.
                    self.git("checkout", "-q", "--", "a.txt")
                for kind in kinds:
                    params, given = self.prepare(name, kind)
                    preview = given["preview"]
                    self.assertEqual((preview["candidateEdited"], preview["files"], preview["added"]), (None, 1, 1))
                self.done(self.confirm(params, given))
                self.drop_backups()
        name = self.session()
        self.pend(name, writeStarted=False)
        self.git("checkout", "-q", "--", "a.txt")
        self.git("worktree", "remove", "--force", str(self.folder(name)))
        # The owner needs no folder to resume from the pinned result.
        for replace in (lambda folder: None, lambda folder: folder.write_text("a file"),
                        lambda folder: folder.symlink_to("nowhere")):
            replace(self.folder(name))
            params, given = self.prepare(name, "resume")
            self.assertIsNone(given["preview"]["candidateEdited"])
            self.done(self.confirm(params, given))
            self.assertEqual((self.repo / "a.txt").read_text(), "one\nresult 0\n")
            self.drop_backups()
            name = self.session()
            self.pend(name, writeStarted=False)
            self.git("checkout", "-q", "--", "a.txt")
            self.git("worktree", "remove", "--force", str(self.folder(name)))
        self.done(self.adopt(name, "cancel"))
        self.drop_backups()
        name = self.session()
        with patch.object(RetryStore, "cleanup_session_worktrees", side_effect=OSError):
            self.done(self.adopt(name, keepOthers=False))
        (self.folder(name) / ".git").unlink()
        self.assertIsNone(self.prepare(name, "cleanup")[1]["preview"]["candidateEdited"])
        self.drop_backups()
        name = self.session()
        (self.folder(name) / ".git").unlink()
        self.refused(self.post("retry", "adopt.prepare", self.target, {
            "kind": "adopt", "sessionId": name, "winnerId": "c1"}, operation=False), "owner_refused")

    def test_only_a_later_edit_counts_as_edited(self):
        name = self.session()
        new = self.folder(name) / "new.sh"
        new.write_text("echo one\n")
        new.chmod(0o755)
        self.pend(name, writeStarted=True)

        def edited():
            return self.prepare(name, "finalize")[1]["preview"]["candidateEdited"]

        self.assertIs(edited(), False)
        os.utime(new, (1, 1))
        self.assertIs(edited(), False)
        for change, undo in ((lambda: new.write_text("echo two\n"), lambda: new.write_text("echo one\n")),
                             (lambda: new.chmod(0o644), lambda: new.chmod(0o755)), (new.unlink, None)):
            change()
            self.assertIs(edited(), True)
            if undo:
                undo()
                self.assertIs(edited(), False)

    def test_a_staged_edit_counts_and_a_removed_folder_is_unknown(self):
        name = self.session()
        tracked = self.folder(name) / "a.txt"
        self.pend(name, writeStarted=True)
        pinned = tracked.read_text()
        tracked.write_text("staged\n")
        self.run_process(["git", "add", "a.txt"], tracked.parent)
        tracked.write_text(pinned)
        self.assertIs(self.prepare(name, "finalize")[1]["preview"]["candidateEdited"], True)
        self.run_process(["git", "reset", "-q"], tracked.parent)
        self.assertIs(self.prepare(name, "finalize")[1]["preview"]["candidateEdited"], False)
        data = self.store.load()
        row = next(row for row in data["sessions"] if row["id"] == name)
        row["candidates"][0]["worktreePath"] = ""
        self.store._write(data)
        self.assertIsNone(self.prepare(name, "finalize")[1]["preview"]["candidateEdited"])

    def unborn(self):
        """This fixture in a repository without a commit."""
        self.repo = self.tmp / "unborn"
        self.repo.mkdir()
        for args in (("init", "-q", "-b", "main"), ("config", "user.name", "Test"),
                     ("config", "user.email", "test@example.invalid")):
            self.git(*args)
        (self.repo / "a.txt").write_text("one\n")
        known = {row["repositoryId"] for row in self.service.contexts.view()}
        self.service.contexts.register({"threads": [
            {"threadId": THREAD, "projectId": None, "checkout": str(self.repo)}]})
        row, = [row for row in self.service.contexts.view() if row["repositoryId"] not in known]
        self.checkout_id = row["checkouts"][0]["checkoutId"]
        self.target = {"checkoutId": self.checkout_id, "threadId": THREAD}
        self.store = RetryStore(self.repo, THREAD)

    def test_a_repository_without_a_commit_can_adopt(self):
        self.unborn()
        name = self.session()
        params, given = self.prepare(name)
        self.assertEqual(given["preview"]["destination"], {"branch": "main", "head": None, "dirtyCount": 1})
        self.git("commit", "-q", "--allow-empty", "-m", "first")
        self.refused(self.confirm(params, given), "state_changed")
        self.assertEqual((self.repo / "a.txt").read_text(), "one\n")
        self.git("update-ref", "-d", "HEAD")
        self.done(self.adopt(name))
        self.assertEqual((self.repo / "a.txt").read_text(), "one\nresult 0\n")

    def test_a_damaged_head_is_no_empty_repository(self):
        name = self.session()
        params, given = self.prepare(name)
        head = self.repo / ".git/refs/heads/main"
        good = head.read_text()
        for text in ("damaged\n", "", "0" * 40 + "\n", "1" * 40 + "\n"):
            with self.subTest(text[:8]):
                head.write_text(text)
                body = {"kind": "adopt", "sessionId": name, "winnerId": "c1"}
                self.refused(self.post("retry", "adopt.prepare", self.target, body, operation=False), "owner_refused")
        head.write_text(good)
        self.done(self.confirm(params, given))

    def test_an_adoption_keeps_or_removes_the_other_worktrees(self):
        for keep in (None, False):
            name = self.session()
            folders = [Path(row["worktreePath"]) for row in self.record(name)["candidates"]]
            result = self.done(self.adopt(name, **({} if keep is None else {"keepOthers": keep})))["result"]
            self.assertEqual((result["state"], result["winnerId"]), ("adopted", "c1"))
            self.assertEqual(result["cleanup"]["state"], "not_requested" if keep is None else "complete")
            self.assertEqual([path.exists() for path in folders], [keep is None] * 2)
            self.assertEqual((self.repo / "a.txt").read_text(), "one\nresult 0\n")
            self.git("checkout", "-q", "--", "a.txt")

    def test_a_locked_worktree_stays_until_it_is_unlocked(self):
        name = self.session()
        locked = Path(self.record(name)["candidates"][1]["worktreePath"])
        self.git("worktree", "lock", str(locked))
        cleanup = self.done(self.adopt(name, keepOthers=False))["result"]["cleanup"]
        self.assertEqual(cleanup, {"state": "incomplete", "cleaned": ["c1"], "retained": ["c2"]})
        self.assertTrue((locked / "a.txt").exists())
        self.git("worktree", "unlock", str(locked))
        cleanup = self.done(self.adopt(name, "cleanup"))["result"]["cleanup"]
        self.assertEqual((cleanup["state"], locked.exists()), ("complete", False))
        self.assertNotIn(str(locked), self.run_process(["git", "worktree", "list"], self.repo))

    def test_a_confirmation_is_bound_and_works_once(self):
        name = self.session()
        params, given = self.prepare(name)
        used = given["confirmation"]["id"]
        self.refused(self.write("adopt.confirm", params, given["expected"]), "confirmation_required")
        self.refused(self.write("adopt.confirm", {**params, "keepOthers": False}, given["expected"], confirmation=used),
                     "confirmation_invalid")
        self.done(self.write("adopt.confirm", params, given["expected"], confirmation=used))
        self.refused(self.write("adopt.confirm", params, given["expected"], confirmation=used), "confirmation_invalid")

    def test_a_change_after_the_preview_stops_the_adoption(self):
        name = self.session()
        worktree = Path(self.record(name)["candidates"][0]["worktreePath"])
        for path in (worktree / "late.txt", self.repo / "mine.txt"):
            params, given = self.prepare(name)
            path.write_text("late\n")
            answer = self.write("adopt.confirm", params, given["expected"], confirmation=given["confirmation"]["id"])
            self.assertIn("current", self.refused(answer, "state_changed"))
        self.assertIsNone(self.record(name).get("pendingResolution"))
        self.assertEqual((self.repo / "a.txt").read_text(), "one\n")

    def test_the_owner_record_decides_an_unfinished_adoption(self):
        for number, (fields, state, shown, offers, kind) in enumerate((
                ({"writeStarted": False}, "interrupted", "resumable", ["resume", "cancel"], "cancel"),
                ({"writeStarted": True}, "uncertain", "uncertain", ["finalize", "abandon"], "finalize"))):
            name = self.session()
            self.pend(name, **fields)
            entry = {"action": "adopt.confirm", "state": "pending", "params": {"kind": "adopt"},
                     "owner": {"repository": str(self.repo), "threadId": THREAD},
                     "resources": {"sessionId": name, "backupId": "preadopt-one", "winnerId": "c1"}}
            found = retry_adapter.classify(self.service, entry)
            self.assertEqual((found[0], found[1]["state"], found[3]), (state, shown, offers))
            other = retry_adapter.classify(self.service, {**entry, "resources": {
                **entry["resources"], "backupId": "preadopt-two"}})
            self.assertEqual((other[0], other[1]["state"], other[3]), ("failed", "unchanged", []))
            wrong = {"kind": "resume" if kind == "finalize" else "abandon", "sessionId": name}
            self.refused(self.post("retry", "adopt.prepare", self.target, wrong, operation=False), "owner_refused")
            result = self.done(self.adopt(name, kind))["result"]
            self.assertEqual(result["state"], "ended_otherwise" if kind == "cancel" else "adopted")
            found = retry_adapter.classify(self.service, entry)
            self.assertEqual((found[0], found[1]["state"]), ("failed", "ended_otherwise") if kind == "cancel" else
                             ("completed", "adopted"))
            self.git("checkout", "-q", "--", "a.txt")
            for ref in self.git("for-each-ref", "--format=%(refname)", snapshots.REF_PREFIX + "preadopt-*").split():
                self.git("update-ref", "-d", ref)

    def test_a_crash_leaves_names_that_can_be_found(self):
        snapshots.create_snapshot(self.repo, "snap-lost", message="lost")
        entry = {"action": "snapshot.create", "state": "pending", "params": {"anchor": {}},
                 "resources": {"snapshotId": "snap-lost"}, "owner": {"repository": str(self.repo), "threadId": THREAD}}
        self.assertEqual(retry_adapter.classify(self.service, entry), (
            "failed", None, [{"kind": "ref", "name": snapshots.REF_PREFIX + "snap-lost"}], []))

    def test_a_saved_session_completes_its_unfinished_operation(self):
        """The service ended after the owner had saved and before the end of the operation was recorded."""
        name = self.session()
        entry = {"state": "pending", "owner": {"repository": str(self.repo), "threadId": THREAD},
                 "resources": {"sessionId": name, "snapshotId": self.store.load()["snapshots"][0]["id"]}}
        found = retry_adapter.classify(self.service, {**entry, "action": "session.plan", "params": {
            "anchor": {"type": "latest_stable"}, "candidates": [ROUTE, ROUTE]}})
        self.assertEqual((found[0], found[1]["sessionId"], found[2:]), ("completed", name, ([], [])))
        close = {**entry, "action": "session.close", "params": {"outcome": "cancelled", "winnerId": None}}
        self.assertEqual(retry_adapter.classify(self.service, close), ("failed", None, [], []))
        self.store.resolve_session(name, outcome="cancelled", cleanup=False)
        self.assertEqual(retry_adapter.classify(self.service, close)[0], "completed")

    def test_facts_are_needed_and_expire(self):
        body = {"anchor": {"type": "latest_stable"}, "label": "Now"}
        self.refused(self.write("snapshot.create", body, "x"), "facts_missing")
        self.facts()
        now = time.monotonic()
        with patch.object(contexts.time, "monotonic", lambda: now + contexts.RUN_SECONDS + 1):
            self.assertEqual(self.shown("empty")["data"]["facts"], {"catalog": "ok", "runs": "expired"})

    def test_a_damaged_store_is_shown_and_kept(self):
        self.store.path.parent.mkdir(parents=True, exist_ok=True)
        self.store.path.write_text("{")
        self.shown("damaged")
        self.refused(self.write("combo.delete", {"name": "x"}, "x"), "records_damaged")
        self.assertEqual(self.store.path.read_text(), "{")


class Models(Bridge, SidebarFixture):
    def setUp(self):
        super().setUp()
        self.gid = self.bootstrap()
        self.scope = f"group-{self.gid}"
        self.open_bridge()
        self.target = {"checkoutId": self.checkout_id, "threadId": LEAD_THREAD, "threadScope": self.scope,
                       "taskId": None}

    def shown(self):
        return self.get("models", checkoutId=self.checkout_id, threadId=LEAD_THREAD)

    def write(self, action, params, expected=None, target=None):
        return self.post("models", action, target or self.target, params, expected or self.shown()["revision"])

    def test_a_group_shares_the_settings_of_its_scope(self):
        self.assertEqual(self.shown()["data"]["scope"], {
            "threadId": LEAD_THREAD, "threadScope": self.scope, "role": "lead"})
        layer = {"scope": "thread", "roles": {"HOST": ROUTE}}
        self.refused(self.write("save", layer), "facts_missing")
        self.facts(threadId=None, runs=None)
        answer = self.write("save", layer)
        self.assertEqual(self.done(answer)["result"]["revision"], self.shown()["revision"])
        host = self.shown()["data"]["effective"]["HOST"]
        self.assertEqual(host, {"value": ROUTE, "origin": "thread", "managed": False, "available": True})
        self.refused(self.write("save", layer, target={**self.target, "threadScope": LEAD_THREAD}), "scope_changed")
        data = self.refused(self.write("save", layer, target={**self.target, "threadId": DISPATCHER}),
                            "dispatcher_context")
        self.assertEqual(data["link"], LEAD_THREAD)

    def test_two_stores_can_end_differently(self):
        self.facts(threadId=None, runs=None)
        choice = {"mode": "external-handoff", "prompt": "Sketch it", "expected": "old"}
        answer = self.write("save", {"scope": "project", "roles": {"HOST": ROUTE}, "uiDesign": choice})
        parts = self.done(answer)["result"]["parts"]
        self.assertEqual((parts["models"]["state"], parts["uiDesign"]["error"]["code"]), ("completed", "state_changed"))
        policy = self.shown()["data"]["policy"]
        self.done(self.write("uiDesign.save", {"scope": "project", **{name: choice[name] for name in (
            "mode", "prompt")}}, policy["revision"]))
        self.assertEqual(self.shown()["data"]["policy"]["effective"], {
            "uiDesign": "external-handoff", "uiDesignPrompt": "Sketch it"})

    def recovered(self, action, wanted):
        """What a recovery reports for the prompt of an interrupted save in the scope of the project."""
        choice = {"mode": None, "prompt": wanted}
        params = {"scope": "project", **choice} if action == "uiDesign.save" else {
            "scope": "project", "roles": {"HOST": ROUTE}, "uiDesign": {**choice, "expected": "x"}}
        entry = {"action": action, "params": params, "owner": {
            "repository": str(self.repo), "scope": self.scope, "task": None}}
        found, result, *_rest = router.MODULES["models"].classify(self.service, entry)
        return result["parts"]["uiDesign"]["state"] if action == "save" and result else found

    def save_prompt(self, scope, prompt):
        revision = self.shown()["data"]["policy"]["revision"]
        self.done(self.write("uiDesign.save", {"scope": scope, "mode": None, "prompt": prompt}, revision))

    def test_a_redundant_empty_prompt_is_not_saved(self):
        self.facts(threadId=None, runs=None)
        self.done(self.write("save", {"scope": "project", "roles": {"HOST": ROUTE}}))
        for scope, prompt in (("global", "Outer"), ("project", ""), ("global", None)):
            self.save_prompt(scope, prompt)
        # The empty entry of the project hides nothing now, so the interrupted save would have removed it.
        for action in ("uiDesign.save", "save"):
            self.assertEqual(self.recovered(action, ""), "failed", action)
        self.save_prompt("project", "")
        for action in ("uiDesign.save", "save"):
            self.assertEqual(self.recovered(action, ""), "completed", action)
        self.save_prompt("global", "New")
        self.assertEqual(self.shown()["data"]["policy"]["effective"]["uiDesignPrompt"], "New")

    def test_an_interrupted_prompt_is_compared_with_its_effect(self):
        state, save = self.recovered, self.save_prompt
        self.assertEqual(state("uiDesign.save", ""), "completed")      # Nothing to hide, so nothing is stored.
        self.facts(threadId=None, runs=None)
        self.done(self.write("save", {"scope": "project", "roles": {"HOST": ROUTE}}))
        save("global", "Outer")
        for stored, wanted, expected in ((None, "", "failed"), (None, None, "completed"), ("", "", "completed"),
                                         ("", None, "failed"), ("One\r\ntwo ", "One\ntwo", "completed")):
            save("project", stored)
            for action in ("uiDesign.save", "save"):
                with self.subTest(action, stored=stored, wanted=wanted):
                    self.assertEqual(state(action, wanted), expected)

    def test_a_stale_revision_changes_nothing(self):
        self.facts(threadId=None, runs=None)
        before = self.shown()["revision"]
        self.done(self.write("preset.save", {"name": "Pair", "roles": {"HOST": ROUTE}}))
        data = self.refused(self.write("preset.delete", {"name": "Pair"}, before), "state_changed")
        self.assertIn("Pair", data["current"]["presets"])

    def test_damaged_group_records_stop_a_write(self):
        path = next((self.repo / ".git/t3-project-groups-v1/groups").glob("*.json"))
        path.write_text("{")
        self.refused(self.write("preset.delete", {"name": "Pair"}, "x", {
            **self.target, "threadId": None, "threadScope": None}), "records_damaged")


class Audit(Bridge, Sandbox):
    def setUp(self):
        super().setUp()
        changed = patch.dict(os.environ, self.env, clear=True)
        changed.start()
        self.addCleanup(changed.stop)
        self.sid = self.enable()
        self.decision(self.sid)
        self.open_bridge()
        self.target = {"checkoutId": self.checkout_id, "threadId": THREAD, "threadScope": THREAD}

    def shown(self, expected="ok", **query):
        return self.get("audit", expected, checkoutId=self.checkout_id, threadId=THREAD, **query)["data"]

    def category(self):
        handle = self.shown()["sessions"][0]["session"]
        row = self.shown(session=handle)["selected"]["categories"][0]
        return {**self.target, "session": handle}, row, [
            {key: item[key] for key in ("id", "digest")} for item in row["decisions"]]

    def test_the_displayed_decisions_are_confirmed(self):
        target, row, refs = self.category()
        params = {"category": row["category"], "decisions": refs}
        self.decision(self.sid, "later")
        self.refused(self.post("audit", "confirm", target, params, row["revision"]), "state_changed")
        target, row, refs = self.category()
        answer = self.post("audit", "confirm", target, {**params, "decisions": refs}, row["revision"])
        self.done(answer)
        self.assertTrue(self.category()[1]["confirmed"])

    def test_a_rule_is_created_moved_and_revoked(self):
        target, row, refs = self.category()
        name = row["category"]
        rules = self.shown()["rules"]["digest"]
        create = {"category": name, "scope": "project", "decisions": refs}
        self.refused(self.post("audit", "rule.create", target, create, "old"), "state_changed")
        rules = self.done(self.post("audit", "rule.create", target, create, rules))["result"]["digest"]
        self.assertEqual(self.category()[1]["rule"]["scope"], "project")
        rules = self.done(self.post("audit", "rule.move", self.target, {
            "category": name, "from": "project", "to": "global"}, rules))["result"]["digest"]
        self.done(self.post("audit", "rule.revoke", self.target, {"category": name, "scope": "global"}, rules))
        self.assertEqual(self.shown()["rules"]["items"], [])

    def test_a_handle_belongs_to_its_place(self):
        answer = self.call("GET", f"/v1/audit?session={self.category()[0]['session']}")
        self.refused(answer, "unknown_target", 404)

    def test_a_scoped_session_is_apart_from_the_repository(self):
        scoped = self.enable("--scope", "Sample scope")
        self.decision(scoped, extra=("--scope", "Sample scope"))
        self.assertEqual([row["sessionId"] for row in self.shown()["sessions"]], [self.sid])
        row, = self.get("audit")["data"]["sessions"]
        self.assertEqual((row["sessionId"], row["scopeLabel"]), (scoped, "Sample scope"))
        handle = row["session"]
        self.refused(self.call("GET", f"/v1/audit?checkoutId={self.checkout_id}&session={handle}"), "unknown_target", 404)

        def category():
            return self.get("audit", session=handle)["data"]["selected"]["categories"][0]

        row, target = category(), {**self.target, "session": handle}
        params = {"category": row["category"], "decisions": [
            {key: item[key] for key in ("id", "digest")} for item in row["decisions"]]}
        answer = self.post("audit", "rule.create", target, {**params, "scope": "project"},
                           self.shown()["rules"]["digest"])
        self.assertEqual(self.refused(answer, "owner_refused")["current"]["selected"]["session"], handle)
        answer = self.post("audit", "confirm", target, params, row["revision"])
        self.done(answer)
        self.assertEqual(answer[1]["data"]["current"]["selected"]["categories"], [category()])
        self.assertTrue(category()["confirmed"])
        self.assertFalse(self.category()[1]["confirmed"])

    def test_damaged_rules_leave_the_rest_usable(self):
        self.install_rules()
        self.rules_file.write_text("{")
        data = self.shown("partial")
        self.assertEqual((data["rules"]["status"], len(data["sessions"])), ("damaged", 1))
        self.assertIn({"scope": "rules", "code": "damaged"}, data["problems"])


class Hub(Bridge, KerriganFixture):
    def setUp(self):
        super().setUp()
        self.open_bridge()

    def item(self, version):
        data = self.get("hub")["data"]
        return next(row for row in [*filter(None, [data["active"]]), *data["queue"]] if row["version"] == version)

    def reply(self, version, params, **fields):
        return self.post("hub", "reply.instruction", {"item": version}, params, version, operation=False, **fields)

    def text(self, answer):
        self.assertEqual((answer[0], answer[1]["status"]), (200, "ok"), answer)
        return answer[1]["data"]["instruction"]["text"]

    def test_no_hub_shows_the_questions_of_the_groups(self):
        self.submit(self.gid, "launch", "task.launch", task="task-b", transportMode="local-direct-legacy")
        self.ask(self.gid)
        data = self.get("hub", "missing")["data"]
        self.assertEqual([(row["decisionId"], row["link"]) for row in data["groupDecisions"]],
                         [("xd-1-launch", link(LEAD))])
        answer = self.post("hub", "enable.instruction", operation=False)
        self.assertEqual(answer[1]["data"]["instruction"]["kind"], "newThread")
        self.refused(self.post("hub", "request.instruction", {}, {"text": "Hi"}, operation=False), "unknown_target", 404)

    def test_the_messages_are_exact(self):
        self.start()
        self.publish(source="plain")
        self.publish("ready", "--strict", source="strict")
        start = f"[1:1, epoch {self.epoch}] — "
        self.assertEqual(self.text(self.reply("1:1", {"option": 2})), f"Kerrigan #1 r1 {start}I choose option 2.")
        self.assertEqual(self.text(self.reply("1:1", {"text": "Keep it."})), f"Kerrigan #1 r1 {start}My answer: Keep it.")
        show = self.post("hub", "show.instruction", {"item": "2:1"}, {}, "2:1", operation=False)
        self.assertEqual(self.text(show), f"Kerrigan — Show #2 r1 [2:1, epoch {self.epoch}] in full for my review. "
                                          "This is not an answer.")
        self.refused(self.reply("2:1", {"option": 1}), "confirmation_required")
        prepared = self.post("hub", "reply.prepare", {"item": "2:1"}, {"option": 1}, "2:1", operation=False)
        name = prepared[1]["data"]["confirmation"]["id"]
        said = self.reply("2:1", {"option": 1}, confirmation=name)
        self.assertEqual(self.text(said), f"Kerrigan #2 r1 [2:1, epoch {self.epoch}] — I explicitly confirm option 1.")
        self.assertEqual(said[1]["data"]["completion"], {"module": "hub", "version": "2:1", "expects": "reply_accepted"})
        self.refused(self.reply("2:1", {"option": 1}, confirmation=name), "confirmation_invalid")
        asked = self.post("hub", "request.instruction", {"checkoutId": self.checkout_id, "projectId": "P1"},
                          {"text": "Review it."}, operation=False)
        self.assertEqual(self.text(asked), "Kerrigan — New request for project P1: Review it.")

    def test_some_questions_belong_to_the_chat(self):
        self.start()
        blocker = envelope("blocker", options=OPTIONS)
        self.publish(source="chat-only:one")
        self.publish(source="two", body=envelope("blocker"))
        self.publish(source="three", body=blocker)
        self.assertEqual([self.item(f"{number}:1")["interaction"]["reason"] for number in (1, 2, 3)],
                         ["marked", "unclear", None])
        self.refused(self.reply("1:1", {"option": 1}), "chat_only")

    def test_an_old_version_shows_the_current_item(self):
        self.start()
        self.publish()
        self.publish("ready", "--update", "1:1", body=envelope(options=["Use XML", "Use CSV"]))
        data = self.refused(self.reply("1:1", {"option": 1}), "state_changed")
        self.assertEqual(data["current"]["version"], "1:2")
        for params, code in (({"option": 3}, "invalid_request"), ({}, "invalid_request"),
                             ({"text": "T3_KERRIGAN_REPLY_V1"}, "invalid_request")):
            self.refused(self.reply("1:2", params), code, 400)

    def test_a_label_names_one_revision(self):
        self.start()
        self.publish("ready", "--strict")
        self.assertIn("[1:1, ", self.text(self.post("hub", "show.instruction", {"item": "#1"}, {}, "1:1", operation=False)))
        self.publish("ready", "--strict", "--update", "1:1", body=envelope(options=["Use XML", "Use CSV"]))
        self.assertEqual(self.item("1:2")["label"], "#1 r2")
        for action, params in (("reply.prepare", {"option": 1}), ("reply.instruction", {"option": 1}),
                               ("show.instruction", {}), ("chat.link", {})):
            expected = None if action == "chat.link" else "1:2"
            for name in ("#1", "1:1", "#1 r3"):
                with self.subTest(action, name=name):
                    data = self.refused(self.post("hub", action, {"item": name}, params, expected, operation=False),
                                        "state_changed")
                    self.assertEqual(data["current"]["version"], "1:2")
            for name in ("#1-1 r2", "#2", "one"):
                with self.subTest(action, name=name):
                    self.refused(self.post("hub", action, {"item": name}, params, expected, operation=False),
                                 "unknown_target", 404)
        # The label and the version are one target.
        prepared = self.post("hub", "reply.prepare", {"item": "#1 r2"}, {"option": 1}, "1:2", operation=False)
        said = self.reply("1:2", {"option": 1}, confirmation=prepared[1]["data"]["confirmation"]["id"])
        self.assertIn("Kerrigan #1 r2 [1:2, ", self.text(said))
        linked = self.post("hub", "chat.link", {"item": "#1 r2"}, operation=False)
        self.assertEqual(linked[1]["data"]["instruction"]["threadId"], LEAD)

    def test_a_full_ref_is_named_as_the_hub_looks_for_it(self):
        self.start()
        self.hub("none", "request", *self.hub_args(), *self.proof([(1, "human", WORDING)], active=1), *self.selection())
        row, = self.get("hub")["data"]["requests"]
        for stream, said in ((None, "."), (" billing ", ", line of work billing.")):
            params = {"branch": "refs/heads/release/2.0", **({"stream": stream} if stream else {})}
            text = self.text(self.post("hub", "continue.instruction", {"request": row["version"]}, params,
                                       row["version"], operation=False))
            self.assertTrue(text.endswith(f" — For my request use branch release/2.0{said}"), text)
            named = requests._named_slot(SimpleNamespace(branch=params["branch"], stream=stream), SimpleNamespace(
                rows=[{"text": text}]), {"targetRef": None, "stream": None})
            self.assertEqual(named, {"targetRef": "refs/heads/release/2.0", "stream": "billing" if stream else ""})

    def test_reading_is_no_turn_of_the_hub(self):
        self.start()
        self.publish()
        with self.unchanged():
            self.assertFalse(self.item("1:1")["listed"])


class Groups(Bridge, RetirementFixture):
    def setUp(self):
        super().setUp()
        self.gid = self.unit()
        self.path = self.member(self.gid)
        self.open_bridge()
        self.target = {"repositoryId": self.repository_id, "groupId": self.gid, "taskId": TASK}

    def test_the_board_shows_only_what_is_recorded(self):
        data = self.get("groups")["data"]
        task = data["groups"][0]["tasks"][0]
        self.assertEqual((task["taskId"], task["workerThreadId"], task["settle"]), (
            TASK, WORKER, {"available": True, "reason": None}))
        self.assertEqual([row["name"] for row in task["steps"]], ["plan", "implement", "review", "deliver"])
        self.assertIsNone(data["focus"])
        self.refused(self.call("GET", "/v1/groups?groupId=other"), "unknown_target", 404)

    def board(self, name, tier, *, stage=1, **fields):
        """(phase, states of the steps) of a task that its Dispatcher has launched with this workflow tier."""
        plan = self.launch_payload()
        plan["meta"].update(workflowTier=tier, tddExemptReason="A small change" if tier == "single-track" else "")
        command = {"v": 1, "task": name, "op": "task.start" if stage == 1 else "stage.resume", "stage": stage,
                   "channel": "output", "request": str(uuid4()), "head": plan["meta"]["expectedBaseSha"],
                   "tier": "standard"}
        validate("command", command)
        with patch.object(self, "launch_payload", lambda: json.loads(json.dumps(plan))):
            if name not in self.record(self.gid)["tasks"]:
                self.member(self.gid, task=name, worker=f"worker-{name}", status="running",
                            merged=False, v2=True)
            self.flow_record(f"group-{self.gid}", gid=self.gid, task=name, worker=f"worker-{name}", run="run-1",
                             command=command, **fields)
        task, = [row for group in self.get("groups", taskId=name)["data"]["groups"] for row in group["tasks"]]
        return " ".join([task["phase"], *(row["state"] for row in task["steps"])])

    def test_the_phase_follows_the_execution_path(self):
        standard = {"standard": {"independentTest": False, "planDigest": "0" * 64}}
        done = {"event": "task.completed", "completedPublication": {
            "prUrl": "https://github.com/sample/repo/pull/1", "head": "1" * 40}}
        for name, tier, fields, launched, published in (
                ("direct", "small-direct", {}, "implement unknown current open open",
                 "deliver unknown done unknown current"),
                ("standard", "single-track", standard, "implement unknown current open open",
                 "deliver unknown done done current"),
                ("staged", "tdd", {}, "plan current open open open", "deliver done done done current")):
            with self.subTest(name):
                self.assertEqual(self.board(name, tier, **fields), launched)
                if name == "staged":
                    self.assertEqual(self.board(name, tier, stage=2), "implement done current open open")
                    self.assertEqual(self.board(name, tier, stage=3), "review done done current open")
                last = 3 if name == "staged" else 1
                self.assertEqual(self.board(name, tier, stage=last, event="task.completed"),
                                 published.removesuffix("current") + "done")
                self.assertEqual(self.board(name, tier, stage=last, **done), published)

    def test_a_merge_proves_only_what_its_path_records(self):
        for flow, stage, merged, cleanup in (
                ({"direct": True, "authorized": True}, 1, "unknown done unknown current",
                 "unknown unknown unknown current"),
                ({"direct": False, "authorized": True, "standard": {}}, 1, "unknown done done current",
                 "unknown unknown unknown current"),
                ({"direct": False, "authorized": True}, 3, "done done done current", "done done done current"),
                ({}, None, "unknown done unknown current", "unknown unknown unknown current")):
            with self.subTest(flow):
                use = SimpleNamespace(flow=flow, task={"stage": stage}, intent={})
                self.assertEqual(" ".join(row["state"] for row in project_groups._steps(use, None, True)[1]), merged)
                use.intent = {"commandId": "cleanup"}
                self.assertEqual(" ".join(row["state"] for row in project_groups._steps(use, None, False)[1]), cleanup)
        use = SimpleNamespace(flow={}, task={}, intent={})
        self.assertEqual(project_groups._steps(use, None, False)[0], "unknown")

    def test_a_merged_task_can_be_settled_after_a_preview(self):
        status, reply = self.post("groups", "settle.prepare", self.target, operation=False)
        self.assertEqual(status, 200, reply)
        given = reply["data"]
        preview = given["preview"]
        command = lifecycle.project_groups.settle_preview(str(self.repo), self.gid, TASK)
        self.assertEqual((command["outcome"], command["digest"], command["headSha"]), (
            "preview", preview["digest"], preview["headSha"]))
        fields = {"operation": False, "confirmation": given["confirmation"]["id"]}
        answer = self.post("groups", "settle.instruction", self.target, {}, given["expected"], **fields)
        self.assertEqual(answer[1]["data"]["instruction"]["text"], (
            f"I confirm post-merge task.settle for group {self.gid}, task {TASK}, worker {WORKER}, at head "
            f"{preview['headSha']}, preview {preview['digest']}. Recheck the same ownership and merge evidence. "
            "Stop if anything changed."))
        self.refused(self.post("groups", "settle.instruction", self.target, {}, given["expected"], **fields),
                     "confirmation_invalid")

    def test_the_preview_command_writes_no_index(self):
        script = ROOT / "scripts/t3-native-bridge.py"
        index = Path(self.run_process(["git", "rev-parse", "--absolute-git-dir"], self.path).strip(), "index")
        tracked = Path(self.path, self.run_process(["git", "ls-files"], self.path).splitlines()[0])
        os.utime(tracked, (1, 1))
        before = index.read_bytes()
        env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_OPTIONAL")}
        done = subprocess.run([sys.executable, "-B", str(script), "settle-preview", "--repo", str(self.repo), "--group",
                               self.gid, "--task", TASK], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(done.stdout)["outcome"], "preview", done.stderr)
        self.assertEqual(index.read_bytes(), before)

    def settling(self, name):
        """The reasons of the board, the preparation and the command, each None if the task can be settled."""
        task, = [row for group in self.get("groups", taskId=name)["data"]["groups"] for row in group["tasks"]]
        self.assertEqual(task["settle"]["available"], task["settle"]["reason"] is None)
        answer = self.post("groups", "settle.prepare", {**self.target, "taskId": name}, operation=False)
        prepared = None if answer[0] == 200 else self.refused(answer, "owner_refused")
        self.assertTrue(prepared is None or prepared["link"])
        command = project_groups.settle_preview(str(self.repo), self.gid, name)
        self.assertEqual(command["outcome"], "unavailable" if "reason" in command else "preview")
        return [task["settle"]["reason"], prepared and prepared["reason"], command.get("reason")]

    def running(self, name):
        """A new Worker on the tip of the target branch. Returns a function that changes its flow record."""
        path = self.member(self.gid, task=name, worker=f"worker-{name}", status="running", v2=True)
        self.git("reset", "-q", "--hard", "main", at=path)

        def record(**fields):
            self.worktree = path
            self.flow_record(f"group-{self.gid}", gid=self.gid, task=name, worker=f"worker-{name}", **fields)

        record(run="run-1")
        self.assertEqual(self.git("rev-parse", "HEAD", at=path), self.git("rev-parse", "main"))
        self.assertEqual(project_groups.gitfacts.merge_proof(
            str(self.repo), self.git("rev-parse", "HEAD", at=path), f"feat/{name}", "main", [])[0], "ancestor")
        return record

    def test_only_a_finished_task_can_be_settled(self):
        record = self.running("fresh")
        self.assertEqual(self.settling("fresh"), ["task_unfinished"] * 3)
        record(event="stage.completed")
        self.assertEqual(self.settling("fresh"), ["task_unfinished"] * 3)
        record(event="task.completed")
        self.assertEqual(self.settling("fresh"), [None] * 3)
        target = {**self.target, "taskId": "fresh"}
        given = self.post("groups", "settle.prepare", target, operation=False)[1]["data"]
        record(event="stage.completed")
        answer = self.post("groups", "settle.instruction", target, {}, given["expected"], operation=False,
                           confirmation=given["confirmation"]["id"])
        self.assertEqual(self.refused(answer, "owner_refused")["reason"], "task_unfinished")

    def test_a_publication_or_a_rejection_finishes_a_task(self):
        self.running("published")(reportedPublication={"prUrl": "https://github.com/sample/repo/pull/1"})
        self.assertEqual(self.settling("published"), [None] * 3)
        self.worktree = self.tree("rejected")
        self.submit(self.gid, "launch-rejected", "task.launch", task="rejected", transportMode="local-v2",
                    payload=self.launch_payload())
        self.claim(self.gid, "launch-rejected")
        self.flow_record(f"group-{self.gid}", gid=self.gid, task="rejected", worker="worker-rejected")
        self.assertEqual(self.settling("rejected"), ["task_unfinished"] * 3)
        self.group_flow(self.gid, "complete", "launch-rejected", "--status", "rejected", "--error", "Not needed",
                        "--no-send")
        self.assertEqual(self.settling("rejected"), [None] * 3)

    def test_unmerged_work_has_no_confirmation(self):
        self.commit(self.path, "more.txt")
        self.refused(self.post("groups", "settle.prepare", self.target, operation=False), "integration_unproven")
        self.assertEqual(lifecycle.project_groups.settle_preview(str(self.repo), self.gid, "other"), {
            "outcome": "unavailable", "reason": "unknown_task"})


if __name__ == "__main__":
    unittest.main()
