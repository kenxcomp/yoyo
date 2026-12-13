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
