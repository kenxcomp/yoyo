from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import http.client
import json
import os
import select
import signal
import socket
import subprocess
import threading
from urllib.parse import urlsplit

from fixtures.standing.support import CATEGORY, HOSTILE, SCRIPTS, Sandbox, fields, rule, tree
from test_webpanel import PanelCLI, preview_target

PANEL = SCRIPTS / "t3-autonomous-panel.py"


class AutonomousPanel(Sandbox):
    def panel_command(self, *args, repo=None):
        return ("python3", "-B", str(PANEL), "serve", "--repo", str(repo or self.repo),
                "--idle", "15", *args)

    @contextmanager
    def serve(self, *args, repo=None):
        with subprocess.Popen(self.panel_command(*args, repo=repo), cwd=repo or self.repo,
                              env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
            try:
                ready, _, _ = select.select([proc.stdout], [], [], 8)
                self.assertTrue(ready, "panel must announce its URL")
                line = proc.stdout.readline().strip()
                self.assertTrue(line.startswith("http://127.0.0.1:"), f"panel URL: {line!r}")
                url = urlsplit(line)
                self.assertTrue(url.fragment)
                yield url
            finally:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

    def request(self, url, action=None, *, path=None, headers=None):
        path = path or ("/api/state" if action is None else "/api/action")
        body = None if action is None else json.dumps(action).encode()
        request_headers = {"X-Panel-Token": url.fragment}
        if body is not None:
            request_headers.update({"Origin": "http://" + url.netloc,
                                    "Content-Type": "application/json"})
        request_headers.update(headers or {})
        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=7)
        try:
            conn.request("GET" if body is None else "POST", path, body, request_headers)
            response = conn.getresponse()
            return response.status, response.read(), response.headers
        finally:
            conn.close()

    def api(self, url, action=None, expected=200):
        status, body, _ = self.request(url, action)
        self.assertEqual(status, expected, body)
        return json.loads(body)

    def category(self, state, key=CATEGORY):
        return next(row for row in state["categories"] if row["category"] == key)

    def confirm(self, state, key=CATEGORY):
        rows = self.category(state, key)["decisions"]
        return {"action": "confirm", "category": key,
                "decisions": [{k: row[k] for k in ("id", "digest")} for row in rows]}

    def test_A1_http_request_guards(self):
        sid = self.enable()
        self.decision(sid)
        with self.serve("--session", sid) as url:
            state = self.api(url)
            confirm = self.confirm(state)
            before = tree(self.base)
            for header, value in (("Host", "wrong.invalid"), ("Origin", "http://wrong.invalid"),
                                  ("X-Panel-Token", "wrong"), ("Content-Type", "text/plain")):
                with self.subTest(header=header):
                    self.assertEqual(self.request(url, confirm, headers={header: value})[0], 403)
                    self.assertEqual(tree(self.base), before)
            self.assertEqual(self.request(url, path="/", headers={"Host": "wrong.invalid"})[0], 403)
            for duplicate in ("Host", "Origin"):
                with self.subTest(duplicate=duplicate):
                    data = json.dumps(confirm).encode()
                    lines = ["POST /api/action HTTP/1.1", "Host: " + url.netloc,
                             "Origin: http://" + url.netloc, "X-Panel-Token: " + url.fragment,
                             "Content-Type: application/json", "Connection: close",
                             f"Content-Length: {len(data)}"]
                    lines.append(next(line for line in lines if line.startswith(duplicate + ":")))
                    with socket.create_connection((url.hostname, url.port), timeout=7) as conn:
                        conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + data)
                        with conn.makefile("rb") as response:
                            self.assertEqual(response.readline().split()[1], b"403")
                    self.assertEqual(tree(self.base), before)
            self.assertEqual(self.api(url, confirm)["state"]["progress"], {"confirmed": 1, "total": 1})
            status, _, headers = self.request(url, path="/")
            self.assertEqual(status, 200)
            self.assertIn("no-store", headers.get("Cache-Control", ""))
            self.assertTrue(headers.get("Content-Security-Policy"))

    def test_A1_t3_preview(self):
        sid = self.enable()
        # Select only the detached server for this unique synthetic session.
        def terminate_server():
            processes = subprocess.check_output(["ps", "-ax", "-o", "pid=,command="], text=True)
            for line in processes.splitlines():
                pid, _, command = line.strip().partition(" ")
                if str(PANEL) in command and " serve " in command and sid in command.split():
                    try:
                        os.kill(int(pid), signal.SIGTERM)
                    except ProcessLookupError:
                        pass

        self.addCleanup(terminate_server)
        result = self.good(self.auto("panel", "--session", sid, "--t3-preview"))
        self.assertEqual(len(result.stdout.splitlines()), 1)
        preview = json.loads(result.stdout)
        self.assertEqual({k: preview[k] for k in ("open", "reuseExistingTab")},
                         {"open": True, "reuseExistingTab": False})
        self.assertTrue("target" in preview, "shell preview must emit an environment-port target")
        target = preview["target"]
        url = urlsplit(f"http://127.0.0.1:{target['port']}{target['path']}")
        self.assertEqual(preview, preview_target(url.port, url.fragment))
        self.assertEqual((url.scheme, url.hostname, url.path), ("http", "127.0.0.1", "/"))
        self.assertTrue(url.fragment)
        self.assertEqual(self.api(url)["session"]["sessionId"], sid)

    def test_A2_cli_preview_roundtrip(self):
        sid = self.enable()
        cli = PanelCLI(self, PANEL, self.repo, self.env)
        cli.assert_preview_roundtrip("--session", sid, "--idle", "30")

    def test_A2_cli_plain_url(self):
        sid = self.enable()
        cli = PanelCLI(self, PANEL, self.repo, self.env)
        cli.assert_plain("--session", sid, "--idle", "30", no_browser_supported=False)

    def test_A2_foreground_server_exits_when_idle(self):
        sid = self.enable()
        result = self.good(self.run_command(*self.panel_command("--session", sid, "--idle", "1")))
        lines = result.stdout.decode().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"^http://127\.0\.0\.1:[0-9]+/#[A-Za-z0-9_-]{43}$")

    def test_A2_cli_external_payloads(self):
        cli = PanelCLI(self, PANEL, self.repo, self.env)
        cli.assert_external_payloads()

    def test_A2_cli_external_retains_url_option(self):
        cli = PanelCLI(self, PANEL, self.repo, self.env)
        url = "http://127.0.0.1:49152/#" + "a" * 43
        cli.assert_opens(url, "--url", url)

    def test_A2_cli_external_refuses_invalid_stdin(self):
        cli = PanelCLI(self, PANEL, self.repo, self.env)
        cli.assert_refusals()

    def test_A2_A3_A4_confirm_lifecycle_and_correction(self):
        sid = self.enable()
        first = fields(self.decision(sid))["DECISION_ID"]
        with self.serve("--session", sid) as url:
            state = self.api(url)
            rows = self.category(state)["decisions"]
            self.assertEqual([row["id"] for row in rows], [first])
            self.assertEqual(state["progress"], {"confirmed": 0, "total": 1})
            prompt = rows[0]["correctionPrompt"]
            for value in (sid, first, CATEGORY, HOSTILE, "fixture"):
                variants = [json.dumps(value), json.dumps(value, ensure_ascii=False)]
                self.assertTrue(any(encoded in prompt for encoded in variants), value)
            self.assertRegex(prompt.lower(), "untrusted|不可信|非信任")
            stale = self.confirm(state)
            self.assertEqual(self.api(url, stale)["state"]["progress"]["confirmed"], 1)
        with self.serve("--session", sid) as url:
            self.assertEqual(self.api(url)["progress"], {"confirmed": 1, "total": 1})
            second = fields(self.decision(sid, key="second"))["DECISION_ID"]
            before = tree(self.base)
            conflict = self.api(url, stale, expected=409)["state"]
            self.assertEqual(tree(self.base), before)
            self.assertCountEqual([row["id"] for row in self.category(conflict)["decisions"]],
                                  [first, second])
            self.assertEqual(conflict["progress"]["confirmed"], 0)
            self.api(url, self.confirm(conflict))
            self.good(self.auto("disable", "--session", sid))
            archived = self.api(url)
            self.assertEqual(archived["session"]["status"], "disabled")
            self.assertEqual(archived["progress"], {"confirmed": 1, "total": 1})
        with self.serve("--session", sid) as url:
            self.assertEqual(self.api(url)["progress"]["confirmed"], 1)

    def test_A5_rule_scope_conflicts_and_revoke(self):
        sid = self.enable()
        self.decision(sid)
        with self.serve("--session", sid) as url:
            create = {"action": "rule.create", "category": CATEGORY,
                      "digest": self.api(url)["rules"]["digest"]}
            state = self.api(url, create)["state"]
            project = self.category(state)["rule"]
            self.assertEqual(project["scope"], "project")
            move = {"action": "rule.move", "category": CATEGORY, "from": "project", "to": "global",
                    "digest": state["rules"]["digest"]}
            moved = self.api(url, move)["state"]
            self.assertEqual(self.category(moved)["rule"], dict(
                ruleId=project["ruleId"], scope="global", revision=project["revision"] + 1))
            before = tree(self.base)
            self.assertEqual(self.api(url, create, expected=409)["state"]["rules"], moved["rules"])
            self.assertEqual(tree(self.base), before)
            state = self.api(url, dict(create, digest=moved["rules"]["digest"]))["state"]
            move["digest"] = state["rules"]["digest"]
            before = tree(self.base)
            self.api(url, move, expected=409)
            self.assertEqual(tree(self.base), before)
            self.assertEqual(sorted((row["scope"], row["hidden"]) for row in state["rules"]["items"]),
                             [("global", True), ("project", False)])
        with self.serve("--rules-only") as url:
            state = self.api(url)
            revoke = {"action": "rule.revoke", "category": CATEGORY, "scope": "project",
                      "digest": state["rules"]["digest"]}
            result = self.api(url, revoke)
            self.assertEqual(result["effective"], "global")
            result = self.api(url, dict(revoke, scope="global", digest=result["state"]["rules"]["digest"]))
            self.assertIsNone(result["effective"])
            self.assertEqual(result["state"]["rules"]["items"], [])

    def test_A6_rules_across_projects(self):
        sid = self.enable()
        self.decision(sid)
        other = self.new_repo("other")
        with self.serve("--session", sid) as origin, self.serve("--rules-only", repo=other) as foreign:
            state = self.api(origin)
            project = self.api(origin, {"action": "rule.create", "category": CATEGORY,
                                       "digest": state["rules"]["digest"]})["state"]
            self.assertEqual(self.api(foreign)["rules"]["items"], [])
            self.api(origin, {"action": "rule.move", "category": CATEGORY, "from": "project",
                              "to": "global", "digest": project["rules"]["digest"]})
            self.assertEqual(self.api(foreign)["rules"]["items"][0]["scope"], "global")

    def test_A5_two_servers_serialize_rule_writes(self):
        sid = self.enable()
        other = "ux-interaction-5a"
        self.decision(sid)
        self.decision(sid, key="second-category", category=other)
        with self.serve("--session", sid) as one, self.serve("--session", sid) as two:
            digest = self.api(one)["rules"]["digest"]
            barrier = threading.Barrier(2, timeout=5)

            def write(url, category):
                action = {"action": "rule.create", "category": category, "digest": digest}
                barrier.wait()
                result = self.request(url, action)
                return category, result[0], json.loads(result[1])

            with ThreadPoolExecutor(max_workers=2) as pool:
                pending = [pool.submit(write, one, CATEGORY), pool.submit(write, two, other)]
                results = [future.result(timeout=10) for future in pending]
            self.assertCountEqual([status for _, status, _ in results], [200, 409])
            retry = next((key, result["state"]["rules"]["digest"])
                         for key, status, result in results if status == 409)
            both = self.api(two, {"action": "rule.create", "category": retry[0],
                                  "digest": retry[1]})["state"]["rules"]["items"]
            self.assertCountEqual([row["category"] for row in both], [CATEGORY, other])
            self.assertEqual(self.api(one)["rules"]["items"], both)

    def test_A5_A13_modes_and_ineligible_categories(self):
        sid = self.enable("--scope", "fixture")
        scoped = ("--scope", "fixture")
        self.decision(sid, extra=scoped)
        with self.serve("--session", sid, *scoped) as url:
            state = self.api(url)
            self.assertTrue(state["session"]["scoped"])
            create = {"action": "rule.create", "category": CATEGORY, "digest": state["rules"]["digest"]}
            before = tree(self.base)
            self.api(url, create, expected=400)
            self.assertEqual(tree(self.base), before)
            self.assertEqual(self.api(url, self.confirm(state))["state"]["progress"]["confirmed"], 1)
        self.good(self.auto("disable", "--session", sid, *scoped))
        sid = self.enable()
        self.decision(sid)
        rejected = ("fixture-custom-category", "general-decision")
        for category in rejected:
            self.decision(sid, key=category, category=category)
        with self.serve("--rules-only") as url:
            state = self.api(url)
            self.assertEqual(state["mode"], "rules-only")
            self.assertIsNone(state["session"])
            before = tree(self.base)
            self.api(url, dict(create, digest=state["rules"]["digest"]), expected=400)
            self.assertEqual(tree(self.base), before)
        with self.serve("--session", sid) as url:
            state = self.api(url)
            before = tree(self.base)
            for category in rejected:
                with self.subTest(category=category):
                    row = self.category(state, category)
                    self.assertFalse(row["eligible"])
                    if category == rejected[0]:
                        self.assertEqual(row["label"], category)
                    self.api(url, dict(create, category=category, digest=state["rules"]["digest"]),
                             expected=400)
                    self.assertEqual(tree(self.base), before)
            self.api(url, dict(create, digest=state["rules"]["digest"]))

    def test_A13_empty_default_session_and_ambiguity(self):
        sid = self.enable()
        self.install_rules(global_rules={CATEGORY: rule()})
        self.good(self.auto("queue-pending", "--session", sid, "--json", json.dumps({
            "category": "external-blocker-requires-human", "threadId": "fixture-thread",
            "threadLink": "https://example.invalid/", "blockingPoint": "Sample blocker", "riskReason": "Need input",
            "impactAnalysis": "Export stays pending", "options": ["Wait"], "recommendedOption": "Wait",
        })))
        self.good(self.auto("record-patrol", "--session", sid, "--json", json.dumps({
            "threadsChecked": 1, "forgottenReportsRecovered": 0, "autoDecisionsMade": 0,
            "pendingAdded": 0, "summary": "Sample patrol", "activeThreads": [],
        })))
        with self.serve() as url:
            state = self.api(url)
            self.assertEqual(state["session"]["sessionId"], sid)
            self.assertEqual(state["progress"], {"confirmed": 0, "total": 0})
            self.assertEqual(len(state["pendingDecisions"]), 1)
            self.assertEqual(len(state["patrols"]), 1)
            self.assertEqual(state["rules"]["items"][0]["category"], CATEGORY)
        other = self.enable(*self.group())
        before = tree(self.base)
        result = self.run_command(*self.panel_command())
        self.assertNotEqual(result.returncode, 0)
        output = result.stdout + result.stderr
        for session in (sid, other):
            self.assertIn(session.encode(), output)
        self.assertEqual(tree(self.base), before)
        with self.serve("--session", other) as url:
            self.assertEqual(self.api(url)["session"]["sessionId"], other)
