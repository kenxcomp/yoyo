"""Cross-stage model selection via the same CLI the skills use."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from settings import Settings, catalog
from test_bridge import NativeFixture, PLUGINS, model, native


class BatchTests(NativeFixture):
    def setUp(self):
        super().setUp()
        self.panel = Path(__file__).with_name("panel.py").resolve()
        self.settings = Settings(self.repo, "coord", "job", models=catalog(json.loads(self.caps.read_text())))
        self.state = self.caps.parent / "state.json"

    def save(self, **roles):
        self.settings.change(dict(action="save", scope="task", roles=roles,
                                  revision=self.settings.state()["revision"]))

    def select(self, roles, key, *extra, fail=False, pins=None):
        cmd = [sys.executable, "-B", str(self.panel), "batch", "--id", key, "--roles", roles,
               "--repo", str(self.repo), "--capabilities", str(self.caps)]
        if not {"--workflow", "--thread", "--task"}.intersection(extra):
            if self.state.is_file():
                cmd += ["--workflow", str(self.state)]
            else:
                cmd += ["--thread", "coord", "--task", "job"]
        if pins:
            path = self.caps.parent / "explicit.json"
            path.write_text(json.dumps(pins))
            cmd += ["--override", str(path)]
        if roles.startswith("CR_"):
            cmd += ["--script", str(PLUGINS / "t3-cr-loop/scripts/t3-cr-state.sh")]
        if roles.startswith("PLAN_") or roles in ("DESIGNERS", "JUDGE"):
            cmd += ["--script", str(PLUGINS / "t3-tri-plan/scripts/t3-tri-plan-state.sh")]
        result = subprocess.run([*cmd, *extra], text=True, capture_output=True, timeout=15)
        if fail:
            self.assertNotEqual(result.returncode, 0)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def launch(self, **pins):
        self.save(HOST=model("a"), BLUE=model("a"), RED=model("b"))
        card = self.select("HOST", "start", pins=pins)["modelConfig"]
        meta = dict(coordinatorThreadId="coord", taskThreadId="child", modelConfig=card)
        self.state.write_text(json.dumps(dict(taskMeta=meta)))

    def models(self, *args, **kwargs):
        return [target["model"] for target in self.select(*args, **kwargs)["targets"]]

    def test_live_workflow_with_pins_and_retries(self):
        self.launch(BLUE=model("d"))
        self.save(HOST=model("b"), BLUE=model("c"), RED=model("a"), RED_LOGIC=model("b"))
        self.assertEqual(self.models("HOST", "stage2"), ["b"])
        first = self.select("BLUE,RED", "pair")
        self.assertEqual([t["model"] for t in first["targets"]], ["d", "a"])
        self.save(HOST=model("c"), BLUE=model("a"), RED=model("b", effort="low"),
                  RED_LOGIC=model("c"), ARBITER=model("d"))
        self.assertEqual(self.select("BLUE,RED", "pair"), first)
        self.assertEqual(self.models("HOST", "stage3"), ["c"])
        self.assertEqual(self.models("BLUE,RED", "repair", "--complex"), ["d", "c"])
        red = self.select("RED", "fixture")["targets"][0]
        self.assertEqual(red["options"], {"effort": "low"})
        self.assertEqual(self.models("ARBITER", "arbitrate"), ["d"])
        self.assertEqual(os.stat(first["receipt"]).st_mode & 0o777, 0o600)
        self.assertIn("另一组", self.select("BLUE", "pair", fail=True))

    def test_explicit_scope_isolated_from_an_inherited_card(self):
        self.launch(BLUE=model("d"))
        other = Settings(self.repo, "coord2", "job2", models=self.settings.models)
        other.change(dict(action="save", scope="task", roles={"BLUE": model("b")},
                          revision=other.state()["revision"]))
        new = ("--thread", "coord2", "--task", "job2")
        same = ("--thread", "coord", "--task", "job")
        for variable in ("T3_MODEL_WORKFLOW", "T3_MODEL_SNAPSHOT"):
            with self.subTest(variable=variable):
                os.environ[variable] = str(self.state)
                result = self.select("BLUE", variable, *new)
                self.assertEqual(result["targets"][0]["model"], "b")
                original = self.select("BLUE", variable, *same)
                self.assertEqual(original["targets"][0]["model"], "d")
                self.assertNotEqual(result["receipt"], original["receipt"])
                del os.environ[variable]
                self.assertEqual(self.select("BLUE", variable, *new), result)

    def test_new_task_in_same_thread_does_not_inherit_pins(self):
        self.launch(BLUE=model("d"))
        os.environ["T3_MODEL_WORKFLOW"] = str(self.state)
        self.save(BLUE=model("a"), HOST=model("a"))
        next_scope = ("--thread", "coord", "--task", "different")
        other = Settings(self.repo, "coord", "different", models=self.settings.models)
        other.change(dict(action="save", scope="task", roles={"HOST": model("b")},
                          revision=other.state()["revision"]))
        card = self.select("HOST", "next", *next_scope)["modelConfig"]
        self.assertEqual(card["HOST"]["model"], "b")
        self.assertEqual(card["_routing"]["task"], "different")
        self.assertEqual(card["_routing"]["pins"], {})
        os.environ.update(T3_MODEL_THREAD="stale", T3_MODEL_TASK="stale")
        self.assertEqual(self.models("BLUE", "resume", "--workflow", str(self.state)), ["d"])

    def test_conflicting_explicit_card_fails_before_dispatch(self):
        self.launch(BLUE=model("d"))
        for flag, value in (("--thread", "coord2"), ("--task", "job2")):
            with self.subTest(flag=flag):
                error = self.select("BLUE", flag[2:], "--workflow", str(self.state), flag, value, fail=True)
                self.assertIn("不匹配", error)
        os.environ["T3_MODEL_WORKFLOW"] = str(self.state)
        self.assertIn("不匹配", self.select("BLUE", "partial", "--thread", "coord2", fail=True))
        self.assertEqual(self.models("BLUE", "partial"), ["d"])

    def test_plan_and_cr_each_refresh_between_rounds(self):
        self.launch(JUDGE=model("a"))
        self.save(DESIGNERS=[model(n) for n in "bcd"], JUDGE=model("c"),
                  PLAN_COUNCIL=[model("a"), model("b")], CR_COUNCIL=[model("c")])
        self.assertEqual(self.models("DESIGNERS", "design"), list("bcd"))
        self.assertEqual(self.models("JUDGE", "judge"), ["a"])
        self.assertEqual(self.models("PLAN_COUNCIL", "plan1"), list("ab"))
        self.assertEqual(self.models("CR_COUNCIL", "cr1"), ["c"])
        self.save(PLAN_REVIEWER=model("d"), CR_REVIEWER=model("b"), CR_COUNCIL=[model("d"), model("a")])
        self.assertEqual(self.models("PLAN_REVIEWER", "plan2"), ["d"])
        self.assertEqual(self.models("CR_REVIEWER", "cr2"), ["b"])
        self.assertEqual(self.models("CR_COUNCIL", "cr1"), ["c"])
        self.assertEqual(self.models("CR_COUNCIL", "cr3"), ["d", "a"])
        self.assertEqual(self.models("CR_COUNCIL", "cr4", "--", "--single", "local/c:high"), ["c"])
        self.save()
        self.assertEqual(self.models("PLAN_REVIEWER", "plan3"), ["a"])
        self.assertEqual(self.models("CR_REVIEWER", "post-rebase"), ["a"])

    def test_concurrent_ui_batch_has_single_receipt(self):
        self.save(UI_A=model("a"), UI_B=model("c"))
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: self.select("UI_A,UI_B", "design"), range(4)))
        self.assertTrue(all(r == results[0] for r in results))
        self.save(UI_A=model("d"), UI_B=model("b"))
        self.assertEqual(self.models("UI_A,UI_B", "design"), ["a", "c"])
        self.assertEqual(self.models("UI_A,UI_B", "new"), ["d", "b"])

    def test_block_unapproved_or_unavailable_targets(self):
        self.project["cr"].write_text(json.dumps(dict(defaultReviewer=native("b", "external"))))
        self.assertIn("external", self.select("CR_REVIEWER", "cr", fail=True))
        self.project["cr"].unlink()
        self.assertEqual(self.models("CR_REVIEWER", "cr"), ["a"])
        caps = json.loads(self.caps.read_text())
        caps["providers"][0]["models"].pop(0)
        self.caps.write_text(json.dumps(caps))
        self.assertIn("不可用", self.select("CR_REVIEWER", "cr", fail=True))

    def test_card_rejects_foreign_project(self):
        self.launch()
        self.repo = self.repo.parent / "other"
        self.repo.mkdir()
        self.assertIn("另一个项目", self.select("HOST", "stage2", fail=True))


if __name__ == "__main__":
    unittest.main()
