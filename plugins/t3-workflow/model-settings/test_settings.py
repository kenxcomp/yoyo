"""Exercise the real loopback API and scope storage using an isolated home."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from panel import server_for
from settings import Settings, catalog, normalize

sys.path.append(str(Path(__file__).resolve().parents[1] / "tests"))
from home_isolation import isolate_home
from test_webpanel import assert_request_matrix, concurrent_writes, raw_request


CAPS = {"providers": [
    {"providerInstanceId": "codex", "canRunChildTask": True,
     "models": [{"id": "one", "options": [{"id": "reasoningEffort", "values": ["low", "high"]}]},
                {"id": "two"}, {"id": "three"}]},
    {"providerInstanceId": "disabled", "canRunChildTask": False, "models": [{"id": "hidden"}]},
    {"providerInstanceId": "other", "canRunChildTask": True, "canRunCrossProviderChildTask": False,
     "models": [{"id": "hidden"}]},
]}
ONE = dict(provider="codex", model="one", effort="high")
TWO = dict(provider="codex", model="two", effort="")
THREE = dict(provider="codex", model="three", effort="")


class PanelTests(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "T3_"))}
        env.update(HOME=temp.name)
        mocked = patch.dict(os.environ, env, clear=True)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.repo = Path(temp.name) / "示例项目"
        self.repo.mkdir()
        self.models = catalog(CAPS)
        self.settings = Settings(self.repo, "coordinator", "task", models=self.models)

    def save(self, scope, roles):
        return self.settings.change(dict(action="save", scope=scope,
                                         roles=roles, revision=self.settings.state()["revision"]))

    def test_scope_fallback_isolation_and_clear(self):
        self.save("global", {"HOST": ONE})
        self.save("project", {"HOST": TWO})
        self.save("thread", {"HOST": THREE})
        self.save("task", {"HOST": ONE})
        other = self.repo.parent
        for repo, thread, task, expected in [
            (self.repo, "coordinator", "task", "one"),
            (self.repo, "coordinator", "different", "three"),
            (self.repo, "new", "task", "two"),
            (other, "coordinator", "task", "one"),
        ]:
            self.assertEqual(Settings(repo, thread, task).overrides()["HOST"]["model"], expected)
        self.save("task", {})
        self.assertEqual(self.settings.overrides()["HOST"]["model"], "three")
        self.assertEqual(self.settings.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.repo.iterdir()), [])

    def test_task_scope_requires_a_coordinator(self):
        incomplete = Settings(self.repo, task="job", scope="project", models=self.models)
        state = incomplete.state()
        self.assertFalse(state["task"])
        self.assertFalse(incomplete.keys["task"])
        with self.assertRaises(ValueError):
            incomplete.change(dict(action="save", scope="task", roles={"BLUE": ONE},
                                   revision=state["revision"]))
        self.assertFalse(incomplete.path.exists())
        with self.assertRaises(ValueError):
            Settings(self.repo, task="job", scope="task", models=self.models)
        incomplete.change(dict(action="save", scope="project", roles={"BLUE": TWO},
                               revision=state["revision"]))
        self.assertEqual(self.settings.overrides()["BLUE"]["model"], "two")

    def test_worktrees_share_project_but_not_thread(self):
        def git(*args):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        git("init", "-q")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c",
            "commit.gpgsign=false", "commit", "--allow-empty", "-m", "test")
        linked = self.repo.parent / "linked"
        git("worktree", "add", "--detach", str(linked), "HEAD")
        self.settings = Settings(self.repo, "coord", models=self.models)
        self.save("project", {"HOST": ONE})
        self.save("thread", {"HOST": TWO})
        self.assertEqual(Settings(linked, "different").overrides()["HOST"]["model"], "one")
        self.assertEqual(Settings(linked, "coord").overrides()["HOST"]["model"], "two")

    def test_catalog_and_group_validation(self):
        self.assertEqual(len(self.models), 3)
        for bad in [{"DESIGNERS": [ONE, TWO]}, {"CR_COUNCIL": [ONE, ONE]},
                    {"HOST": dict(ONE, effort="ultra")}, {"HOST": dict(TWO, effort="low")},
                    {"HOST": dict(TWO, provider="disabled")}, {"UNKNOWN": TWO}]:
            with self.assertRaises(ValueError):
                self.save("global", bad)
        self.assertFalse(self.settings.path.exists())
        value = normalize({"DESIGNERS": [ONE, TWO, THREE]}, self.models)
        self.assertEqual(value["DESIGNERS"][0]["effortKey"], "reasoningEffort")
        self.assertEqual(value["DESIGNERS"][1]["effortKey"], "")

    def test_presets_do_not_activate_automatically(self):
        result = self.settings.change(dict(action="preset", name="日常",
                                           revision=self.settings.state()["revision"], roles={"HOST": ONE}))
        self.assertIn("日常", result["presets"])
        self.assertEqual(self.settings.overrides(), {})
        self.save("project", result["presets"]["日常"])
        self.settings.change(dict(action="delete", name="日常", revision=self.settings.state()["revision"]))
        self.assertEqual(self.settings.state()["presets"], {})
        self.assertEqual(self.settings.overrides()["HOST"]["model"], "one")

    def test_native_plugin_files_are_independent(self):
        self.save("global", {"CR_REVIEWER": ONE, "JUDGE": TWO})
        (self.repo / ".t3-tri-plan.json").write_text("{")
        self.assertEqual(list(self.settings.overrides(kind="cr")), ["CR_REVIEWER"])
        with self.assertRaises(ValueError):
            self.settings.overrides(kind="plan")

    def test_corrupt_file_preserved(self):
        self.save("project", {"BLUE": ONE})
        self.settings.path.write_text("{")
        with self.assertRaises(ValueError):
            self.settings.state()
        self.assertEqual(self.settings.path.read_text(), "{")

    def start_api_server(self):
        server = server_for(self.settings)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.server_address[0], "127.0.0.1")

        return server

    def start_api(self):
        server = self.start_api_server()

        def request(change=None, **headers):
            client = HTTPConnection(server.host, timeout=4)
            try:
                args = {"Content-Type": "application/json", "X-Panel-Token": server.token,
                        "Origin": "http://" + server.host, **headers}
                client.request("POST" if change else "GET", "/api/state",
                               json.dumps(change) if change else None, args)
                response = client.getresponse()
                return response.status, json.loads(response.read())
            finally:
                client.close()
        return request

    def test_A1_host_origin_matrix(self):
        server = self.start_api_server()

        def body():
            return dict(action="save", scope="project", roles={"HOST": ONE},
                        revision=self.settings.state()["revision"])

        with patch.object(self.settings, "change", wraps=self.settings.change) as change:
            def write_state():
                path = self.settings.path
                return change.call_count, path.read_bytes() if path.exists() else None

            assert_request_matrix(self, server, "/api/state", body, write_state)

    def test_A1_concurrent_writes_match_their_own_host(self):
        server = self.start_api_server()
        revision = self.settings.state()["revision"]
        bodies = [dict(action="save", scope="project", revision=revision, roles={"HOST": route})
                  for route in (ONE, TWO)]
        with patch.object(self.settings, "change", wraps=self.settings.change) as change:
            first, mixed_first, mixed_second, second = concurrent_writes(server, "/api/state", bodies)
            self.assertEqual((mixed_first, mixed_second), (403, 403))
            self.assertEqual(sorted((first, second)), [200, 409])
            self.assertCountEqual([call.args[0] for call in change.call_args_list], bodies)
        self.assertEqual(self.settings.overrides()["HOST"]["model"], (ONE if first == 200 else TWO)["model"])

    def test_api_write_limit_and_content_type_keep_localized_400(self):
        server = self.start_api_server()
        change = dict(action="save", scope="project", revision=self.settings.state()["revision"],
                      roles={"HOST": ONE})
        data = json.dumps(change).encode()
        headers = [("Host", server.host), ("Origin", "http://" + server.host),
                   ("X-Panel-Token", server.token), ("Accept-Language", "en")]
        for content_type, size in (("text/plain", len(data)), ("application/json", 131073)):
            with self.subTest(content_type=content_type, size=size):
                status, _, result = raw_request(
                    server.server_address, "POST", "/api/state",
                    [*headers, ("Content-Type", content_type), ("Content-Length", size)], data,
                )
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(result)["error"], "The request is too large or has an invalid format.")
                self.assertFalse(self.settings.path.exists())
        status, _, _ = raw_request(
            server.server_address, "POST", "/api/state",
            [*headers, ("Content-Type", "application/json; charset=utf-8"), ("Content-Length", 131072)],
            data.ljust(131072, b" "),
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.settings.overrides()["HOST"]["model"], ONE["model"])

    def test_api_errors_follow_each_panels_language(self):
        request = self.start_api()
        en = {"Accept-Language": "en"}
        zh = {"Accept-Language": "zh-CN"}
        invalid_token = {"X-Panel-Token": ""}
        self.assertIn("Invalid panel link", request(**en, **invalid_token)[1]["error"])
        self.assertIn("面板链接无效", request(**zh, **invalid_token)[1]["error"])
        self.assertEqual(request(**invalid_token), request(**zh, **invalid_token))

        revision = request(**en)[1]["revision"]
        body = dict(action="save", scope="project", revision=revision)
        invalid = dict(body, roles={"DESIGNERS": [ONE, TWO]})
        status, result = request(invalid, **en)
        self.assertEqual(status, 400)
        self.assertIn("3 distinct models", result["error"])
        self.assertIn("3 个不同的模型", request(invalid, **zh)[1]["error"])
        self.assertFalse(self.settings.path.exists())
        body["roles"] = {"HOST": ONE}
        self.assertEqual(request(body, **zh)[0], 200)
        status, result = request(body, **en)
        self.assertEqual(status, 409)
        self.assertIn("changed elsewhere", result["error"])
        self.assertIn("设置已在别处更改", request(body, **zh)[1]["error"])
        self.assertEqual(request(**zh), request(**en))

    def test_api_internal_errors_hide_exception_details(self):
        request = self.start_api()
        for exc, code, en, zh in [
            (ValueError("private detail"), 400, "request format", "请求格式"),
            (OSError("private detail"), 500, "disk space", "磁盘空间"),
        ]:
            with patch.object(self.settings, "state", side_effect=exc):
                for language, message in (("en", en), ("zh-CN", zh)):
                    status, response = request(**{"Accept-Language": language})
                    self.assertEqual(status, code)
                    self.assertIn(message, response["error"])
                    self.assertNotIn("private detail", response["error"])

    def test_api_access_and_concurrent_edits(self):
        request = self.start_api()
        self.assertEqual(request(**{"X-Panel-Token": ""})[0], 403)
        self.assertEqual(request(Host="example.invalid")[0], 403)
        status, state = request()
        self.assertEqual(status, 200)
        self.assertFalse(self.settings.path.exists())
        body = dict(action="save", scope="project", roles={"HOST": ONE}, revision=state["revision"])
        self.assertEqual(request(body, Origin="https://example.invalid")[0], 403)
        self.assertEqual(request(dict(body, roles={"BLUE": None}))[0], 400)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(request, [body, dict(body, roles={"HOST": TWO})]))
        self.assertEqual(sorted(status for status, _ in results), [200, 409])
        self.assertIn("HOST", self.settings.overrides())

    def test_static_ui_mode_script_served(self):
        server = server_for(self.settings)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        client = HTTPConnection(server.host, timeout=4)
        try:
            client.request("GET", "/ui-mode.js", headers={"Host": server.host})
            resp = client.getresponse()
            body = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("resolveUiDesign", body)
        finally:
            client.close()

    def test_cleanup_profiles_need_a_repository_for_the_project_scope(self):
        value = dict(worktree=True, localBranch=False, remoteBranch=False, dontAskAgain=True)
        request = self.start_api()
        cleanup = request()[1]["cleanup"]
        self.assertEqual((cleanup["projectKey"], cleanup["status"]), ("", "ok"))
        body = dict(action="cleanup", profile="taskCleanup", scope="project", value=value,
                    cleanupRevision=cleanup["revision"])
        self.assertEqual(request(body)[0], 400)
        status, saved = request(dict(body, scope="global"))
        self.assertEqual((status, set(saved)), (200, {"cleanup", "policy"}))
        self.assertEqual(saved["cleanup"]["profiles"]["taskCleanup"]["effective"], value)
        self.assertEqual(request(dict(body, scope="global"))[0], 409)
        for change in (dict(scope="thread"), dict(profile="wipCap"), dict(scope="global", value={"worktree": True})):
            self.assertEqual(request({**body, "cleanupRevision": saved["cleanup"]["revision"], **change})[0], 400)
        # Every save returns both projections of the one saved document.
        status, policy = request(dict(action="policy", scope="global", tier="deep",
                                      policyRevision=saved["policy"]["revision"]))
        self.assertEqual((status, set(policy)), (200, {"revision", "layers", "metrics", "effective", "cleanup"}))
        status, cleared = request(dict(body, scope="global", value=None, cleanupRevision=policy["cleanup"]["revision"]))
        self.assertEqual(status, 200)
        self.assertEqual(cleared["policy"]["effective"]["tier"], "deep")
        self.assertEqual(cleared["cleanup"]["profiles"]["taskCleanup"]["status"], "not_configured")

    def test_panel_state_reads_strategy_once_so_cleanup_save_cannot_mask_concurrent_policy_write(self):
        """C17: policy and cleanup projections share one strategy.json read so concurrent strategy edits conflict."""
        from policy import preferences as policy_store
        request = self.start_api()
        calls = []
        real_read = policy_store._read

        def counting_read(*args, **kwargs):
            calls.append(1)
            return real_read(*args, **kwargs)

        with unittest.mock.patch.object(policy_store, "_read", counting_read):
            status, initial = request()
        self.assertEqual(status, 200)
        self.assertEqual(len(calls), 1)
        # Concurrent strategy edit after initial GET invalidates the initial cleanupRevision too.
        concurrent_status, concurrent = request(dict(
            action="policy", scope="global", tier="deep", policyRevision=initial["policy"]["revision"]))
        self.assertEqual(concurrent_status, 200)
        value = dict(worktree=True, localBranch=False, remoteBranch=False, dontAskAgain=False)
        stale_cleanup_status, _ = request(dict(
            action="cleanup", profile="taskCleanup", scope="global", value=value,
            cleanupRevision=initial["cleanup"]["revision"]))
        self.assertEqual(stale_cleanup_status, 409)
        # A stale strategy draft using the old policy revision still conflicts after a fresh cleanup save.
        fresh_status, fresh = request(dict(
            action="cleanup", profile="taskCleanup", scope="global", value=value,
            cleanupRevision=concurrent["cleanup"]["revision"]))
        self.assertEqual(fresh_status, 200)
        stale_policy_status, _ = request(dict(
            action="policy", scope="global", tier="fast", policyRevision=initial["policy"]["revision"]))
        self.assertEqual(stale_policy_status, 409)
        self.assertEqual(request()[1]["policy"]["effective"]["tier"], "deep")


if __name__ == "__main__":
    unittest.main()
