"""Isolated end-to-end config-show tests against both shipped engines."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import bridge

sys.path.append(str(Path(__file__).resolve().parents[1] / "tests"))
from home_isolation import isolate_home


PLUGINS = Path(__file__).resolve().parents[2]
NAMES = {"plan": "t3-tri-plan", "cr": "t3-cr-loop"}


def model(name, provider="local", effort="high"):
    return dict(provider=provider, model=name, effort=effort, effortKey="effort" if effort else "")


def native(name, provider="local"):
    return dict(providerInstanceId=provider, model=name, effort="high", effortKey="effort")


def group(*names):
    return dict(effortMode="per-model", members=[native(n) for n in names])


class NativeFixture(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.repo = root / "隔离 repo"
        self.repo.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("T3_", "GIT_"))}
        env.update(HOME=str(root), PYTHONDONTWRITEBYTECODE="1")
        mocked = patch.dict(os.environ, env, clear=True)
        mocked.start()
        self.addCleanup(mocked.stop)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.user = {}
        self.project = {}
        for kind, plugin in NAMES.items():
            path = root / ".config" / plugin / "config.json"
            path.parent.mkdir(parents=True)
            config = dict(version=1, authorizedProviders=["local"], defaultReviewer=native("a"))
            if kind == "plan":
                config.update(designers=group("a", "b", "c"), reviewCouncil=group("b", "c"))
            else:
                config.update(council=dict(effortMode="per-model", reviewers=[native("b"), native("c")]))
            path.write_text(json.dumps(config))
            self.user[kind] = path
            self.project[kind] = self.repo / f".{plugin}.json"
        self.caps = root / "catalog.json"
        option = dict(id="effort", default="low", values=["high", "low"])
        models = [dict(id=n, options=[option]) for n in "abcd"] + [dict(id="plain")]
        providers = [dict(providerInstanceId=p, canRunChildTask=True, models=models)
                     for p in ["local", "external"]]
        self.caps.write_text(json.dumps(dict(providers=providers)))


class BridgeTests(NativeFixture):
    def resolve(self, kind, roles, *extra, expected=0):
        name = NAMES[kind]
        script = PLUGINS / name / "scripts" / f"{name.replace('-loop', '')}-state.sh"
        paths = [*self.project.values(), *self.user.values()]

        def snapshot():
            return {p: p.read_bytes() for p in paths if p.exists()}

        before = snapshot()
        result = bridge.resolve(kind, script, self.repo, roles, ["--capabilities", str(self.caps), *extra])
        self.assertEqual(before, snapshot())
        self.assertEqual(result.returncode, expected, result.stdout)
        return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)

    def test_panel_cli_scopes_and_legacy_card(self):
        from settings import Settings, catalog
        settings = Settings(self.repo, "coord", "task", models=catalog(json.loads(self.caps.read_text())))
        for scope, target in (("global", "a"), ("project", "b"), ("thread", "c"), ("task", "d")):
            settings.change(dict(action="save", revision=settings.state()["revision"], scope=scope,
                                 roles={"CR_REVIEWER": model(target)}))
        panel = Path(__file__).with_name("panel.py").resolve()
        script = PLUGINS / "t3-cr-loop/scripts/t3-cr-state.sh"
        cmd = [sys.executable, "-B", str(panel), "config-show", "--kind", "cr", "--script",
               str(script), "--repo", str(self.repo), "--", "--capabilities", str(self.caps)]
        def resolved(*extra):
            output = subprocess.check_output([*cmd, *extra], cwd=self.repo, text=True)
            return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)["DEFAULT_MODEL"]

        self.assertEqual(resolved(), "b")
        os.environ["T3_MODEL_THREAD"] = "coord"
        self.assertEqual(resolved(), "c")
        os.environ["T3_MODEL_TASK"] = "task"
        self.assertEqual(resolved(), "d")
        snapshot = self.caps.parent / "state.json"
        snapshot.write_text(json.dumps(dict(taskMeta=dict(modelConfig={"CR_REVIEWER": model("a")}))))
        os.environ["T3_MODEL_SNAPSHOT"] = str(snapshot)
        # A pre-panel role map has no provenance. Never pin derived defaults.
        self.assertEqual(resolved(), "d")
        self.assertEqual(resolved("--single", "local/b:low"), "b")

    def test_user_setup_still_required(self):
        for kind in NAMES:
            self.user[kind].unlink()
            out = self.resolve(kind, {"JUDGE": model("d"), "CR_REVIEWER": model("d")})
            self.assertEqual(out["CONFIGURED"], "0")

    def test_all_plan_slots_and_review_fallback(self):
        roles = {"PLAN_COUNCIL": [model("d")], "PLAN_REVIEWER": model("plain", effort=""),
                 "DESIGNERS": [model(n) for n in "bcd"]}
        first = self.resolve("plan", roles)
        self.assertEqual(first["DEFAULT_REVIEWER_OPTIONS"], "{}")
        self.assertEqual(first["JUDGE_MODEL"], "a")
        roles["JUDGE"] = model("d")
        out = self.resolve("plan", roles)
        self.assertEqual(out["DESIGNER_1_MODEL"], "b")
        self.assertEqual(out["COUNCIL_1_MODEL"], "d")
        self.assertEqual(out["JUDGE_MODEL"], "d")
        self.assertEqual(json.loads(out["EFFECTIVE_JSON"])["judge"]["model"], "d")
        explicit = self.resolve("plan", roles, "--single", "local/a:low", "--override-judge", "local/c")
        self.assertEqual(explicit["COUNCIL_1_MODEL"], "a")
        self.assertEqual(explicit["JUDGE_MODEL"], "c")
        self.assertEqual(explicit["DESIGNER_1_MODEL"], "b")

    def test_cr_explicit_overrides_and_conflict(self):
        roles = {"CR_COUNCIL": [model("b"), model("a")], "CR_REVIEWER": model("d")}
        first = self.resolve("cr", roles, "--override-effort", "low")
        self.assertEqual(first["DEFAULT_EFFORT"], "low")
        self.assertEqual(first["DEFAULT_MODEL"], "d")
        self.assertIn("local|a|effort|high", first["COUNCIL_SLOT_2"])
        second = self.resolve("cr", roles, "--single", "local/plain")
        self.assertEqual(second["DEFAULT_OPTIONS_JSON"], "{}")
        self.assertEqual(second["COUNCIL_COUNT"], "1")
        error = self.resolve("cr", roles, "--single", "local/a", "--override-council", "local/b", expected=3)
        self.assertIn("conflicts", error["CONFIG_ERROR"])

    def test_project_authorization_and_no_effort_reviewer(self):
        for kind, role in [("cr", "CR_REVIEWER"), ("plan", "PLAN_REVIEWER")]:
            project = dict(version=1, defaultReviewer=native("b", "external"), knobs=dict(roundCap=4))
            if kind == "cr":
                project.update(council=dict(effortMode="per-model", reviewers=[native("c", "external")]))
            self.project[kind].write_text(json.dumps(project))
            roles = {role: model("plain", effort="")}
            out = self.resolve(kind, roles)
            self.assertEqual(out["NEEDS_PROVIDER_AUTH"], "1")
            self.assertEqual(out["UNAUTHORIZED_PROVIDERS"], "external")
            self.assertEqual(out["DEFAULT_MODEL" if kind == "cr" else "DEFAULT_REVIEWER_MODEL"], "plain")
            self.assertEqual(out["KNOB_roundCap" if kind == "cr" else "KNOB_ROUND_CAP"], "4")
            if kind == "plan":
                self.assertEqual(out["JUDGE_PROVIDER"], "external")
            self.assertEqual(Path(out["PROJECT_CONFIG"]), self.project[kind].resolve())
            ignored = self.resolve(kind, roles, "--ignore-project-config")
            self.assertEqual(ignored["NEEDS_PROVIDER_AUTH"], "0")
            self.assertEqual(ignored["PROJECT_CONFIG_IGNORED"], "1")

    def test_subdirectory_and_persisted_ignore(self):
        work = self.repo / "subdir"
        work.mkdir()
        os.environ.update(GIT_DIR="/invalid", GIT_WORK_TREE="/invalid")
        self.assertEqual(bridge.repo_root(work), self.repo.resolve())
        plan = PLUGINS / "t3-tri-plan/scripts/t3-tri-plan-state.sh"
        cr = PLUGINS / "t3-cr-loop/scripts/t3-cr-state.sh"
        for path in self.project.values():
            path.write_text(json.dumps(dict(defaultReviewer=native("b"))))
        for kind, script, key in [("plan", plan, "T3_TRI_PLAN_IGNORE_PROJECT_CONFIG"),
                                  ("cr", cr, "T3_CR_IGNORE_PROJECT_CONFIG")]:
            self.assertFalse(bridge.project_ignored(kind, script, work, []))
            os.environ[key] = "1"
            self.assertTrue(bridge.project_ignored(kind, script, work, []))
            self.assertFalse(bridge.project_ignored(kind, script, work, ["--use-project-config"]))
            del os.environ[key]
        planning = work / "research/plans"
        planning.mkdir(parents=True)
        (planning / "planning-state.json").write_text('{"ignore_project_config":true}')
        self.assertTrue(bridge.project_ignored("plan", plan, work, ["--task", str(work)]))
        branch = (self.repo / ".git/HEAD").read_text().strip().split("/")[-1]
        cr_state = self.repo / ".git/t3-cr-loop" / branch
        cr_state.mkdir(parents=True)
        (cr_state / "state").write_text(f"branch={branch}\nignore_project_config=1\n")
        self.assertTrue(bridge.project_ignored("cr", cr, work, []))

    def test_cli_project_beats_global_unless_ignored(self):
        from settings import Settings, catalog
        settings = Settings(self.repo, models=catalog(json.loads(self.caps.read_text())))
        settings.change(dict(action="save", revision=settings.state()["revision"], scope="global",
                             roles={"CR_REVIEWER": model("d"), "PLAN_REVIEWER": model("d")}))
        panel = Path(__file__).with_name("panel.py").resolve()
        sub = self.repo / "subdir"
        sub.mkdir()
        for kind, plugin in NAMES.items():
            self.project[kind].write_text(json.dumps(dict(defaultReviewer=native("b"))))
            script = PLUGINS / plugin / "scripts" / f"{plugin.replace('-loop', '')}-state.sh"
            cmd = [sys.executable, "-B", str(panel), "config-show", "--kind", kind, "--script",
                   str(script), "--repo", str(sub), "--", "--capabilities", str(self.caps)]
            key = "DEFAULT_MODEL" if kind == "cr" else "DEFAULT_REVIEWER_MODEL"
            enabled = subprocess.check_output(cmd, text=True)
            self.assertIn(f"{key}=b\n", enabled)
            os.environ["T3_TRI_PLAN_IGNORE_PROJECT_CONFIG" if kind == "plan"
                       else "T3_CR_IGNORE_PROJECT_CONFIG"] = "1"
            ignored = subprocess.check_output(cmd, text=True)
            self.assertIn(f"{key}=d\n", ignored)
            restored = subprocess.check_output(cmd + ["--use-project-config"], text=True)
            self.assertIn(f"{key}=b\n", restored)

    def test_native_validation_and_repair(self):
        for kind, role in [("cr", "CR_REVIEWER"), ("plan", "PLAN_REVIEWER")]:
            self.project[kind].write_text(json.dumps(dict(defaultReviewer=native("retired"))))
            self.resolve(kind, {}, expected=3)
            self.resolve(kind, {role: model("removed"), "JUDGE": model("b")}, expected=3)
            self.resolve(kind, {role: model("a"), "JUDGE": model("b")})
            self.project[kind].write_text('{"authorizedProviders":["external"]}')
            self.resolve(kind, {role: model("a")}, expected=3)
            self.project[kind].write_text('{"version":1,"version":1}')
            self.resolve(kind, {role: model("a")}, expected=3)


if __name__ == "__main__":
    unittest.main()
