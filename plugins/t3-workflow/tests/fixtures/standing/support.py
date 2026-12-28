"""Real entry points and isolated repositories for the standing integration cases."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
# A suite script starts these cases with only this directory on the path.
sys.path.append(str(ROOT / "tests"))

from home_isolation import isolate_home

SCRIPTS = ROOT / "scripts"
CATEGORY = "product-fork"
FIXTURE = Path(__file__).parent
HOSTILE = '</textarea><script>example()</script> `example`\n\u202e example'
BASELINE = "cede359d4ebe88acd250165ff18cd40cc242668e"


def fields(result):
    return dict(line.split("=", 1) for line in result.stdout.decode().splitlines() if "=" in line)


def tree(path):
    data = {}
    for child in sorted(path.rglob("*")):
        key = str(child.relative_to(path))
        if child.is_symlink():
            data[key] = ("symlink", os.readlink(child))
        elif child.is_file():
            data[key] = ("file", child.stat().st_mode & 0o777, child.read_bytes())
        elif child.is_dir():
            data[key] = ("directory", child.stat().st_mode & 0o777)
    return data


def rule(rule_id="0123456789abcdef", revision=1):
    return dict(ruleId="SR-" + rule_id, revision=revision,
                createdAt="2026-01-02T03:04:05Z", updatedAt="2026-01-02T03:04:05Z",
                origin=dict(via="panel", sessionId="auto-example-0001"))


def dossier(category=CATEGORY, action=None):
    return dict(schemaVersion=1, category=category, threadId="fixture-thread",
                threadLink="", summary="Choose an export format.",
                availableOptions=[dict(label="CSV", action=action or
                                       dict(kind="choice", outcome="Export CSV."))],
                recommendedChoice="CSV", rationale="The importer reads CSV.",
                evidence={"consumer": "importer"}, effects=[])


class Sandbox(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        temp = tempfile.TemporaryDirectory(prefix="t3-standing-red-")
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.base = self.tmp / "state"
        home = self.tmp / "home"
        home.mkdir()
        self.env = {key: val for key, val in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                        GIT_CONFIG_NOSYSTEM="1", PYTHONDONTWRITEBYTECODE="1",
                        T3_AUTONOMOUS_STATE_DIR=str(self.base))
        self.repo = self.new_repo("出口 repository")
        self.project_key = fields(self.good(self.auto("path")))["PROJECT_KEY"]
        self.project = self.base / self.project_key
        self.rules_file = self.base / "standing" / "rules.json"

    def run_command(self, *args, cwd=None, env=None):
        return subprocess.run(args, cwd=cwd or self.repo, env=env or self.env,
                              capture_output=True, timeout=15)

    def good(self, result):
        self.assertEqual(result.returncode, 0, result.stderr.decode() or result.stdout.decode())
        return result

    def auto(self, *args, **kwargs):
        return self.run_command("bash", str(SCRIPTS / "t3-autonomous-state.sh"), *args, **kwargs)

    def cli(self, *args, **kwargs):
        return self.run_command("python3", "-B", str(SCRIPTS / "t3-standing.py"), *args, **kwargs)

    def new_repo(self, name):
        root = self.tmp / name
        root.mkdir()
        for args in (("init", "-q", "-b", "main"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@example.invalid"),
                     ("commit", "-qm", "base", "--allow-empty")):
            self.good(self.run_command("git", *args, cwd=root))
        return root

    def enable(self, *args):
        return fields(self.good(self.auto("enable", "--target-branch", "main", *args)))["SESSION_ID"]

    def decision(self, sid, key="initial", category=CATEGORY, extra=()):
        body = dict(category=category, threadId="fixture-thread",
                    threadLink="https://example.invalid/evidence", summary=HOSTILE,
                    availableOptions=[HOSTILE, "JSON"], recommendedChoice=HOSTILE,
                    rationale=HOSTILE, evidence={"fixture": HOSTILE}, dedupeKey=key)
        return self.good(self.auto("record-decision", "--session", sid, *extra,
                                   "--json", json.dumps(body)))

    def install_rules(self, project=None, global_rules=None, version=1):
        for directory in (self.base, self.rules_file.parent):
            directory.mkdir(mode=0o700, exist_ok=True)
        self.rules_file.write_text(json.dumps({
            "schemaVersion": version, "global": global_rules or {},
            "projects": {self.project_key: project} if project else {},
        }))
        self.rules_file.chmod(0o600)

    def authorize(self, body=None, key="export", extra=(), **kwargs):
        if not isinstance(body, str):
            body = json.dumps(body or dossier())
        return self.auto("record-standing-decision", "--json", body, "--dedupe-key", key,
                         *extra, **kwargs)

    def group(self, target="main"):
        reply = self.good(self.run_command("python3", "-B", str(SCRIPTS / "t3-flow.py"),
                                          "group", "bootstrap", "--target", target,
                                          "--lead", "fixture-lead", "--project", "fixture"))
        group = json.loads(reply.stdout)
        return ("--group", group["groupId"], "--target-ref", "refs/heads/" + target,
                "--coordinator", group["groupScopeId"])

    def read_json(self, result):
        return json.loads(self.good(result).stdout)
