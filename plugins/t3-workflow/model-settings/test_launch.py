"""Run the panel CLI with a simulated server pipe and system browser."""
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


PANEL = Path(__file__).with_name("panel.py")
CAPS = {"providers": [{"providerInstanceId": "codex", "canRunChildTask": True,
                       "models": [{"id": "one"}]}]}
TOKEN = "x" * 41 + "-_"
URL = "http://127.0.0.1:49152/#" + TOKEN
PREVIEW = {"url": URL, "open": True, "reuseExistingTab": False}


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
        self.assertEqual(json.loads(output), PREVIEW)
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
                code, _, browser = self.invoke("open-external", payload=PREVIEW, browser_ok=accepted)
                self.assertEqual(code == 0, accepted)
                browser.assert_called_once_with(URL)

    def test_external_rejects_non_panel_links_without_echoing_them(self):
        for url in [URL.replace("127.0.0.1", "localhost"), URL.replace("127.0.0.1", "example.org"),
                    URL.replace("49152", "65536"), URL.replace("/#", "/other#"),
                    URL.split("#")[0], URL + "?extra"]:
            with self.subTest(url=url):
                code, _, browser = self.invoke("open-external", payload=dict(PREVIEW, url=url))
                self.assertNotEqual(code, 0)
                browser.assert_not_called()
