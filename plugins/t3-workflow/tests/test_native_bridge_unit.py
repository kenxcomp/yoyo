"""The Native UI Bridge inside one process: the transport, the leases, the journal and each adapter."""
import json
import os
from pathlib import Path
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
from kerrigan_support import OPTIONS, KerriganFixture, envelope
from retirement_support import RetirementFixture
from sidebar_support import DISPATCHER, LEAD as LEAD_THREAD, TASK, WORKER, SidebarFixture

from nativebridge import Refused, capability, contexts, control, lifecycle, operations, paths, router, server
from nativebridge import retry_adapter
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

    def test_unmerged_work_has_no_confirmation(self):
        self.commit(self.path, "more.txt")
        self.refused(self.post("groups", "settle.prepare", self.target, operation=False), "integration_unproven")
        self.assertEqual(lifecycle.project_groups.settle_preview(str(self.repo), self.gid, "other"), {
            "outcome": "unavailable", "reason": "unknown_task"})


if __name__ == "__main__":
    unittest.main()
