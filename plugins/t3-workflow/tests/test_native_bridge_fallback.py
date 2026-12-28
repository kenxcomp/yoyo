"""CLI and installation contracts, and independently usable standalone panels."""
from functools import partial
import io
import json
from pathlib import Path
import re
import select
from shutil import copytree
import subprocess
import sys
import tarfile
from urllib.parse import urlsplit

from kerrigan_support import KerriganFixture
from native_bridge_support import (
    BridgeCase, ROOT, RetryCase, THREAD, inventory, isolated_fixture, sample_catalog, write_json,
)
import test_native_bridge_snapshots


class Installed(BridgeCase):
    def test_commands_and_exit_codes(self):
        initial = self.bridge_command("status", outcome="not_running")
        self.assertFalse(initial["staleRecord"])
        self.bridge_command("stop", outcome="not_running")
        self.bridge_command("register-context", outcome="not_running", code=1, payload={
            "version": 1, "threads": [{"threadId": THREAD, "projectId": None, "checkout": str(self.repo())}],
        })
        for argv in (("unknown",), ("start", "--unrecognized"), ("settle-preview",)):
            with self.subTest(argv=argv):
                result = self.bridge_run(*argv)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertEqual(len(result.stderr.splitlines()), 1)
                self.assertTrue(result.stderr.startswith("t3-native-bridge:"))
        self.start_bridge()
        self.bridge_command("start", outcome="already_running")
        self.bridge_command("status", outcome="running")
        self.bridge_command("stop", outcome="stopped")

    def test_installed_copy_serves_from_a_link(self):
        copy = copytree(ROOT, self.sandbox / "installed-plugin")
        installer = copy / "scripts/install-skills.sh"
        target = self.sandbox / "skills"

        def install(*args, success=True):
            result = subprocess.run(["bash", installer, "--target", target, *args],
                                    env=self.bridge_env, cwd=self.sandbox, timeout=15,
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)

        install()
        self.addCleanup(install, "--uninstall")
        self.cli_path = self.sandbox / "bridge-link"
        self.cli_path.symlink_to(copy / "scripts/t3-native-bridge.py")
        self.start_bridge()
        install("--check")
        self.assertEqual(self.get("health")["data"]["service"]["instanceId"], self.discovery["instanceId"])
        self.bridge_command("stop", outcome="stopped")
        resource = copy / "scripts/t3-native-bridge.py"
        resource.unlink()
        install("--check", success=False)


