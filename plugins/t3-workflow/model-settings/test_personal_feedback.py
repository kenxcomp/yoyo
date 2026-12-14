"""Verify end-to-end feedback loop: retry/UI comparisons -> Settings.state().personal -> per-role apply + Scope Undo."""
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


if __name__ == "__main__":
    unittest.main()
