"""Exercise panel snapshots against real ranking, settings, policy and frozen batch storage."""
from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from batches import batch
from profiles import ROOT
from recommendations import cache
from recommendations.evidence import today
from settings import Conflict, Settings, SettingsError, catalog
from test_bridge import NativeFixture


class ProfileTests(NativeFixture):
    def setUp(self):
        super().setUp()
        self.option = dict(id="reasoningEffort", values=["low", "medium", "high"], default="medium")
        self.a = dict(id="fake-a-1", access="unknown", options=[self.option])
        self.b = dict(id="fake-b-2", access="subscribed")
        self.caps_data = dict(providers=[dict(providerInstanceId="demo", canRunChildTask=True,
                                              models=[self.a, self.b])])
        self.settings = Settings(self.repo, "coord", "job")
        self.update()
        self.fixture = json.loads((ROOT / "references/recommend-example.json").read_text().replace(
            ".invalid/", ".example/"))
        self.fixture["asOf"] = today().isoformat()
        self.v1 = cache.activate(self.fixture, self.settings.models, "none")

    def update(self):
        self.caps.write_text(json.dumps(self.caps_data))
        self.settings.models = catalog(self.caps_data)

    def change(self, action, **kwargs):
        return self.settings.change(dict(action=action, revision=self.settings.state()["revision"], **kwargs))

    def apply(self, follow=False, scope="project", mode="best"):
        result = self.settings.state()["recommendation"]
        return self.change("profile", mode=mode, scope=scope, follow=follow, version=result["version"],
                           problem="routine", comparison=result["comparison"])

    def confirm(self, subscribed=True):
        return self.change("confirm", provider="demo", model=self.a["id"], subscribed=subscribed)

    def dispatch(self, key, **pins):
        args = SimpleNamespace(roles="BLUE", capabilities=str(self.caps), id=key,
                               args=[], script=None, complex=False)
        return batch(args, self.settings, pins)

    def upgrade(self):
        changed = deepcopy(self.fixture)
        changed["cases"][0]["candidates"].pop(0)
        return cache.activate(changed, self.settings.models, self.v1)

    def test_confirm_unknown_only_and_revalidate_at_dispatch(self):
        result = self.settings.state()["recommendation"]["roles"]["BLUE"]["best"]
        self.assertEqual(result["ranking"][0]["reason"], "unknown")
        self.assertEqual(result["ranking"][1]["rank"], 2)
        self.assertEqual(result["selection"]["model"], self.b["id"])
        self.assertFalse(self.settings.path.exists())
        self.confirm()
        self.apply()
        first = self.dispatch("one")
        self.assertEqual(first["targets"][0]["model"], self.a["id"])
        self.assertEqual(first["targets"][0]["effort"], "medium")
        self.assertEqual(first["recommendationVersions"]["project"]["BLUE"], self.v1)
        self.confirm(False)
        with self.assertRaisesRegex(ValueError, "订阅"):
            self.dispatch("one")
        with self.assertRaises(SettingsError):
            self.dispatch("two")
        self.confirm()
        self.assertEqual(self.dispatch("one"), first)
        self.a["access"] = "unsubscribed"
        self.update()
        with self.assertRaisesRegex(ValueError, "订阅"):
            self.dispatch("one")
        with self.assertRaises(SettingsError):
            self.confirm()
        with self.assertRaises(SettingsError):
            self.dispatch("three")
        explicit = dict(provider="demo", model=self.b["id"], effort="", effortKey="")
        self.assertEqual(self.dispatch("four", BLUE=explicit)["targets"][0]["model"], self.b["id"])
        self.change("save", scope="thread", roles={"BLUE": explicit})
        self.assertEqual(self.dispatch("five")["targets"][0]["model"], self.b["id"])

    def test_follow_new_versions_only_and_rollback_freezes_actual_previous_choices(self):
        self.confirm()
        self.apply(follow=True)
        first = self.dispatch("old")
        v2 = self.upgrade()
        self.assertEqual(first, self.dispatch("old"))
        current = self.dispatch("new")
        self.assertEqual(current["targets"][0]["model"], self.b["id"])
        self.assertEqual(current["recommendationVersions"]["project"]["BLUE"], v2)
        history = self.change("preview", problem="routine", version=self.v1)
        self.assertEqual(history["active"]["version"], v2)
        self.assertEqual(history["roles"]["BLUE"]["best"]["selection"]["model"], self.a["id"])
        self.change("save", scope="project", roles={"BLUE": history["roles"]["BLUE"]["best"]["selection"]})
        cache.rollback(self.v1, v2)
        restored = self.change("rollback", scope="project")
        self.assertFalse(restored["profiles"]["project"]["follow"])
        self.assertEqual(restored["versions"]["project"]["BLUE"], v2)
        self.assertEqual(self.dispatch("restored")["targets"][0]["model"], self.b["id"])

    def test_fixed_custom_and_preset_do_not_follow(self):
        self.confirm()
        initial = self.apply()
        custom = initial["layers"]["project"]
        self.change("preset", name="snapshot", roles=custom)
        self.upgrade()
        self.assertEqual(self.dispatch("one")["targets"][0]["model"], self.a["id"])
        self.change("save", scope="project", roles=custom)
        self.assertEqual(self.settings.state()["presets"]["snapshot"], custom)
        self.assertNotIn("recommendationVersions", self.dispatch("two"))
        self.assertEqual(self.dispatch("two")["targets"][0]["model"], self.a["id"])
        self.change("save", scope="project", roles={})
        self.assertNotIn("project", self.settings.state()["rollback"])

    def test_subscription_and_fixed_model_do_not_survive_alias_change(self):
        self.confirm()
        self.apply()
        self.a["version"] = "replacement"
        self.update()
        state = self.settings.state()
        self.assertFalse(state["confirmed"][0])
        self.assertEqual(state["recommendation"]["status"], "drift")
        self.a["access"] = "subscribed"
        self.update()
        with self.assertRaises(SettingsError):
            self.dispatch("changed")

    def test_native_authorization_and_advisory_boundaries(self):
        proposal = self.fixture["cases"][0]
        for role in ("HANDOFF", "COORDINATOR", "CR_REVIEWER"):
            self.fixture["cases"].append(dict(proposal, role=role))
        cache.activate(self.fixture, self.settings.models, self.v1)
        state = self.apply()
        self.assertEqual(set(state["layers"]["project"]), {"BLUE"})
        cr = state["recommendation"]["roles"]["CR_REVIEWER"]["best"]
        self.assertIsNone(cr["selection"])
        self.assertEqual(cr["ranking"][0]["reason"], "unauthorized")

    def test_expiry_and_refresh_are_advisory(self):
        self.assertFalse(self.settings.state()["refresh"]["autoCheck"])
        earlier = self.settings.state()["recommendation"]
        with patch("recommendations.cache.today", return_value=today() + timedelta(days=7)):
            state = self.change("autoCheck", enabled=True)
            self.assertEqual(state["refresh"], dict(autoCheck=True, due=True, status="expired"))
            self.assertIsNone(state["recommendation"]["roles"]["BLUE"]["best"]["selection"])
            with self.assertRaises(Conflict):
                self.change("profile", scope="global", mode="best", follow=False, version=self.v1,
                            problem="routine", comparison=earlier["comparison"])

    def test_policy_separate_revision_and_metrics_scope(self):
        state = self.settings.state()
        request = dict(action="policy", policyRevision=state["policy"]["revision"], scope="global",
                       tier="auto", shadow=False, metrics=True)
        saved = self.change(**request)
        self.assertTrue(saved["effective"]["shadow"])
        self.assertTrue(saved["metrics"])
        self.assertFalse(self.settings.path.exists())
        with self.assertRaises(Conflict):
            self.change(**request)
        with self.assertRaises(SettingsError):
            self.change(**dict(request, scope="task", policyRevision=saved["revision"]))
        task = self.change(**dict(request, scope="task", tier="deep", metrics=None,
                                  policyRevision=saved["revision"]))
        self.assertEqual(task["effective"]["tier"], "deep")
        self.assertTrue(task["metrics"])

    def test_ui_design_policy_action_and_cli(self):
        import subprocess
        state = self.settings.state()
        self.assertEqual(state["policy"]["effective"]["uiDesign"], "dual-model")
        self.assertEqual(state["policy"]["effective"]["uiDesignPrompt"], "")

        # Partial action="policy" sets uiDesign & uiDesignPrompt without overwriting tier/shadow.
        p1 = self.change("policy", scope="project", policyRevision=state["policy"]["revision"],
                         tier="standard", shadow=False, metrics=None)
        p2 = self.change("policy", scope="project", policyRevision=p1["revision"],
                         uiDesign="external-handoff", uiDesignPrompt="Design in Claude Desktop")
        self.assertEqual(p2["effective"]["tier"], "standard")
        self.assertEqual(p2["effective"]["uiDesign"], "external-handoff")
        self.assertEqual(p2["effective"]["uiDesignPrompt"], "Design in Claude Desktop")

        # Invalid mode and overlong prompt raise localized SettingsError.
        with self.assertRaises(SettingsError):
            self.change("policy", scope="project", policyRevision=p2["revision"], uiDesign="invalid")
        with self.assertRaises(SettingsError):
            self.change("policy", scope="project", policyRevision=p2["revision"], uiDesignPrompt="a" * 1001)
        with self.assertRaises(Conflict):
            self.change("policy", scope="project", policyRevision=p1["revision"], uiDesign="dual-model")

        # CLI `panel.py ui-design show` / `set` round-trip.
        panel_cli = str(Path(__file__).resolve().parent / "panel.py")
        shown = json.loads(subprocess.run(
            ["python3", "-B", panel_cli, "ui-design", "show", "--repo", str(self.repo),
             "--thread", "coord", "--task", "job"],
            check=True, capture_output=True, text=True,
        ).stdout)
        self.assertEqual(shown["effective"]["uiDesign"], "external-handoff")
        self.assertEqual(shown["effective"]["uiDesignPrompt"], "Design in Claude Desktop")

        updated = json.loads(subprocess.run(
            ["python3", "-B", panel_cli, "ui-design", "set", "--scope", "thread",
             "--repo", str(self.repo), "--thread", "coord", "--task", "job",
             "--mode", "dual-model", "--prompt", "Thread override"],
            check=True, capture_output=True, text=True,
        ).stdout)
        self.assertEqual(updated["effective"]["uiDesign"], "dual-model")
        self.assertEqual(updated["effective"]["uiDesignPrompt"], "Thread override")

        inherited = json.loads(subprocess.run(
            ["python3", "-B", panel_cli, "ui-design", "set", "--scope", "thread",
             "--repo", str(self.repo), "--thread", "coord", "--task", "job",
             "--mode", "inherit", "--clear-prompt"],
            check=True, capture_output=True, text=True,
        ).stdout)
        self.assertEqual(inherited["effective"]["uiDesign"], "external-handoff")
        self.assertEqual(inherited["effective"]["uiDesignPrompt"], "Design in Claude Desktop")

    def test_partial_profile_preserves_validation_of_earlier_roles(self):
        self.confirm()
        self.apply()
        self.a["access"] = "unsubscribed"
        self.update()
        changed = deepcopy(self.fixture)
        changed["cases"][0]["role"] = "RED"
        v2 = cache.activate(changed, self.settings.models, self.v1)
        state = self.apply()
        self.assertEqual(state["versions"]["project"], {"BLUE": self.v1, "RED": v2})
        self.assertEqual(state["blocked"]["project"], ["BLUE"])
        with self.assertRaises(SettingsError):
            self.dispatch("unavailable")

    def test_provider_denial_and_role_limits_win_over_model_access(self):
        provider = self.caps_data["providers"][0]
        provider.update(access="unauthorized", roles=["RED", "HOST"])
        self.a.update(access="subscribed", roles=["RED", "BLUE"])
        self.update()
        spec = self.settings.models["demo", self.a["id"]]
        self.assertEqual(spec["access"], "unauthorized")
        self.assertEqual(spec["roles"], ["RED"])
        with self.assertRaises(SettingsError):
            self.confirm()
        provider.pop("roles")
        self.a.pop("roles")
        self.update()
        result = self.settings.state()["recommendation"]["roles"]["BLUE"]["best"]
        self.assertEqual(result["ranking"][0]["reason"], "unauthorized")
        self.assertIsNone(result["selection"])

    def test_follow_freezes_new_choice_until_next_version_and_blocks_stale(self):
        self.confirm()
        self.apply(follow=True)
        changed = deepcopy(self.fixture)
        changed["cases"][0]["candidates"][0]["trials"] = [
            dict(t, firstPass=4, accepted=7, retries=6, retryMicros=10000)
            for t in changed["cases"][0]["candidates"][0]["trials"]]
        v2 = cache.activate(changed, self.settings.models, self.v1)
        current = self.dispatch("fresh")
        self.assertEqual(current["targets"][0]["model"], self.b["id"])
        self.assertEqual(current["recommendationVersions"]["project"]["BLUE"], v2)
        with patch("recommendations.cache.today", return_value=today() + timedelta(days=7)):
            self.assertEqual(self.dispatch("fresh"), current)
            self.assertEqual(self.settings.state()["layers"]["project"]["BLUE"]["model"], self.b["id"])
            with self.assertRaises(SettingsError):
                self.dispatch("expired")

    def test_follow_cannot_substitute_on_same_version_when_access_changes(self):
        self.confirm()
        self.apply(follow=True)
        changed = deepcopy(self.fixture)
        changed["cases"][0]["criteria"] += " after refresh"
        cache.activate(changed, self.settings.models, self.v1)
        first = self.dispatch("first")
        self.assertEqual(first["targets"][0]["model"], self.a["id"])
        self.confirm(False)
        with self.assertRaisesRegex(ValueError, "订阅"):
            self.dispatch("first")
        self.assertEqual(self.settings.state()["recommendation"]["roles"]["BLUE"]["best"]["selection"]["model"],
                         self.b["id"])
        with self.assertRaises(SettingsError):
            self.dispatch("second")

    def test_peak_quality_and_selected_effort_quality_are_distinct(self):
        result = self.confirm()["recommendation"]["roles"]["BLUE"]["best"]["ranking"][0]
        self.assertEqual(result["effort"], "medium")
        self.assertEqual(result["quality"], 100)
        self.assertEqual(result["selectedQuality"], 90)

    def test_live_denial_blocks_pins_retries_and_custom_but_allows_revocation(self):
        self.confirm()
        self.apply()
        first = self.dispatch("once")
        current = self.settings.state()["layers"]["project"]
        self.a["access"] = "unauthorized"
        self.update()
        with self.assertRaises(SettingsError):
            self.change("save", scope="project", roles=current)
        with self.assertRaises(SettingsError):
            self.dispatch("pin", **current)
        with self.assertRaises(ValueError):
            self.dispatch("once")
        self.confirm(False)
        self.a["access"] = "unknown"
        self.update()
        self.assertFalse(self.settings.state()["confirmed"][0])
        with self.assertRaises(SettingsError):
            self.dispatch("unconfirmed")
        with self.assertRaisesRegex(ValueError, "订阅"):
            self.dispatch("once")
        self.confirm()
        self.assertEqual(self.dispatch("once"), first)

    def test_complex_red_keeps_original_role_for_retries(self):
        self.b["roles"] = ["RED_LOGIC"]
        self.update()
        explicit = dict(provider="demo", model=self.b["id"], effort="", effortKey="")
        self.change("save", scope="task", roles={"RED_LOGIC": explicit})
        args = SimpleNamespace(roles="RED", capabilities=str(self.caps), id="logic",
                               args=[], script=None, complex=True)
        first = batch(args, self.settings, {})
        self.assertEqual(first["targets"][0]["role"], "RED")
        args.complex = False
        self.assertEqual(batch(args, self.settings, {}), first)
        with self.assertRaises(SettingsError):
            self.change("save", scope="task", roles={"RED": explicit})

    def test_editing_another_role_cannot_bypass_revoked_confirmation(self):
        self.confirm()
        self.apply()
        state = self.confirm(False)
        previous = state["layers"]["project"]
        manual = dict(provider="demo", model=self.b["id"], effort="", effortKey="")
        with self.assertRaises(SettingsError):
            self.change("save", scope="project", roles={**previous, "RED": manual})
        with self.assertRaises(SettingsError):
            self.dispatch("new")
        self.change("save", scope="project", roles={"BLUE": manual, "RED": manual})
        self.assertEqual(self.dispatch("new")["targets"][0]["model"], self.b["id"])

    def test_frozen_recommendation_rejects_retargeted_alias_but_custom_stays_manual(self):
        self.confirm()
        self.apply()
        first = self.dispatch("frozen")
        self.assertIn("BLUE", first["recommendationRoutes"])
        explicit = dict(provider="demo", model=self.a["id"], effort="medium", effortKey="reasoningEffort")
        custom = self.dispatch("custom", BLUE=explicit)
        self.a.update(access="subscribed", version="new-release")
        self.update()
        with self.assertRaisesRegex(ValueError, "版本"):
            self.dispatch("frozen")
        self.assertEqual(self.dispatch("custom"), custom)
        self.a.pop("version")
        self.update()
        self.assertEqual(self.dispatch("frozen"), first)

    def test_downgrade_role_dispatcher_crash_expiry_and_partial_snapshot(self):
        """I-13 / D12: resumable downgrade after crash + snapshot expiry, and partial 14-role snapshot."""
        import downgrade
        from recommendations import cache as rec_cache

        # Activate a partial 14-role compatible snapshot (RED only, missing HOST/BLUE), then a 15-role snapshot with DISPATCHER + HOST + RED.
        today_str = rec_cache.today().isoformat()
        ver_a = self.a.get("version") or self.a["id"]
        def _case(role):
            return {
                "role": role, "problem": "routine", "criteria": "accuracy", "harness": "bench",
                "runs": 10, "minAccepted": 8,
                "candidates": [{
                    "provider": "demo", "model": self.a["id"], "version": ver_a, "family": "famA",
                    "effortKey": "reasoningEffort",
                    "sources": [
                        {"kind": "official", "url": "https://example.com/model", "date": today_str},
                        {"kind": "price", "url": "https://example.com/price", "date": today_str},
                        {"kind": "benchmark", "url": "https://example.com/bench", "date": today_str},
                    ],
                    "trials": [
                        {"effort": "medium", "firstPass": 9, "accepted": 9, "retries": 0, "workMicros": 100, "retryMicros": 0, "elapsedSeconds": 5},
                        {"effort": "high", "firstPass": 10, "accepted": 10, "retries": 0, "workMicros": 200, "retryMicros": 0, "elapsedSeconds": 6},
                    ],
                }],
            }
        self.confirm()
        models = self.settings.models
        v14_partial = rec_cache.activate({"schema": 1, "asOf": today_str, "cases": [_case("RED")]},
                                         models, rec_cache.active() or "none")
        v15 = rec_cache.activate({"schema": 1, "asOf": today_str, "cases": [_case("RED"), _case("HOST"), _case("DISPATCHER")]},
                                 models, v14_partial)
        self.assertEqual(rec_cache.read_compat_rollback()["lastCompatibleVersion"], v14_partial)
        # Active index remains strictly 2 keys (never polluted with extra keys!)
        self.assertEqual(set(rec_cache.read("active").keys()), {"active", "versions"})

        # Apply 15-role recommendation with follow=True (creates DISPATCHER + HOST + RED in project layer, profile, and previous undo)
        preview = self.settings.change({"action": "preview", "version": v15, "problem": "routine"})
        self.change("profile", scope="project", mode="best", follow=True,
                    version=v15, problem="routine", comparison=preview["comparison"])
        # Save a preset containing DISPATCHER
        st = self.settings.state()
        self.change("preset", name="with-disp", roles={**st["layers"]["project"], "DISPATCHER": st["layers"]["project"]["DISPATCHER"]})

        # Scenario A: partial 14-role snapshot (RED only, missing HOST).
        # Inject crash after settingsCleanedTarget write, then resume!
        crashed = {"hit": False}
        def _boom(mid_state):
            if not crashed["hit"]:
                crashed["hit"] = True
                self.assertFalse(mid_state["cacheRestored"])
                self.assertEqual(mid_state["settingsCleanedTarget"], f"version:{v14_partial}")
                raise RuntimeError("injected crash after settingsCleanedTarget")

        with self.assertRaisesRegex(RuntimeError, "injected crash"):
            downgrade.downgrade_role("DISPATCHER", repo=self.repo, models=models, _after_settings_hook=_boom)

        # Resume cleanly under partial compatible snapshot with live models
        res_partial = downgrade.downgrade_role("DISPATCHER", repo=self.repo, models=models)
        self.assertTrue(res_partial["cacheRestored"])
        self.assertEqual(res_partial["targetVersion"], v14_partial)
        # <cache_dir>/active strictly has 2 keys and filtered versions (v15 excluded!)
        active_idx = rec_cache.read("active")
        self.assertEqual(set(active_idx.keys()), {"active", "versions"})
        self.assertEqual(active_idx["active"], v14_partial)
        self.assertNotIn(v15, active_idx["versions"])
        # DISPATCHER stripped from layer, preset, profile, previous; HOST saved model preserved as custom (untracked)!
        raw = self.settings.load()
        pkey = self.settings.keys["project"]
        self.assertNotIn("DISPATCHER", raw["projects"][pkey])
        self.assertNotIn("DISPATCHER", raw["presets"]["with-disp"])
        self.assertEqual(raw["projects"][pkey]["HOST"]["model"], self.a["id"])
        self.assertNotIn("HOST", raw["profiles"][pkey]["roles"])
        self.assertIn("RED", raw["profiles"][pkey]["roles"])
        # HOST batch and panel save succeed cleanly!
        args_host = SimpleNamespace(roles="HOST", capabilities=str(self.caps), id="post-dg-host",
                                    args=[], script=None, complex=False)
        self.assertEqual(batch(args_host, self.settings, {})["targets"][0]["model"], self.a["id"])

        # Scenario B: inject crash after settingsCleanedTarget write AND expire compatible snapshot before resume (D12)!
        v15_b = rec_cache.activate({"schema": 1, "asOf": today_str, "cases": [_case("RED"), _case("HOST"), _case("DISPATCHER")]},
                                   models, rec_cache.active())
        preview_b = self.settings.change({"action": "preview", "version": v15_b, "problem": "routine"})
        self.change("profile", scope="project", mode="best", follow=True,
                    version=v15_b, problem="routine", comparison=preview_b["comparison"])
        downgrade.state_path().unlink(missing_ok=True)
        # Re-inject crash after settingsCleanedTarget write targeting v14_partial, then expire ALL compatible snapshots before resume!
        orig_today = rec_cache.today
        def _boom_then_expire(_mid):
            raise RuntimeError("injected crash before expiry")
        with self.assertRaisesRegex(RuntimeError, "injected crash before expiry"):
            downgrade.downgrade_role("DISPATCHER", repo=self.repo, _after_settings_hook=_boom_then_expire)
        # Advance clock by 30 days so compatible snapshot is expired on resume!
        from datetime import timedelta
        rec_cache.today = lambda: orig_today() + timedelta(days=30)
        try:
            res_unlinked = downgrade.downgrade_role("DISPATCHER", repo=self.repo)
        finally:
            rec_cache.today = orig_today
        self.assertTrue(res_unlinked["cacheRestored"])
        self.assertTrue(res_unlinked["activeUnlinked"])
        self.assertEqual(res_unlinked["settingsCleanedTarget"], "unlinked")
        self.assertFalse((rec_cache.directory() / "active").exists())
        # Verify HOST batch & panel save succeed with saved model preserved!
        raw2 = self.settings.load()
        self.assertEqual(raw2["projects"][pkey]["HOST"]["model"], self.a["id"])
        self.assertNotIn(pkey, raw2.get("profiles", {}))
        args_host2 = SimpleNamespace(roles="HOST", capabilities=str(self.caps), id="post-dg-unlinked",
                                     args=[], script=None, complex=False)
        self.assertEqual(batch(args_host2, self.settings, {})["targets"][0]["model"], self.a["id"])
        self.change("save", scope="project", roles=raw2["projects"][pkey])

        # Scenario C (C2): repeat downgrade WITHOUT deleting downgrade-state.json scrubs newly re-added DISPATCHER
        # and creates a fresh backup directory!
        raw_re = self.settings.load()
        raw_re["projects"][pkey]["DISPATCHER"] = dict(raw_re["projects"][pkey]["HOST"])
        self.settings.write(raw_re)
        res_repeat = downgrade.downgrade_role("DISPATCHER", repo=self.repo)
        self.assertTrue(res_repeat["readyForLegacyRestore"])
        self.assertNotEqual(res_repeat["backupDir"], res_unlinked["backupDir"])
        self.assertNotIn("DISPATCHER", self.settings.load()["projects"][pkey])

        # Scenario D (C11): partial 14-role snapshot covers HOST only under 'debugging' while user follows 'routine'
        # -> downgrade converts routine HOST follow to custom so HOST batch succeeds cleanly!
        def _case_prob(role, prob):
            c = _case(role)
            c["problem"] = prob
            return c
        v14_dbg = rec_cache.activate(
            {"schema": 1, "asOf": today_str, "cases": [_case_prob("RED", "routine"), _case_prob("HOST", "debugging")]},
            models, "none",
        )
        v15_rt = rec_cache.activate(
            {"schema": 1, "asOf": today_str,
             "cases": [_case_prob("RED", "routine"), _case_prob("HOST", "routine"), _case_prob("DISPATCHER", "routine")]},
            models, v14_dbg,
        )
        preview_rt = self.settings.change({"action": "preview", "version": v15_rt, "problem": "routine"})
        self.change("profile", scope="project", mode="best", follow=True,
                    version=v15_rt, problem="routine", comparison=preview_rt["comparison"])
        res_prob = downgrade.downgrade_role("DISPATCHER", repo=self.repo, models=models)
        self.assertEqual(res_prob["targetVersion"], v14_dbg)
        raw_prob = self.settings.load()
        self.assertNotIn("HOST", raw_prob["profiles"][pkey]["roles"])
        self.assertIn("RED", raw_prob["profiles"][pkey]["roles"])
        args_host3 = SimpleNamespace(roles="HOST", capabilities=str(self.caps), id="post-dg-prob",
                                     args=[], script=None, complex=False)
        self.assertEqual(batch(args_host3, self.settings, {})["targets"][0]["model"], self.a["id"])

        # Scenario D2 (C11): 14-role snapshot has a HOST case whose candidates all fail minAccepted ->
        # downgrade with live models converts unselectable HOST to custom while keeping selectable RED tracked!
        low_host = _case("HOST")
        low_host["minAccepted"] = 8
        for t in low_host["candidates"][0]["trials"]:
            t["accepted"] = 1
            t["firstPass"] = 1
        v14_insuff = rec_cache.activate(
            {"schema": 1, "asOf": today_str, "cases": [_case("RED"), low_host]},
            models, rec_cache.active(),
        )
        v15_insuff = rec_cache.activate(
            {"schema": 1, "asOf": today_str, "cases": [_case("RED"), _case("HOST"), _case("DISPATCHER")]},
            models, v14_insuff,
        )
        preview_in = self.settings.change({"action": "preview", "version": v15_insuff, "problem": "routine"})
        self.change("profile", scope="project", mode="best", follow=True,
                    version=v15_insuff, problem="routine", comparison=preview_in["comparison"])
        res_insuff = downgrade.downgrade_role("DISPATCHER", repo=self.repo, models=models)
        self.assertEqual(res_insuff["targetVersion"], v14_insuff)
        raw_insuff = self.settings.load()
        self.assertNotIn("HOST", raw_insuff["profiles"][pkey]["roles"])
        self.assertIn("RED", raw_insuff["profiles"][pkey]["roles"])
        args_host4 = SimpleNamespace(roles="HOST", capabilities=str(self.caps), id="post-dg-insuff",
                                     args=[], script=None, complex=False)
        self.assertEqual(batch(args_host4, self.settings, {})["targets"][0]["model"], self.a["id"])

        # Scenario D4 (C11): README default CLI (NO --capabilities) on a 1-trial provisional non-default effort candidate
        # converts unverified followed roles & undo tracking to custom while preserving saved models -> subsequent batch succeeds!
        import subprocess
        prov_host = _case("HOST")
        prov_host["candidates"][0]["trials"] = [
            {"effort": "high", "firstPass": 10, "accepted": 10, "retries": 0,
             "workMicros": 200, "retryMicros": 0, "elapsedSeconds": 6},
        ]
        v14_prov = rec_cache.activate(
            {"schema": 1, "asOf": today_str, "cases": [_case("RED"), prov_host]},
            models, rec_cache.active(),
        )
        v15_prov = rec_cache.activate(
            {"schema": 1, "asOf": today_str, "cases": [_case("RED"), _case("HOST"), _case("DISPATCHER")]},
            models, v14_prov,
        )
        preview_pv = self.settings.change({"action": "preview", "version": v15_prov, "problem": "routine"})
        self.change("profile", scope="project", mode="best", follow=True,
                    version=v15_prov, problem="routine", comparison=preview_pv["comparison"])
        cli_proc = subprocess.run(
            ["python3", "-B", str(Path(__file__).resolve().parent / "panel.py"),
             "downgrade-role", "DISPATCHER", "--repo", str(self.repo)],
            check=True, capture_output=True, text=True,
        )
        cli_res = json.loads(cli_proc.stdout)
        self.assertTrue(cli_res["readyForLegacyRestore"])
        self.assertEqual(cli_res["targetVersion"], v14_prov)
        raw_prov = self.settings.load()
        self.assertNotIn(pkey, raw_prov.get("profiles", {}))
        self.assertEqual(raw_prov["projects"][pkey]["HOST"]["model"], self.a["id"])
        args_host_pv = SimpleNamespace(roles="HOST", capabilities=str(self.caps), id="post-dg-prov",
                                       args=[], script=None, complex=False)
        self.assertEqual(batch(args_host_pv, self.settings, {})["targets"][0]["model"], self.a["id"])

        # Scenario D3 (C11): 14-role snapshot has catalog drift vs active 15-role snapshot (or live models) ->
        # downgrade detects catalogDrifted=True and converts all followed roles to custom so batch never blocks on drift!
        drifted_models = dict(models)
        first_key = next(iter(drifted_models))
        drifted_models[first_key] = dict(drifted_models[first_key], efforts=["low"])
        v14_drift = rec_cache.activate(
            {"schema": 1, "asOf": today_str, "cases": [_case("RED"), _case("HOST")]},
            drifted_models, rec_cache.active(),
        )
        v15_live = rec_cache.activate(
            {"schema": 1, "asOf": today_str, "cases": [_case("RED"), _case("HOST"), _case("DISPATCHER")]},
            models, v14_drift,
        )
        preview_dr = self.settings.change({"action": "preview", "version": v15_live, "problem": "routine"})
        self.change("profile", scope="project", mode="best", follow=True,
                    version=v15_live, problem="routine", comparison=preview_dr["comparison"])
        res_drift = downgrade.downgrade_role("DISPATCHER", repo=self.repo, models=models)
        self.assertTrue(res_drift["catalogDrifted"])
        self.assertNotIn(pkey, self.settings.load().get("profiles", {}))
        args_host5 = SimpleNamespace(roles="HOST", capabilities=str(self.caps), id="post-dg-drift",
                                     args=[], script=None, complex=False)
        self.assertEqual(batch(args_host5, self.settings, {})["targets"][0]["model"], self.a["id"])

        # Scenario E (C17): inherited T3_MODEL_WORKFLOW grouped card from another repo is discarded when explicit
        # --repo/--thread/--task identify a new batch!
        import os
        from batches import context as batch_context
        stale_card = self.caps.parent / "other-repo-card.json"
        stale_card.write_text(json.dumps({
            "taskMeta": {
                "coordinatorThreadId": "D-other",
                "modelConfig": {
                    "_routing": {
                        "version": 1, "project": "other-proj-key",
                        "thread": "group-g-other", "task": "task-other", "groupId": "g-other",
                    }
                }
            }
        }), encoding="utf-8")
        old_env = os.environ.get("T3_MODEL_WORKFLOW")
        os.environ["T3_MODEL_WORKFLOW"] = str(stale_card)
        try:
            b_args = SimpleNamespace(repo=str(self.repo), thread="new-thread", task="new-task",
                                     workflow=None, scope="global", group=None, override=None)
            ctx_settings, _pins = batch_context(b_args)
            self.assertEqual(ctx_settings.keys["thread"], Settings(self.repo, "new-thread", "new-task").keys["thread"])
            self.assertIsNone(ctx_settings.group_id)
        finally:
            if old_env is None:
                os.environ.pop("T3_MODEL_WORKFLOW", None)
            else:
                os.environ["T3_MODEL_WORKFLOW"] = old_env