class Retained(RetryCase):
    def test_panels_work_without_the_bridge(self):
        plugin = copytree(ROOT, self.sandbox / "plugin-without-bridge")
        self.cli_path = plugin / "scripts/t3-native-bridge.py"
        self.cli_path.unlink()
        before = inventory(self.home)
        probe = (
            "import json, sys; from retry.panel import RetryPanelApp; from retry.store import RetryStore; "
            "print(json.dumps(RetryPanelApp(RetryStore(sys.argv[1], sys.argv[2]), {}).state()))"
        )
        result = subprocess.run([sys.executable, "-B", "-c", probe, self.checkout, THREAD], cwd=plugin,
                                env=self.bridge_env, capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads(result.stdout)
        self.assertEqual(state["threadId"], THREAD)
        self.assertEqual(state["snapshots"], [])
        self.assertEqual(state["sessions"], [])
        self.assertEqual(inventory(self.home), before)
        self.assertFalse(self.runtime_directory.exists())

        audit_type = test_native_bridge_snapshots.Audit
        with isolated_fixture(audit_type) as audit:
            sid = audit.enable()
            audit.decision(sid)
            audit.panel_command = lambda *args, repo=None: [
                sys.executable, "-B", plugin / "scripts/t3-autonomous-panel.py", "serve",
                "--repo", repo or audit.repo, *args,
            ]
            with audit.serve("--session", sid) as url:
                state = audit.api(url)
                self.assertEqual(state["session"]["sessionId"], sid)
                self.assertTrue(state["categories"])
            self.assertFalse(audit.runtime_directory.exists())

        caps = self.sandbox / "catalog.json"
        write_json(caps, sample_catalog(self.candidates))
        with subprocess.Popen(
                [sys.executable, "-B", plugin / "model-settings/panel.py", "serve",
                 "--repo", self.checkout, "--thread", THREAD, "--scope", "thread", "--capabilities", caps],
                env=self.bridge_env, cwd=self.sandbox, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True) as process:
            try:
                ready, _, _ = select.select([process.stdout], [], [], 45)
                self.assertTrue(ready, "The standalone model settings panel must announce its URL")
                url = urlsplit(process.stdout.readline().strip())
                self.assertEqual(url.hostname, "127.0.0.1")
                self.assertTrue(url.fragment)
                reply = audit_type.request(self, url)
                self.assertEqual(reply[0], 200)
                self.assertEqual(json.loads(reply[1])["thread"], THREAD)
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()

        with isolated_fixture(KerriganFixture) as hub:
            hub.invoke = partial(hub.invoke, cli=plugin / "scripts/t3-kerrigan.py")
            hub.start()
            publication = hub.publish()
            self.assertIn(publication["label"], hub.displayed(publication["label"]))

    def test_panel_and_cli_cleanup_output_is_unchanged(self):
        baseline = "6a94feb6af9d763e5803222cacce1aae8d15da8d"
        archive = subprocess.check_output(
            ["git", "-C", ROOT.parents[1], "archive", baseline, "plugins/t3-workflow"], timeout=45, env=self.bridge_env,
        )
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            bundle.extractall(self.sandbox / "baseline")
        older = self.sandbox / "baseline/plugins/t3-workflow"
        for retained in (False, True):
            for entry in ("panel", "cli"):
                with self.subTest(retained=retained, entry=entry):
                    before = self.cleanup_output(older, entry, retained)
                    current = self.cleanup_output(ROOT, entry, retained)
                    self.assertEqual(current, before)
                    self.assertEqual(current[0], 0)
                    self.assertEqual(current[1]["retainedWorktrees"], ["c2"] if retained else [])
                    self.assertEqual(current[1]["cleanedWorktrees"], ["c1"] if retained else ["c1", "c2"])

    def cleanup_output(self, plugin, entry, retained):
        with isolated_fixture(RetryCase) as fixture:
            _, session = fixture.retry_fixture(resolved=True)
            if retained:
                nested = Path(session["candidates"][1]["worktreePath"]) / "nested"
                nested.mkdir()
                fixture.git(nested, "init")
                (nested / "untracked").write_text("An independent checkout\n")
            env = {**fixture.bridge_env, "PYTHONPATH": str(plugin)}
            args = [str(fixture.checkout), THREAD, session["id"]]
            if entry == "panel":
                code = """
import json, sys
from retry.panel import RetryPanelApp
from retry.store import RetryStore
repo, thread, session = sys.argv[1:]
panel = RetryPanelApp(RetryStore(repo, thread), {})
print(json.dumps(panel.handle_action({"action": "cleanupWorktrees", "sessionId": session})))
"""
                argv = [sys.executable, "-B", "-c", code, *args]
            else:
                argv = [sys.executable, "-B", plugin / "scripts/t3-retry.py", "cleanup-worktrees",
                        "--repo", args[0], "--thread", args[1], "--session-id", args[2]]
            result = subprocess.run(argv, env=env, cwd=plugin, capture_output=True, text=True, timeout=45)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            record = output["cleaned"] if entry == "panel" else output
            if entry == "panel":
                self.assertEqual(set(output), {"cleaned", "state"})
            owner = record["session"]
            substitutions = {
                str(fixture.sandbox): "<fixture>",
                session["id"]: "<session>",
                session["snapshotId"]: "<snapshot>",
                session["preAdoptRef"]: "<backup-ref>",
            }

            def normalize(value, key=""):
                if isinstance(value, dict):
                    return {name: normalize(item, name) for name, item in value.items()}
                if isinstance(value, list):
                    return [normalize(item) for item in value]
                if value is not None and key.endswith("At"):
                    return "<time>"
                if isinstance(value, str):
                    for original, stable in substitutions.items():
                        if original:
                            value = value.replace(original, stable)
                    return re.sub(r"(?<![0-9a-f])(?:[0-9a-f]{64}|[0-9a-f]{40})(?![0-9a-f])", "<object>", value)
                return value

            return result.returncode, {
                "completeOutput": normalize(output), "stderr": normalize(result.stderr),
                "keys": sorted(record), "cleanedWorktrees": record["cleanedWorktrees"],
                "retainedWorktrees": record["retainedWorktrees"], "status": owner["status"],
                "outcome": owner["outcome"], "winnerId": owner["winnerId"],
                "candidates": [(row["id"], row["status"], bool(row["worktreePath"]))
                               for row in owner["candidates"]],
            }
