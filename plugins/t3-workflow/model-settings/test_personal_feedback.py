"""Verify end-to-end feedback loop: retry/UI comparisons -> Settings.state().personal -> per-role apply + Scope Undo."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "model-settings"))
sys.path.append(str(ROOT / "tests"))

from home_isolation import isolate_home
from observability.quality import record_quality
from settings import WORKFLOW, Settings, SettingsError, catalog


CAPS = {
    "inheritedProviderInstanceId": "antigravity",
    "providers": [
        {
            "providerInstanceId": "antigravity",
            "canRunChildTask": True,
            "canRunCrossProviderChildTask": True,
            "models": [{"id": "gemini-4-neon", "access": "subscribed",
                        "options": [{"id": "thought_level", "values": ["medium", "high"], "default": "high"}]}],
        },
        {
            "providerInstanceId": "claudeAgent",
            "canRunChildTask": True,
            "canRunCrossProviderChildTask": True,
            "models": [{"id": "claude-opus-5-5", "access": "subscribed",
                        "options": [{"id": "effort", "values": ["high", "xhigh"], "default": "high"}]}],
        },
        {
            "providerInstanceId": "codex",
            "canRunChildTask": True,
            "canRunCrossProviderChildTask": True,
            "models": [{"id": "gpt-6.2-sol", "access": "subscribed",
                        "options": [{"id": "reasoningEffort", "values": ["high", "xhigh"], "default": "high"}]}],
        },
    ],
}


class PersonalFeedback(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), T3_WORKFLOW_METRICS="1")
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.home / "proj"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=self.repo, check=True)
        (self.repo / "a.txt").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.txt"], cwd=self.repo, check=True)
        subprocess.run(
            ["git", "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "init"],
            cwd=self.repo, check=True,
        )

    def test_comparisons_feed_model_settings_preserve_follow_and_support_undo(self):
        settings = Settings(self.repo, scope="project", models=catalog(CAPS))
        pkey = settings.keys["project"]
        for i in range(3):
            self.assertTrue(record_quality(
                project=pkey, coordinator="c", task=f"retry-{i}",
                event=dict(
                    v=1, event_id=f"retry-{i}", kind="comparison", source="retry_fork",
                    role="HOST", problem="debugging", reason="buggy_code",
                    origin=dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                    candidates=[
                        dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                        dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                    ],
                    winner=dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                    outcome="selected",
                ),
            ))

        # Seed a followed recommendation profile for BLUE in project scope to verify action='personal' preserves it (C4).
        data = settings.load()
        blue_val = dict(provider="claudeAgent", model="claude-opus-5-5", effort="high", effortKey="effort")
        host_old = dict(provider="antigravity", model="gemini-4-neon", effort="high", effortKey="thought_level")
        import profiles
        data["projects"][pkey] = dict(BLUE=blue_val, HOST=host_old)
        data["profiles"] = {
            pkey: dict(
                mode="best", problem="routine", follow=True,
                roles=["BLUE", "HOST"], tracking=["BLUE", "HOST"],
                history={"BLUE": "v1", "HOST": "v1"},
                routes={"BLUE": profiles.routes(blue_val, settings.models),
                        "HOST": profiles.routes(host_old, settings.models)},
            )
        }
        settings.path.parent.mkdir(parents=True, exist_ok=True)
        settings.write(data)

        state = settings.state()
        proj_personal = state["personal"]["project"]
        self.assertEqual(proj_personal["totalComparisons"], 3)
        self.assertEqual(proj_personal["roles"]["HOST"]["status"], "ready")
        host_pick = proj_personal["roles"]["HOST"]["selection"]
        self.assertEqual((host_pick["provider"], host_pick["model"], host_pick["effort"]),
                         ("codex", "gpt-6.2-sol", "xhigh"))

        # Apply ONLY HOST via action='personal' -> BLUE keeps following, HOST becomes personal, Undo works!
        saved = settings.change(dict(action="personal", scope="project", revision=state["revision"],
                                     roles={"HOST": host_pick}))
        self.assertEqual(saved["layers"]["project"]["HOST"]["model"], "gpt-6.2-sol")
        self.assertEqual(saved["layers"]["project"]["BLUE"]["model"], "claude-opus-5-5")
        self.assertTrue(saved["profiles"]["project"]["follow"])
        self.assertEqual(saved["profiles"]["project"]["tracking"], ["BLUE"])
        self.assertEqual(saved["profiles"]["project"]["roles"], ["BLUE"])
        self.assertIn("project", saved["rollback"])

        # Undo restores previous HOST & BLUE choices cleanly.
        undone = settings.change(dict(action="rollback", scope="project", revision=saved["revision"]))
        self.assertEqual(undone["layers"]["project"]["HOST"]["model"], "gemini-4-neon")
        self.assertEqual(undone["layers"]["project"]["BLUE"]["model"], "claude-opus-5-5")

    def test_personal_apply_blocks_unauthorized_native_plugin_role(self):
        # Configure t3-cr-loop to authorize ONLY codex, NOT claudeAgent (C10).
        cr_cfg = self.home / ".config/t3-cr-loop/config.json"
        cr_cfg.parent.mkdir(parents=True, exist_ok=True)
        cr_cfg.write_text(json.dumps({"authorizedProviders": ["codex"]}), encoding="utf-8")

        settings = Settings(self.repo, scope="project", models=catalog(CAPS))
        state = settings.state()
        with self.assertRaises(SettingsError):
            settings.change(dict(
                action="personal", scope="project", revision=state["revision"],
                roles={"CR_REVIEWER": dict(provider="claudeAgent", model="claude-opus-5-5",
                                           effort="high", effortKey="effort")},
            ))

    def test_personal_apply_preserves_raw_layer_against_display_resolve_and_guards_ui_diversity(self):
        # 1) Single UI winner (Opus) colliding with default UI_B (Opus) must NOT collapse UI_A & UI_B (C9).
        settings = Settings(self.repo, scope="project", models=catalog(CAPS))
        pkey = settings.keys["project"]
        for i in range(3):
            self.assertTrue(record_quality(
                project=pkey, coordinator="c", task=f"solo-{i}",
                event=dict(
                    v=1, event_id=f"solo-{i}", kind="comparison", source="ui_gate",
                    role="UI", problem="ui", reason="exploratory_ab",
                    candidates=[
                        dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                        dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                    ],
                    winner=dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                    outcome="selected",
                ),
            ))
        state = settings.state()
        # Default UI_B is Opus, so panel state must withhold colliding UI_A selection and leave UI_B None.
        self.assertIsNone(state["personal"]["project"]["roles"]["UI_A"]["selection"])
        self.assertIsNone(state["personal"]["project"]["roles"]["UI_B"]["selection"])
        # Server-side action='personal' also blocks setting UI_A to match effective UI_B.
        with self.assertRaises(SettingsError):
            settings.change(dict(
                action="personal", scope="project", revision=state["revision"],
                roles={"UI_A": dict(provider="claudeAgent", model="claude-opus-5-5", effort="high", effortKey="effort")},
            ))

        # 2) action='personal' for HOST while followed BLUE has newer live evidence keeps stored BLUE consistent with orig_profile (C4).
        import profiles
        data = settings.load()
        pkey = settings.keys["project"]
        blue_v1 = dict(provider="claudeAgent", model="claude-opus-5-5", effort="high", effortKey="effort")
        blue_v2 = dict(provider="codex", model="gpt-6.2-sol", effort="xhigh", effortKey="reasoningEffort")
        host_old = dict(provider="antigravity", model="gemini-4-neon", effort="high", effortKey="thought_level")
        data["projects"][pkey] = dict(BLUE=blue_v1, HOST=host_old)
        data["profiles"] = {
            pkey: dict(
                mode="best", problem="routine", follow=True,
                roles=["BLUE"], tracking=["BLUE"],
                history={"BLUE": "v1"},
                routes={"BLUE": profiles.routes(blue_v1, settings.models)},
            )
        }
        settings.path.parent.mkdir(parents=True, exist_ok=True)
        settings.write(data)
        fake_v2 = dict(status="ok", version="v2", problem="routine", roles={"BLUE": {"best": {"selection": blue_v2}}})
        with patch.object(profiles, "ranking", return_value=fake_v2):
            cur_state = settings.state()
            saved = settings.change(dict(
                action="personal", scope="project", revision=cur_state["revision"],
                roles={"HOST": blue_v2},
            ))
        # Persisted BLUE on disk MUST remain blue_v1 matching orig_profile history='v1' and routes(blue_v1)!
        persisted = settings.load()
        self.assertEqual(persisted["projects"][pkey]["BLUE"], blue_v1)
        self.assertEqual(persisted["profiles"][pkey]["history"]["BLUE"], "v1")
        self.assertEqual(persisted["profiles"][pkey]["routes"]["BLUE"], profiles.routes(blue_v1, settings.models))
        self.assertEqual(persisted["projects"][pkey]["HOST"], blue_v2)

        # 3) Active followed recommendation on UI_B (stored=Sol, live v2=Opus) MUST be seen by UI diversity guard (C9).
        data = settings.load()
        ui_b_v1 = dict(provider="codex", model="gpt-6.2-sol", effort="xhigh", effortKey="reasoningEffort")
        ui_b_v2 = dict(provider="claudeAgent", model="claude-opus-5-5", effort="high", effortKey="effort")
        data["projects"][pkey]["UI_B"] = ui_b_v1
        data["profiles"][pkey] = dict(
            mode="best", problem="ui", follow=True,
            roles=["UI_B"], tracking=["UI_B"],
            history={"UI_B": "v1"},
            routes={"UI_B": profiles.routes(ui_b_v1, settings.models)},
        )
        settings.path.parent.mkdir(parents=True, exist_ok=True)
        settings.write(data)
        fake_ui_v2 = dict(status="ok", version="v2", problem="ui", roles={"UI_B": {"best": {"selection": ui_b_v2}}})
        with patch.object(profiles, "ranking", return_value=fake_ui_v2):
            live_state = settings.state()
            self.assertIsNone(live_state["personal"]["project"]["roles"]["UI_A"]["selection"])
            with self.assertRaises(SettingsError):
                settings.change(dict(
                    action="personal", scope="project", revision=live_state["revision"],
                    roles={"UI_A": ui_b_v2},
                ))
            # 4) Applying global UI_A=Opus MUST also be blocked when active project's followed UI_B resolves to Opus (C9),
            # keeping next UI Gate batch dispatch strictly dual-model!
            data = settings.load()
            data["global"]["UI_B"] = ui_b_v1  # global UI_B is Sol, while project followed UI_B resolves to Opus
            settings.path.parent.mkdir(parents=True, exist_ok=True)
            settings.write(data)
            glob_state = settings.state()
            self.assertIsNone(glob_state["personal"]["global"]["roles"]["UI_A"]["selection"])
            self.assertTrue(glob_state["personal"]["global"]["roles"]["UI_A"].get("diversityBlocked"))
            with self.assertRaises(SettingsError):
                settings.change(dict(
                    action="personal", scope="global", revision=glob_state["revision"],
                    roles={"UI_A": ui_b_v2},
                ))
            selected = WORKFLOW.copy()
            selected.update(settings.overrides(True, kind="workflow", wanted={"UI_A", "UI_B"}))
            ui_models = {(selected[r]["provider"], selected[r]["model"]) for r in ("UI_A", "UI_B")}
            self.assertEqual(len(ui_models), 2)

    def test_pr1_cr_regressions_global_profile_dual_slot_rollback_batches_and_single_scan(self):
        import argparse
        import batches
        import profiles
        from observability import comparisons as comp_mod

        settings = Settings(self.repo, thread="th-1", task="tk-1", scope="thread", models=catalog(CAPS))
        pkey = settings.keys["project"]
        neon = dict(provider="antigravity", model="gemini-4-neon", effort="high", effortKey="thought_level")
        opus = dict(provider="claudeAgent", model="claude-opus-5-5", effort="high", effortKey="effort")
        sol = dict(provider="codex", model="gpt-6.2-sol", effort="xhigh", effortKey="reasoningEffort")

        # Seed 2 winning UI models (Opus 2 wins, Neon 1 win -> UI_A=Opus, UI_B=Neon) and HOST=Sol (3 wins).
        for i in range(3):
            self.assertTrue(record_quality(
                project=pkey, coordinator="c", task=f"dual-ui-{i}",
                event=dict(
                    v=1, event_id=f"dual-ui-{i}", kind="comparison", source="ui_gate",
                    role="UI", problem="ui", reason="exploratory_ab",
                    candidates=[
                        dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                        dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                    ],
                    winner=(dict(provider="claudeAgent", model="claude-opus-5-5", effort="high") if i < 2
                            else dict(provider="antigravity", model="gemini-4-neon", effort="high")),
                    outcome="selected",
                ),
            ))
            self.assertTrue(record_quality(
                project=pkey, coordinator="c", task=f"host-win-{i}",
                event=dict(
                    v=1, event_id=f"host-win-{i}", kind="comparison", source="retry_fork",
                    role="HOST", problem="debugging", reason="buggy_code",
                    candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="xhigh")],
                    winner=dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                    outcome="selected",
                ),
            ))

        # 1) C1: global-scope followed profile tracking UI_A (v1=Neon, live v2=Sol) while global UI_B=Opus.
        # Applying global personal UI_A=Opus MUST prune global profile before checking -> blocked!
        data = settings.load()
        data["global"]["UI_A"] = neon
        data["global"]["UI_B"] = opus
        data["profiles"] = {
            "global": dict(
                mode="best", problem="ui", follow=True,
                roles=["UI_A"], tracking=["UI_A"],
                history={"UI_A": "v1"},
                routes={"UI_A": profiles.routes(neon, settings.models)},
            )
        }
        settings.path.parent.mkdir(parents=True, exist_ok=True)
        settings.write(data)
        fake_glob_v2 = dict(status="ok", version="v2", problem="ui", roles={"UI_A": {"best": {"selection": sol}}})
        with patch.object(profiles, "ranking", return_value=fake_glob_v2):
            st = settings.state()
            with self.assertRaises(SettingsError):
                settings.change(dict(action="personal", scope="global", revision=st["revision"],
                                     roles={"UI_A": opus}))

        # 2) C1 intermediate layer + C2 dual-slot + active thread/task scopes:
        # global sets UI_A=Sol, project pins UI_B=Opus, thread overrides UI_B=Neon -> global apply UI_A=Opus MUST still
        # detect the intermediate project collision (Opus/Opus) while keeping safe UI_B=Neon + HOST!
        data = settings.load()
        data["profiles"] = {}
        data["global"] = {"UI_A": sol}
        data["projects"][pkey] = {"UI_B": opus}
        data["threads"][settings.keys["thread"]] = {"UI_B": neon}
        settings.write(data)
        st = settings.state()
        for sc in ("global", "project", "thread", "task"):
            self.assertIn(sc, st["personal"])
            ready = {r: e["selection"] for r, e in st["personal"][sc]["roles"].items()
                     if e["status"] == "ready" and e["selection"]}
            self.assertIn("HOST", ready)
            if sc == "global":
                self.assertIsNone(st["personal"]["global"]["roles"]["UI_A"]["selection"])
                self.assertTrue(st["personal"]["global"]["roles"]["UI_A"].get("diversityBlocked"))
                self.assertIsNotNone(st["personal"]["global"]["roles"]["UI_B"]["selection"])
            saved_sc = settings.change(dict(action="personal", scope=sc, revision=st["revision"], roles=ready))
            st = saved_sc

        # 3) C1 batches.py UI dispatch guard refuses identical UI_A/UI_B even after manual custom override.
        data = settings.load()
        data["global"] = {"UI_A": opus, "UI_B": opus}
        data["projects"][pkey] = {}
        data["threads"][settings.keys["thread"]] = {}
        data["tasks"][settings.keys["task"]] = {}
        settings.write(data)
        args = argparse.Namespace(args=[], script="", capabilities="", complex=False)
        with self.assertRaises(ValueError):
            batches.targets_for(args, settings, {}, ["UI_A", "UI_B"], CAPS)

        # 4) C4: unrelated delisted model in RED must NOT block Scope Undo after applying personal HOST.
        data = settings.load()
        delisted_red = dict(provider="legacy", model="retired-model-1", effort="high", effortKey="effort")
        data["projects"][pkey] = {"RED": delisted_red, "HOST": neon}
        settings.write(data)
        st_undo = settings.state()
        applied = settings.change(dict(action="personal", scope="project", revision=st_undo["revision"],
                                       roles={"HOST": sol}))
        self.assertEqual(applied["layers"]["project"]["HOST"]["model"], "gpt-6.2-sol")
        rolled = settings.change(dict(action="rollback", scope="project", revision=applied["revision"]))
        self.assertEqual(rolled["layers"]["project"]["HOST"]["model"], "gemini-4-neon")
        self.assertEqual(rolled["layers"]["project"]["RED"], delisted_red)

        # 5) C6: ordinary save does NOT read observation store; state() visits each observation folder at most once.
        from observability import insights as ins_mod
        seen_folders = []
        orig_folders = ins_mod.folders
        def spy_folders(project, health):
            for f in orig_folders(project, health):
                seen_folders.append(f)
                yield f
        with patch.object(ins_mod, "folders", side_effect=spy_folders):
            st_fresh = settings.state()
            self.assertEqual(len(seen_folders), len(set(seen_folders)))
            seen_folders.clear()
            # Ordinary save must NOT trigger any observation folder scan.
            settings.change(dict(action="save", scope="project", revision=st_fresh["revision"],
                                 roles={"HOST": neon}))
            self.assertEqual(seen_folders, [])

    def test_pr1_round2_regressions_atomic_ui_batch_solo_swap_partial_undo_and_lazy_panel(self):
        import argparse
        import threading
        from urllib.request import Request, urlopen
        import batches
        import panel as panel_mod
        import profiles
        from observability import insights as ins_mod

        settings = Settings(self.repo, thread="th-2", task="tk-2", scope="project", models=catalog(CAPS))
        pkey = settings.keys["project"]
        neon = dict(provider="antigravity", model="gemini-4-neon", effort="high", effortKey="thought_level")
        opus = dict(provider="claudeAgent", model="claude-opus-5-5", effort="high", effortKey="effort")
        sol = dict(provider="codex", model="gpt-6.2-sol", effort="xhigh", effortKey="reasoningEffort")

        # Seed swap UI comparisons: Opus beats Neon (2-1 -> UI_A=Opus, UI_B=Neon) + HOST=Sol.
        for i in range(3):
            self.assertTrue(record_quality(
                project=pkey, coordinator="c", task=f"swap-ui-{i}",
                event=dict(
                    v=1, event_id=f"swap-ui-{i}", kind="comparison", source="ui_gate",
                    role="UI", problem="ui", reason="exploratory_ab",
                    candidates=[
                        dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                        dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                    ],
                    winner=(dict(provider="claudeAgent", model="claude-opus-5-5", effort="high") if i < 2
                            else dict(provider="antigravity", model="gemini-4-neon", effort="high")),
                    outcome="selected",
                ),
            ))
            self.assertTrue(record_quality(
                project=pkey, coordinator="c", task=f"swap-host-{i}",
                event=dict(
                    v=1, event_id=f"swap-host-{i}", kind="comparison", source="retry_fork",
                    role="HOST", problem="debugging", reason="buggy_code",
                    candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="xhigh")],
                    winner=dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                    outcome="selected",
                ),
            ))

        # 1) C2: Default pair Neon/Opus with reverse proposal Opus/Neon -> canApplySolo=False on both UI slots,
        # while applying the pair together succeeds cleanly!
        st_swap = settings.state()
        proj_roles = st_swap["personal"]["project"]["roles"]
        self.assertEqual(proj_roles["UI_A"]["selection"]["model"], "claude-opus-5-5")
        self.assertEqual(proj_roles["UI_B"]["selection"]["model"], "gemini-4-neon")
        self.assertFalse(proj_roles["UI_A"]["canApplySolo"])
        self.assertFalse(proj_roles["UI_B"]["canApplySolo"])
        # Batch apply of both succeeds cleanly.
        swapped = settings.change(dict(
            action="personal", scope="project", revision=st_swap["revision"],
            roles={"UI_A": proj_roles["UI_A"]["selection"], "UI_B": proj_roles["UI_B"]["selection"]},
        ))
        self.assertEqual(swapped["layers"]["project"]["UI_A"]["model"], "claude-opus-5-5")
        self.assertEqual(swapped["layers"]["project"]["UI_B"]["model"], "gemini-4-neon")

        # 2) C1 [P0]: Followed UI_A update colliding with UI_B=Opus MUST fail BEFORE writing settings or receipt,
        # AND an existing receipt with duplicate UI_A==UI_B MUST also be rejected on replay!
        caps_file = self.home / "caps.json"
        caps_file.write_text(json.dumps(CAPS), encoding="utf-8")
        data = settings.load()
        data["global"] = {"UI_A": neon, "UI_B": opus}
        data["projects"][pkey] = {}
        data["profiles"] = {
            "global": dict(
                mode="best", problem="ui", follow=True,
                roles=["UI_A"], tracking=["UI_A"],
                history={"UI_A": "v1"},
                routes={"UI_A": profiles.routes(neon, settings.models)},
            )
        }
        settings.path.parent.mkdir(parents=True, exist_ok=True)
        settings.write(data)
        before_disk = settings.path.read_text(encoding="utf-8")
        fake_v2 = dict(status="ok", version="v2", problem="ui", roles={"UI_A": {"best": {"selection": opus}}})
        bargs = argparse.Namespace(id="b-ui-conflict", roles="UI_A,UI_B", args=[], script="",
                                   capabilities=str(caps_file), complex=False)
        with patch.object(profiles, "ranking", return_value=fake_v2):
            with self.assertRaises(ValueError):
                batches.batch(bargs, settings, {})
        # Zero writes to settings AND zero receipt written!
        self.assertEqual(settings.path.read_text(encoding="utf-8"), before_disk)
        self.assertFalse(batches.receipt_path(settings, "b-ui-conflict").exists())

        # Pre-existing legacy receipt with duplicate UI_A == UI_B MUST be rejected on read-back!
        dup_path = batches.receipt_path(settings, "b-ui-legacy-dup")
        dup_path.parent.mkdir(parents=True, exist_ok=True)
        dup_path.write_text(json.dumps(dict(
            version=1, batch="b-ui-legacy-dup", roles=["UI_A", "UI_B"],
            targets=[
                dict(role="UI_A", providerInstanceId="claudeAgent", driverKind="claudeAgent",
                     model="claude-opus-5-5", effortKey="effort", effort="high", options={"effort": "high"}),
                dict(role="UI_B", providerInstanceId="claudeAgent", driverKind="claudeAgent",
                     model="claude-opus-5-5", effortKey="effort", effort="high", options={"effort": "high"}),
            ],
            selectedAt="2026-12-15T00:00:00+00:00",
        )), encoding="utf-8")
        bargs_dup = argparse.Namespace(id="b-ui-legacy-dup", roles="UI_A,UI_B", args=[], script="",
                                       capabilities=str(caps_file), complex=False)
        with self.assertRaises(ValueError):
            batches.batch(bargs_dup, settings, {})

        # 3) C4: Untouched followed BLUE has unpersisted live v2=Opus; apply personal HOST=Sol,
        # then delist Opus from catalog -> rollback MUST still restore HOST and keep BLUE followed!
        data = settings.load()
        data["global"] = {}
        data["projects"][pkey] = {"BLUE": neon, "HOST": neon}
        data["profiles"] = {
            pkey: dict(
                mode="best", problem="routine", follow=True,
                roles=["BLUE"], tracking=["BLUE"],
                history={"BLUE": "v1"},
                routes={"BLUE": profiles.routes(neon, settings.models)},
            )
        }
        settings.write(data)
        fake_blue_v2 = dict(status="ok", version="v2", problem="routine", roles={"BLUE": {"best": {"selection": opus}}})
        with patch.object(profiles, "ranking", return_value=fake_blue_v2):
            st_pre = settings.state()
            st_post = settings.change(dict(action="personal", scope="project", revision=st_pre["revision"],
                                           roles={"HOST": sol}))
        # Delist Opus from the live catalog before clicking Undo!
        caps_no_opus = copy.deepcopy(CAPS)
        caps_no_opus["providers"] = [p for p in caps_no_opus["providers"] if p["providerInstanceId"] != "claudeAgent"]
        settings_after = Settings(self.repo, thread="th-2", task="tk-2", scope="project", models=catalog(caps_no_opus))
        rolled = settings_after.change(dict(action="rollback", scope="project", revision=st_post["revision"]))
        persisted = settings_after.load()
        self.assertEqual(persisted["projects"][pkey]["HOST"], neon)
        self.assertEqual(persisted["projects"][pkey]["BLUE"], neon)
        self.assertTrue(persisted["profiles"][pkey]["follow"])
        self.assertEqual(persisted["profiles"][pkey]["tracking"], ["BLUE"])

        # 4) C6: Model-settings panel initial GET /api/state & ordinary save do ZERO observation scans;
        # expanding personal panel triggers action='personalPreview' scanning each folder once!
        panel_settings = Settings(self.repo, thread="th-2", task="tk-2", scope="project", models=catalog(CAPS))
        seen = []
        orig_folders = ins_mod.folders
        def spy_folders(project, health):
            for f in orig_folders(project, health):
                seen.append(f)
                yield f
        with patch.object(ins_mod, "folders", side_effect=spy_folders):
            srv = panel_mod.server_for(panel_settings)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            base = f"http://{srv.host}"

            def req(path, body=None):
                hdrs = {"X-Panel-Token": srv.token}
                raw = None
                if body is not None:
                    hdrs["Content-Type"] = "application/json"
                    hdrs["Origin"] = base
                    raw = json.dumps(body).encode("utf-8")
                r = Request(base + path, data=raw, headers=hdrs, method="POST" if body is not None else "GET")
                with urlopen(r, timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            initial = req("/api/state")
            self.assertIsNone(initial["personal"])
            self.assertEqual(seen, [])
            req("/api/state", {"action": "save", "scope": "project", "revision": initial["revision"],
                               "roles": {"HOST": neon}})
            self.assertEqual(seen, [])
            # Expanding personal panel triggers lazy single-pass scan.
            preview = req("/api/state", {"action": "personalPreview"})
            self.assertEqual(preview["personal"]["project"]["totalComparisons"], 6)
            self.assertEqual(len(seen), len(set(seen)))
            self.assertGreater(len(seen), 0)

    def test_pr1_step_back_unified_ui_write_guard_and_symmetric_undo_roundtrip(self):
        import argparse
        import batches
        import profiles

        settings = Settings(self.repo, thread="th-sb", task="tk-sb", scope="project", models=catalog(CAPS))
        pkey = settings.keys["project"]
        neon = dict(provider="antigravity", model="gemini-4-neon", effort="high", effortKey="thought_level")
        opus = dict(provider="claudeAgent", model="claude-opus-5-5", effort="high", effortKey="effort")
        sol = dict(provider="codex", model="gpt-6.2-sol", effort="xhigh", effortKey="reasoningEffort")
        caps_file = self.home / "caps-sb.json"
        caps_file.write_text(json.dumps(CAPS), encoding="utf-8")

        # 1) C1: Project override OR transient batch pin on UI_B=Sol MUST NOT allow global followed UI_A->Opus
        # to freeze global Opus/Opus onto disk!
        data = settings.load()
        data["global"] = {"UI_A": neon, "UI_B": opus}
        data["projects"][pkey] = {"UI_B": sol}
        data["profiles"] = {
            "global": dict(
                mode="best", problem="ui", follow=True,
                roles=["UI_A"], tracking=["UI_A"],
                history={"UI_A": "v1"},
                routes={"UI_A": profiles.routes(neon, settings.models)},
            )
        }
        settings.path.parent.mkdir(parents=True, exist_ok=True)
        settings.write(data)
        before_disk = settings.path.read_text(encoding="utf-8")
        fake_v2 = dict(status="ok", version="v2", problem="ui", roles={"UI_A": {"best": {"selection": opus}}})
        bargs = argparse.Namespace(id="b-sb-mask", roles="UI_A,UI_B", args=[], script="",
                                   capabilities=str(caps_file), complex=False)
        with patch.object(profiles, "ranking", return_value=fake_v2):
            with self.assertRaises(ValueError):
                batches.batch(bargs, settings, {})
        self.assertEqual(settings.path.read_text(encoding="utf-8"), before_disk)
        # Same check with transient pin UI_B=Sol (project empty).
        data["projects"][pkey] = {}
        settings.write(data)
        before_disk2 = settings.path.read_text(encoding="utf-8")
        bargs_pin = argparse.Namespace(id="b-sb-pin", roles="UI_A,UI_B", args=[], script="",
                                       capabilities=str(caps_file), complex=False)
        with patch.object(profiles, "ranking", return_value=fake_v2):
            with self.assertRaises(ValueError):
                batches.batch(bargs_pin, settings, {"UI_B": sol})
        self.assertEqual(settings.path.read_text(encoding="utf-8"), before_disk2)

        # 2) C1: Custom save of single-side swap (UI_A=Opus against default UI_B=Opus) AND conflicting rollback rejected!
        data = settings.load()
        data["global"] = {}
        data["projects"][pkey] = {}
        data["profiles"] = {}
        settings.write(data)
        st0 = settings.state()
        with self.assertRaises(SettingsError):
            settings.change(dict(action="save", scope="project", revision=st0["revision"], roles={"UI_A": opus}))
        # Rollback colliding with a later global UI edit must also fail closed keeping current valid settings.
        st1 = settings.change(dict(action="save", scope="project", revision=st0["revision"], roles={"UI_A": sol}))
        st2 = settings.change(dict(action="save", scope="project", revision=st1["revision"], roles={"UI_A": neon}))
        st3 = settings.change(dict(action="save", scope="global", revision=st2["revision"], roles={"UI_B": sol}))
        with self.assertRaises(SettingsError):
            settings.change(dict(action="rollback", scope="project", revision=st3["revision"]))
        self.assertEqual(settings.load()["projects"][pkey]["UI_A"], neon)

        # 3) C4: Symmetric round-trip apply -> Undo #1 -> Undo #2 -> Undo #3 on partially tracked profile
        # (roles=['BLUE','HOST'], tracking=['HOST'], follow=True) + unchanged role RED delisted!
        data = settings.load()
        data["global"] = {}
        data["projects"][pkey] = {"BLUE": opus, "HOST": neon, "RED": neon}
        data["profiles"] = {
            pkey: dict(
                mode="best", problem="routine", follow=True,
                roles=["BLUE", "HOST"], tracking=["HOST"],
                history={"BLUE": "v1", "HOST": "v1"},
                routes={"BLUE": profiles.routes(opus, settings.models),
                        "HOST": profiles.routes(neon, settings.models)},
            )
        }
        settings.write(data)
        st = settings.state()
        # Apply personal with HOST=Sol AND unchanged RED=Neon (non-profile no-op -> excluded from changed!).
        s_apply = settings.change(dict(action="personal", scope="project", revision=st["revision"],
                                       roles={"HOST": sol, "RED": neon}))
        self.assertEqual(settings.load()["previous"][pkey]["changed"], ["HOST"])
        self.assertFalse(settings.load()["profiles"][pkey]["follow"])
        self.assertEqual(settings.load()["profiles"][pkey]["tracking"], [])
        self.assertEqual(s_apply["blocked"], {})
        self.assertEqual(settings.overrides(True, kind="workflow", wanted={"HOST"})["HOST"]["model"], "gpt-6.2-sol")

        # Undo #1: HOST restored & frozen in profile; follow==bool(tracking)==False; zero blocked; dispatch works!
        s_u1 = settings.change(dict(action="rollback", scope="project", revision=s_apply["revision"]))
        p_u1 = settings.load()["profiles"][pkey]
        l_u1 = settings.load()["projects"][pkey]
        self.assertEqual(l_u1["HOST"], neon)
        self.assertEqual(p_u1["roles"], ["BLUE", "HOST"])
        self.assertEqual(p_u1["follow"], bool(p_u1["tracking"]))
        self.assertEqual(s_u1["blocked"], {})
        self.assertEqual(settings.overrides(True, kind="workflow", wanted={"HOST"})["HOST"]["model"], "gemini-4-neon")

        # Undo #2 (redo): HOST restored to Sol AND stripped cleanly from profile; zero blocked; dispatch works!
        s_u2 = settings.change(dict(action="rollback", scope="project", revision=s_u1["revision"]))
        p_u2 = settings.load()["profiles"][pkey]
        l_u2 = settings.load()["projects"][pkey]
        self.assertEqual(l_u2["HOST"], sol)
        self.assertEqual(p_u2["roles"], ["BLUE"])
        self.assertNotIn("HOST", p_u2["history"])
        self.assertNotIn("HOST", p_u2["routes"])
        self.assertEqual(s_u2["blocked"], {})
        self.assertEqual(settings.overrides(True, kind="workflow", wanted={"HOST"})["HOST"]["model"], "gpt-6.2-sol")

        # Undo #3: byte-identical to Undo #1!
        s_u3 = settings.change(dict(action="rollback", scope="project", revision=s_u2["revision"]))
        self.assertEqual(settings.load()["projects"][pkey], l_u1)
        self.assertEqual(settings.load()["profiles"][pkey], p_u1)
        self.assertEqual(s_u3["blocked"], {})

        # 4) C1 raw-persisted check: swap recommendation masked by transient pin on UI_B=Sol MUST NOT freeze UI_A=Opus
        # onto global UI_B=Opus, AND personal apply UI_B=Neon MUST NOT collide with raw UI_A=Neon (following live Sol).
        data = settings.load()
        data["global"] = {"UI_A": neon, "UI_B": opus}
        data["projects"][pkey] = {}
        data["profiles"] = {
            "global": dict(
                mode="best", problem="design", follow=True,
                roles=["UI_A", "UI_B"], tracking=["UI_A", "UI_B"],
                history={"UI_A": "v1", "UI_B": "v1"},
                routes={"UI_A": profiles.routes(neon, settings.models),
                        "UI_B": profiles.routes(opus, settings.models)},
            )
        }
        settings.write(data)
        before_swap = settings.path.read_text(encoding="utf-8")
        swap_v2 = dict(status="ok", version="v2", problem="design",
                       roles={"UI_A": {"best": {"selection": opus}}, "UI_B": {"best": {"selection": neon}}})
        bargs_swap = argparse.Namespace(id="b-sb-half-swap", roles="UI_A,UI_B", args=[], script="",
                                        capabilities=str(caps_file), complex=False)
        with patch.object(profiles, "ranking", return_value=swap_v2):
            with self.assertRaises(ValueError):
                batches.batch(bargs_swap, settings, {"UI_B": sol})
        self.assertEqual(settings.path.read_text(encoding="utf-8"), before_swap)
        self.assertFalse(batches.receipt_path(settings, "b-sb-half-swap").exists())
        live_sol = dict(status="ok", version="v2", problem="design", roles={"UI_A": {"best": {"selection": sol}}})
        with patch.object(profiles, "ranking", return_value=live_sol):
            st_raw = settings.state()
            with self.assertRaises(SettingsError):
                settings.change(dict(action="personal", scope="global", revision=st_raw["revision"],
                                     roles={"UI_B": neon}))

        # 5) C6: personalPreview distinguishes observation store PermissionError (raises SettingsError for Retry UI)
        # from clean empty store while ordinary save remains unaffected.
        from observability import comparisons as comp_mod
        with patch.object(comp_mod, "personal_calibrations", side_effect=PermissionError("unsafe")):
            with self.assertRaises(SettingsError):
                settings.change(dict(action="personalPreview"))
            st_ok = settings.state(include_personal=False)
            settings.change(dict(action="save", scope="project", revision=st_ok["revision"], roles={"HOST": sol}))
        ok_preview = settings.change(dict(action="personalPreview"))
        self.assertIn("global", ok_preview["personal"])


if __name__ == "__main__":
    unittest.main()
