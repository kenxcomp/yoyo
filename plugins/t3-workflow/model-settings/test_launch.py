"""Exercise model-settings launch output, real server startup, and browser fallback."""
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


PANEL = Path(__file__).resolve().with_name("panel.py")
sys.path.append(str(PANEL.parents[1] / "tests"))

from home_isolation import isolate_home
from test_webpanel import PanelCLI, preview_target

CAPS = {"providers": [{"providerInstanceId": "codex", "canRunChildTask": True,
                       "models": [{"id": "one"}]}]}
TOKEN = "x" * 41 + "-_"
URL = "http://127.0.0.1:49152/#" + TOKEN
LEGACY_PREVIEW = {"url": URL, "open": True, "reuseExistingTab": False}


class LaunchTests(unittest.TestCase):
    def invoke(self, command, *flags, payload=CAPS, browser_ok=True):
        argv = [str(PANEL), command, *flags]
        if command == "open":
            argv.extend(["--capabilities", "-"])
        out, err = io.StringIO(), io.StringIO()
        settings = SimpleNamespace(thread="thread", task="task")
        with tempfile.TemporaryDirectory() as home, ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {"HOME": home}))
            stack.enter_context(patch("batches.context", return_value=(settings, {})))
            stack.enter_context(patch.multiple(sys, argv=argv, stdin=io.StringIO(json.dumps(payload)),
                                               stdout=out, stderr=err))
            spawn = stack.enter_context(patch("subprocess.Popen"))
            browser = stack.enter_context(patch("webbrowser.open", return_value=browser_ok))
            spawn.return_value.stdout = io.StringIO(URL + "\n")
            spawn.return_value.stdin = io.StringIO()
            with self.assertRaises(SystemExit) as exit_status:
                runpy.run_path(str(PANEL), run_name="__main__")
        self.assertNotIn(TOKEN, err.getvalue())
        if command == "open-external":
            spawn.assert_not_called()
            self.assertNotIn(TOKEN, out.getvalue())
        elif not exit_status.exception.code:
            spawn.assert_called_once()
        else:
            spawn.assert_not_called()
        return exit_status.exception.code or 0, out.getvalue(), browser

    def test_t3_preview_hands_off_one_new_tab_without_opening_a_browser(self):
        code, output, browser = self.invoke("open", "--t3-preview")
        self.assertEqual(code, 0)
        self.assertEqual(len(output.splitlines()), 1)
        self.assertEqual(json.loads(output), preview_target(49152, TOKEN))
        browser.assert_not_called()

    def test_existing_plain_url_modes(self):
        for flags in [(), ("--no-browser",)]:
            with self.subTest(flags=flags):
                code, output, browser = self.invoke("open", *flags)
                self.assertEqual(code, 0)
                self.assertEqual(output.splitlines(), [URL])
                if flags:
                    browser.assert_not_called()
                else:
                    browser.assert_called_once_with(URL)

    def test_preview_and_link_only_are_mutually_exclusive(self):
        code, output, browser = self.invoke("open", "--t3-preview", "--no-browser")
        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        browser.assert_not_called()

    def test_external_reuses_the_same_panel_and_reports_browser_failure(self):
        for accepted in (True, False):
            with self.subTest(accepted=accepted):
                code, _, browser = self.invoke("open-external", payload=LEGACY_PREVIEW, browser_ok=accepted)
                self.assertEqual(code == 0, accepted)
                browser.assert_called_once_with(URL)

    def test_external_rejects_non_panel_links_without_echoing_them(self):
        for url in [URL.replace("127.0.0.1", "example.org"),
                    URL.replace("49152", "65536"), URL.replace("/#", "/other#"),
                    URL.split("#")[0], URL + "?extra"]:
            with self.subTest(url=url):
                code, _, browser = self.invoke("open-external", payload=dict(LEGACY_PREVIEW, url=url))
                self.assertNotEqual(code, 0)
                browser.assert_not_called()


class LaunchIntegration(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        env = {key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "T3_"))}
        env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))
        repo = home / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, env=env, check=True, timeout=5)
        self.cli = PanelCLI(self, PANEL, repo, env)

    def test_A2_cli_preview_roundtrip(self):
        self.cli.assert_preview_roundtrip("--capabilities", "-", "--idle", "30", stdin=json.dumps(CAPS))

    def test_A2_cli_plain_urls(self):
        self.cli.assert_plain("--capabilities", "-", "--idle", "30", stdin=json.dumps(CAPS))

    def test_A2_cli_external_payloads(self):
        self.cli.assert_external_payloads()

    def test_A2_cli_external_refuses_invalid_stdin(self):
        self.cli.assert_refusals()
